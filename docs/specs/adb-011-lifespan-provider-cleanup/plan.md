# adb-011-lifespan-provider-cleanup — plan

## Context

Today:

- `app/main.py` is ten lines: `app = FastAPI(title="AskDimitri Backend")`, two `include_router`
  calls, and `handler = Mangum(app)`. It registers no lifespan and no logger.
- `app/api/deps.py:75` `reset_providers()` closes then clears each of the three cached provider
  dependencies. It never builds a provider that is not cached (`deps.py:_release` guards on
  `cache_info().currsize`), collects failures across providers, and re-raises a lone failure as
  itself or several as an `ExceptionGroup`. Its bound is `Exception` on purpose — a
  `BaseException` propagates immediately. Production code never calls it; only
  `tests/api/conftest.py` and `tests/api/test_deps.py` do.
- **Mangum runs the lifespan per invocation.** `mangum/adapter.py:__call__` opens a
  `LifespanCycle` on every handler call when `lifespan` is `"auto"` (the default) or `"on"`:
  startup, then the HTTP cycle, then shutdown, all inside one `ExitStack`. The `LifespanCycle` is
  not cached across invocations. This is the finding behind spec OQ-1.
- Locally the app runs as `uvicorn app.main:app` (`docker/Dockerfile:25`) — uvicorn drives ASGI
  lifespan once per process. In Lambda the image entry is `app.main.handler`.
- No test uses `TestClient` as a context manager today, so no existing test triggers a lifespan.

## Decisions

### Add a lifespan context manager to `app/main.py` whose shutdown half calls `deps.reset_providers()`

```python
@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield  # startup: deliberately empty — AC-2
    try:
        deps.reset_providers()
    except Exception:
        logger.exception("releasing cached providers at shutdown failed")

app = FastAPI(title="AskDimitri Backend", lifespan=lifespan)
```

Startup is the empty half before `yield`: it cannot construct a provider because it contains no
code. `reset_providers()` is reached through the `deps` module attribute (not `from … import`) so a
test replaces the single definition rather than a second binding in `main`. `logger.exception`
logs ERROR with the traceback (OQ-3); an `ExceptionGroup` from several failures is logged whole.

The `except` is bound to `Exception`, matching `reset_providers()`'s own documented bound: a
`KeyboardInterrupt` or `SystemExit` during shutdown means stop now and is allowed through. This
mirrors `reset_providers()`'s own documented bound and is a design note, not an acceptance criterion:
it is deliberately untested, since forcing a `BaseException` through an async lifespan only tests the
interpreter.

*Rejected:* `@app.on_event("shutdown")` — deprecated in FastAPI/Starlette in favor of lifespan.
Calling `reset_providers()` from a signal handler — bypasses the server's own ordering and does not
run under the test client.

### Release inline on the event loop (OQ-4)

`reset_providers()` is synchronous and `close()` may block briefly on the network. Called directly
inside the async lifespan, it blocks only a loop that has already finished serving. No bound applies: uvicorn's
`timeout_graceful_shutdown` (default `None`) covers in-flight tasks, not lifespan shutdown, so a
`close()` that hangs holds shutdown until the supervisor kills the process. Accepted — closing
disposes a pool, is not expected to hang, and this path runs only locally. *Rejected:* `run_in_threadpool` — adds a thread hop and a failure mode
(pool already stopping) for no observable gain.

### `Mangum(app, lifespan="off")` keeps Lambda out of the lifespan (OQ-1)

With `"auto"`, the shutdown above would run after every invocation, closing and rebuilding all three
providers each time — undoing adb-002. `"off"` makes the Lambda adapter skip the lifespan entirely, so
the warm-environment cache is untouched (AC-5). uvicorn and the test client do not go through Mangum
and still run it (AC-1).

*Rejected:* `"auto"` plus a Lambda-environment check inside `lifespan` — infrastructure detection
inside app logic, and it would leave `"auto"` running a cycle per invocation for nothing.
`"on"` — same per-invocation cycle, and it fails the invocation if lifespan startup fails.

### No change to `reset_providers()`, `Closeable`, the routes, or settings

Per the ticket's out-of-scope list. `app/api/deps.py` is read, not edited.

## Affected layers

