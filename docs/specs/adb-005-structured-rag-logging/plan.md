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
via `extra={"fields": {...}}`; an exception is serialized into `exception`. The `fields` channel is
an **allow-list**: `SUMMARY_FIELD_TYPES` in `logging_config.py` maps each permitted key to a type
(`answered_by`, `language`: `str` ≤ 16 chars; `in_scope`: `bool`; `best_score`,
`similarity_threshold`, `latency_ms`, `classifier_ms`, `retrieval_ms`, `generation_ms`: `float`;
`chunks_retrieved`, `chunks_over_threshold`: `int`). Any other key, or a value of the wrong type or
over-length, is dropped by the formatter. Rejected: `python-json-logger` / `structlog` — a
dependency (and a Lambda package-size cost) for something this small, and we need the allow-list.

### `request_id` lives in a `ContextVar`, set by a pure-ASGI middleware

`RequestIdMiddleware` runs first on every HTTP request: it takes
`scope["aws.context"].aws_request_id` when present, else `uuid4().hex`, sets the `ContextVar`, and
resets it in `finally`. A `logging.Filter` on the handler copies the var onto each record. Context
propagates into the `chat` worker thread via anyio. Rejected: `BaseHTTPMiddleware` (runs the app
in a separate task and has known contextvar pitfalls); a FastAPI dependency (would not cover
`/health` or 422s, and OQ-7 chose app-wide); passing the id as an argument (would force every
service signature, including `classify_scope`, to carry it).

### Configure logging by adapting the existing root handler

`configure_logging()` reads `LOG_LEVEL` and sets it on the `app` logger only (valid:
`DEBUG|INFO|WARNING|ERROR|CRITICAL`, case-insensitive; else `INFO` + a warning emitted **after** the
handler is attached so it is JSON, AC-8). It pins `botocore`, `boto3`, `urllib3`, `httpx`,
`langchain`, `llama_index` and `sqlalchemy.engine` at `WARNING` so a debug `LOG_LEVEL` can never
turn on botocore's request-body logging (AC-5). If the root logger already has handlers (Lambda), it sets our formatter and filter **on those
handlers**; otherwise it adds one `StreamHandler(sys.stdout)`. Setting the formatter replaces the
runtime's text prefix, so each line is pure JSON that CloudWatch indexes. It is idempotent
(handlers already carrying our formatter are skipped), so a re-import does not duplicate output.
Rejected: `logging.basicConfig` (no-op when the runtime already installed a handler — logs would
stay text); `dictConfig` with `disable_existing_loggers` (would silence uvicorn/third-party).
Called once from `app/main.py`.

### The summary is built by a closed-schema object, timed in the route

