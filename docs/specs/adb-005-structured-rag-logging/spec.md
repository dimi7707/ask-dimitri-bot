# adb-005-structured-rag-logging — Structured per-request logging of the RAG path

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-005) |
| **Type** | feature (observability) |
| **Related** | adb-003 (first logging; question-text restriction D1), adb-004 (provider-error logging), adb-010 (rate limit), AWS-9 (blocked by this) |

## Problem

Verified against `main` (3440d2f):

- `app/api/routes/chat.py` leaves no trace of a request. The only logging in `app/` is the
  `logger.warning` in `classify_scope` (adb-003); the rest is `ingestion/ingest.py`.
- In production `INCLUDE_DEBUG_CONTEXT=false`, so similarity scores appear nowhere. The operator
  calibrating `SIMILARITY_THRESHOLD` (AWS-9) cannot see which guard answered a request or how close
  it came to the threshold, and the only way to see scores is to turn on the flag that exposes raw
  chunks in the HTTP response.
- Nothing correlates the log lines of one request, and nothing records where a request's time went
  (classifier vs. embedding+retrieval vs. generation).

## Goals

- One machine-parseable summary record per `/chat` request saying which guard acted, with which
  scores and counts, and how long each stage took — enough to tune the threshold from CloudWatch
  Logs Insights.
- A shared `request_id` on every log line of a request.
- Logging configured in one place: JSON to stdout, level from an environment variable, compatible
  with the handler the Lambda runtime already installs.
- No change to the HTTP contract and no leak of the question or chunk text into logs.

## Non-goals

- CloudWatch metrics, alarms, dashboards, X-Ray (not tracked here).
- Logging provider failures (adb-004).
- Logging the question or chunk content (blocked by the PII policy, adb-003 D1).
- The `rate_limit` value of `answered_by` (adb-010 adds it if this lands first; otherwise a
  follow-up).
- Changing the `Protocol`s of the providers.

## Acceptance criteria

- **AC-1** — WHEN a `/chat` request completes with a response, the system SHALL emit exactly **one**
  summary record, as a single line of valid JSON on stdout.
- **AC-2** — The summary record SHALL contain `request_id`, `language`, `in_scope`, `answered_by`,
  `latency_ms` (total) and per-stage latencies for the stages that ran (scope classifier,
  embedding+retrieval, generation).
- **AC-3** — WHEN retrieval ran, the summary record SHALL contain `best_score`,
  `chunks_retrieved` and `chunks_over_threshold`; WHEN retrieval did not run
  (`answered_by="scope_guard"`), those fields SHALL be absent.
- **AC-4** — `answered_by` SHALL be `scope_guard` when the classifier declined the question,
  `threshold_guard` when retrieval ran but `best_score` was below `SIMILARITY_THRESHOLD`, and
  `generation` when an answer was generated.
- **AC-5** *(invariant)* — No log record emitted on the `/chat` path SHALL contain the text of the
  question or the text of any retrieved chunk.
- **AC-6** *(invariant)* — All log records of one request SHALL carry the same `request_id`,
  including those emitted by `classify_scope`; two different requests SHALL have different ids.
  WHEN running under Lambda, the id SHALL be the invocation's request id; otherwise a UUID.
- **AC-7** — The summary record's content SHALL NOT depend on `INCLUDE_DEBUG_CONTEXT`.
- **AC-8** — The system SHALL read the log level from the `LOG_LEVEL` environment variable and emit
  application logs as JSON, without installing a duplicate handler when the runtime has already
  installed one on the root logger.
- **AC-9** — The status, body and headers of every `/chat` response, and the provider call
  sequence, SHALL be unchanged.

## Open questions

Raised by the blindspot pass; each must be resolved with the requester before planning.

### OQ-1 — Summary record when the request fails
AC-1 says "completes with a response". If a provider raises mid-request (adb-004 turns that into
429/503/500), is a summary still emitted? If not, failed requests are invisible to the calibration
queries (survivorship bias); if so, `answered_by` needs a value the ticket doesn't list.

### OQ-2 — Value of absent fields and unrun stages
For `scope_guard`, the ticket says no `best_score`/`chunks_*`. For stage latencies of stages that
did not run (no embedding on `scope_guard`, no generation on `threshold_guard`): omit the key, or
emit `null`? Logs Insights queries differ.

### OQ-3 — Summary suppressed by `LOG_LEVEL`
If the summary is INFO and an operator sets `LOG_LEVEL=WARNING`, the calibration data silently
disappears. Is that acceptable, or must the summary be emitted regardless of `LOG_LEVEL`?

### OQ-4 — Invalid `LOG_LEVEL`
A typo (`LOG_LEVEL=verbose`): fail at startup, or fall back to a default? Failing a Lambda cold
start over a logging typo is costly; silently ignoring hides the misconfiguration.

### OQ-5 — Record the configured threshold?
`best_score` is only interpretable against the `SIMILARITY_THRESHOLD` in force, and that value will
change during calibration. The ticket doesn't list it. Add `similarity_threshold` to the record?

### OQ-6 — Echo `request_id` to the client?
Returning it (e.g. an `X-Request-ID` header) would let a user report a failing request, but AC-9
and the ticket say the HTTP response does not change.

### OQ-7 — Which requests are covered?
`/health` and 422 validation failures never reach the `/chat` handler. Does the `request_id`
correlation and JSON format apply app-wide, with only the summary record specific to `/chat`?

### OQ-8 — Coordination with adb-004 / adb-010
Both edit `chat.py`; adb-004's spec is still open. Merge order, and who owns the failure-path
record (OQ-1), must be settled so the two don't both log or both skip.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS.
- `openspec/specs/rag-chat-api` — capability contract of `/chat`; AC-9 keeps it unchanged.
- `tests/architecture/test_integration_boundaries.py` — SDK imports stay inside `*_provider.py`;
  timing must live in the route/services, not in providers.
- adb-003 decision D1 — no question text in logs.
- No ADRs and no `CLAUDE.md`/`AGENTS.md` exist in this repo.
