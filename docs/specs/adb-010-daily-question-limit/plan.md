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
how AC-12 is made structural rather than promised. *Rejected:* a counter module in `app/services/`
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

`question_limit_config(id boolean PRIMARY KEY DEFAULT true CHECK (id), daily_limit integer NOT NULL
CHECK (daily_limit > 0))` — `id` pinned to `true` makes a second row impossible. The migration
inserts `50` (spec OQ-1). The operator changes it with
`UPDATE question_limit_config SET daily_limit = 100;`. `daily_question_count(day date PRIMARY KEY,
count integer NOT NULL CHECK (count >= 0))` keeps every day (OQ-2). Both are SQLModel classes in
`app/models/rate_limit.py`, imported in `alembic/env.py` beside the existing models so
autogenerate does not propose dropping them.

### Retry-After from the clock and the zone

`retry_after_seconds = ceil((next_local_midnight_as_utc − now_utc).total_seconds())`, clamped to at
least 1. Both operands are converted to UTC first: subtracting two aware datetimes that share a
`ZoneInfo` does wall-clock arithmetic and would be an hour wrong on a DST day. `tzdata` becomes a
**direct** dependency (`pyproject.toml`): `zoneinfo` needs it where the OS has no zone database, and
it is today only a transitive one.

## Affected layers

Direction assumed (the repo documents none beyond "no SDKs outside `app/integrations/`"):
`api → services → integrations (base.py only)`; `*_provider.py` → `models`, SQLAlchemy.

| Layer | File | Change |
|---|---|---|
| core | `app/core/config.py` | `daily_question_limit: int = Field(default=50, ge=1)`, `question_limit_timezone: str = "UTC"` (validated with `ZoneInfo`), `rate_limit_provider: str = "postgres"` |
| core | `app/core/prompts.py` | `RATE_LIMIT_ANSWER = {"es": …, "en": …}` |
| models | `app/models/rate_limit.py` (new) | `QuestionLimitConfig`, `DailyQuestionCount` |
| integrations | `app/integrations/rate_limit/{base,factory,postgres_provider}.py` (new) | Protocol, registry, provider with `close()` and an injectable clock |
| services | `app/services/question_limit.py` (new) | `check_daily_limit` (fail-open) |
| services | `app/services/request_summary.py` | `AnsweredBy.RATE_LIMIT = "rate_limit"` |
| api | `app/api/deps.py` | cached `get_rate_limiter`, added to `_CACHED_PROVIDER_DEPENDENCIES` |
| api | `app/api/routes/chat.py` | first-step check, 429 exit |
| db | `alembic/versions/<rev>_create_rate_limit_tables.py`, `alembic/env.py` | tables + seed; model import |
| deps / docs | `pyproject.toml`, `uv.lock`, `.env.example`, `README.md`, `openspec/specs/rag-chat-api/spec.md` | `tzdata`; new variables and the `UPDATE` recipe; "Daily question limit" requirement, and the 429 in "Provider failure responses" noted as having a second, distinct origin |

**API contract.** Rejection: `429`, header `Retry-After: <int>`, body `{"answer": "<es|en text>"}`
(no `detail`, no `debug_context`). adb-004's provider 429 keeps `{"detail": …}` and no
`Retry-After`; clients tell them apart by the body key. Responses under the cap are unchanged
(AC-15).

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-2 | never more than `L` admitted per day | the single `INSERT … ON CONFLICT … WHERE count < limit` in `PostgresRateLimitProvider.consume_daily_question` | `tests/integrations/rate_limit/test_postgres_provider.py`: 20 threads against real Postgres with `L=5` → exactly 5 admitted, stored count 5; and a statement-counting test (SQLAlchemy `before_cursor_execute`) asserting exactly **1** statement per call, so a read-then-write cannot be introduced |
| AC-4 | 0 provider calls on rejection | the early return in `chat()` placed before the classifier stage | `tests/api/test_chat_rate_limit.py`: classifier/embedder/vector-store/generator fakes that raise on any call, plus assertion of empty call lists, with a full limiter |
| AC-12 | question text never stored or logged by the limiter | `consume_daily_question()` takes no argument; the only log site is `check_daily_limit` | `tests/services/test_question_limit.py`: the fail-open record, captured with a distinctive question, contains neither it nor any prefix of it; `test_log_call_sites.py` lists the new site |

## Gates this change adds

- **Registry release gate extended** (`tests/integrations/test_registry.py`): `"rate limit"` joins
  `CACHED_PROVIDER_REGISTRIES`, and the count tripwire now expects 4. *Rejects:* a rate-limit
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
- **One extra pooled connection per warm container** (OQ-4), `DB_POOL_SIZE`-sized. Aurora
  `max_connections` headroom should be checked against the Lambda concurrency in use.
- **One extra round trip per request** (single statement, sub-10 ms in-region), including on the
  cold-start connection.
- **During a database outage**, fail-open admits the request and the classifier's Bedrock call runs
  before retrieval fails with 503: at most one cheap call per request, bounded by API Gateway
  throttling. Accepted.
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