`RequestSummary` (a dataclass in `app/services/request_summary.py`) has typed fields only — ids,
booleans, numbers, enum-valued `answered_by`, `language` — and no free-text slot. Its logger is
`logging.getLogger(__name__)` = `app.services.request_summary` (fixed; tests pin it). It offers `stage(name)` (a context manager around
`time.perf_counter`) and `emit()`. `chat` wraps its three existing calls in `stage(...)` and sets
`best_score` etc. from the `RetrievalResult` it already has; the providers and their `Protocol`s are
untouched. The route returns through one helper (`_complete(summary, answered_by, response)`) that calls
`emit()`, so a new exit (adb-010's `rate_limit`) reuses it rather than remembering a manual call.
It is called on each of the three success exits; an exception propagates before
`emit()`, so failures log no summary (AC-1). `latency_ms` is measured from handler entry, so it
excludes Lambda cold start and Mangum/FastAPI parsing; per-stage values are rounded to 0.1 ms.
Rejected: a decorator around the providers (couples timing to integrations, the ticket forbids
changing them); timing in the middleware (cannot see stages).

Absent-key rule (AC-2, AC-3): `emit()` builds the dict from non-`None` fields only.
`chunks_over_threshold` is the count of `retrieval.chunks` with `score >= threshold`, the same
predicate the route already uses to select context.

### Summary record shape

`message="chat_request"`, level INFO, logger `app.services.request_summary`; keys (the
authoritative list, equal to `SUMMARY_FIELD_TYPES` plus `request_id`): `answered_by`, `language`,
`in_scope`, `latency_ms`, `classifier_ms`, `retrieval_ms`, `generation_ms`, `best_score`,
`chunks_retrieved`, `chunks_over_threshold`, `similarity_threshold`. `tasks.md` tests assert this
literal set.

## Affected layers

| Layer | File | Change |
|---|---|---|
| core | `app/core/logging_config.py` (new) | `JsonFormatter`, `RequestIdFilter`, `request_id_var`, `configure_logging()` |
| core | `app/core/config.py` | `log_level: str = "INFO"` setting (`LOG_LEVEL`) |
| api | `app/api/middleware.py` (new) | `RequestIdMiddleware` (pure ASGI) |
| api | `app/main.py` | call `configure_logging()`, `add_middleware(RequestIdMiddleware)` |
| services | `app/services/generation.py` | truncate the verdict in the unrecognized-verdict warning to 40 chars (AC-5); adjust adb-003's test accordingly |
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
| AC-5 | No question or chunk text in any `/chat` log, at any `LOG_LEVEL` | Two named points: (1) the formatter's `SUMMARY_FIELD_TYPES` allow-list, the only way structured values reach a line; (2) `configure_logging()`'s pin of third-party loggers at WARNING. The verdict warning is bounded by truncation in `classify_scope` | `tests/core/test_logging_config.py::test_formatter_drops_unlisted_and_mistyped_fields`, `::test_third_party_loggers_stay_at_warning_when_log_level_is_debug` (a botocore-named logger emitting a sentinel at DEBUG under `LOG_LEVEL=DEBUG`); `tests/api/test_chat_logging.py::test_no_log_contains_question_or_chunk_text` (three paths, a fake classifier echoing the question as its verdict, every captured record incl. `exc_text`, run at `LOG_LEVEL=DEBUG`) |
| AC-6 | One `request_id` per request, distinct across requests | `request_id_var` is set only in `RequestIdMiddleware`; `RequestIdFilter` is the only reader that stamps records | `tests/api/test_chat_logging.py::test_all_records_of_a_request_share_one_request_id` (includes the `classify_scope` warning, forced by a fake returning an odd verdict), `::test_two_requests_get_distinct_ids`, `::test_lambda_context_request_id_is_used` (scope carrying a fake `aws.context`) |

## Gates this change adds

No lint rule, type, or architecture test is added; the gates are the tests named above. The existing
`tests/architecture/test_integration_boundaries.py` still applies and is unaffected: the new code
imports no SDK. The allow-list rejects unlisted keys and mistyped or over-long (> 16 chars) string values; what
still passes it: a short string (≤ 16 chars) in `language`/`answered_by`, which the typed
`RequestSummary` and `AnsweredBy` enum prevent in practice. What no gate catches: a future
`logger.info("... %s", question)` call that puts text in the `message` itself — only the sentinel
test on the three existing paths covers that, and only for code that runs on them. Third-party
WARNING+ records are outside the guarantee.

## Risks / trade-offs

- **Lambda formatter replacement is untested locally.** Replacing the runtime handler's formatter
  is expected to yield pure JSON lines, but only a deployed Lambda proves it. Handled by the
  post-deploy check below; local tests simulate a pre-installed root handler.
- **Unhandled-exception record carries no `request_id`** (OQ-9): the middleware sits inside
  Starlette's error layer. Accepted; adb-004's handler can add it later.
- **Import-time `configure_logging()`** in `app/main.py` mutates process-global state and makes an
  invalid `Settings` fail at cold start instead of first request. Accepted for Lambda (no other hook
  runs before the first log); tests restore logger state via a `conftest` fixture (task 3.4).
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
