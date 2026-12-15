# adb-005-structured-rag-logging — plan

## Context

On `main` (3440d2f):

- `app/main.py` builds the `FastAPI` app and `handler = Mangum(app)`; it configures no logging.
- `app/api/routes/chat.py` (`chat`) runs `classify_scope` → `retrieve` → threshold check →
  `generate_answer`, returning on three exits (scope decline, threshold decline, generation). It
  logs nothing.
- `app/services/generation.py` has the only app logger: `logger.warning(...)` on an unrecognized
  classifier verdict (adb-003). It logs the model's verdict, never the question.
- `chat` is a sync `def`, so Starlette runs it in a worker thread; `anyio` copies the current
  `contextvars` context into that thread.
- Mangum puts the Lambda context in the ASGI scope as `scope["aws.context"]`
  (`mangum/handlers/api_gateway.py:107`); `aws_request_id` is its invocation id.
- Under Lambda the runtime installs a handler on the root logger; locally nothing is installed.

## Decisions

### Stdlib JSON formatter, no new dependency

A ~30-line `logging.Formatter` subclass emits one JSON object per record: `timestamp`, `level`,
`logger`, `message`, `request_id` when present, plus the keys of an optional `fields` dict attached
via `extra={"fields": {...}}`; an exception is serialized into `exception`. Rejected:
`python-json-logger` / `structlog` — a dependency (and a Lambda package-size cost) for something
this small, and the closed field set matters for AC-5.

### `request_id` lives in a `ContextVar`, set by a pure-ASGI middleware

`RequestIdMiddleware` runs first on every HTTP request: it takes
`scope["aws.context"].aws_request_id` when present, else `uuid4().hex`, sets the `ContextVar`, and
resets it in `finally`. A `logging.Filter` on the handler copies the var onto each record. Context
propagates into the `chat` worker thread via anyio. Rejected: `BaseHTTPMiddleware` (runs the app
in a separate task and has known contextvar pitfalls); a FastAPI dependency (would not cover
`/health` or 422s, and OQ-7 chose app-wide); passing the id as an argument (would force every
service signature, including `classify_scope`, to carry it).

### Configure logging by adapting the existing root handler

`configure_logging()` reads `LOG_LEVEL`, sets the root level (invalid → `INFO` + a warning, AC-8).
If the root logger already has handlers (Lambda), it sets our formatter and filter **on those
handlers**; otherwise it adds one `StreamHandler(sys.stdout)`. Setting the formatter replaces the
runtime's text prefix, so each line is pure JSON that CloudWatch indexes. It is idempotent
(handlers already carrying our formatter are skipped), so a re-import does not duplicate output.
Rejected: `logging.basicConfig` (no-op when the runtime already installed a handler — logs would
stay text); `dictConfig` with `disable_existing_loggers` (would silence uvicorn/third-party).
Called once from `app/main.py`.

### The summary is built by a closed-schema object, timed in the route

`RequestSummary` (a dataclass in `app/services/request_summary.py`) has typed fields only — ids,
booleans, numbers, enum-valued `answered_by`, `language` — and no free-text slot, which is what
makes AC-5 structural rather than a promise. It offers `stage(name)` (a context manager around
`time.perf_counter`) and `emit()`. `chat` wraps its three existing calls in `stage(...)` and sets
`best_score` etc. from the `RetrievalResult` it already has; the providers and their `Protocol`s are
untouched. `emit()` is called on each of the three success exits; an exception propagates before
`emit()`, so failures log no summary (AC-1). `latency_ms` is measured from handler entry, so it
excludes Lambda cold start and Mangum/FastAPI parsing; per-stage values are rounded to 0.1 ms.
Rejected: a decorator around the providers (couples timing to integrations, the ticket forbids
changing them); timing in the middleware (cannot see stages).

Absent-key rule (AC-2, AC-3): `emit()` builds the dict from non-`None` fields only.
`chunks_over_threshold` is the count of `retrieval.chunks` with `score >= threshold`, the same
predicate the route already uses to select context.

### Summary record shape

