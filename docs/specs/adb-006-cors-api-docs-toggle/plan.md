# adb-006-cors-api-docs-toggle — plan

## Context

Today:

- `app/main.py` is a handful of lines of wiring: `app = FastAPI(title="AskDimitri Backend")`, the `health`
  and `chat` routers, and `handler = Mangum(app)`. No middleware, and `docs_url`/`redoc_url`/
  `openapi_url` keep FastAPI's defaults (all on).
- `app/core/config.py` — `Settings(BaseSettings)` with `env_file=".env"`, `extra="ignore"`, read
  through the cached `get_settings()`. Existing bounded fields use `Field(...)` constraints so a
  `.env` typo fails at startup rather than degrading silently.
- Tests import the module-level `app` (`tests/api/test_health.py`, `tests/api/conftest.py`), which is
  built at import time, so a setting that shapes the app cannot be varied per test today.
- `infra/terraform` defines no Lambda environment and no API Gateway; README step 6 describes
  API Gateway as a manual `ANY /{proxy+}` proxy. README line 119 points readers at `/docs`.
- No `CLAUDE.md`, `docs/architecture.md` or ADRs exist. Capability specs under `openspec/specs/`
  say nothing about CORS or the docs routes, so no capability spec changes.

## Decisions

### Add `create_app(settings)` and keep `app = create_app(get_settings())` at module level

CORS and the docs URLs are fixed when the `FastAPI` object is constructed, so verifying AC-1, AC-7
and AC-8 needs an app built with different settings per test. A factory takes a `Settings` and
returns the app; `main.py` still exposes `app` and `handler = Mangum(app)`, so every existing
import (`from app.main import app`, the Lambda entrypoint) is unchanged.

*Rejected:* reloading `app.main` with `importlib.reload` and monkeypatched env vars — it fights the
`lru_cache` on `get_settings()` and the process-wide dependency overrides the API conftest already
has to manage. *Rejected:* mutating `app.user_middleware`/routes after construction — Starlette
builds the middleware stack lazily and FastAPI registers docs routes in `__init__`, so this is
fragile and undocumented.

### `CORS_ALLOWED_ORIGINS` is parsed by a `NoDecode` field with a `before` validator

`cors_allowed_origins: Annotated[list[str], NoDecode] = []`, with a `field_validator(mode="before")`
that, for a string, splits on commas, strips, and drops empties (AC-10). `NoDecode` (pydantic-settings
>= 2.7; the repo requires >= 2.15) stops the library from JSON-decoding the env value first, which is
why a bare `a,b` or an empty value would otherwise crash.

