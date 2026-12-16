# adb-005-structured-rag-logging — Structured per-request logging of the RAG path

| | |
|---|---|
| **Status** | Implemented |
| **Ticket** | [ticket.md](./ticket.md) (adb-005) |
| **Type** | feature (observability) |
| **Related** | adb-003 (first logging; AC-6 forbids question text in logs), adb-004 (provider-error logging), adb-010 (rate limit), AWS-9 (blocked by this) |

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
- API logging configured in one place: JSON to stdout, level from an environment variable,
  compatible with the handler the Lambda runtime already installs. (`ingestion/` keeps its own
  `basicConfig`; it is a separate entry point and out of scope.)
- No change to the HTTP contract and no leak of the question or chunk text into logs.

## Non-goals

- CloudWatch metrics, alarms, dashboards, X-Ray (not tracked here).
- Logging provider failures (adb-004).
- Logging the question or chunk content (blocked by the PII policy referenced in the ticket and adb-003's AC-6).
- The `rate_limit` value of `answered_by` (adb-010 adds it if this lands first; otherwise a
  follow-up).
- Changing the `Protocol`s of the providers.

## Acceptance criteria

- **AC-1** — WHILE the effective log level admits INFO, WHEN a `/chat` request completes with a
  normal answer (any of the three `answered_by` values), the system SHALL emit exactly **one**
  summary record, with message `chat_request`, as a single line of valid JSON on stdout. IF a provider failure aborts the request, THEN no summary record is emitted (failure
  logging belongs to adb-004).
- **AC-2** — The summary record SHALL contain `request_id`, `language`, `in_scope`, `answered_by`,
  total `latency_ms` and, for each stage that ran, `classifier_ms`, `retrieval_ms` (embedding +
  similarity search) and `generation_ms`. These key names are part of the contract (CloudWatch
  queries depend on them), as are the envelope keys of every line: `timestamp`, `level`, `logger`,
  `message`, `request_id` (present whenever a request is in flight) and `exception` (when any). `latency_ms` runs from the start of the `/chat` handler to just before
  the summary is emitted: it excludes Lambda cold start and HTTP parsing and is not end-to-end. The
  key of a stage that did not run SHALL be absent, not `null`.
- **AC-3** — WHEN retrieval ran, the summary record SHALL contain `best_score`,
  `chunks_retrieved`, `chunks_over_threshold` and `similarity_threshold` (the value in force);
  WHEN retrieval did not run (`answered_by="scope_guard"`), those four keys SHALL be absent.
- **AC-4** — `answered_by` SHALL be `scope_guard` when the classifier declined the question,
  `threshold_guard` when retrieval ran but `best_score` was below `SIMILARITY_THRESHOLD`, and
  `generation` when an answer was generated.
- **AC-5** *(invariant)* — At any `LOG_LEVEL`, no log record emitted by application code (the
  `app.*` loggers) on the `/chat` path SHALL contain the text of the question, the text of any
  retrieved chunk, or any text produced by the model. WHEN the scope classifier's answer is not
  recognized, the existing warning SHALL record only that fact and the answer's length in
  characters, never the answer. Records logged with `exc_info` by adb-004's provider-failure
  handlers are excluded: they carry the exception text as the SDK or provider wrote it, which this
  spec does not filter (adb-004 AC-5 accepts the same). Records from third-party loggers are outside this guarantee; they
  are held at WARNING or above by AC-8's root level, not enforced here.
- **AC-6** *(invariant)* — All application log records emitted by route, dependency and service
  code while handling one HTTP request (any route, including `/health`) SHALL carry the same
  `request_id`, including those emitted by `classify_scope`; two different requests SHALL have
  different ids. WHEN running under Lambda, the id SHALL be the invocation's request id; otherwise
  (or when no Lambda context is present) a 32-character lowercase hex string (`uuid4().hex`). The
  id SHALL NOT be returned to the client. Records emitted by the framework's outermost error layer
  after the request code has unwound carry no id (accepted; see OQ-9).
- **AC-7** — The summary record's content SHALL NOT depend on `INCLUDE_DEBUG_CONTEXT`.
- **AC-8** — The system SHALL read the log level from the `LOG_LEVEL` environment variable
  (default `INFO`) and apply it to the application loggers (`app.*`) only; the root logger SHALL
  stay at `WARNING`, so third-party loggers (botocore, langchain, psycopg, …) never emit below
  WARNING whatever `LOG_LEVEL` says. Every record that reaches the root handler SHALL be emitted as
  JSON, without installing a duplicate handler when the runtime has already installed one.
  uvicorn's own `uvicorn`/`uvicorn.access` loggers do not propagate to the root and stay in
  uvicorn's text format locally (outside scope; Lambda does not use uvicorn). Valid `LOG_LEVEL`
  values are `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, case-insensitive; anything else
  (including empty, numeric and `WARN`) is invalid. IF `LOG_LEVEL` is invalid, THEN the system SHALL
  fall back to `INFO` and emit a JSON warning record, and SHALL NOT fail to start. A level above
  `INFO` suppresses the summary record (AC-1 is conditioned on this); this is accepted.
- **AC-9** — The status, body and headers of every `/chat` response, and the provider call
  sequence, SHALL be unchanged.

## Open questions

Raised by the blindspot pass and resolved with the requester. All **Closed**.

### OQ-1 — Summary record when the request fails — **Closed**
**Decision:** no summary on failure; only requests that complete with a normal answer are logged.
Provider failures are adb-004's ERROR log. Accepted trade-off: failed requests are absent from
calibration queries. Drives AC-1.

### OQ-2 — Absent fields and unrun stages — **Closed**
**Decision:** omit the key (no `null`), matching the ticket's "no `best_score`" wording. Drives
AC-2, AC-3.

### OQ-3 — Summary suppressed by `LOG_LEVEL` — **Closed**
**Decision:** acceptable; the summary is INFO, default level INFO, and raising the level silences
it. One mechanism, standard behavior. Drives AC-8.

### OQ-4 — Invalid `LOG_LEVEL` — **Closed**
**Decision:** fall back to `INFO` and log a warning; never fail a cold start over a typo. Drives
AC-8.

### OQ-5 — Record the configured threshold — **Closed**
**Decision:** add `similarity_threshold` whenever retrieval ran, since `best_score` is only
interpretable against the value in force and it will change during calibration. Drives AC-3.

### OQ-6 — Echo `request_id` to the client — **Closed**
**Decision:** no; the HTTP response does not change. A follow-up may add a header if support needs
it. Drives AC-6, AC-9.

### OQ-7 — Which requests are covered — **Closed**
**Decision:** JSON format and `request_id` are app-wide (including `/health`); only the summary
record is specific to `/chat`. Requests that fail validation (422) never reach the handler and get
no summary. Drives AC-6.

### OQ-8 — Coordination with adb-004 / adb-010 — **Closed**
**Decision:** assume adb-004 merges first; otherwise rebase. Because of OQ-1, adb-005 does not
depend on adb-004's handler and the two never log the same event. adb-010 adds `rate_limit` to
`answered_by` if this lands first.

### OQ-9 — Records after the request code unwinds — **Closed**
Raised by the independent spec review. The request-id middleware sits inside Starlette's outermost
error layer, so a record that layer emits for an unhandled exception is written after the id is
reset. **Decision:** accepted limitation for this ticket; provider failures are adb-004's handler,
which can be extended to carry the id as a follow-up. Drives AC-6.

### OQ-10 — Raw verdict in the adb-003 warning — **Closed**
Raised by the independent spec review: `classify_scope` logs the model's verdict with `%r`,
unbounded, which can echo the question. A first decision (truncate to 40 characters) was reversed
after the second independent review: a truncated echo is still question text. **Decision:** log
only that the answer was unrecognized and its length. Rejected: truncation or exclusion from AC-5
(both leave a possible echo). Cost accepted: the raw text adb-003 wanted to see is gone. Drives
AC-5.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS.
- `openspec/specs/rag-chat-api` — capability contract of `/chat`; AC-9 keeps it unchanged.
- `tests/architecture/test_integration_boundaries.py` — SDK imports stay inside `*_provider.py`;
  timing must live in the route/services, not in providers.
- adb-003 AC-6 — no question text in logs. This change **amends adb-003's AC-3 and AC-6**, which
  require the raw verdict string to be logged: the warning now carries only the length (OQ-10).
  Task 2.5 adds an "Amended by adb-005" note to that spec and updates its tests.
- No ADRs and no `CLAUDE.md`/`AGENTS.md` exist in this repo.
