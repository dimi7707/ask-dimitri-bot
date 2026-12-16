# adb-006-cors-api-docs-toggle — tasks

Ordered so the suite stays green at every step: settings first (nothing consumes them yet), then the
`create_app` factory with the docs toggle (a pure refactor plus one switch), then CORS on top of the
factory, then docs and templates.

## 1. Baseline

- [x] 1.1 Run the full suite (`make test`) and record the passing/skipped count to compare against —
      **285 passed, 8 skipped**, recorded 2026-12-16 on `main` at `ec66102` (adb-004, adb-007, adb-011
      already merged). After merging adb-005 (`96326b1`) the suite is 395 passed, 8 skipped; the
      difference is adb-005's tests plus this change's.
- [x] 1.2 Reproduce both gaps against the current code, and record what you saw: `GET /docs`,
      `/redoc` and `/openapi.json` return `200` with no setting, and a preflight
      `OPTIONS /chat` with `Origin: http://localhost:4321` returns no `Access-Control-*` header
      (a `405` from the router).
- [x] 1.3 Confirm in the worktree (`uv sync` first) the Starlette behaviours `plan.md` assumes:
      unlisted origin → no `Access-Control-Allow-Origin`; unlisted method/header on preflight →
      `400`; `Allow-Headers` also lists the safelisted headers. If any differs, fix `plan.md` and
      AC-5 before coding.

## 2. Settings

- [x] 2.0 New `tests/conftest.py` with an autouse fixture that `monkeypatch.delenv`s
      `CORS_ALLOWED_ORIGINS` and `ENABLE_API_DOCS` for every test, so no shell export can flip a
      default-based assertion (plan "Test isolation"); tests that need a value set it explicitly.

- [x] 2.1 `app/core/config.py`: add `enable_api_docs: bool = False` and
      `cors_allowed_origins: Annotated[list[str], NoDecode] = []` with the `before` CSV validator
      (AC-10) and the `after` shape validator (AC-11). The `before` validator also accepts an
      already-built list, so tests can construct `Settings(cors_allowed_origins=[...])` — **AC-10**,
      **AC-11**.
- [x] 2.2 `tests/core/test_config.py` (extend):
      - `test_cors_and_docs_defaults_are_off` — default origins `[]`, `enable_api_docs is False`,
        (**AC-1**, **AC-7**)
      - `test_cors_origins_parsed_from_env_csv` — `monkeypatch.setenv("CORS_ALLOWED_ORIGINS",
        "https://a.com, http://localhost:4321")` yields both, trimmed (**AC-10**; proves the
        env path, not just kwargs)
      - `test_cors_origins_ignore_empty_entries` — `"https://a.com,,http://localhost:4321,"` →
        exactly those two origins; `""` and `" , "` → `[]` (**AC-10**)
      - `test_cors_origins_reject_wildcard_and_unmatchable` — parametrized over this exact set,
        each raising `ValidationError` whose message names `cors_allowed_origins` (**AC-11**):
        `*`, `https://a.com,*`, `site.com`, `https://a.com/`, `https://a.com/x`, `ftp://a.com`,
        `https://a.com?x=1`, `https://user@a.com`, `https://A.COM`, `https://a.com:abc`,
        `https://a.com:443`, `http://a.com:80`, `https://a.com:70000`, `https://a.com:08080`,
        `https://a.com:65536`, `https://a.com:0`, `http://[::1]:4321`, `https://-`, `http://.`, `https://a..b`, `https://-a.com`
      - `test_cors_origins_accept_valid_origins` — `http://localhost:4321`, `https://a.com`,
        `https://a.com:8443`, `http://127.0.0.1:3000`, `http://a.com:1`, `http://a.com:65535` pass (**AC-11**, no false rejections)
      - `test_enable_api_docs_reads_env_bool` — `ENABLE_API_DOCS=true` → `True`
      - `test_enable_api_docs_rejects_invalid_value` — `""` and `maybe` raise `ValidationError`
        naming `enable_api_docs` (**AC-13**)

## 3. App factory and docs toggle

- [x] 3.1 `app/main.py`: introduce `create_app(settings: Settings) -> FastAPI` carrying the current
      wiring and the explicit `docs_url`/`redoc_url`/`openapi_url` kwargs; keep
      `app = create_app(get_settings())` and `handler = Mangum(app)` — **AC-7**, **AC-8**,
      **AC-12**.
