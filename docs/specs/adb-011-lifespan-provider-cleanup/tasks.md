# adb-011-lifespan-provider-cleanup — tasks

Ordered so the suite stays green at every step. The Lambda opt-out (`lifespan="off"`) lands **before**
the lifespan itself: alone it changes nothing, whereas the lifespan landing first would — for one
commit — release providers after every Lambda invocation. Tests for the Lambda guard and the shutdown
release share one new file, `tests/api/test_lifespan.py`.

## 1. Baseline

- [x] 1.1 Run the full suite and record the passing count to compare against — `uv run pytest -q`
- [x] 1.2 Confirm the gap reproduces today: `with TestClient(app): ...` exits without any provider
      `close()` being called, and `reset_providers` is referenced by no module under `app/`
      (`grep -rn reset_providers app`)

## 2. Lambda stays out of the lifespan (lands first)

- [x] 2.1 New `tests/api/test_lifespan.py` with helpers: fake `Closeable` providers that count
      constructions and `close()` calls, wired through the factory functions in `app.api.deps` (the
      pattern `tests/api/test_deps.py` uses for `EngineHoldingVectorStore`). No
      `dependency_overrides`: they bypass the cache this change is about.
- [x] 2.2 `test_a_warm_lambda_invocation_reuses_the_previous_providers` — **AC-5**: call
      `app.main.handler` twice with an API Gateway event for `POST /chat`, assert both invocations were
      served by the same provider instances, each built once, and no `close()` ran between them
- [x] 2.3 `app/main.py`: `handler = Mangum(app, lifespan="off")` — **AC-5**. Passes immediately
      (behavior already holds today); its value is guarding task 3.

## 3. Shutdown releases the providers

- [x] 3.1 Add the tests to `tests/api/test_lifespan.py`. Red-first (fail before 3.2): the AC-1 and
      AC-3 tests. Regression guards (already green before 3.2, they pin behavior against a future
      lifespan that builds at startup): the AC-2 and AC-6 tests. The AC-6 test differs from AC-2's
      only by also exiting the context.

      - `test_shutdown_closes_every_cached_provider_and_empties_the_caches` — **AC-1**: inside
        `with TestClient(app) as client`, serve one `/chat` request and assert its status and body equal
        the no-lifespan response (**AC-4**'s proof); after exit assert every spy provider was closed
        once and every `cache_info().currsize == 0`
      - `test_starting_the_app_constructs_no_provider` — **AC-2**: on entering the context, assert zero
        constructions and every `currsize == 0`
      - `test_shutdown_with_no_traffic_constructs_nothing_and_does_not_raise` — **AC-6**: enter and
        exit the context with no request; zero constructions, no exception
      - `test_a_failing_release_is_logged_and_does_not_propagate` — **AC-3**: replace
        `deps.reset_providers` with a function raising `RuntimeError("boom")`; exiting the context does
        not raise, and `caplog` holds one ERROR record whose `exc_info` carries the `RuntimeError`
      - `test_a_provider_whose_close_raises_is_logged_and_every_cache_is_still_emptied` — **AC-1,
        AC-3**: real `deps.reset_providers`, one spy provider whose `close()` raises; context exit
        does not raise, one ERROR record, every cache empty
      - `test_two_failing_closes_are_logged_once_and_do_not_propagate` — **AC-3**: two spy providers
        whose `close()` raise (an `ExceptionGroup` from `reset_providers`); no propagation, one ERROR
        record
- [x] 3.2 `app/main.py`: add `logging`, `asynccontextmanager` and `AsyncIterator` imports, a module
      logger, the `lifespan` (empty startup; shutdown calls `deps.reset_providers()` inside
      `try/except Exception` with `logger.exception`), and `FastAPI(..., lifespan=lifespan)` —
      **AC-1, AC-2, AC-3, AC-6**. Import `deps` as a module (`from app.api import deps`) so the
      3.1 test patches the single definition.
- [x] 3.3 Re-run 2.2 and confirm it still passes with the lifespan installed — **AC-5**

## 4. Capability spec

- [x] 4.1 `openspec/specs/provider-lifecycle/spec.md`: add requirement *Cached providers are released
      on application shutdown, and not between Lambda invocations* with scenarios for AC-1 (shutdown
      releases), AC-3 (a failing release does not block shutdown; AC-1 and AC-3 scenarios scoped to runtimes that deliver an ASGI lifespan shutdown, not Lambda) and AC-5 (warm invocation reuses
      providers) — keeps the capability spec from going stale the moment this ships, per
      `docs/specs/README.md`

## 5. Verify nothing else regressed

- [x] 5.1 Confirm each new test fails when its AC is violated. Red-first tests: temporarily remove
      the `lifespan=` argument (AC-1 and AC-3 tests fail). Guards: temporarily make the lifespan
      construct a provider at startup (AC-2 and AC-6 tests fail), and temporarily set `Mangum(app)`
      with the lifespan installed (2.2 fails). Revert all.
- [x] 5.2 Run the full suite and confirm it is green at the baseline count plus the new tests —
      **AC-4** — the existing suite is the evidence for unchanged routes (the repo defines no lint command, so none is run)
- [x] 5.3 Tick the ticket's acceptance criteria, set `spec.md` Status to `Implemented`, and close it

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 3.1, 3.2 | `test_shutdown_closes_every_cached_provider_and_empties_the_caches`, `test_a_provider_whose_close_raises_is_logged_and_every_cache_is_still_emptied` |
| AC-2 | 3.1, 3.2 | `test_starting_the_app_constructs_no_provider` |
| AC-3 | 3.1, 3.2 | `test_a_failing_release_is_logged_and_does_not_propagate`, `test_a_provider_whose_close_raises_…`, `test_two_failing_closes_are_logged_once_and_do_not_propagate` |
| AC-4 | 3.1, 5.2 | the in-context `/chat` assertion in the AC-1 test, plus the existing suite unchanged and green |
| AC-5 | 2.2, 2.3, 3.3 | `test_a_warm_lambda_invocation_reuses_the_previous_providers` |
| AC-6 | 3.1, 3.2 | `test_shutdown_with_no_traffic_constructs_nothing_and_does_not_raise` |
