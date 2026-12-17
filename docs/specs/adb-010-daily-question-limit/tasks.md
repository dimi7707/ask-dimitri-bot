# adb-010-daily-question-limit — tasks

Ordered so the suite stays green at every step: configuration and schema first, then the provider
on its own, then the thinnest end-to-end slice (`/chat` rejecting once the cap is reached), then
breadth. The migration is its own task because the Lambda image does not carry `alembic/`: it has
to exist, and be applied, before the code that reads it ships.

> **As built.** Baseline was 446 passing tests, no skips; the end state is 519, no skips, with the CI
> command (`-p tests.fail_on_skip_plugin`). Deviations from the plan, all small:
> 6.1 and 6.2 landed in two commits but not in the written order, because
> `test_every_cached_dependency_in_deps_is_registered_for_release` refuses a cached dependency that is
> missing from the release tuple, so the dependency and its registration had to arrive together.
> The migration test builds alembic's `Config` without `alembic.ini`, because `env.py` calls
> `logging.config.fileConfig` whenever a config file is set, which disabled the `app.*` loggers and
> broke the logging tests that ran after it. 9.1 was done by three temporary mutations (route ignores
> the limiter: 11 tests fail; classifier before the check: 3 fail; no `WHERE` guard in the statement:
> 7 fail), each reverted.

## 1. Baseline

- [x] 1.1 With the local stack up (`make up`), run the full suite and record the passing count to
      compare against, and confirm CI's `-p tests.fail_on_skip_plugin` run has no skips
