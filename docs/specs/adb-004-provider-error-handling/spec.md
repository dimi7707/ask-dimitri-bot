# adb-004-provider-error-handling — Provider failures on `/chat` leak as raw 500s

| | |
|---|---|
| **Status** | Implemented |
| **Ticket** | [ticket.md](./ticket.md) (adb-004) |
| **Type** | feature (error contract) |
| **Related** | adb-002 (closed the timeout half of C2), adb-005 / adb-006 / adb-010 / adb-011 (touch the same files; out of scope here) |

## Problem

Verified against `main` (3440d2f):

- `app/main.py` registers no exception handler and `app/api/routes/chat.py` has no `try/except`.
  Any failure inside the three providers (four call sites) on the `/chat` path — Bedrock embeddings, Bedrock
  generation (also used by the scope classifier), and the pgvector similarity search — escapes as an
  unhandled exception.
- The visitor of the public page therefore gets a bare `500`, and depending on the runtime the
  response or the platform logs carry the SDK's message and traceback. The operator gets no stable,
  deliberate log record of *which* provider failed or why.
- A throttled request and a dead database are indistinguishable to the frontend: both are `500`,
  so the frontend cannot tell "try again in a moment" from "something is broken".
- The architecture rule (`tests/architecture/test_integration_boundaries.py`) forbids importing
  `boto3`/`botocore`/`langchain`/`llama_index` outside `*_provider.py`, so the API layer cannot be
  written to catch SDK exceptions even if it wanted to.

## Goals

- A provider failure on `/chat` produces a short, generic, stable error response whose status says
  what class of failure it was (throttled vs. unavailable vs. unexpected).
- The failure detail (original exception, traceback) goes to the log, never to the response.
- A successful request is unchanged.

## Non-goals

- Structured/RAG-wide logging, request ids, scores, latencies → adb-005.
- The response when the daily question limit is exhausted → adb-010 (not a provider error).
- Retries or circuit breakers beyond the bounded retries adb-002 already configured.
- Errors in the ingestion script (`ingestion/`) and the write-path methods of the vector store
  (`upsert_*`, `delete_*`) — the ticket scopes translation to the `/chat` read path.
- CORS headers on error responses → adb-006.
- Localizing the error text to the question's language; a short stable `detail` is enough.

## Acceptance criteria

- **AC-1** — WHEN a Bedrock-backed provider on the `/chat` path (embeddings, generation) fails
  because the upstream service throttled the call — Bedrock `ThrottlingException`,
  `TooManyRequestsException` or `ServiceQuotaExceededException` — the system SHALL respond **429**
  with the body `{"detail": "Too many requests, please try again shortly."}`.
- **AC-2** — WHEN a provider on the `/chat` path fails for any other upstream transport or service
  reason — a non-throttling service error, a timeout, a connection error, missing credentials, a
  database operational error, or exhaustion of the database connection pool — the system SHALL
  respond **503** with the body `{"detail": "Service temporarily unavailable."}`.