- [x] 3.2 `tests/api/test_docs_toggle.py` (new), apps built with
      `create_app(Settings(_env_file=None, ...))`:
      - `test_docs_routes_return_404_by_default` — `/docs`, `/redoc`, `/openapi.json` (**AC-7**)
      - `test_docs_routes_return_200_when_enabled` — same three (**AC-8**)
      - `test_health_and_chat_unaffected_by_docs_toggle` — `GET /health` is `200` with the same body,
        and `POST /chat` with the fakes returns the same response, in both modes; asserted against
        literal expected statuses and bodies (`{"status": "healthy"}`), not against each other (**AC-12**)
      - `test_module_level_app_fails_to_start_on_invalid_settings` — same subprocess shape with
        `CORS_ALLOWED_ORIGINS=https://a.com/` and, separately, `ENABLE_API_DOCS=maybe`: `import
        app.main` exits non-zero and stderr names the setting (**AC-11**, **AC-13**)
      - `test_module_level_app_follows_environment` — `subprocess.run([sys.executable, "-c", ...])`
        with `cwd=tmp_path` (no `.env`), and `env` limited to `PATH`, `PYTHONPATH=<repo root>` and
        the variable under test, imports `app.main.app` through `TestClient`: without `ENABLE_API_DOCS` the three routes are `404`,
        with `ENABLE_API_DOCS=true` they are `200` (**AC-7**, **AC-8**; proves the production
        wiring `app = create_app(get_settings())`)

## 4. CORS

- [x] 4.1 `app/main.py` (+ `app/api/errors.py`, the public `catch_unhandled`): add `CORSMiddleware` in `create_app` only when
      `settings.cors_allowed_origins` is non-empty, with the literal methods, headers and
      `allow_credentials=False`, preceded (so it sits inside CORS) by the catch-all
      exception middleware from `plan.md` — **AC-1**–**AC-6**, **AC-14**.
- [x] 4.2 `tests/api/test_cors.py` (new), apps built with `create_app`, `/chat` dependencies
      overridden with the fakes in `tests/api/fakes.py` as `test_chat.py` does:
      - `test_no_origins_configured_emits_no_cors_headers` — preflight, `GET /health` and
        `POST /chat` (with the fakes) carrying an `Origin` header have no `Access-Control-*` header, and
        `OPTIONS /chat` is `405` (**AC-1**, **AC-12**)
      - `test_preflight_from_allowed_origin_returns_cors_headers` — `200`, ACAO equals the origin,
        Allow-Methods contains `POST`, Allow-Headers contains `Content-Type` (**AC-2**)
      - `test_unlisted_origin_gets_no_allow_origin` — preflight (`400`, on `/chat` and `/health`) and
        `GET /health` from another origin, no ACAO (**AC-3**)
      - `test_credentials_header_never_sent` — across preflight, `GET /health`,
        `POST /chat` and an unlisted origin: no `Access-Control-Allow-Credentials` (**AC-4**)
      - `test_preflight_rejects_other_methods_and_headers` — `DELETE`, and
        `Access-Control-Request-Headers: authorization`, each → `400`; Allow-Methods is exactly
        `GET, POST, OPTIONS` (**AC-5**)
      - `test_preflight_accepts_safelisted_request_headers` — a preflight requesting `accept` is
        `200` (**AC-5**)
      - `test_simple_requests_from_allowed_origin_carry_allow_origin` — `GET /health`, a
        successful `POST /chat`, and a `POST /chat` that yields a handled `422` (**AC-6**)
      - `test_unhandled_exception_returns_500_with_cors_headers` — a route added to the test app
        raises; from an allowed origin the response is `500`, body `{"detail": INTERNAL_ERROR_DETAIL}`, ACAO equals
        the origin; with CORS off the app adds no middleware (**AC-14**, **AC-12**)
      - `test_multiple_origins_each_allowed_and_others_not` — two configured origins, each echoed
        back individually (**AC-2**, **AC-3**)

## 5. Templates and documentation

- [x] 5.1 `.env.example`: add `ENABLE_API_DOCS=true` and `CORS_ALLOWED_ORIGINS=http://localhost:4321`
      under a short "API exposure" heading with a comment on the comma-separated format and that
      production leaves docs off — **AC-9**.