An `after` validator then rejects (AC-11) any entry that is `*` or does not `re.fullmatch`
`https?://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:[1-9][0-9]{0,4})?`, or
fails the extra port rule (at most 65535, and not the scheme's default `80`/`443`). It raises `ValueError`, which pydantic wraps in a `ValidationError` naming the
field, so the app fails at import (cold start) with the setting named.

*Rejected:* JSON syntax (`["a","b"]`) — contradicts the ticket's comma-separated list and is easy to
mistype in a Lambda console. *Rejected:* a hand-written parse inside `create_app` — validation would
live outside `Settings`, where every other `.env` typo is already caught.

The grammar rejects the entries a browser can never send that a typo is likely to produce
(uppercase, userinfo, IPv6 brackets, default ports, leading-zero ports, empty or hyphen-edged labels,
a trailing `\n`, which `fullmatch` refuses). It does not validate that the host is a
real domain, so a well-formed but wrong origin such as `https://typo.com` still passes. IPv6 literal
origins are not supported; if ever needed, the grammar is widened in this one validator.

### The middleware is registered only when the list is non-empty, with fixed method/header/credential settings

```python
if settings.cors_allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
        allow_credentials=False,
    )
```

With nothing configured no middleware is added, so AC-1 holds by construction. Methods, headers and
credentials are literals in `create_app`, not settings: the ticket fixes them and a knob would be scope
nobody asked for. Starlette behaviours this relies on (to be confirmed by the tests, not assumed):
a request from an unlisted origin simply gets no `Access-Control-Allow-Origin`; a preflight asking for
an unlisted method or header gets `400`; `Access-Control-Allow-Headers` always also lists the
CORS-safelisted headers, which is why AC-5 is phrased as rejection of anything else rather than "only
`Content-Type`"; `Max-Age` stays at Starlette's default (OQ-4).

### Docs are controlled in the same constructor call

```python
docs = settings.enable_api_docs
FastAPI(title=..., docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None, openapi_url="/openapi.json" if docs else None)
```

`enable_api_docs: bool = False`; pydantic's boolean parsing accepts `true/false/1/0/yes/no/on/off/t/f/y/n` (case-insensitive) and makes anything else (empty, `maybe`) a startup `ValidationError` (AC-13); this is documented in the README row and proven by a config test. Note that `on`/`1`/`yes` therefore enable docs. Disabling `openapi_url` alone already removes `/docs` and `/redoc`
from working, but all three are set explicitly so the 404s do not depend on that coupling. The
unset default is "off": if AWS-7 forgets the variable, production is safe.

## Affected layers

| Layer | File | Change |
|---|---|---|
| Config | `app/core/config.py` | `cors_allowed_origins` (NoDecode CSV, validators), `enable_api_docs` |
| App wiring | `app/main.py` | `create_app(settings)` (keeps adb-011's `lifespan`, adb-004's `register_exception_handlers`, `Mangum(app, lifespan="off")`); conditional catch-all + `CORSMiddleware`; docs URLs; module `app`/`handler` kept |
| API errors | `app/api/errors.py` | Public `catch_unhandled` middleware function reusing `_handle_unexpected` |
| Env template | `.env.example` | `ENABLE_API_DOCS=true`, `CORS_ALLOWED_ORIGINS=http://localhost:4321` |
| Docs | `README.md` | Two rows in the configuration reference; note that CORS is handled by the app, not API Gateway (step 6); `CORS_ALLOWED_ORIGINS` added to the Lambda environment list (step 5) with "leave `ENABLE_API_DOCS` unset"; line 119 notes that `/docs` needs `ENABLE_API_DOCS=true` |
| Tests | `tests/conftest.py` (new, autouse env isolation), `tests/core/test_config.py`, `tests/api/test_cors.py`, `tests/api/test_docs_toggle.py` | New (the docs test file also holds the production-wiring subprocess test) |

Dependency direction is unchanged: `app/main.py` depends on `app.core.config` and the routers; nothing
depends on `main` except the Lambda handler and tests.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-3 | Unlisted origins get no `Access-Control-Allow-Origin` | `CORSMiddleware(allow_origins=settings.cors_allowed_origins)` in `create_app` | `tests/api/test_cors.py`: preflight and simple request from unlisted origin carry no ACAO |
| AC-4 | No credentials header | `allow_credentials=False` literal in `create_app` | `tests/api/test_cors.py`: no `Access-Control-Allow-Credentials` on preflight or simple responses |
| AC-7 | Docs 404 unless enabled, in production's `app` | `create_app` docs kwargs, driven by `Settings.enable_api_docs` (default `False`); the module-level `app` is built only by `create_app(get_settings())` | `tests/api/test_docs_toggle.py`: default settings → all three `404`; a subprocess test imports `app.main.app` with an isolated environment and checks the same three routes (below) |
| AC-11 | Bad or wildcard origin never starts (this also keeps `*` out of the middleware, so no wildcard response exists) | The `after` validator on `Settings.cors_allowed_origins` | `tests/core/test_config.py`: the enumerated rejected set in `tasks.md` 2.2 raises `ValidationError` naming the field |

**Production-wiring proof for AC-7.** `test_module_level_app_follows_environment` runs
`[sys.executable, "-c", ...]` in a subprocess with `cwd=tmp_path` (so no `.env` is read) and an
explicit minimal environment: `PATH`, `PYTHONPATH` set to the repo root (the project is a virtual uv
project, not an installed package, so the subprocess cannot otherwise import `app`), plus the variable
under test. `sys.executable` is the venv interpreter that already has the dependencies. It runs
twice, once without `ENABLE_API_DOCS` and once with `ENABLE_API_DOCS=true`, importing `app.main.app` and
requesting the three routes through `TestClient`. A subprocess avoids `importlib.reload` and the
`lru_cache`/dependency-override state rejected above.

## Gates this change adds

None new (no lint rule, type or architecture test). The existing `tests/architecture` boundary test is
unaffected: no new package imports are introduced.

## Risks / trade-offs

- **App built at import time.** `app = create_app(get_settings())` runs at import, so a bad
  `CORS_ALLOWED_ORIGINS` fails the Lambda cold start. This is the intended fail-fast (AC-11) but the
  error surfaces in CloudWatch, not to a caller. Accepted.
- **Unhandled `500` and CORS (AC-14).** Starlette emits it from `ServerErrorMiddleware`, outside
  `CORSMiddleware`. `create_app` therefore adds, only when CORS is on and *before* the CORS middleware
  (so it sits inside it), a small catch-all `@app.middleware("http")` that catches `Exception` and answers with
  adb-004's own `_handle_unexpected` (logged, `{"detail": "Internal server error."}`, `500`), which
  CORS then decorates. adb-004 is merged: `app/api/errors.py` already registers
  `add_exception_handler(Exception, …)`, which Starlette serves from the outer `ServerErrorMiddleware`
  (outside CORS, and it re-raises). The new middleware reuses that handler through a public
  `app.api.errors.catch_unhandled` function so status, body and log line are defined once; with CORS
  on it intercepts first, so the outer handler is never reached and the traceback is logged once. The
  specific handlers (429/503, 422, `HTTPException`) run in `ExceptionMiddleware`, inside everything,
  and are unaffected. With CORS off nothing is added (AC-1, AC-12).
  *Rejected:* `@app.exception_handler(Exception)` — Starlette registers it on the outer
  `ServerErrorMiddleware`, so it would still be outside CORS. *Rejected:* a second, separate 500 body in `main.py` — it would duplicate adb-004's contract.
- **Shape-only validation** accepts well-formed but wrong origins (`https://typo.com`). Accepted; only
  the operator knows the real domain.
- **Shared `app.main` with adb-004 and adb-011.** The ticket asks for serial work. Keeping edits
  confined to `create_app` and its constructor arguments minimises merge conflicts.
- **Test isolation.** Tests build their own apps via `create_app(Settings(_env_file=None, ...))`, so a
  developer's local `.env` (which will have `ENABLE_API_DOCS=true`) cannot change results of the new tests. The existing API tests import the module-level `app` at import time (`tests/api/conftest.py`), before any fixture runs, so on a developer machine with the copied `.env` they run against an app with docs and CORS on; they send no `Origin` header and request no docs route, so their results are unaffected, and this is accepted rather than re-plumbed. A single
  autouse fixture in `tests/conftest.py` `monkeypatch.delenv`s `CORS_ALLOWED_ORIGINS` and
  `ENABLE_API_DOCS` for every test, because real environment variables outrank the env file and a
  shell export would otherwise flip them; tests that need a value set it explicitly.

## Rollout & rollback

Merge, then deploy. With no new variables set in production, behaviour is identical except that
`/docs`, `/redoc` and `/openapi.json` now return `404` (a deliberate change). Browser access needs
AWS-7 to set `CORS_ALLOWED_ORIGINS` on the Lambda. Rollback is reverting the PR; unsetting
`CORS_ALLOWED_ORIGINS` alone disables CORS. Post-deploy check: `curl -i https://<invoke-url>/docs`
returns `404`, and a preflight with the real origin returns the CORS headers.

## ADR impact

None. The repo keeps no ADRs; the decisions above (factory function, allowlist-only CORS with no
wildcard, docs off by default) are recorded here.
