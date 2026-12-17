# adb-010-daily-question-limit — plan

## Context

`chat()` (`app/api/routes/chat.py:18`) runs the scope classifier first, then retrieval, then
generation: up to three Bedrock calls per request, and nothing counts requests. Every provider is a
cached dependency built from a factory (`app/api/deps.py`), is released by `reset_providers()`, and
is held to the release gate in `tests/integrations/test_registry.py`. The request has one exit,
`_complete()` (`chat.py:75`), which emits the adb-005 summary; its docstring already names this
ticket's rejection as a future exit. The database holds two tables (`documents`, `document_chunks`)
created by the only Alembic revision, `23317ecb9ea0`. The Lambda image does not contain `alembic/`;
CI runs `alembic upgrade head` against Postgres before the suite.

## Decisions

### A new provider domain `rate_limit`, not a helper in `chat.py`

`app/integrations/rate_limit/` follows the repo's pattern: `base.py` (Protocol + result type),
`factory.py` (`PROVIDERS` registry), `postgres_provider.py` (the only module that imports
SQLAlchemy for this domain). The Protocol is

```python
@dataclass(frozen=True)
class QuotaDecision:
    allowed: bool
    retry_after_seconds: int   # whole seconds to the next midnight in the configured zone, >= 1

class RateLimitProvider(Protocol):
    def consume_daily_question(self) -> QuotaDecision: ...
```

`consume_daily_question` takes **no arguments**: the provider cannot receive the question, which is
how AC-12 is made hard to break rather than merely promised (a Protocol cannot enforce a signature; the guarantee is that the one call site passes nothing). *Rejected:* a counter module in `app/services/`
talking to SQLAlchemy directly (breaks "storage lives behind `app/integrations/`"); passing the
question or a client id "for later per-IP use" (a parameter that exists only to be misused).

### One atomic statement is the whole limiter

```sql
INSERT INTO daily_question_count AS c (day, count) VALUES (:day, 1)
ON CONFLICT (day) DO UPDATE SET count = c.count + 1
WHERE c.count < COALESCE((SELECT daily_limit FROM question_limit_config), :fallback)
RETURNING c.count
```

A returned row means admitted; no row means the `WHERE` was false, so the counter is untouched
(AC-6). The first insert of a day needs no guard because the cap is `>= 1` (CHECK, AC-11). Under
`READ COMMITTED`, a concurrent updater waits on the row lock and re-evaluates the `WHERE` against
the latest row, so `L` is never exceeded (AC-2). The cap is read in the same statement (AC-8) and
`COALESCE` supplies `DAILY_QUESTION_LIMIT` when the row is absent (AC-9). `day` is the date in the
configured zone computed from the injected clock, so day rollover (AC-7) is testable without
`sleep`. *Rejected:* `SELECT` then `UPDATE` (the race AC-2 forbids), a `SERIALIZABLE` retry loop,
`SELECT … FOR UPDATE` (two round trips and a held lock for no gain), an in-memory counter (lost on
cold start, not shared between containers).

### Fail-open lives in one place: a service function

`app/services/question_limit.py::check_daily_limit(limiter)` calls the provider and returns the
`QuotaDecision`, or `None` after catching **`Exception`** (a missing table is a `ProgrammingError`,
not an outage; AC-10 says "any error") and logging it at ERROR with `logger.exception`. `None` means
"admit". `BaseException` passes through. The provider translates only the outage cases
(`OperationalError`, pool `TimeoutError`) to `ProviderUnavailableError`, like the vector store; the
service does not depend on that translation. The route cannot reach fail-open any other way.

The wait is bounded, because a black-holed database would otherwise hold every request past
Lambda's 30 s. With `T = RATE_LIMIT_DB_TIMEOUT` (default 3 s) the provider's engine gets three
bounds, one per phase: `pool_timeout = T` (waiting for the one pooled connection), libpq
`connect_timeout = ceil(T)` (connecting), and for the statement both a server-side
`statement_timeout = ceil(T·1000)` ms *and* a client-side libpq `tcp_user_timeout` of the same
value, because the server-side one cannot fire when packets never arrive (a frozen Lambda's stale
pooled connection). Worst case added to one request: **3T = 9 s** (AC-10). `tcp_user_timeout` is
honored on Linux, which is Lambda; elsewhere it is a no-op and only the server-side bound applies. `get_rate_limiter` resolves before `check_daily_limit` runs, but building the
provider only creates a lazy engine; an unknown `RATE_LIMIT_PROVIDER` raises there and is a
deployment error like every other selector (AC-10 says so).

### The rejection is a normal exit of `chat()`

`chat()` gains a `response: Response` parameter. The limit check is the first thing after the
`RequestSummary` is created and before the classifier stage; on rejection it sets
`response.status_code = 429` and `response.headers["Retry-After"]`, then returns
`_complete(summary, AnsweredBy.RATE_LIMIT, ChatResponse(answer=RATE_LIMIT_ANSWER[language]))`. The
route keeps `response_model_exclude_none=True` and declares `responses={429: …}` so OpenAPI shows
the body. 422 never reaches the handler (FastAPI validates first), which is what makes AC-5 free.
`language` is already `detect_language(question)`: no model call, nothing stored (AC-12).
*Rejected:* an HTTP middleware or a `Depends` that raises (it would run for `/health`, and a raised
`HTTPException` would produce `{"detail": …}` instead of the `answer` body, AC-3); returning a
`JSONResponse` (bypasses `_complete`, so no adb-005 summary, AC-13).

