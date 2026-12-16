# adb-007-normalize-message-content — Generation provider returns `message.content` unnormalized

| | |
|---|---|
| **Status** | Implemented |
| **Ticket** | [ticket.md](./ticket.md) (adb-007) |
| **Type** | bug (latent) / chore |
| **Related** | adb-004 (provider error handling — its code has since landed; `generate`'s `message.content` read stays outside its translation `try`, so the no-text error is not mistranslated as an outage), adb-003 (`classify_scope` unrecognized-verdict fallback) |

## Problem

Verified against `main` (3440d2f; line numbers are as of then — adb-004 has since moved `generate` down the file):

- `BedrockGenerationProvider.generate` (`app/integrations/generation/bedrock_provider.py:74-81`)
  returns `message.content` exactly as LangChain gives it. The `GenerationProvider` protocol
  (`app/integrations/generation/base.py:8`) promises `str`.
- With Anthropic models on Bedrock, LangChain may return `content` as a **list of blocks**
  (`[{"type": "text", "text": "..."}]`) instead of a `str`. With the default model (Nova Micro) this
  does not happen today, so nothing fails.
- When it does happen, a non-`str` value reaches two consumers: `classify_scope`
  (`app/services/generation.py:32`) calls `.strip()` on it and raises `AttributeError`, and the
  answer path hands it to `ChatResponse.answer`, which fails validation. Either way the visitor
  gets a 500.
- Every existing provider/service test mocks `content` as a `str`, so the gap is invisible to the
  suite.

The promised "swap `BEDROCK_MODEL_ID` to an Anthropic model without touching code" therefore does
not hold.

## Goals

- `generate` always returns a `str`, whichever shape the chat model's `content` has.
- A swap to an Anthropic model on Bedrock yields working answers and a working scope classifier.
- A model response that contains no usable text is handled by a deliberate, documented behavior
  rather than by an accidental empty answer.

## Non-goals

- Changing the default model, or testing against real Claude on Bedrock (ticket, out of scope).
- Tool use, images, or streaming support (ticket, out of scope).
- Mapping provider errors to HTTP responses — adb-004. This change only decides *what the provider
  raises* when no text comes back.
- Changing the `GenerationProvider` protocol, `classify_scope`, or `generate_answer`: the fix lives
  in `*_provider.py` only (ticket AC).

## Acceptance criteria

- **AC-1** — WHEN the chat model returns `content` as a `str` containing at least one
  non-whitespace character, `generate` SHALL return it unchanged (not stripped, not altered).
- **AC-2** — WHEN the chat model returns `content` as a list, `generate` SHALL return the text of
  its text parts concatenated in list order with **no separator**, where a text part is a block with
  `"type": "text"` and a `str` `"text"` value, or an element that is itself a `str`.
- **AC-3** — WHEN the list contains elements that are not text parts — blocks of another `type`, or
  `"type": "text"` blocks whose `"text"` is missing or not a `str` — `generate` SHALL ignore them
  without raising and without logging, and the returned text SHALL equal what the text parts alone
  would produce.
- **AC-4** — IF the resulting text is empty or consists only of whitespace — `content` is `""`,
  whitespace-only, an empty list, a list with no text parts, or a list whose text parts are all
  whitespace-only — THEN `generate` SHALL raise an error to its caller rather than return a string.
  "Whitespace" is what Python's `str.strip()` removes; exotic characters it keeps (e.g. a zero-width
  space) count as text.
- **AC-5** *(invariant)* — `generate` SHALL either return a non-blank `str` or raise; no value of
  any other type, and no blank string, SHALL reach `classify_scope`, `generate_answer` or
  `ChatResponse.answer`. This includes `content` of an unexpected type (`None`, a dict, a number),
  which raises the AC-4 error.
- **AC-6** — WHEN the provider yields list-shaped content, `classify_scope` and `generate_answer`
  SHALL each produce the same result as for the equivalent plain-`str` content (service-level test).
- **AC-7** — IF the classifier's generation has no text, THEN the request SHALL fail through the
  AC-4 error, not fall back to in-scope; `classify_scope`'s adb-003 fallback for *non-blank*
  unrecognized verdicts is unchanged.
- **AC-8** *(invariant)* — No module outside `*_provider.py` files SHALL import `boto3`, `botocore`,
  `langchain*` or `llama_index*`; the content-shape handling stays inside the provider. (The ticket's
  further constraint that the production change touch only `bedrock_provider.py` is a process
  check, tracked in tasks 5.3, not an invariant: no automated gate can enforce it.)
- **AC-9** — The existing behavior for non-blank `str` content SHALL be preserved: the full
  existing suite stays green with no edits to its current assertions.

## Open questions

Raised by the blindspot pass and resolved with the requester before planning.

### OQ-1 — What is raised when no text comes back? — **Closed**

At spec time adb-004's domain errors were not yet in code on `main` (they have since landed), and its OQ-6 says a malformed provider response surfaces
as 500, not a translated outage.

**Decision:** a provider-local exception defined in `bedrock_provider.py`. No coupling to adb-004's
merge order; under adb-004 it surfaces as the generic 500. This deliberately **supersedes the
ticket's conditional** ("reuse adb-004's domain errors if they exist"): the requester chose local
even if adb-004 merges first, because an empty generation is not an outage. Drives AC-4.

### OQ-2 — Does whitespace-only text count as "no text"? — **Closed**

**Decision:** yes. Blank (empty or whitespace-only) text raises. Non-blank text is returned
verbatim, never stripped. Drives AC-1, AC-4.

### OQ-3 — Separator, and malformed text blocks — **Closed**

**Decision:** join with `""` (faithful to the model's output). A `"type": "text"` block lacking a
`str` `"text"` is treated like a non-text block and ignored. Drives AC-2, AC-3.

### OQ-4 — `content` of an unexpected type — **Closed**

**Decision:** raises the same AC-4 error, so the "always `str` or raise" invariant holds for every
input. Drives AC-5.

### OQ-5 — Empty classifier verdict changes behavior — **Closed**

Previously `""` fell through to in-scope (adb-003 fallback, logged).

**Decision:** accepted. A no-text generation is a provider failure on both paths; `classify_scope`
is not touched. Drives AC-7.

### OQ-6 — Should ignored blocks leave a trace? — **Closed**

**Decision:** no; silent. Non-text blocks (e.g. thinking) are expected, not anomalies. Drives AC-3.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow, EARS, status lifecycle.
- [`tests/architecture/test_integration_boundaries.py`](../../../tests/architecture/test_integration_boundaries.py)
  — SDK/framework imports allowed only in `*_provider.py` (AC-8).
- [`app/integrations/generation/base.py`](../../../app/integrations/generation/base.py) — the
  `GenerationProvider` protocol (`-> str`), unchanged by this ticket.
- No `CLAUDE.md` or `docs/adr/` exists in the repo; the review leans on the generic checklist plus
  the two rules above.
