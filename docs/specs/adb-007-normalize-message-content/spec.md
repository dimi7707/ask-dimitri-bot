# adb-007-normalize-message-content — Generation provider returns `message.content` unnormalized

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-007) |
| **Type** | bug (latent) / chore |
| **Related** | adb-004 (provider error handling — spec PR open; decides how a non-outage provider failure surfaces), adb-003 (`classify_scope` unrecognized-verdict fallback) |

## Problem

Verified against `main` (3440d2f):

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

- **AC-1** — WHEN the chat model returns `content` as a `str`, `generate` SHALL return it
  unchanged. *(Refined by OQ-2 if whitespace-only text is treated as "no text".)*
- **AC-2** — WHEN the chat model returns `content` as a list, `generate` SHALL return the text of
  its text parts concatenated in list order, where a text part is a block with `"type": "text"` or
  an element that is itself a `str`. *(Separator and malformed-block handling pending OQ-1, OQ-3.)*
- **AC-3** — WHEN the list contains blocks that are not text parts, `generate` SHALL ignore them
  without raising, and the returned text SHALL equal what the text parts alone would produce.
- **AC-4** — IF the response contains no text (empty string, empty list, or a list with no text
  parts), THEN `generate` SHALL raise an error rather than return an empty string. *(Error type,
  whitespace and `None` handling pending OQ-1, OQ-2, OQ-4.)*
- **AC-5** *(invariant)* — `generate` SHALL return a `str` for every non-raising path; no other
  type SHALL reach `classify_scope`, `generate_answer` or `ChatResponse.answer`.
- **AC-6** — WHEN the provider yields list-shaped content, `classify_scope` and `generate_answer`
  SHALL each produce the same result as they do for the equivalent plain-`str` content (service-level
  test).
- **AC-7** *(invariant)* — The change SHALL be confined to `*_provider.py` files; no module outside
  them imports `boto3`, `botocore`, `langchain*` or `llama_index*`, and `tests/architecture/`
  stays green.
- **AC-8** — The existing behavior for `str` content SHALL be preserved: the full existing suite
  stays green with no edits to its current assertions.

## Open questions

Raised by the blindspot pass; all to be resolved with the requester before planning.

### OQ-1 — What exactly is raised when no text comes back, and is it translated by adb-004? — **Open**

The ticket recommends a "clear provider error" and says to reuse adb-004's domain errors if they
exist, else a simple local exception. adb-004's spec is not merged, so its errors
(`ProviderThrottledError`, `ProviderUnavailableError`) do not exist on `main`; and adb-004's own
OQ-6 says a *malformed* provider response is **not** translated and surfaces as 500
("Internal server error."). An empty generation is exactly that class. Decision needed: a local
exception defined in `bedrock_provider.py` (surfaces as 500 under adb-004, no coupling), or wait and
reuse an adb-004 type (maps to 503, couples the two tickets' merge order).

### OQ-2 — Does whitespace-only text count as "no text"? — **Open**

`[{"type": "text", "text": "  \n"}]` or `"   "` contains a text part but no usable text. If it
counts as text, an empty-looking answer reaches the visitor; if not, AC-1 ("`str` unchanged") gains
an exception. Also decides whether returned text is stripped or kept verbatim.

### OQ-3 — Separator between concatenated text blocks, and malformed text blocks — **Open**

Anthropic may split one reply across several text blocks. Joining with `""` is faithful to the
model's output; `"\n"` or `" "` would insert characters the model did not emit. Separately: a block
`{"type": "text"}` with no `text` key, or with a non-`str` `text`, is malformed — ignore it like a
non-text block, or raise?

### OQ-4 — `content` of an unexpected type (`None`, dict, number) — **Open**

The ticket covers `str` and list only. `None` or a bare dict would today pass through to a
validation error. Should AC-5's "always `str`" invariant make those raise the same no-text error, or
is that scope creep?

### OQ-5 — `classify_scope` with an empty verdict changes behavior — **Open**

Today an empty classifier answer (`""`) is treated as in-scope by adb-003's deliberate fallback (and
logged as unrecognized). If AC-4 makes an empty generation raise, an empty classifier verdict now
fails the whole request instead of falling through to retrieval. Is that the intended outcome, or
should the classifier path keep its lenient fallback for no-text responses?

### OQ-6 — Should ignored blocks leave a trace? — **Open**

Silently dropping non-text blocks could hide, say, a refusal or tool-use block the operator would
want to know about. Log at DEBUG/WARNING the types of ignored blocks (never their content), or stay
silent as the ticket implies?

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow, EARS, status lifecycle.
- [`tests/architecture/test_integration_boundaries.py`](../../../tests/architecture/test_integration_boundaries.py)
  — SDK/framework imports allowed only in `*_provider.py` (AC-7).
- [`app/integrations/generation/base.py`](../../../app/integrations/generation/base.py) — the
  `GenerationProvider` protocol (`-> str`), unchanged by this ticket.
- No `CLAUDE.md` or `docs/adr/` exists in the repo; the review leans on the generic checklist plus
  the two rules above.
