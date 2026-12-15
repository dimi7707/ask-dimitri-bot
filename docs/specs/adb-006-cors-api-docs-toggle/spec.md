# adb-006-cors-api-docs-toggle — Configurable CORS and API docs off by default

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-006) |
| **Type** | feature (browser access) + hardening (docs exposure) |
| **Related** | adb-004 (error handling, also touches `app/main.py`), adb-011 (touches `app/main.py`); roadmap items C5, M5, M6; AWS-7 (API Gateway) |

## Problem

Two gaps in how the API is exposed, verified against the code on 2026-12-15:

1. `app/main.py` builds `FastAPI(title=...)` with no CORS handling. A browser on another origin —
   the Astro personal page — sends a preflight `OPTIONS /chat` before its JSON `POST`, gets no CORS
   headers back, and blocks the call. The bot cannot work from the page it exists for.
2. FastAPI serves `/docs`, `/redoc` and `/openapi.json` unconditionally. Behind the planned
   API Gateway `ANY /{proxy+}` proxy they would be public on the internet, handing out the full
   API contract. Locally they are useful (next to Postman), so the fix cannot be "remove them".

The real origin of the page is not known yet, so it must be configuration, not code.

## Goals

- A browser page served from an explicitly configured origin can call `POST /chat` and `GET /health`.
- With nothing configured, the API behaves exactly as it does today.
- The interactive docs and OpenAPI schema are unreachable unless an operator explicitly enables them.
- The README records that CORS is resolved in the app, not in API Gateway.

## Non-goals

- CORS configuration in API Gateway (AWS-7 must not duplicate it).
- Authentication, API keys, WAF.
- Error handling and the headers of error responses — adb-004.
- Choosing the production domain; an env var is enough.

## Acceptance criteria

- **AC-1** — IF `CORS_ALLOWED_ORIGINS` is unset or empty, THEN the system SHALL NOT emit any
  `Access-Control-*` header on any response, including a preflight `OPTIONS /chat`, and every
  response SHALL be identical to today's.
- **AC-2** — WHEN `CORS_ALLOWED_ORIGINS` lists an origin and a preflight `OPTIONS /chat` arrives
  with `Origin` equal to that origin, `Access-Control-Request-Method: POST` and
  `Access-Control-Request-Headers: content-type`, the system SHALL respond `200` with
  `Access-Control-Allow-Origin` equal to that origin, `Access-Control-Allow-Methods` including
  `POST`, and `Access-Control-Allow-Headers` including `Content-Type`.
- **AC-3** *(invariant)* — WHEN a request carries an `Origin` not in `CORS_ALLOWED_ORIGINS`, the
  system SHALL NOT emit `Access-Control-Allow-Origin` for it, on a preflight or a simple request.
- **AC-4** *(invariant)* — The system SHALL NOT send `Access-Control-Allow-Credentials` on any
  response, and SHALL NOT send `Access-Control-Allow-Origin: *` unless `*` was explicitly listed
  (subject to OQ-2).
- **AC-5** — The system SHALL allow only the methods `GET`, `POST`, `OPTIONS` and only the request
  header `Content-Type` in CORS preflight responses.
- **AC-6** — WHEN a non-preflight request (`GET /health`, `POST /chat`) arrives from an allowed
  origin, the system SHALL include `Access-Control-Allow-Origin` with that origin on the response.
- **AC-7** *(invariant)* — WHILE `ENABLE_API_DOCS` is unset or false, `GET /docs`, `/redoc` and
  `/openapi.json` SHALL each return `404`.
- **AC-8** — WHILE `ENABLE_API_DOCS` is true, `GET /docs`, `/redoc` and `/openapi.json` SHALL each
  return `200`.
- **AC-9** — `.env.example` SHALL set `ENABLE_API_DOCS=true` and
  `CORS_ALLOWED_ORIGINS=http://localhost:4321`, and the README configuration reference SHALL
  document both variables, their defaults, and that CORS is handled by the app and not by API Gateway.
- **AC-10** — The existing test suite SHALL pass unchanged in behavior, apart from tests that
  require the docs routes (none known today).

## Open questions

### OQ-1 — How is the origin list written and parsed? — **Open**

The ticket says "comma-separated list". pydantic-settings reads a `list[str]` field from the
environment as JSON by default, so `a,b` fails and an empty value can crash startup. Decide the
accepted format, including whitespace (`a, b`), empty entries (`a,,b`) and a trailing comma, and
whether a malformed value fails the app at startup or is ignored.

### OQ-2 — Is an explicit `*` allowed? — **Open**

"Never an implicit `*`" does not say whether an operator may write `CORS_ALLOWED_ORIGINS=*`. With
no credentials it is technically safe, but it opens the API to any origin and contradicts the
spirit of an explicit allowlist. Accept it, or reject it at startup?

### OQ-3 — Origin validation and normalisation — **Open**

Browsers send origins as `scheme://host[:port]` with no path or trailing slash. A configured
`https://site.com/` or a bare `site.com` would silently never match, and the operator would see only
a browser CORS error. Reject malformed entries at startup, normalise them, or take them verbatim?

### OQ-4 — Preflight caching — **Open**

Without `Access-Control-Max-Age` browsers re-preflight frequently, adding an extra Lambda
invocation per chat call. Starlette's default is 600 s. Keep the default, set an explicit value, or
leave it out of the contract?

### OQ-5 — Responses to error paths — **Open**

adb-004 owns error handling, but a `422` from validation and a handled exception pass through the
CORS middleware while an unhandled `500` does not, so a browser may see an opaque CORS failure
instead of the error. Confirm this is deliberately left to adb-004, and that this spec's ACs cover
only successful and 422 responses.

### OQ-6 — Deployment configuration — **Open**

`infra/terraform` has no Lambda environment block yet. Confirm that setting the production values
(`CORS_ALLOWED_ORIGINS`, and `ENABLE_API_DOCS` left unset) belongs to AWS-7, and that a safe default
(docs off) is what protects production if that block forgets the variable.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow, EARS and the observable-behavior test.
- `openspec/specs/` — capability specs; none currently describes CORS or the docs routes.
- No `CLAUDE.md`, `docs/architecture.md` or `docs/adr/` exist in this repo; the review leans on the
  generic checklist.