| Layer | File | Change |
|---|---|---|
| App entry | `app/main.py` | Add module logger and `lifespan`; pass `lifespan=` to `FastAPI(...)`; `Mangum(app, lifespan="off")`. |
| Tests | `tests/api/test_lifespan.py` (new) | AC-1, 2, 3, 5, 6 as behavior tests, including a provider whose real `close()` raises and a two-failure case. |
| Capability spec | `openspec/specs/provider-lifecycle/spec.md` | Add requirement *Cached providers are released on application shutdown, and not between Lambda invocations* with scenarios for AC-1, AC-3, AC-5. The AC-1 and AC-3 scenarios are scoped, as the ACs are, to runtimes that deliver an ASGI lifespan shutdown (not Lambda). |

Dependency direction assumed: `app.main` → `app.api.deps` (already true transitively through the
routers). `app.api.deps` does not import `app.main`. No new edge in the layering, and no import of a
vendor SDK, so `tests/architecture/test_integration_boundaries.py` is not triggered.

Assumed conflict surface: adb-004 and adb-006 edit the same `FastAPI(...)` line. They are
implemented in series (OQ-5); this plan assumes the current `main.py` and the second implementer
rebases.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-2 | Startup constructs no provider | The pre-`yield` half of `lifespan` in `app/main.py`, which contains no code | `tests/api/test_lifespan.py::test_starting_the_app_constructs_no_provider` — enter `TestClient(app)` with counting factories, assert zero constructions and every `cache_info().currsize == 0` while inside the context. Limit, accepted: counting happens on the factory names `deps` binds, so a startup that imported a factory directly would escape it; the empty pre-`yield` half is the real chokepoint and is reviewed as such |
| AC-5 | Lambda never releases between invocations | The `lifespan="off"` argument of `Mangum(...)` in `app/main.py` | `tests/api/test_lifespan.py::test_a_warm_lambda_invocation_reuses_the_previous_providers` — call `app.main.handler` twice with an API Gateway event, assert the same provider instances served both and no `close()` ran between them |

Each invariant has one chokepoint. AC-5's proof asserts behavior (instances reused, nothing closed),
not the Mangum setting, so it fails if anyone later switches to `"auto"`.

## Gates this change adds

None. No lint rule, type, scan or architecture test is added; the two proofs above are ordinary
behavior tests.

## Risks / trade-offs

- **A failed release hides behind a log line.** Accepted: shutdown must complete (AC-3), and the
  traceback is recorded. There is no metric/alert pipeline to feed yet.
- **`lifespan="off"` also disables any future lifespan work in Lambda** (warm-up, startup checks).
  Accepted and recorded here: the ticket excludes startup hooks, and a future need would reopen this
  decision rather than silently running per invocation.
- **First logger on the `app.main` module path.** It follows adb-003's `logging.getLogger(__name__)`
  pattern; no logging configuration is added, so ERROR reaches stderr via the default last-resort
  handler. The shutdown log is **local-only** by construction: Lambda never runs the lifespan
  (AC-5), so no production alerting should be built on it, and the capability-spec scenario for AC-3
  is scoped to non-Lambda runtimes.
- **Test-client lifespan now runs wherever a test uses `with TestClient(app)`.** None does today; the
  autouse fixture in `tests/api/conftest.py` already resets providers around every API test, so a
  release at exit cannot leak state into the next test.

## Rollout & rollback

No flag, no migration, no ordering constraint. Tasks 2.3 and 3.2 land in one PR and revert together. Reverting the lifespan alone is safe; reverting only `lifespan="off"` while the lifespan stays would reintroduce per-invocation release in Lambda, so never do that.
Post-deploy signal: in Lambda, nothing observable changes (requests, latency, connection counts on a
warm environment). Locally, stopping `uvicorn` with Ctrl-C produces no error and, if a provider's
`close()` fails, one ERROR record with a traceback. In Lambda there is no shutdown log to expect.

## ADR impact

None, and the repo keeps no ADRs. The one decision with architectural weight — Lambda opts out of
ASGI lifespan — is recorded above under *`Mangum(app, lifespan="off")`*, and the capability-level
statement of it goes into `openspec/specs/provider-lifecycle/spec.md` in the implementation PR.
