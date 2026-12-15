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

> Drafted from the ticket's five checkboxes. AC-5 and AC-6 depend on OQ-1 and OQ-2, which the
> blindspot pass raised; their wording is provisional until those are closed.

- **AC-1** — WHEN the application shuts down after having served traffic, the system SHALL close
  every cached provider and leave every provider cache empty.
- **AC-2** *(invariant)* — WHEN the application starts, the system SHALL NOT construct any provider
  (embedder, vector store or generator): the provider caches are as empty after startup as before.
- **AC-3** — IF releasing providers raises during shutdown, THEN the system SHALL log the failure
  at **ERROR** level and SHALL NOT propagate it, so shutdown completes.
- **AC-4** — The system SHALL leave the routes, status codes, response bodies and the existing test
  suite unchanged in behavior.
- **AC-5** *(invariant, provisional — OQ-1)* — WHILE the application runs under AWS Lambda, the
  system SHALL NOT release the cached providers between invocations: a warm invocation reuses the
  providers the previous one built.
- **AC-6** — WHEN shutdown occurs with no provider ever constructed, the system SHALL complete
  without constructing one.

## Open questions

### OQ-1 — Mangum runs the lifespan on *every* Lambda invocation, not once per environment — **Open**

The ticket (item 3) asks to "confirm how `Mangum(app)` treats the lifespan (`lifespan="auto"`)
and that normal Lambda behavior does not change". Reading Mangum's `adapter.py:__call__`: with
`"auto"` or `"on"`, **each handler invocation** opens a `LifespanCycle` — startup before the HTTP
cycle, shutdown after it. So adding a lifespan whose shutdown calls `reset_providers()`, with
`Mangum(app)` left as is, would release and rebuild all three providers after every single
invocation. That silently undoes adb-002 (one pool per warm environment) and `provider-lifecycle`'s
"a warm invocation creates no new connection pool" scenario — the opposite of the ticket's intent.

Options: (a) `Mangum(app, lifespan="off")` — Lambda never runs the lifespan; uvicorn/compose/tests
still do, since they speak ASGI lifespan directly; (b) keep `"auto"` and make shutdown skip release
under Lambda (env sniffing in app code); (c) skip the lifespan entirely (abandon the ticket).

### OQ-2 — How is "Lambda does not release" proven at the HTTP/handler layer? — **Open**

AC-5 must become a test, not a comment. Candidate: invoke `app.main.handler` twice with an API
Gateway event and assert the provider caches were not emptied between the two calls, plus an
assertion that `handler.lifespan == "off"` is *not* the proof (that is implementation).

### OQ-3 — What does the failure log contain? — **Open**

AC-3 logs at ERROR. Provider close errors can carry connection strings or hostnames in their
message. Log with traceback (`logger.exception`), or the exception type only? The repo has no PII
policy yet (see adb-003 AC-6, roadmap C9).

### OQ-4 — Does a blocking `close()` belong on the event loop at shutdown? — **Open**

`reset_providers()` is synchronous and `Closeable.close()` can touch the network (engine dispose).
Run it inline in the async lifespan (simple, blocks only a loop that is shutting down) or offload
to a thread. Also: is any bound on how long shutdown may take required (AC states a number?)

### OQ-5 — Ordering with adb-004 and adb-006, which also edit `app/main.py` — **Open**

adb-006 (spec branch already exists) changes the `FastAPI(...)` construction (CORS, docs toggle),
the same line this change must touch to pass `lifespan=`. Merge order decides who rebases; the
ticket says "same agent or in series". Confirm series and which goes first.

## Constraints from the repo's own rules

- EARS phrasing and the invariant → enforcement bridge follow [`docs/specs/README.md`](../README.md).
- Capability contract: `openspec/specs/provider-lifecycle/spec.md` documents the release contract
  and warm-invocation reuse; `plan.md` names the requirement this change adds there.
- `reset_providers()` semantics (collects failures, `Exception` bound, no construction on empty
  caches) are fixed by adb-002 — see `app/api/deps.py:75` — and are not changed here.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or ADR directory exists in this repo (same as
  adb-002 and adb-003); the authorities above are what exist.