- [x] 5.2 `README.md`: two rows in the configuration reference (variable, default, purpose, format
      rules); `CORS_ALLOWED_ORIGINS` (and "leave `ENABLE_API_DOCS` unset") in step 5's Lambda
      environment list; a note at step 6 (API Gateway) that CORS is resolved in the app and must
      not be configured again there (the roadmap's AWS-7 item, the API Gateway setup); update line 119 so `/docs` is documented as requiring
      `ENABLE_API_DOCS=true` — **AC-9**.
- [x] 5.3 Add a test that guards `.env.example`: `Settings(_env_file=<repo root>/.env.example)`, the path resolved from `Path(__file__)` so the test does not depend on the working directory, loads and has
      `enable_api_docs is True` and `cors_allowed_origins == ["http://localhost:4321"]` so the template can never ship an invalid value — **AC-9**, `tests/core/test_config.py`.

## 6. Verify nothing else regressed

- [x] 6.1 Confirm each new behavioral test fails by assertion, not by `ImportError`, against the
      old behavior: temporarily make `create_app` return the old wiring (no middleware, default docs
      URLs), run the new tests, expect assertion failures, then restore. Settings tests fail
      against `origin/main` simply because the fields do not exist; that is acceptable for them.
- [x] 6.2 Run the full suite and confirm it is green at the baseline count plus the new tests —
      **AC-12**.
- [x] 6.3 (done through `TestClient` on `create_app(Settings(_env_file=".env.example"))`, not a browser: `/docs` → 200, preflight from `http://localhost:4321` → the CORS headers; with no configuration `/docs` → 404 and the preflight → 405.) Run the app locally with `.env.example` and confirm `/docs` loads in a browser and a
      preflight from `http://localhost:4321` succeeds; then with the variables unset, `/docs`
      is `404`.
- [ ] 6.4 (out-of-repo follow-up, done after the implementation PR merges) Tick the ticket's acceptance criteria in the second brain and close it. Flag AWS-7 that
      it owns `CORS_ALLOWED_ORIGINS` on the Lambda.

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked, every AC covered by a named test (the README half of AC-9 excepted, which is verified in review), `make test`
green, no new lint or type errors (none are configured in this repo today), no terraform
changes; and no existing test fails.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.1, 4.1 | `test_no_origins_configured_emits_no_cors_headers`; `test_cors_and_docs_defaults_are_off` |
| AC-2 | 4.1 | `test_preflight_from_allowed_origin_returns_cors_headers`; `test_multiple_origins_each_allowed_and_others_not` |
| AC-3 | 4.1 | `test_unlisted_origin_gets_no_allow_origin` |
| AC-4 | 4.1 | `test_credentials_header_never_sent` (wildcard exclusion is AC-11) |
| AC-5 | 4.1 | `test_preflight_rejects_other_methods_and_headers`; `test_preflight_accepts_safelisted_request_headers` |
| AC-6 | 4.1 | `test_simple_requests_from_allowed_origin_carry_allow_origin` (incl. the `422` case) |
| AC-7 | 2.1, 3.1 | `test_docs_routes_return_404_by_default`; `test_module_level_app_follows_environment`; `test_cors_and_docs_defaults_are_off` |
| AC-8 | 3.1 | `test_docs_routes_return_200_when_enabled`; `test_module_level_app_follows_environment` |
| AC-9 | 5.1, 5.2, 5.3 | the `.env.example` load test; the README half is verified by review only (no test) |
| AC-10 | 2.1 | `test_cors_origins_parsed_from_env_csv`; `test_cors_origins_ignore_empty_entries` |
| AC-11 | 2.1 | `test_cors_origins_reject_wildcard_and_unmatchable`; `test_cors_origins_accept_valid_origins`; `test_module_level_app_fails_to_start_on_invalid_settings` |
| AC-12 | 3.1, 3.2, 4.2, 6.2 | `test_health_and_chat_unaffected_by_docs_toggle`; `test_no_origins_configured_emits_no_cors_headers` |
| AC-14 | 4.1 | `test_unhandled_exception_returns_500_with_cors_headers` |
| AC-13 | 2.1 | `test_enable_api_docs_rejects_invalid_value`; `test_module_level_app_fails_to_start_on_invalid_settings` |