`message="chat_request"`, level INFO, logger `app.api.routes.chat`; fields: `answered_by`,
`language`, `in_scope`, `latency_ms`, `classifier_ms`, `retrieval_ms`, `generation_ms`,
`best_score`, `chunks_retrieved`, `chunks_over_threshold`, `similarity_threshold`. Exact key names
are fixed in `tasks.md` tests.

## Affected layers

| Layer | File | Change |
|---|---|---|
| core | `app/core/logging_config.py` (new) | `JsonFormatter`, `RequestIdFilter`, `request_id_var`, `configure_logging()` |
| core | `app/core/config.py` | `log_level: str = "INFO"` setting (`LOG_LEVEL`) |
| api | `app/api/middleware.py` (new) | `RequestIdMiddleware` (pure ASGI) |
| api | `app/main.py` | call `configure_logging()`, `add_middleware(RequestIdMiddleware)` |
| services | `app/services/request_summary.py` (new) | `RequestSummary`, `AnsweredBy` |
| api | `app/api/routes/chat.py` | wrap stages, populate and emit the summary on the three exits |
| tests | `tests/core/test_logging_config.py`, `tests/api/test_chat_logging.py`, `tests/services/test_request_summary.py` (new) | see `tasks.md` |

Dependency direction (assumed, matches current imports): `api → services → core`; `core` imports
nothing from `app.*` above it. The middleware and route import `core`/`services`; `core` never
imports the API.

`openspec/specs/rag-chat-api` is unaffected: the HTTP contract does not change (AC-9).

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-5 | No question or chunk text in any `/chat` log | `RequestSummary` has no free-text field, and it is the only new emitter; `classify_scope`'s existing warning logs the model verdict only | `tests/api/test_chat_logging.py::test_no_log_contains_question_or_chunk_text` — for each of the three paths, send a sentinel question and chunk text, capture **all** records (formatted JSON, including `exc_text`), assert neither sentinel appears |
| AC-6 | One `request_id` per request, distinct across requests | `request_id_var` is set only in `RequestIdMiddleware`; `RequestIdFilter` is the only reader that stamps records | `tests/api/test_chat_logging.py::test_all_records_of_a_request_share_one_request_id` (includes the `classify_scope` warning, forced by a fake returning an odd verdict), `::test_two_requests_get_distinct_ids`, `::test_lambda_context_request_id_is_used` (scope carrying a fake `aws.context`) |

## Gates this change adds

No lint rule, type, or architecture test is added. The existing
`tests/architecture/test_integration_boundaries.py` still applies and is unaffected: the new code
imports no SDK. The closed-schema property of `RequestSummary` is guarded by its test
(`test_request_summary.py` asserts the exact set of field names), so adding a free-text field
fails a test rather than passing silently. What this does **not** catch: a future developer adding
a new `logger.info(question)` elsewhere — only the sentinel test on the three existing paths
covers that, and only for code that runs on them.

## Risks / trade-offs

- **Lambda formatter replacement is untested locally.** Replacing the runtime handler's formatter
  is expected to yield pure JSON lines, but only a deployed Lambda proves it. Handled by the
  post-deploy check below; local tests simulate a pre-installed root handler.
- **Failed requests are absent from the summary** (OQ-1): calibration queries over-represent
  success. Accepted; adb-004's ERROR log covers failures.
- **`LOG_LEVEL` above INFO silences the summary** (OQ-3). Accepted and documented.
- **Latency excludes cold start / ASGI parse** (see Decisions). Accepted; stated in the code
  comment so nobody reads `latency_ms` as end-to-end.
- **Merge conflicts in `chat.py`** with adb-004/adb-010. Handled by merge order (OQ-8): merge
  adb-004 first, rebase this branch; adb-010 adds its `answered_by` value afterwards.

## Rollout & rollback

Single deploy, no flag, no data migration. `LOG_LEVEL` defaults to `INFO`, so no env change is
needed. Rollback is a revert of the PR. Post-deploy signal: one `/chat` call in CloudWatch Logs
shows a single-line JSON `chat_request` record, and a Logs Insights query
`filter message = "chat_request" | stats count() by answered_by` returns rows.

## ADR impact

None. The repo keeps no ADRs; the one rule introduced — app logs are JSON on stdout with a
per-request `request_id`, and log call sites never take free text from the user — is recorded here.
