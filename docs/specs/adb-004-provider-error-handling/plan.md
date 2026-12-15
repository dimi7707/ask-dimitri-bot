# adb-004-provider-error-handling — plan

## Context

Today (`main` at 3440d2f):

- `app/main.py` builds `FastAPI(...)`, includes the `health` and `chat` routers and wraps the app in
  `Mangum`. It registers no exception handler.
- `app/api/routes/chat.py` is a sync route (`def chat`, run in Starlette's threadpool) with no
  `try/except`. It makes up to four external calls (three providers, four call sites) through providers
  resolved by cached dependencies in `app/api/deps.py`:
  1. `classify_scope` → `GenerationProvider.generate` (`generation/bedrock_provider.py`),
  2. `retrieve` → `EmbeddingProvider.embed` (`embeddings/bedrock_provider.py`) then
     `VectorStoreProvider.similarity_search` (`vector_store/pgvector_provider.py`),
  3. `generate_answer` → `GenerationProvider.generate` again.
- The providers translate nothing. `ClientError` / `BotoCoreError` from botocore, and SQLAlchemy's
  `OperationalError` / pool `TimeoutError`, reach the route untouched and surface as a bare 500.
- Nova models route through `ChatBedrock._as_converse` (`chat_models/bedrock.py:1121-1128`), whose
  error handling is `_handle_bedrock_error` in `chat_models/bedrock_converse.py` (~`:2222-2250`):
  it appears to re-raise the original `ClientError`, except an `AccessDeniedException` whose message
  contains "InvokeTool", which becomes a `ValueError` (and so a 500). This was read, not executed;
  task 1.3 is the confirmation, and until it runs nothing here asserts that a `ClientError` reaches
  `BedrockGenerationProvider.generate` unchanged.
- `tests/architecture/test_integration_boundaries.py` forbids `boto3`/`botocore`/`langchain*`/
  `llama_index*` imports in any file under `app/` or `ingestion/` that is not
  `<integrations subdir>/*_provider.py`.
- No module under `app/` configures logging; `app/services/generation.py` has the only logger.
  `WARNING`+ reaches stderr / CloudWatch with no configuration (see adb-003 OQ-1), so an `ERROR`
  record is visible without adding any.

## Decisions

### Translate at the provider boundary into two SDK-free domain errors in `app/integrations/errors.py`

`ProviderThrottledError` and `ProviderUnavailableError`, plain `Exception` subclasses with no
payload fields. Providers catch their SDK's exceptions and `raise ... from exc`; the API layer then
maps only these two types. This keeps the existing rule ("only `*_provider.py` knows an SDK") intact
and makes AC-7 a property of imports, not of discipline.

*Rejected:* a handler catching `ClientError` directly — violates the architecture test, and the
ticket forbids it. *Rejected:* a shared base `ProviderError` — nothing would catch it; the handlers
are per concrete type, so the base would be unused structure.

### The Bedrock throttling code set lives once, as data, in `errors.py`

`THROTTLING_ERROR_CODES = frozenset({"ThrottlingException", "TooManyRequestsException",
"ServiceQuotaExceededException"})`. Both Bedrock providers test
`exc.response.get("Error", {}).get("Code") in THROTTLING_ERROR_CODES` — a defensive lookup, so a
`ClientError` with a degenerate response (`ClientError({}, "op")`) classifies as unavailable (503)
instead of raising `KeyError` from inside the `except`. A frozenset of strings imports no SDK, so
it may sit in a non-provider module, and it makes OQ-1's decision a single definition rather than
two copies that can drift.

*Rejected:* a shared translation helper. It would have to import `botocore` to name `ClientError`,
and any file outside `<subdir>/*_provider.py` is forbidden to do that. *Rejected:* a new
`integrations/bedrock/` package with its own `*_provider.py` just to host a helper — it adds a
directory the provider registry/lifecycle tests would have to learn about, to save about six lines.
*Rejected:* copying the set into both providers — that is the drift the decision exists to prevent.

### Narrow `try` blocks around the network call only

Per OQ-6, only transport/service failures are translated; a malformed response is a bug and must
surface as 500.

- **Embeddings:** the `try` wraps `invoke_model(...)` **and** `response["body"].read()` — the body is
  a streaming read and can raise `ReadTimeoutError` / `ResponseStreamingError` (both `BotoCoreError`).
  `json.loads` and `payload["embedding"]` stay outside, so `JSONDecodeError`/`KeyError` fall to 500.
- **Generation:** the `try` wraps `self._get_chat_model().invoke(...)`, so a failure while *building*
  `ChatBedrock` (credential resolution → `NoCredentialsError`, a `BotoCoreError`) is also translated.
  `message.content` is read outside.
- **Vector store:** the `try` wraps the `with self._session() as session: ... session.exec(...).all()`
  block of `similarity_search` only. The write-path methods are untouched (non-goal).

Caught types: `botocore.exceptions.ClientError` (throttle code → throttled, else unavailable),
`botocore.exceptions.BotoCoreError` (→ unavailable; covers timeouts, connection errors, missing
credentials), `sqlalchemy.exc.OperationalError` and `sqlalchemy.exc.TimeoutError` (→ unavailable).
The vector store has no throttle path: AC-1 covers the two Bedrock providers only (spec OQ-8).
`sqlalchemy.exc.InterfaceError` and other `DBAPIError`s are deliberately **not** caught: the spec
names operational errors and pool exhaustion, and widening to all DB errors would turn
`ProgrammingError` (a schema bug) into a 503.

### Handlers live in `app/api/errors.py`, registered from `app/main.py`

`register_exception_handlers(app)` adds three handlers: `ProviderThrottledError` → 429,
`ProviderUnavailableError` → 503, `Exception` → 500. Each returns
`JSONResponse(status_code=..., content={"detail": <module constant>})` — the body is built from
three module-level constants and never from the exception, so no SDK text can reach it by
construction. Each logs `logger.error("...", exc_info=exc)`; the original cause is printed through
`__cause__` chaining, and the question is never passed to the logger. `exc_info=exc` rather than
`logger.exception`, because the latter needs an active `except` context and the handler should not
depend on how Starlette invokes it.

*Rejected:* inline in `main.py` — it is being edited by adb-006 and adb-011; a separate module keeps
this change out of that merge conflict beyond a single registration line.
*Rejected:* a `try/except` in the route — it would cover only `/chat`, not the next route, and puts
mapping policy in route code.

### `Exception` handler semantics are accepted as Starlette defines them

The catch-all is served by `ServerErrorMiddleware`: it sends our 500 and then **re-raises**, so the
server also logs the traceback (twice in the log, once ours at ERROR and once by the server), and
`TestClient` must be built with `raise_server_exceptions=False` to observe the response. It sits
outside CORS middleware, so a 500 carries no CORS headers until adb-006 (OQ-7, accepted).
`HTTPException` and `RequestValidationError` are served by the inner `ExceptionMiddleware` before the
catch-all, which is why AC-9 holds — proven by test, not assumed.

### Hand-off to adb-006

500-with-CORS is owned by adb-006 (spec OQ-7). When this change merges, tell adb-006's owner that the
catch-all 500 is served by `ServerErrorMiddleware` outside CORS middleware, so that ticket must add
CORS to that case explicitly rather than assume its middleware covers it.

### Behavior under Mangum is proven, not assumed

Production runs through `handler = Mangum(app)`. One test invokes `app.main.handler` with an API
Gateway event while a provider is forced to raise, and asserts a 500 with the fixed body, to show the
re-raise does not replace our response on the Lambda path.

## Affected layers

| Layer | File | Change |
|---|---|---|
| Integrations (domain) | `app/integrations/errors.py` (new) | `ProviderThrottledError`, `ProviderUnavailableError`, `THROTTLING_ERROR_CODES`. No SDK imports. |
| Integrations (provider) | `app/integrations/embeddings/bedrock_provider.py` | Translate around `invoke_model` + body read. |
| Integrations (provider) | `app/integrations/generation/bedrock_provider.py` | Translate around `_get_chat_model().invoke(...)`. |
| Integrations (provider) | `app/integrations/vector_store/pgvector_provider.py` | Translate around the `similarity_search` session block only. |
| API | `app/api/errors.py` (new) | Constants, three handlers, `register_exception_handlers`. |
| App wiring | `app/main.py` | One call: `register_exception_handlers(app)`. |
| Capability spec | `openspec/specs/rag-chat-api/spec.md` | Add a "Provider failure responses" requirement with scenarios for 429 / 503 / 500 (this change alters the `/chat` observable contract). |
| Tests | see `tasks.md` | New API, provider and gate tests. |

**Direction assumed (matches today's code):** `api → services → integrations`. `app/api/errors.py`
imports `app.integrations.errors` (as `chat.py` already imports `integrations/*/base`); providers
import `app.integrations.errors`; `app/integrations/errors.py` imports nothing from the app. Services
and the route are unchanged.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-4 | No 429/503/500 body contains SDK text, ARN, connection string, traceback or the question; body is exactly one fixed `detail`; no `Retry-After` on 429. | `app/api/errors.py` — the only code that builds these bodies, from three module constants and never from the exception. | `tests/api/test_chat_errors.py`: parametrized over the three statuses (429, 503, 500), with the **real** provider behind the override in each reachable cell (embeddings and generation for 429/503, vector store for 503, any for 500); the raised exception's message holds sentinels (fake ARN, `postgresql://user:secret@host/db`, the question text); asserts `response.json() == {"detail": <constant>}`, the sentinels absent from `response.text`, and `"retry-after" not in response.headers`. |
| AC-6 | The domain error preserves the original as `__cause__`. | The `raise ... from exc` in each provider's translation block. | The per-provider unit tests (`test_bedrock_provider.py` ×2, `test_pgvector_errors.py`) assert `error.__cause__ is original` — **these are the enforcement**. The AST gate below is a backstop for a forgotten `from`, not a second chokepoint. |
| AC-7 | No SDK import outside `*_provider.py`. | `tests/architecture/test_integration_boundaries.py::test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework` (existing). | Existing test, unchanged, stays green; it already scans the two new files. |

## Gates this change adds

1. **AST gate: every `raise ProviderThrottledError/ProviderUnavailableError` in a `*_provider.py`
   has a cause** (new test in `tests/architecture/`). *Rejects:* a bare `raise ProviderUnavailableError(...)`
   and `raise ... from None`. *Still passes:* `raise errors.ProviderUnavailableError(...)` in attribute form with no `from`, an aliased import, and `raise ProviderUnavailableError(...) from <any expression>`
   — including one that is not the caught exception — so it cannot prove the cause is the *right*
   one; the per-provider `__cause__ is original` tests carry that. It also does not see a domain
   error raised through a helper or `raise error_variable`; today no such pattern exists, and the
   gate scans only direct `raise <Call>`/`raise <Name>` forms of the two class names.
2. **No new SDK-import gate** — AC-7 relies on the existing test. Its limits stand: it checks four
   prefixes only, so an API module importing `sqlalchemy.exc` and catching `OperationalError` would
   pass (accepted; extending the forbidden set is a follow-up), and it detects imports, not
   duck-typed handling, so an API module that catches `Exception` and inspects
   `.response["Error"]` would pass too. Nothing in this plan does that; review is the backstop.

## Risks / trade-offs

- **`ChatBedrock` may wrap or alter exceptions** on the Converse path (langchain upgrades, retry
  wrappers). Mitigation: task 1.3 verifies against the installed version before translation is written; the
  provider test uses a chat model double raising a real `ClientError`. If a wrapper appears, the
  catch is widened in that provider only.
- **Double logging of 500s** (our ERROR record plus the server's re-raise log). Accepted; harmless
  and Starlette's documented behavior.
- **A hung database is still unbounded** (OQ-2, deferred, signed off). Only failures that raise are
  translated; a connection that never errors still holds the request to the Lambda limit. Recorded
  here so the follow-up has its origin.
- **`InterfaceError`/other DB errors → 500**, by design (see Decisions). If production shows real
  outages arriving as `InterfaceError`, the catch set is a one-line change in one file.
- **`ServiceQuotaExceededException` as 429** tells the visitor to retry when a quota may not recover for hours.
  Accepted by OQ-1; the generic text is the only message either way.
- **Retries already multiply latency** (adb-002: 2 attempts). A throttle therefore surfaces after
  the budget, not instantly. Unchanged by this ticket.

## Rollout & rollback

No flag, no schema or config change, no data migration; `Settings` is untouched. Deploy with the
normal Lambda release. Revert is a plain revert of the implementation PR; callers get 500s again, as
today. Post-deploy signals: a throttled or unavailable call appears as a 429/503 in the API Gateway
status metrics and as an `ERROR` log record with the original cause; an unexpected 500 appears as an
`ERROR` record with a traceback. Nothing alarms on these yet (outside this ticket).

## ADR impact

None — the repo keeps no ADRs. The rule this change establishes is recorded here: **SDK exceptions
are translated to SDK-free domain errors at the provider boundary, and the API layer maps only
domain errors.** It extends the existing import rule enforced by the architecture test; it does not
change it. The capability-level contract change is recorded in `openspec/specs/rag-chat-api/spec.md`
(see Affected layers).
