# adb-003-scope-verdict-visibility — Unbounded question length and no visibility into the scope-classifier fallback

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-003) |
| **Type** | chore (cost guardrail + observability) |
| **Related** | n/a — roadmap item C3; C2 (Bedrock error handling) and C4 (RAG-wide structured logging) are explicitly out of scope, tracked separately |

## Problem

Two small gaps in the chat request path, verified against the code on 2026-12-09:

1. `ChatRequest.question` (`app/models/schemas.py:7`) declares `min_length=1` only. Nothing
   bounds the upper end, so an arbitrarily long question pays the same path as a short one — up
   to three Bedrock calls per request (scope classifier, embeddings, generation) — with no cost
   ceiling on the input that drives all three.
2. `classify_scope` (`app/services/generation.py:20-28`) treats any verdict other than exactly
   `OUT_OF_SCOPE_LABEL` as in-scope. That fallback is deliberate — the similarity-threshold guard
   still filters the final answer, so the docstring is correct and is not being changed — but it is
   invisible. When Nova Micro answers something that is neither `OUT_OF_SCOPE` nor the expected
   `IN_SCOPE` label, nothing records that it happened. In production, where
   `INCLUDE_DEBUG_CONTEXT` is `false`, there is no way to notice the classifier drifting into
   unanticipated text until someone reports a wrong answer.

Both gaps are invisible today precisely because nothing fails: an over-long question returns 200,
and an unrecognized verdict is silently treated the same as an explicit `IN_SCOPE`.

## Goals

- `ChatRequest.question` is rejected at validation time, before any provider is called, once it
  exceeds a stated length ceiling.
- A question within that ceiling behaves exactly as it does today — same validation, same
  downstream calls.
- When `classify_scope` receives a verdict that is neither the out-of-scope label nor the expected
  in-scope label, that raw verdict becomes visible outside the process, independent of
  `INCLUDE_DEBUG_CONTEXT`.
- The fallback decision itself (an unrecognized verdict is treated as in-scope) is unchanged bit
  for bit — this is an observability addition, not a behavior change.

## Non-goals

- Changing the scope-classification criterion, the fallback decision, or `SCOPE_CLASSIFIER_PROMPT`.
- Structured logging across the rest of the RAG path (retrieval, generation) — roadmap item **C4**,
  a separate ticket.
- Bedrock error handling (`ClientError`, throttling) — roadmap item **C2**.
- Making the question-length ceiling configurable via `Settings`. The ticket gives a fixed number
  (500); nothing in the ticket or the roadmap asks for a runtime knob, and adding one would be
  scope the ticket did not request.

## Acceptance criteria

- **AC-1** *(invariant)* — The system SHALL reject any `ChatRequest.question` longer than **500**
  characters at request-validation time, before any provider is called.
- **AC-2** — WHEN `question` is 500 characters or fewer, the system SHALL accept and process the
  request exactly as it does today — no new rejection, no change to which providers are called or
  in what order.
- **AC-3** — WHEN `classify_scope` receives a verdict whose `strip().upper()` is neither
  `OUT_OF_SCOPE_LABEL` nor the configured in-scope label, the system SHALL emit a log record
  containing that raw verdict string.
- **AC-4** — WHEN `classify_scope` receives a verdict whose `strip().upper()` equals the configured
  in-scope label exactly, the system SHALL NOT emit the AC-3 log record — an explicit "in scope" is
  not an anomaly, and logging it on every ordinary request would bury the signal AC-3 exists to
  surface.
- **AC-5** *(invariant)* — `classify_scope`'s return value SHALL NOT change for any input: it SHALL
  continue to return `False` if and only if `verdict.strip().upper() == OUT_OF_SCOPE_LABEL`,
  regardless of whether AC-3's logging fires.

## Open questions

Raised while drafting; the blindspot pass may add more before any question here is closed.

### OQ-1 — What log level makes AC-3 actually visible, given the app configures no logging today?

`app/main.py` calls no `logging.basicConfig` / `dictConfig`, and nothing else in `app/` logs
anything (confirmed by search). Python's root logger defaults to `WARNING` with a last-resort
handler to stderr when no handler is configured. A log call at `INFO` would be silently dropped
under that default in both local `uvicorn` and the Lambda/Mangum deployment — which would make
AC-3 true in the test suite (via `caplog`, which captures regardless of level) and false in
production, the one place this ticket is written for.

### OQ-2 — Does "the configured in-scope label" in AC-3/AC-4 mean `IN_SCOPE_LABEL` from `app/core/prompts.py`?

The ticket says to "revisar `app/core/prompts.py` para confirmar qué etiquetas espera
`SCOPE_CLASSIFIER_PROMPT`". `app/core/prompts.py:49` defines `IN_SCOPE_LABEL = "IN_SCOPE"` as the
only other label the prompt asks for, so AC-3/AC-4 are phrased against that constant rather than a
new one. Flagged here rather than assumed silently, since it is the one piece of the ticket that
was left for implementation to "decide".

## Constraints from the repo's own rules

- EARS phrasing and the invariant → enforcement bridge follow `docs/specs/README.md`.
- `tests/architecture/test_integration_boundaries.py` forbids any module outside a
  `*_provider.py` file from importing `boto3`/`botocore`/`langchain`/`llama_index`. Not triggered
  here — logging uses the standard library, not a vendor SDK.
- This repo has no `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md`, or ADR directory (same finding
  as `adb-002`). The authorities above, plus `openspec/specs/`, are what exists.
