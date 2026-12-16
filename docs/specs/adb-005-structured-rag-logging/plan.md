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

`configure_logging(level)` takes the level string (`main.py` passes `get_settings().log_level`;
the default `INFO` lives in `Settings`). It sets that level on the `app` logger only (valid:
`DEBUG|INFO|WARNING|ERROR|CRITICAL`, case-insensitive; else `INFO` + a warning emitted **after** the
handler is attached so it is JSON, AC-8) and sets the **root logger to `WARNING`**. Every
non-`app` logger inherits it, so no list of third-party names is needed and a debug `LOG_LEVEL`
can never turn on botocore's or langchain's request logging. uvicorn's own loggers do not
propagate and stay text locally (AC-8). If the root logger already has handlers (Lambda), it sets our formatter and filter **on those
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
| core | `app/core/logging_config.py` (new) | `JsonFormatter`, `RequestIdFilter`, `request_id_var`, `configure_logging(level)` |
| core | `app/core/config.py` | `log_level: str = "INFO"` setting (`LOG_LEVEL`) |
| api | `app/api/middleware.py` (new) | `RequestIdMiddleware` (pure ASGI) |
| api | `app/main.py` | call `configure_logging(get_settings().log_level)`, `add_middleware(RequestIdMiddleware)` |
| services | `app/services/generation.py` | the unrecognized-verdict warning logs only the answer's length (AC-5); adb-003's tests and spec updated (task 2.5) |
| tests | `tests/architecture/test_log_call_sites.py` (new) | static allow-list of log call sites in `app/` (AC-5) |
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
| AC-5 | No question, chunk or model text in any `app.*` log on the `/chat` path, at any `LOG_LEVEL` | One boundary: the set of log call sites in `app/`. `tests/architecture/test_log_call_sites.py` parses `app/` with `ast` and fails on any `logger.<level>(...)` call outside an explicit allow-list of sites — `RequestSummary.emit`, the `classify_scope` unrecognized-verdict warning, the configure-time invalid-level warning, and the adb-004/adb-011 sites already on main (`app/api/errors.py` handlers, `app/main.py::lifespan`). The summary site takes only typed/numeric values, the verdict warning only a length, the invalid-level warning an environment string, and the adb-004/adb-011 sites log `exc_info` (exempted in AC-5); the formatter's `SUMMARY_FIELD_TYPES` allow-list is how the one structured site is rendered, not a second invariant | `tests/architecture/test_log_call_sites.py::test_only_allow_listed_call_sites_log`; `tests/services/test_generation.py::test_unrecognized_verdict_logs_only_its_length` (sentinel verdict containing the question → absent from the record); `tests/core/test_logging_config.py::test_formatter_drops_unlisted_and_mistyped_fields`; `tests/api/test_chat_logging.py::test_no_log_contains_question_or_chunk_text` (three paths, run at `LOG_LEVEL=DEBUG`, every captured record incl. `exc_text`) |
| AC-6 | One `request_id` per request, distinct across requests | `request_id_var` is set only in `RequestIdMiddleware`; `RequestIdFilter` is the only reader that stamps records | `tests/api/test_chat_logging.py::test_all_records_of_a_request_share_one_request_id` (includes the `classify_scope` warning, forced by a fake returning an odd verdict), `::test_two_requests_get_distinct_ids`, `::test_lambda_context_request_id_is_used` (scope carrying a fake `aws.context`) |

## Gates this change adds

- **`test_log_call_sites.py`** (new, architecture test). Rejects: any `logging`/`logger` call in
  `app/` outside the allow-list, including a new `logger.info("%s", question)` anywhere. Still
  passes it: a change *inside* an allow-listed site that adds text (guarded by that site's own
  sentinel test); a `print()` or `sys.stdout.write` (add them to the scan if the repo ever uses
  them); third-party records, which are not under `app/`.
- **`SUMMARY_FIELD_TYPES` allow-list** in the formatter. Rejects unlisted keys and mistyped or
  over-long (> 16 chars) string values. Still passes it: a short string in `language`/`answered_by`,
  which the typed `RequestSummary` and `AnsweredBy` enum prevent.
- The existing `tests/architecture/test_integration_boundaries.py` is unaffected (no SDK imports).
- Not gated: third-party WARNING+ records, and the root-level `WARNING` itself beyond
  `test_root_logger_stays_at_warning_and_non_app_debug_is_dropped`.

## Risks / trade-offs

- **Lambda formatter replacement is untested locally.** Replacing the runtime handler's formatter
  is expected to yield pure JSON lines, but only a deployed Lambda proves it. Handled by the
  post-deploy check below; local tests simulate a pre-installed root handler.
- **Unhandled-exception record carries no `request_id`** (OQ-9): the middleware sits inside
  Starlette's error layer. Accepted; adb-004's handler can add it later.
- **Import-time `configure_logging()`** in `app/main.py` mutates process-global state and makes an
  invalid `Settings` (e.g. `DB_POOL_SIZE=0`, not only `LOG_LEVEL`) fail at import, i.e. the Lambda init phase, instead of on the first request — a fail-fast change from before. Accepted for Lambda (no other hook
  runs before the first log); tests restore logger state via a `conftest` fixture (task 3.3).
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