### The cap is a one-row table, the env var is the fallback

`question_limit_config` (the ticket's example called it `rate_limit_config`)
`(id boolean PRIMARY KEY DEFAULT true CHECK (id), daily_limit integer NOT NULL
CHECK (daily_limit > 0))` — `id` pinned to `true` makes a second row impossible. The migration
inserts `50` (spec OQ-1). The operator changes it with
`UPDATE question_limit_config SET daily_limit = 100;`. `daily_question_count(day date PRIMARY KEY,
count integer NOT NULL CHECK (count >= 0))` keeps every day (OQ-2). Both are SQLModel classes in
`app/models/rate_limit.py`, imported in `alembic/env.py` beside the existing models so
autogenerate does not propose dropping them.

### Retry-After from the clock and the zone

`retry_after_seconds = ceil((next_local_midnight_as_utc − now_utc).total_seconds())`, clamped to at
least 1. A normal day is 86 400 s and a 25-hour day exactly 90 000 s (AC-3's ceiling, with no
slack). Where DST begins at midnight the local midnight does not exist; the next day then starts at
its first valid instant (01:00 local), which the UTC conversion yields, and a test pins it. Both operands are converted to UTC first: subtracting two aware datetimes that share a
`ZoneInfo` does wall-clock arithmetic and would be an hour wrong on a DST day. `tzdata` becomes a
**direct** dependency (`pyproject.toml`): `zoneinfo` needs it where the OS has no zone database, and
it is today only a transitive one.

## Affected layers

Direction assumed (the repo documents none beyond "no SDKs outside `app/integrations/`"):
`api → services → integrations (base.py only)`; `*_provider.py` → `models`, SQLAlchemy.

| Layer | File | Change |
|---|---|---|
| core | `app/core/config.py` | `daily_question_limit: int = Field(default=50, ge=1)`, `question_limit_timezone: str = "UTC"` (validated with `ZoneInfo`), `rate_limit_provider: str = "postgres"`, `rate_limit_db_timeout: float = Field(default=3, ge=0.1, le=10)`; the zone validator turns `ZoneInfoNotFoundError` (a `KeyError`), `ValueError` and `OSError` (`ZoneInfo("America")` raises `IsADirectoryError`) into a `ValueError`, so a bad value surfaces as pydantic's `ValidationError`. Any name `zoneinfo` resolves is accepted, aliases such as `utc` included |
| core | `app/core/prompts.py` | `RATE_LIMIT_ANSWER = {"es": …, "en": …}` |
| models | `app/models/rate_limit.py` (new) | `QuestionLimitConfig`, `DailyQuestionCount` |
| integrations | `app/integrations/rate_limit/{base,factory,postgres_provider}.py` (new) | Protocol, registry, provider with `close()` and an injectable clock |
| services | `app/services/question_limit.py` (new) | `check_daily_limit` (fail-open) |
| services | `app/services/request_summary.py` | `AnsweredBy.RATE_LIMIT = "rate_limit"` |
| api | `app/api/deps.py` | cached `get_rate_limiter`, added to `_CACHED_PROVIDER_DEPENDENCIES` |
| api | `app/api/routes/chat.py` | first-step check, 429 exit |
| db | `alembic/versions/<rev>_create_rate_limit_tables.py`, `alembic/env.py` | tables + seed; model import |
| deps / docs | `pyproject.toml`, `uv.lock`, `.env.example`, `README.md`, `openspec/specs/rag-chat-api/spec.md` | `tzdata`; four new variables and the `UPDATE` recipe; a "Daily question limit" requirement with its own header rule, the "Provider failure responses" clause *"a 429 SHALL carry no `Retry-After` header"* (line 25) scoped to provider-failure 429s, and the "Chat endpoint contract" scenario (line 14, "valid question → 200") scoped to questions under the cap |

**API contract.** Rejection: `429`, header `Retry-After: <int>`, body `{"answer": "<es|en text>"}`
(no `detail`, no `debug_context`). adb-004's provider 429 keeps `{"detail": …}` and no
`Retry-After` (AC-15, now pinned by a test, since none asserted the header's absence); clients tell
them apart by the body key. Responses under the cap are unchanged
(AC-15).

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-2 | never admit at or above the cap in force, while the counter is available | the single `INSERT … ON CONFLICT … WHERE count < limit` in `PostgresRateLimitProvider.consume_daily_question` | `tests/integrations/rate_limit/test_postgres_provider.py`: 20 threads against real Postgres with `L=5`, on a pool of at least 20 connections so the threads truly overlap → exactly 5 admitted, stored count 5; and a statement-counting test (SQLAlchemy `before_cursor_execute`) asserting exactly **1** statement per call, so a read-then-write cannot be introduced |
| AC-4 | 0 provider calls on rejection | the early return in `chat()` placed before the classifier stage | `tests/api/test_chat_rate_limit.py`: classifier/embedder/vector-store/generator fakes that raise on any call, plus assertion of empty call lists, with a full limiter |
| AC-6 | a rejection leaves the count unchanged | the same statement: its `WHERE` makes the `UPDATE` a no-op | `test_postgres_provider.py`: 50 rejections leave the count at `L` |
| AC-11 | invalid values never start; the cap row is `>= 1` and unique | `Settings` field validators for the env values; the `CHECK` constraints and the `id` pin on `question_limit_config` for the row | `tests/core/test_config.py`; `tests/migrations/test_rate_limit_migration.py` (0 and a second row rejected) |
| AC-12 | question text never stored or logged by the limiter | `consume_daily_question()` takes no argument (a Protocol cannot enforce signatures; the guarantee is that the one call site passes none); the only log site is `check_daily_limit` | `tests/api/test_chat_rate_limit.py`: with a distinctive question, every captured record on the rejection path and on the fail-open path omits it; the migration test asserts the new tables have no text column; `test_log_call_sites.py` lists the new site |

## Gates this change adds

- **Registry release gate extended** (`tests/integrations/test_registry.py`): `"rate limit"` joins
  `CACHED_PROVIDER_REGISTRIES` in the same task that adds the dependency to
  `_CACHED_PROVIDER_DEPENDENCIES` (the tripwire compares the two lengths, so adding one side alone
  turns it red), and the rate-limit factory module joins the settings-pinning fixture so the gate
  never reads a developer's `.env`. *Rejects:* a rate-limit
  provider with no `close()`, or a fifth cached dependency not registered. *Passes:* a `close()`
  that releases nothing, and swapping which registry maps to which dependency (the gate's existing,
  documented limit).
- **Log call-site allow-list** (`tests/architecture/test_log_call_sites.py`): one entry,
  `("app/services/question_limit.py", "check_daily_limit")`. *Rejects:* any other log call added to
  the limiter path. *Passes:* a change inside `check_daily_limit` that logs more text — that site has
  its own test above, not this gate.
- **Seed matches the default** (`tests/core/test_config.py`): the migration's literal equals
  `Settings.model_fields["daily_question_limit"].default`. *Rejects:* changing one 50 without the
  other. *Passes:* a runtime `UPDATE` of the row, by design.
- **Migration round trip** (`tests/migrations/`, real Postgres): downgrade then upgrade leaves the
  schema equal; the seed row is `50`; `daily_limit = 0` is rejected; a second config row is
  rejected. *Does not prove:* that data survives a downgrade (it does not, and need not).
- The existing `test_integration_boundaries.py` already forbids SDK imports outside `*_provider.py`;
  nothing new is needed there.

## Risks / trade-offs

- **One user can exhaust the day for everyone.** The cap is global (ticket); a bot that spends the
  50 turns the bot off until midnight. Accepted for the MVP: it is the same outcome the cap exists
  to buy with money. Per-IP limits are a future ticket.
- **Applying the code before the migration silently turns the cap off** (the fail-open masks a
  missing table). Mitigated by rollout order and by AC-10's ERROR log on every affected request;
  not alarmed on, which is a follow-up.
- **Exactly one extra connection per warm container** (OQ-4: the counter's own pool is fixed at
  size 1, no overflow). Aurora `max_connections` headroom should be checked against the Lambda
  concurrency in use.
- **One extra round trip per request** (single statement, sub-10 ms in-region), including on the
  cold-start connection.
- **During a database outage**, fail-open admits the request after at most 9 s, three times `RATE_LIMIT_DB_TIMEOUT` (AC-10) and the
  classifier's Bedrock call runs before retrieval fails with 503: at most one cheap call per
  request, bounded by API Gateway throttling. Admissions during a counter failure are not bounded by
  the cap; that is the sanctioned exception to AC-2.
- **Changing `QUESTION_LIMIT_TIMEZONE` mid-day** can start a fresh day key and grant one extra
  allowance once. Accepted; document it next to the variable.
- **Clock skew between containers** near midnight can place a request on either side. Accepted; the
  error is bounded by NTP skew, seconds.
- **Rejected requests count nothing, admitted ones count even if Bedrock then fails** (ticket): a
  client retrying a 503 spends cap. Intended: the cost it guards is incurred.

## Rollout & rollback

1. Merge. 2. Run `alembic upgrade head` against Aurora with the AWS-3 mechanism **before** deploying
the image. 3. Deploy the Lambda image. Local: `make up` already migrates.

Post-deploy signal: `SELECT * FROM daily_question_count` shows today's row after the first request;
no ERROR log lines from `app.services.question_limit`; smoke-test the cap by setting
`daily_limit = 2`, sending three questions (third is a 429), then restoring the value.

Rollback: redeploy the previous image. The tables are inert and may stay; `alembic downgrade` drops
them if wanted. Turning the feature off without a deploy: set `daily_limit` to a very large integer.

## ADR impact

None. The repo keeps no ADRs; no architectural rule changes — the new domain applies the existing
provider pattern. Decisions are recorded above and in `spec.md`.