- [x] 1.2 Reproduce the gap (folded into 9.1: with the route's check removed, the 429 tests fail and every request reaches the classifier): send `DAILY_QUESTION_LIMIT + 1` requests to `/chat` with fake providers
      and record that every one reaches the classifier (nothing counts requests)

## 2. Configuration

- [x] 2.1 Add `tzdata` as a direct dependency (`pyproject.toml`, `uv.lock`) — plan, Decisions
- [x] 2.2 Add `daily_question_limit` (`Field(default=50, ge=1)`), `question_limit_timezone`
      (default `UTC`; the validator converts `ZoneInfoNotFoundError` and `ValueError` and `OSError` into a
      `ValueError`), `rate_limit_provider` (`postgres`) and `rate_limit_db_timeout`
      (`Field(default=3, ge=0.1, le=10)`) to `Settings`, with a comment explaining that the stored row wins
      and this is the fallback when the row is absent — **AC-9, AC-10, AC-11**, `app/core/config.py`
- [x] 2.3 Tests in `tests/core/test_config.py`, each asserting pydantic's `ValidationError`: `0`,
      `-1`, `abc` and `1.5` rejected for the limit; `Nowhere/Land`, `""`, `America` (a directory)
      and `../etc/passwd` rejected for the zone; `0`, `0.05`, `11` and `inf` rejected for the
      timeout; `America/Bogota` accepted;
      defaults are 50, `UTC` and 3 — **AC-11**

## 3. Schema (infrastructure the plan assumes)

- [x] 3.1 Add `app/models/rate_limit.py` with `QuestionLimitConfig` and `DailyQuestionCount`, and
      import it in `alembic/env.py` next to the document models
- [x] 3.2 Hand-write the Alembic revision: create both tables with their constraints
      (`CHECK (id)`, `CHECK (daily_limit > 0)`, `CHECK (count >= 0)`), insert the literal `50` as a
      named module constant, and a `downgrade()` that drops both — **AC-14**
- [x] 3.3 `tests/migrations/test_rate_limit_migration.py` (skips like the pgvector tests when
      Postgres is down; targets `TEST_DATABASE_URL`, default port 55432, like the existing provider
      tests, passed to alembic by setting `DATABASE_URL` and clearing the `get_settings` cache;
      "schema equal" is a `sqlalchemy.inspect` comparison of tables, columns and constraints): downgrade to the previous revision then `upgrade head` in a `finally`; the
      seed row is `50`; inserting `daily_limit = 0` and a second config row are both rejected; the
      schema after the round trip equals the schema before; neither new table has a text column —
      **AC-14, AC-11, AC-12**
- [x] 3.4 Test in `tests/core/test_config.py` that the migration's seed constant equals
      `Settings.model_fields["daily_question_limit"].default` — plan, gate "Seed matches the default"

## 4. The `rate_limit` provider domain

- [x] 4.1 `app/integrations/rate_limit/base.py`: `QuotaDecision` and the `RateLimitProvider`
      Protocol (`runtime_checkable`, `consume_daily_question()` with no arguments)
- [x] 4.2 `app/integrations/rate_limit/postgres_provider.py`: own engine sized from the caller, the
      single atomic statement, injectable clock, zone-aware day key, `retry_after_seconds` computed
      in UTC and clamped to 1 or more, `close()` that disposes the engine, outage errors translated
      to `ProviderUnavailableError`, and the engine's `pool_timeout`, libpq `connect_timeout`, server-side
      `statement_timeout` and client-side `tcp_user_timeout` taken from `rate_limit_db_timeout`;
      pool size and overflow are constructor arguments (the factory passes 1 and 0, OQ-4) —
      **AC-2, AC-3, AC-6, AC-7, AC-8, AC-9, AC-10**
- [x] 4.3 `app/integrations/rate_limit/factory.py` with `PROVIDERS = {"postgres": …}` and
      `get_rate_limit_provider`, mirroring the vector store factory (uncached, reads
      `database_url`, zone, fallback limit and timeout from `Settings`; pool fixed at size 1, no
      overflow)
- [x] 4.4 `tests/integrations/rate_limit/test_postgres_provider.py` (real Postgres, tables emptied
      and the config row restored by a fixture):
      - the `L`-th call is admitted, the `L+1`-th is not — **AC-1, AC-3**
      - 20 threads with `L=5` on an engine with a pool of at least 20, so the threads truly
        overlap: exactly 5 admitted, stored count 5 — **AC-2**
      - another connection holds `LOCK TABLE daily_question_count IN ACCESS EXCLUSIVE MODE`, the
        provider (timeout 0.5 s) raises within 2 s instead of blocking — **AC-10**
      - pointed at a non-routable address (`10.255.255.1`), a provider with timeout 0.5 s raises
        within 3 s (the connect phase) — **AC-10**
      - the engine's connect arguments carry `connect_timeout`, `statement_timeout` and
        `tcp_user_timeout` derived from the setting (the stale-connection case itself cannot be
        reproduced in a test) — **AC-10**
      - at 00:00 in a zone whose DST starts at midnight (`America/Havana`), `retry_after_seconds`
        is at least 1 and at most 90 000 — **AC-3**
      - exactly one SQL statement executed per call — **AC-2**
      - 50 rejections leave the count at `L`; raising the cap by 1 then admits exactly one more —
        **AC-6, AC-8**
      - lowering the cap to the current count rejects the next call — **AC-8**
      - row deleted: the fallback limit applies — **AC-9**
      - injected clock across local midnight in a non-UTC zone restarts the count; no `sleep` —
        **AC-7**
      - `retry_after_seconds` at 23:59:30 is 30, at midnight sharp is 86 400, and on a 25-hour DST
        day is not off by an hour — **AC-3**
- [x] 4.5 `tests/integrations/rate_limit/test_factory.py`: the registry builds the provider, an
      unknown name raises with the available names (same shape as the other factories)
- [x] 4.6 *(moved to 6.2: the registry gate and the dependency tuple must change together, or the
      tripwire, which compares their lengths, is red in between)*

## 5. Fail-open service

- [x] 5.1 `app/services/question_limit.py::check_daily_limit`: returns the decision, or `None` after
      catching `Exception` and calling `logger.exception` with a fixed message — **AC-10, AC-12**
- [x] 5.2 Add `("app/services/question_limit.py", "check_daily_limit")` to the allow-list in
      `tests/architecture/test_log_call_sites.py`
- [x] 5.3 `tests/services/test_question_limit.py`: a provider raising `ProviderUnavailableError`, a
      `ProgrammingError` and a plain `RuntimeError` each yield `None` and one ERROR record with a
      traceback; a `KeyboardInterrupt` propagates — **AC-10**. (The question-text check for AC-12
      lives in 6.5: this function never receives the question, so a test here could not fail.)

## 6. Thin slice: `/chat` rejects at the cap

- [x] 6.1 Create `deps.get_rate_limiter` (cached, **not yet** in the release tuple and not yet used
      by the route), add `FakeRateLimitProvider` (in-memory, configurable cap, records calls) to
      `tests/api/fakes.py`, and an autouse permissive override of that dependency in
      `tests/api/conftest.py`, **before** touching the route, so no existing API test reaches a
      database
- [x] 6.2 `deps.get_rate_limiter` added to `_CACHED_PROVIDER_DEPENDENCIES`, **in the same
      commit** as: `"rate limit"` in `CACHED_PROVIDER_REGISTRIES` and the rate-limit factory module in
      the settings-pinning fixture (`tests/integrations/test_registry.py`); and the rewrite of
      `tests/api/test_deps.py` (`cache_a_double_in_every_dependency`, the `[1, 1, 1]` / `[0, 0, 0]`
      and `len(...) == 3` assertions) and of `Wiring` in `tests/api/test_lifespan.py` to four
      providers, with a closeable double for the rate limiter. These tests hard-code three providers,
      so they change here rather than "still pass" — plan, gate "Registry release gate extended"
- [x] 6.3 `RATE_LIMIT_ANSWER` (`es`, `en`) in `app/core/prompts.py`, and `AnsweredBy.RATE_LIMIT`
      — **AC-3, AC-13**
- [x] 6.4 Wire `chat()`: the limit check as the first step after the summary is created, rejection
      through `_complete` with status 429 and `Retry-After`, `responses={429: …}` for OpenAPI —
      **AC-3, AC-4, AC-13**
- [x] 6.5 `tests/api/test_chat_rate_limit.py`:
      - request `L` is a 200, request `L+1` is a 429 with `answer` and an integer `Retry-After` in
        range, and no `detail` key — **AC-1, AC-3**
      - Spanish and English questions each get their language — **AC-3**
      - classifier, embedder, vector store and generator fakes raise if called, and their call
        lists are empty after a rejection — **AC-4**
      - a 422 (empty and 501-character question) leaves the fake's call count at 0, also with a full
        limiter — **AC-5**
      - the `chat_request` record has `answered_by=rate_limit` and `language`, and carries no other
        text — **AC-13**
      - the limiter raising yields a normal 200 plus the ERROR record — **AC-10**
      - with a distinctive question, every record captured on the rejection path and on the
        fail-open path omits it — **AC-12**
      - adb-004's provider-throttling 429 keeps `{"detail": …}` and carries no `Retry-After`
        header (the test that did not exist) — **AC-15**
      - a 200 under the cap is byte-identical to the pre-change body, and `/health` is untouched —
        **AC-15**
- [x] 6.6 Confirm `tests/api/test_chat_logging.py` still passes: the summary's field set is
      unchanged, `rate_limit` fits the 16-character string cap

## 7. Real wiring end to end

- [x] 7.1 One test in `tests/api/` (Postgres required) that drives `/chat` with the real provider
      and fake AI providers: the cap row set to 2, three requests, third is a 429, then
      `UPDATE`-ing the row to 3 admits one more with no restart — **AC-2, AC-8**; and a separate
      case where the classifier fake raises after admission: the stored count is 1 afterwards
      (the real provider, since a fake with no refund method could never fail this) — **AC-16**
- [x] 7.2 In `tests/api/test_lifespan.py`, a test that builds the rate-limit provider through the
      real `deps.get_rate_limiter` (not the autouse override of 6.1; that test clears it) and
      asserts shutdown closes it exactly once — **adb-011 contract**

## 8. Documentation

- [x] 8.1 `.env.example`: `DAILY_QUESTION_LIMIT`, `QUESTION_LIMIT_TIMEZONE`, `RATE_LIMIT_PROVIDER`,
      `RATE_LIMIT_DB_TIMEOUT`, each with a comment (fallback only, the stored row wins; changing the zone mid-day can grant
      one extra allowance)
- [x] 8.2 `README.md`: the four new variables, the `UPDATE question_limit_config SET daily_limit = <n>;`
      recipe, and the rollout order (migrate first, then deploy)
- [x] 8.3 `openspec/specs/rag-chat-api/spec.md`: add the "Daily question limit" requirement (its
      429 *does* carry `Retry-After`), scope the "Chat endpoint contract" scenario (line 14, a valid
      question yields 200) to questions under the cap, and scope the clause in "Provider failure responses" that "a
      429 SHALL carry no `Retry-After` header" to provider-failure 429s, so the two requirements do
      not contradict each other

## 9. Verify nothing else regressed

- [x] 9.1 Confirm each new test fails against the unchanged code (revert the route wiring and the
      provider's `WHERE` clause in turn, and record that 4.4's concurrency test and 6.5's call-list
      assertions fail), so they guard the behavior instead of passing vacuously
- [x] 9.2 Run `uv run ruff check .` and the full suite with `-p tests.fail_on_skip_plugin`;
      confirm green at the baseline count plus the new tests
- [x] 9.3 Run `alembic upgrade head`, `downgrade -1`, `upgrade head` by hand against the local
      stack and record the result
- [ ] 9.4 Tick the ticket's acceptance criteria and close it

---

## Definition of done

**This spec PR** (docs only): spec, plan and tasks reviewed and merged. No suite or lint run
belongs here.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green
including the Postgres tests and with no skips, lint clean, the migration reversible.

**Operational, after merge** (not part of either PR): the migration applied to Aurora before the
image is deployed; the smoke test in `plan.md` (cap set to 2, third question is a 429, value
restored).

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 4.2, 6.4 | `test_postgres_provider.py` (L-th admitted); `test_chat_rate_limit.py` (request L is a 200) |
| AC-2 | 4.2, 7.1 | `test_postgres_provider.py` (20 threads on a 20-connection pool, exactly 5; one statement per call); `tests/api` end-to-end test |
| AC-3 | 4.2, 6.3, 6.4 | `test_chat_rate_limit.py` (429, body, language, `Retry-After`); `test_postgres_provider.py` (seconds to midnight, DST) |
| AC-4 | 6.4 | `test_chat_rate_limit.py` (fakes raise if called, empty call lists) |
| AC-5 | 6.4 | `test_chat_rate_limit.py` (422 leaves the call count at 0, also with a full limiter) |
| AC-6 | 4.2 | `test_postgres_provider.py` (50 rejections leave the count at L; raise by 1, one more admitted) |
| AC-7 | 4.2 | `test_postgres_provider.py` (injected clock across local midnight) |
| AC-8 | 4.2, 7.1 | `test_postgres_provider.py` (raise and lower the cap); `tests/api` end-to-end test (no restart) |
| AC-9 | 2.2, 4.2 | `test_postgres_provider.py` (row deleted, fallback applies) |
| AC-10 | 4.2, 5.1, 5.3, 6.5 | `test_question_limit.py` (three error kinds yield `None` and an ERROR record); `test_postgres_provider.py` (table lock and non-routable address: raise within the timeout; connect arguments); `test_chat_rate_limit.py` (200 on failure) |
| AC-11 | 2.2, 2.3, 3.3 | `test_config.py` (`ValidationError` on invalid values); `test_rate_limit_migration.py` (`CHECK` rejects 0, a second row rejected) |
| AC-12 | 3.3, 4.1, 5.1, 6.5 | `test_chat_rate_limit.py` (no record on either path contains the question); `test_rate_limit_migration.py` (no text column); `test_log_call_sites.py` (one listed site) |
| AC-13 | 6.3, 6.4 | `test_chat_rate_limit.py` (`answered_by=rate_limit`, `language`, no other text) |
| AC-14 | 3.2, 3.3, 9.3 | `test_rate_limit_migration.py` (round trip, schema equal) |
| AC-15 | 6.4, 6.5 | `test_chat_rate_limit.py` (200 body unchanged; provider 429 keeps `detail`, no `Retry-After`); existing `tests/api` suite; `/health` test |
| AC-16 | 7.1 | `tests/api` end-to-end test (real provider; classifier raises after admission, stored count is 1) |
