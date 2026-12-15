# adb-004-provider-error-handling — Provider failures on `/chat` leak as raw 500s

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-004) |
| **Type** | feature (error contract) |
| **Related** | adb-002 (closed the timeout half of C2), adb-005 / adb-006 / adb-010 / adb-011 (touch the same files; out of scope here) |

## Problem

Verified against `main` (3440d2f):

- `app/main.py` registers no exception handler and `app/api/routes/chat.py` has no `try/except`.
  Any failure inside the three external calls on the `/chat` path — Bedrock embeddings, Bedrock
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

- **AC-1** — WHEN a provider on the `/chat` path (embeddings, generation, vector store) fails
  because the upstream service throttled the call, the system SHALL respond **429** with a generic
  body.
- **AC-2** — WHEN a provider on the `/chat` path fails for any other upstream reason — a
  non-throttling service error, a timeout, a connection error, or a database operational error —
  the system SHALL respond **503** with a generic body.
- **AC-3** — IF any other exception escapes the `/chat` path, THEN the system SHALL respond **500**
  with a generic body.
- **AC-4** *(invariant)* — No error response body produced under AC-1, AC-2 or AC-3 SHALL contain
  SDK exception text, model id or ARN, a database connection string, a traceback, or any part of
  the user's question. The body is exactly one fixed `detail` string per status.
- **AC-5** — WHEN a failure is handled under AC-1, AC-2 or AC-3, the system SHALL log its detail
  (original exception type, message and traceback) at **ERROR** level.
- **AC-6** *(invariant)* — The domain error raised for AC-1/AC-2 SHALL preserve the original
  exception as its cause.
- **AC-7** *(invariant)* — No module outside `*_provider.py` files SHALL import `boto3`, `botocore`,
  `langchain*` or `llama_index*`; the API layer maps domain errors only, never SDK exceptions.
- **AC-8** — WHEN a `/chat` request succeeds, the system SHALL respond exactly as it does today —
  same status, body and provider call sequence.
- **AC-9** — Existing non-provider error responses (request validation `422`, unknown route `404`,
  method `405`) SHALL keep their current status and shape.

## Open questions

Raised by the blindspot pass; each one is resolved with the requester before planning.

### OQ-1 — What counts as "throttled", and what happens to the other Bedrock service errors?

The ticket maps only `ThrottlingException` to 429 and every other `ClientError` to 503. Bedrock also
returns `TooManyRequestsException` (quota), `ServiceQuotaExceededException`, `ModelTimeoutException`,
`ServiceUnavailableException`, `ModelNotReadyException`, plus caller-side faults the visitor cannot
fix and a retry will not cure: `AccessDeniedException`, `ValidationException`,
`ResourceNotFoundException`. If left unanswered, the exact set is chosen by accident in code.

### OQ-2 — The database has no connect timeout, so "a DB timeout produces 503" cannot happen today.

`PgVectorStoreProvider` sets no `connect_timeout` and no statement timeout; the only bound is
SQLAlchemy's `pool_timeout` (default 30 s) when the pool is exhausted, which raises
`sqlalchemy.exc.TimeoutError` — *not* `OperationalError`. A hung Aurora therefore holds the request
until the Lambda limit, and the ticket's "timeout → 503" criterion is untestable for the DB without
a bound to hit. Do we add a DB connect timeout in this ticket, translate only what already exists
(`OperationalError`, pool `TimeoutError`), or defer the bound?

### OQ-3 — What are the exact `detail` strings, and is a `Retry-After` header wanted on 429?

AC-4 requires one fixed string per status but the ticket leaves the wording open. The frontend will
branch on status, not text, but the strings become a de-facto contract the moment the frontend
renders them. A `Retry-After` on 429 would let the frontend back off correctly, but no value can be
derived (Bedrock gives none).

### OQ-4 — The ticket says "no error body contains the user's question", but a `422` echoes it.

FastAPI's default validation error body includes an `input` field carrying the submitted value, so a
too-long or blank question comes back verbatim in the `422`. AC-9 as drafted leaves `422` untouched.
Is the `422` leak in scope (change it), out of scope (leave it, track elsewhere), or acceptable?

### OQ-5 — Does the failure log record include the question?

`logger.exception` stores the traceback and the SDK message. SDK messages and some driver errors can
embed request fragments. adb-003 (AC-6) kept the question out of logs because the PII policy is
undecided. Does AC-5 forbid the question in the log, or is the log trusted?

### OQ-6 — Which failures get translated *inside* the provider vs. fall through to 500?

Provider code also fails in ways that are not upstream outages: an unparseable Bedrock response
(`KeyError` on `payload["embedding"]`, `JSONDecodeError`), missing AWS credentials at first use
(`NoCredentialsError`, which today hangs ~90 s before failing), an exception while *constructing*
`ChatBedrock`. Each is either "unavailable" (503) or "bug" (500). Where the line sits decides
whether an on-call engineer is paged for a throttle storm or a code defect.

### OQ-7 — `Exception` handlers sit outside the CORS middleware and the test client re-raises.

Starlette's catch-all `Exception` handler is served by `ServerErrorMiddleware`, the outermost layer,
so a 500 will not carry CORS headers even once adb-006 lands, and the browser will report an opaque
network error rather than the response. The ticket accepts this ("adb-006 guarantees CORS"). Is it
acceptable that the 500 case stays CORS-less until adb-006 solves it explicitly?

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS conventions.
- `tests/architecture/test_integration_boundaries.py` — SDK imports allowed only in `*_provider.py`
  (AC-7).
- `openspec/specs/rag-chat-api/spec.md` — capability-level contract for `/chat`; this change adds
  error requirements to it and must say so in `plan.md`.
- adb-002 spec (`docs/specs/adb-002-reuse-bedrock-clients/`) — fixes the Bedrock timeout/retry
  budget this change must not alter.