- **AC-3** — IF an unhandled exception other than a request-validation error or an `HTTPException`
  escapes any route — including a malformed provider response on `/chat` such as missing keys or
  invalid JSON — THEN the system SHALL respond **500** with the body
  `{"detail": "Internal server error."}`. The handler is app-wide by design (the ticket's "handler
  global"), so `/health` is covered too; request-validation, unknown-route and wrong-method
  responses stay as AC-9 says.
- **AC-4** *(invariant)* — No 429, 503 or 500 response produced under AC-1..AC-3 SHALL contain SDK
  exception text, model id or ARN, a database connection string, a traceback, or any part of the
  user's question. The body is exactly the single fixed `detail` string given per status, and the
  429 carries no `Retry-After` header.
- **AC-5** — WHEN a failure is handled under AC-1, AC-2 or AC-3, the system SHALL log its detail
  (original exception type, message and traceback) at **ERROR** level; the traceback is what
  identifies the failing provider. The system's own log call SHALL
  NOT add the question text; what an SDK embeds in its own exception message is not filtered.
- **AC-6** *(invariant)* — The domain error raised for AC-1/AC-2 SHALL preserve the original
  exception as its cause, so the AC-5 log record shows the original exception chained to it.
- **AC-7** *(invariant)* — No module outside `*_provider.py` files SHALL import `boto3`, `botocore`,
  `langchain*` or `llama_index*`; the API layer maps domain errors only, never SDK exceptions. The
  automated check covers those four prefixes only: SQLAlchemy is not on the forbidden list, so a
  SQLAlchemy import in `app/api/` would pass it (accepted gap, recorded in the plan's Gates section).
- **AC-8** — WHEN a `/chat` request succeeds, the system SHALL respond exactly as it does today —
  same status, body and provider call sequence.
- **AC-9** — Existing non-provider error responses (request validation `422`, unknown route `404`,
  method `405`) SHALL keep their current status and shape. This includes the `422` body's existing
  `input` field, which echoes the submitted question (see OQ-4).

## Open questions

Raised by the blindspot pass and resolved with the requester before planning.

### OQ-1 — What counts as "throttled"? — **Closed**

The ticket maps only `ThrottlingException` to 429; Bedrock also returns `TooManyRequestsException`
and `ServiceQuotaExceededException`, and several non-retryable faults (`AccessDeniedException`,
`ValidationException`, `ResourceNotFoundException`).

**Decision:** throttled = `ThrottlingException`, `TooManyRequestsException`,
`ServiceQuotaExceededException`. Every other `ClientError` is unavailable (503), as the ticket says;
config faults are not split out into 500. Drives AC-1 and AC-2.

### OQ-2 — The database has no connect timeout — **Closed**

`PgVectorStoreProvider` sets no `connect_timeout` or statement timeout; the only bound is
SQLAlchemy's `pool_timeout` (default 30 s), which raises `sqlalchemy.exc.TimeoutError`, not
`OperationalError`.

**Decision:** translate what exists — `OperationalError` and the pool `TimeoutError` → 503. No new DB
connect timeout is added here; a hung Aurora remains unbounded until a follow-up ticket adds it
(**deferred, signed off**). Drives AC-2.

### OQ-3 — Exact `detail` strings and `Retry-After` — **Closed**

**Decision:** fixed English strings — 429 "Too many requests, please try again shortly.", 503
"Service temporarily unavailable.", 500 "Internal server error." — and no `Retry-After` header
(no value can be derived). Drives AC-1..AC-4.

### OQ-4 — The `422` validation body echoes the question — **Closed**

FastAPI's default `422` includes an `input` field carrying the submitted value.

**Decision:** out of scope. A `422` is not a provider error; its shape is unchanged (AC-9) and the
no-question rule of AC-4 is limited to the 429/503/500 bodies this change introduces. Tracked as a
follow-up outside this ticket.

### OQ-5 — Does the failure log include the question? — **Closed**

**Decision:** the system's own log call does not add the question; SDK exception messages are not
sanitized (consistent with adb-003 AC-6, since the PII policy is undecided). Drives AC-5.

### OQ-6 — Failures inside a provider that are not outages — **Closed**

**Decision:** only transport/service failures are translated to domain errors (`ClientError`,
`BotoCoreError` including missing credentials and timeouts, database `OperationalError` and pool
`TimeoutError`). A malformed response (`KeyError`, `JSONDecodeError`) or any bug is not translated
and surfaces as 500. Drives AC-2 and AC-3.

### OQ-7 — The 500 handler sits outside the CORS middleware — **Closed**

Starlette serves the catch-all `Exception` handler from `ServerErrorMiddleware`, outside any CORS
middleware.

**Decision:** accepted as a known limitation. A 500 carries no CORS headers until adb-006 addresses
it explicitly; 429 and 503 are produced by ordinary handlers and do pass through middleware. This
ticket does not add CORS handling. User-visible symptom until then: the browser reports an opaque
CORS/network failure on a 500 instead of the response. adb-006 owns 500-with-CORS and must be told so
when this change merges (hand-off recorded in `plan.md`).

### OQ-8 — The ticket asks for a 429 on a throttled vector store — **Closed**

The ticket's first acceptance criterion lists vector store among the providers whose simulated
`ThrottlingException` produces 429. Bedrock throttle codes cannot originate from pgvector, and
Postgres has no equivalent signal in the failure set OQ-2 chose (`OperationalError`, pool
`TimeoutError`). Found by the independent spec review.

**Decision (requester):** narrow AC-1 to the two Bedrock-backed providers, departing from the
ticket's literal wording. The vector store produces 503 only (AC-2). Postgres `too_many_connections`
is not specially mapped.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS conventions.
- `tests/architecture/test_integration_boundaries.py` — SDK imports allowed only in `*_provider.py`
  (AC-7).
- `openspec/specs/rag-chat-api/spec.md` — capability-level contract for `/chat`; this change adds
  error requirements to it and must say so in `plan.md`.
- adb-002 spec (`docs/specs/adb-002-reuse-bedrock-clients/`) — fixes the Bedrock timeout/retry
  budget this change must not alter.
