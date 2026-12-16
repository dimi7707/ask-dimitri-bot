# adb-003-scope-verdict-visibility — Unbounded question length and no visibility into the scope-classifier fallback

| | |
|---|---|
| **Status** | Implemented |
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
  `OUT_OF_SCOPE_LABEL` nor `IN_SCOPE_LABEL`, the system SHALL emit a log record, at **WARNING**
  level or higher, containing that raw verdict string.
  *(Amended by adb-005: the record now carries only the verdict's length in characters, never the
  string — a model can echo the question back as its verdict.)*
- **AC-4** — WHEN `classify_scope` receives a verdict whose `strip().upper()` equals `IN_SCOPE_LABEL`
  or `OUT_OF_SCOPE_LABEL` exactly, the system SHALL NOT emit the AC-3 log record — either is an
  explicit, recognized answer rather than an anomaly, and logging either on every ordinary request
  would bury the signal AC-3 exists to surface.
- **AC-5** *(invariant)* — `classify_scope`'s return value SHALL NOT change for any input: it SHALL
  continue to return `False` if and only if `verdict.strip().upper() == OUT_OF_SCOPE_LABEL`,
  regardless of whether AC-3's logging fires.
- **AC-6** *(invariant)* — *(Amended by adb-005: the record carries the verdict's length, not the string.)* The AC-3 log record SHALL NOT contain the raw verdict string and SHALL NOT
  contain the original `question` text. The project's PII policy (tracked as an open decision
  blocking roadmap item C9) has not been made yet, and the ticket itself only asks for the
  verdict — logging the question as "useful context" would pre-empt a policy decision that has not
  been taken.

## Open questions

Raised while drafting, then expanded by the blindspot pass. All resolved with the requester before
planning.

### OQ-1 — What log level makes AC-3 actually visible, given the app configures no logging today? — **Closed**

`app/main.py` calls no `logging.basicConfig` / `dictConfig`, and nothing else in `app/` logs
anything (confirmed by search). Python's root logger defaults to `WARNING` with a last-resort
handler to stderr when no handler is configured, and AWS Lambda's Python runtime attaches its own
handler at the same default — so a log call at `WARNING` or higher surfaces in both local `uvicorn`
and production without adding any logging configuration, while `INFO` would be silently dropped in
both.

**Decision: `WARNING`.** Also the semantically correct level — an unrecognized classifier verdict
is an anomaly signal, not routine information. Drives AC-3.

*Rejected:* `ERROR`, because the classifier answering unexpected text is not a system failure — the
fallback still serves the request correctly; reserving `ERROR` for actual failures (a future
Bedrock `ClientError`, per roadmap C2) keeps the severity meaningful. `INFO`, because it is the
wrong severity for an anomaly signal — and, checked directly against this repo's default logging
configuration (none), a test asserting on `caplog` at `INFO` would in fact **fail** here too,
since `caplog` honors the logger's effective level (inherited `WARNING` from the unconfigured root
logger), not just the production gap the question is really about.

### OQ-2 — Does "the configured in-scope label" in AC-3/AC-4 mean `IN_SCOPE_LABEL` from `app/core/prompts.py`? — **Closed**

The ticket says to "revisar `app/core/prompts.py` para confirmar qué etiquetas espera
`SCOPE_CLASSIFIER_PROMPT`". `app/core/prompts.py:49` defines `IN_SCOPE_LABEL = "IN_SCOPE"` as the
only other label the prompt asks for.

**Decision: yes, `IN_SCOPE_LABEL`.** AC-3/AC-4 are phrased directly against that constant.
Confirmed rather than assumed silently, since it was the one piece of the ticket explicitly left
for implementation to "decide".

*Rejected:* logging every verdict that isn't `OUT_OF_SCOPE_LABEL` (i.e. also logging explicit
`IN_SCOPE` verdicts). That would fire on most normal requests, burying the anomaly signal AC-3
exists to surface — the opposite of what the ticket asks for.

### OQ-3 — Should the AC-3 log record ever include the question text? — **Closed**

The ticket asks only to log "el veredicto crudo", but does not say explicitly that the question
must stay out — and a reasonable future edit could add the question "for context" without
realizing it is choosing a PII stance the project has not decided (`Política de PII` is an open
item in the project roadmap, currently blocking C9).

**Decision: explicitly excluded, recorded as AC-6.** *(Amended by adb-005: the log contains only the verdict's length, since the verdict can echo the question.)*

*Rejected:* including the question for easier debugging. Correlating a logged verdict back to its
request is possible via existing request-level context (timestamp, and later a request ID under
C4) without putting user-submitted text in a log stream ahead of a PII policy decision.

## Constraints from the repo's own rules

- EARS phrasing and the invariant → enforcement bridge follow `docs/specs/README.md`.
- `tests/architecture/test_integration_boundaries.py` forbids any module outside a
  `*_provider.py` file from importing `boto3`/`botocore`/`langchain`/`llama_index`. Not triggered
  here — logging uses the standard library, not a vendor SDK.
- This repo has no `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md`, or ADR directory (same finding
  as `adb-002`). The authorities above, plus `openspec/specs/`, are what exists.
- `docs/specs/README.md` requires that a change altering a capability's observable contract name
  the `openspec/specs/` file it affects. AC-1 adds a second, observable validation scenario to
  `POST /chat` (a question past the length ceiling, not just a missing one) that
  `openspec/specs/rag-chat-api/spec.md`'s "Chat endpoint contract" requirement does not document
  today. See `plan.md`'s "Affected layers" for how this is closed, following the precedent
  `adb-002`'s OQ-7 set for the same situation.
