# adb-007-normalize-message-content — plan

## Context

`BedrockGenerationProvider.generate` (`app/integrations/generation/bedrock_provider.py:74-81` at spec time) ends
with `return message.content`. The `GenerationProvider` protocol (`app/integrations/generation/base.py:8`)
declares `-> str`, and both consumers rely on it:

- `classify_scope` (`app/services/generation.py:31-32`) calls `verdict.strip().upper()`.
- `generate_answer` (`app/services/generation.py:17`) returns the value straight into
  `ChatResponse.answer`.

`ChatBedrock` returns `content` as a `str` for Nova Micro and may return a list of blocks for
Anthropic models. Existing provider tests build the fake chat model with `content=self._answer`, a
`str` (`tests/integrations/generation/test_bedrock_provider.py:39`), so the list path is untested.

## Decisions

### Normalize in a module-level function inside `bedrock_provider.py`, applied at the single return of `generate`

`_extract_text(content: object) -> str` is a pure function next to the class; `generate` ends with
`return _extract_text(message.content)`. It needs no SDK import: it works on plain `str`/`list`/`dict`.
The rule is the spec's: `str` → itself; `list` → join (`""`) of `str` elements and of `block["text"]`
for dict blocks with `block.get("type") == "text"` and a `str` `"text"`; anything else (including
`None`) → no text. If the result is blank (`not result.strip()`), raise.

*Rejected:* normalizing in `app/services/generation.py` — it would put knowledge of LangChain's
content shape outside the provider and break the ticket's "lives only in `*_provider.py`"
(AC-8). *Rejected:* a shared helper in a new non-provider module — it would be one more place the
shape is known, for one caller. *Rejected:* a `normalize` hook on the `GenerationProvider` protocol —
changes a contract nothing else needs changed.

### The no-text error is local: `EmptyGenerationError(Exception)` in `bedrock_provider.py`

The provider-local exception named in the spec (OQ-1). Its message is fixed text plus two
diagnostics that cannot carry model output: the Python type name of `content` (`type(content).__name__`)
and, for a list, its length (e.g. `generation returned no text (content: list, 2 items)`). Block `type`
values are deliberately **not** included: they come from the model response and are unbounded, and
OQ-6 promised ignored blocks leave no trace. That is enough to tell `None` from an empty list from a
list of non-text blocks after a model swap; nothing the model wrote reaches a log or a response by
this route. Under adb-004 it is not
translated and reaches the generic 500 handler (adb-004 OQ-6: malformed response → 500).

*Rejected:* reusing adb-004's `ProviderUnavailableError` — not in code at spec time (since landed), it would have forced a merge
order, and an empty generation is not an outage. *Rejected:* a base `ProviderError` — adb-004
already rejected one because nothing would catch it. *Rejected:* returning `""` — the symptom is
the ticket's very problem moved one layer down.

If adb-004 merges first, the implementer may keep this class unchanged; folding it into the shared
errors module is a separate decision, not part of this change.

### Non-blank text is returned verbatim; blankness is only a test, not a transform

The blank check uses `strip()` on a copy to decide whether to raise; the returned value is the
unstripped join (AC-1, AC-2). *Rejected:* returning the stripped text — alters the model's output for
the `str` path that works today (AC-9).

## Affected layers

| Layer | File | Change |
|---|---|---|
| Integrations (provider) | `app/integrations/generation/bedrock_provider.py` | Add `EmptyGenerationError` and `_extract_text`; `generate` returns `_extract_text(message.content)`. |
| Tests (provider) | `tests/integrations/generation/test_bedrock_provider.py` | The fake chat model accepts any `content`; new cases per AC-1..AC-5. |
| Tests (service) | `tests/services/test_generation.py` | Service-level cases with a provider whose chat model returns list content (AC-6, AC-7). |
| API / services / models | — | **No change.** `classify_scope`, `generate_answer`, `ChatResponse` untouched. |

**Dependency direction assumed (matches today's code):** `api → services → integrations`. The change
adds no import: `_extract_text` and the exception use only builtins, so nothing new crosses a
boundary. `openspec/specs/` capability files: none altered. For non-blank `str` content nothing observable
changes. A blank answer or classifier verdict used to flow on (an empty answer, or in-scope) and is now
a 500 — reviewed: `openspec/specs/rag-chat-api/spec.md` has only the scenario that a valid question
returns a non-empty `answer` string, which this change reinforces, so no capability file needs an edit; the 500's shape is adb-004's.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-5 | `generate` returns a non-blank `str` or raises; never any other type or a blank string. | `_extract_text` in `bedrock_provider.py` — `generate` has exactly one `return`, and it is the call to it. | `tests/integrations/generation/test_bedrock_provider.py`: parametrized over the ten no-text inputs of tasks 3.3 (`""`, `"  \n"`, `[]`, `[{"type": "image"}]`, `[{"type": "text"}]`, `[{"type": "text", "text": 5}]`, `[{"type": "text", "text": "  "}]`, `None`, `{}`, `7`) — each raises `EmptyGenerationError`; and over valid shapes asserting `isinstance(result, str)` and non-blank. |
| AC-8 | No SDK/framework import outside `*_provider.py`. | `tests/architecture/test_integration_boundaries.py` (existing) — the one chokepoint. | The existing architecture test run green. |

The ticket's stronger "change lives only in `*_provider.py`" is **not** an invariant of the spec: no gate
can enforce it (see Gates). It is a process check, tasks 5.3.

## Gates this change adds

**None added.** AC-8 leans on the existing `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework`.
Stated honestly, what it rejects: any module outside `*_provider.py` importing `boto3`, `botocore`,
`langchain*` or `llama_index*`. What still passes it: editing `app/services/generation.py` or any other
file without such an import. So "the production change lives only in `bedrock_provider.py`" is **not** machine-enforced;
it is verified by reading the implementing PR's file list (task 5.3), and no new gate is promised.

## Risks / trade-offs

- **An empty classifier verdict now fails the request** instead of falling back to in-scope (AC-7,
  OQ-5). Accepted by the requester. Mitigation: it is rare, and under adb-004 it is a clean 500.
- **A text block with an unexpected shape is silently dropped** (AC-3). If a future model puts the
  answer under a different key, the visitor sees the no-text error rather than a partial answer.
  Accepted: failing loudly is the safer side, and the error is the signal.
- **Anthropic block shapes are verified only against the documented format**, not a live call
  (Non-goal). The first real swap should be smoke-tested by the operator.
- **Concatenating with `""`** could glue two blocks the model meant as separate paragraphs; chosen
  for fidelity (OQ-3).

## Rollout & rollback

No flag, no migration. adb-004 has since merged (code included); its plan reads
`message.content` *outside* the `try` that translates provider failures. That placement is a
constraint on both merge orders: `_extract_text` must stay outside any such `try`, or
`EmptyGenerationError` would be mistranslated as an outage. With it respected, there is no ordering
constraint with adb-004 or any other open spec. Behavior for
non-blank `str` content, the only shape in use today, is identical. Rollback is a revert of the single
commit. Post-deploy signal: none needed for Nova Micro; after a model swap, `/chat` returning a normal
answer (not 500) is the signal.

## ADR impact

None. The repo keeps no ADRs; the decision (normalize at the provider boundary, local error) is
recorded above.
