# adb-011-lifespan-provider-cleanup — Release cached providers when the application shuts down

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-011) |
| **Type** | chore (lifecycle coherence) |
| **Related** | adb-001, adb-002 (built the release contract), adb-004, adb-006 (also touch `app/main.py`) |

## Problem

`reset_providers()` (`app/api/deps.py:75`) closes the three cached providers (embedder, vector
store, generator), but nothing under `app/` calls it: only tests do. The release contract built by
adb-001 and adb-002 is therefore exercised by no production code path. Where the process has an
orderly shutdown — local `uvicorn`, `docker compose`, the test client — the SQLAlchemy engine and
the boto3 clients are dropped on the floor and closed only if the garbage collector gets to them.

Observable only to the operator, and only as lingering connections at shutdown; nothing fails
today.

## Goals

- On an orderly shutdown of the application, every cached provider is released.
- Starting the application costs nothing it did not cost before: no provider is built at startup.
- A failure while releasing never prevents or masks the shutdown; it is recorded.
- Every existing route, response and test behaves exactly as before.

## Non-goals

- Changing `reset_providers()` or the `Closeable` contract (ticket, out of scope).
- Startup hooks: warm-up, provider preloading (ticket, out of scope).
- Provisioned concurrency or any other Lambda tuning (ticket, out of scope).
- Releasing providers reached only from the ingestion entry point (`provider-lifecycle` covers
  them separately).

## Acceptance criteria

- **AC-1** — WHEN the application shuts down after having served traffic, the system SHALL close
  every cached provider and leave every provider cache empty — including when closing one of them
  fails with an error (AC-3 governs what is reported). An interrupt or process-exit request during
  release is the one exception (see AC-3).
- **AC-2** *(invariant)* — WHEN the application starts, the system SHALL NOT construct any provider
  (embedder, vector store or generator): the provider caches are as empty after startup as before.
- **AC-3** — IF releasing providers fails with an error during shutdown, THEN the system SHALL log
  the failure at **ERROR** level, with its traceback, and SHALL NOT propagate it, so shutdown
  completes. An interrupt or process-exit request (`KeyboardInterrupt`, `SystemExit`) is not an
  error: it is not suppressed and is not logged as a release failure, matching `reset_providers()`'s
  own documented bound.
- **AC-4** — The system SHALL leave every route, status code and response body unchanged in
  behavior.
- **AC-5** *(invariant)* — WHILE the application runs under AWS Lambda, the
  system SHALL NOT release the cached providers between invocations: a warm invocation reuses the
  providers the previous one built, and no provider's connections are released between invocations.
- **AC-6** — WHEN shutdown occurs with no provider ever constructed, the system SHALL complete
  without constructing one.

## Open questions

Raised by the blindspot pass; all resolved with the requester before planning.

### OQ-1 — Mangum runs the lifespan on *every* Lambda invocation, not once per environment — **Closed**

The ticket (item 3) asked to confirm how `Mangum(app)` treats the lifespan. Reading Mangum's
`adapter.py:__call__`: with `"auto"` or `"on"`, **each handler invocation** opens a `LifespanCycle`
(startup before the HTTP cycle, shutdown after). A lifespan whose shutdown calls
`reset_providers()`, with `Mangum(app)` left as is, would release and rebuild all three providers
after every invocation — silently undoing adb-002 and `provider-lifecycle`'s "a warm invocation
creates no new connection pool" scenario.

**Decision: `Mangum(app, lifespan="off")`.** Lambda never runs the lifespan, so its behavior does not
change (AC-5); uvicorn, `docker compose` and the test client speak ASGI lifespan directly and do run
it (AC-1). *Rejected:* keeping `"auto"` and skipping release under Lambda via environment sniffing
(infrastructure leaking into app logic, fragile); dropping the ticket (loses the local-shutdown value).

### OQ-2 — How is "Lambda does not release" proven? — **Closed**

**Decision:** a test invokes `app.main.handler` twice with an API Gateway event and fake providers,
asserting the same instances are served and none was closed between invocations. *Rejected:* asserting
on Mangum's `lifespan` setting — implementation detail that would not catch a behavioral regression.

### OQ-3 — What does the failure log contain? — **Closed**

**Decision: `logger.exception` (ERROR with traceback).** Shutdown happens once and is read only by the
operator; the project has no PII policy yet and these are infrastructure errors, not user text.
*Rejected:* exception type only — hides the cause that makes the log useful.

### OQ-4 — Does a blocking `close()` belong on the event loop at shutdown? — **Closed**

**Decision: inline, no thread, no extra timeout.** It only blocks a loop that is already shutting down.
There is no application-level bound: uvicorn's `timeout_graceful_shutdown` (default `None`) does not
cover lifespan shutdown, so a `close()` that hangs holds shutdown until the supervisor's own grace
period (`docker compose stop`, SIGKILL) ends it. Accepted: the providers' `close()` calls dispose a
pool and are not expected to hang, and this runs only in local/dev. *Rejected:* a threadpool — complexity
the use case does not ask for.

### OQ-5 — Ordering with adb-004 and adb-006, which also edit `app/main.py` — **Closed**

**Decision: in series, not coupled.** This spec assumes the current `main.py`; whichever of the three
implements second rebases onto the first. Nothing in the plan depends on adb-006's content.

## Constraints from the repo's own rules

- EARS phrasing and the invariant → enforcement bridge follow [`docs/specs/README.md`](../README.md).
- Capability contract: `openspec/specs/provider-lifecycle/spec.md` documents the release contract
  and warm-invocation reuse; `plan.md` names the requirement this change adds there.
- `reset_providers()` semantics (collects failures, `Exception` bound, no construction on empty
  caches) are fixed by adb-002 — see `app/api/deps.py:75` — and are not changed here.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or ADR directory exists in this repo (same as
  adb-002 and adb-003); the authorities above are what exist.
