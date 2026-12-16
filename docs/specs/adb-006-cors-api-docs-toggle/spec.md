# adb-006-cors-api-docs-toggle — Configurable CORS and API docs off by default

| | |
|---|---|
| **Status** | Implemented |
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
- Mapping errors to status codes and response bodies (e.g. Bedrock `ClientError`) — adb-004. This
  spec only guarantees that an unhandled `500` keeps its status and body and carries CORS headers
  (AC-14).
- Choosing the production domain; an env var is enough.

## Acceptance criteria

- **AC-1** — IF `CORS_ALLOWED_ORIGINS` is unset or empty, THEN the system SHALL NOT emit any
  `Access-Control-*` header on any response, including a preflight `OPTIONS /chat`, and no response
  SHALL differ from today's except the docs routes governed by AC-7.
- **AC-2** — WHEN `CORS_ALLOWED_ORIGINS` lists an origin and a preflight `OPTIONS /chat` (or any
  other path) arrives
  with `Origin` equal to that origin, `Access-Control-Request-Method: POST` and
  `Access-Control-Request-Headers: content-type`, the system SHALL respond `200` with
  `Access-Control-Allow-Origin` equal to that origin, `Access-Control-Allow-Methods` including
  `POST`, and `Access-Control-Allow-Headers` including `Content-Type`.
- **AC-3** *(invariant)* — WHEN a request carries an `Origin` not in `CORS_ALLOWED_ORIGINS`, the
  system SHALL NOT emit `Access-Control-Allow-Origin` for it, on a preflight or a simple request;
  a preflight (`OPTIONS`) from an unlisted origin SHALL be answered `400`, on any path.
- **AC-4** *(invariant)* — The system SHALL NOT send `Access-Control-Allow-Credentials` on any
  response.
- **AC-5** — WHERE `CORS_ALLOWED_ORIGINS` is non-empty, the system SHALL allow only the methods `GET`, `POST` and `OPTIONS` in preflight
  responses (`Access-Control-Allow-Methods`), and SHALL reject a preflight from an allowed origin
  that requests any other method or any request header other than `Content-Type` and the
  CORS-safelisted headers (`Accept`, `Accept-Language`, `Content-Language`), by responding `400`.

- **AC-6** — WHEN a non-preflight request (`GET /health`, `POST /chat`) arrives from an allowed
  origin and the application produces a response (success, a handled error such as a `422`, or an unhandled exception per AC-14), the
  system SHALL include `Access-Control-Allow-Origin` with that origin on it. This includes an
  unhandled `500` (AC-14).
- **AC-7** *(invariant)* — WHILE `ENABLE_API_DOCS` is unset or false, `GET /docs`, `/redoc` and
  `/openapi.json` SHALL each return `404` in the application as production starts it (the Lambda
  entrypoint), not only in an application assembled by a test.
- **AC-8** — WHILE `ENABLE_API_DOCS` is true, `GET /docs`, `/redoc` and `/openapi.json` SHALL each
  return `200`.
- **AC-9** — `.env.example` SHALL set `ENABLE_API_DOCS=true` and
  `CORS_ALLOWED_ORIGINS=http://localhost:4321`, and the README configuration reference SHALL
  document both variables and their defaults, and the README's API Gateway deployment step SHALL state
  that CORS is handled by the app and not by API Gateway.
- **AC-10** — WHEN `CORS_ALLOWED_ORIGINS` is a comma-separated list, the system SHALL trim
  whitespace around each entry and ignore empty entries (`https://a.com, http://localhost:4321`,
  `https://a.com,,http://localhost:4321` and a trailing comma are all valid); a value that is empty or only whitespace/commas SHALL mean "no origins" (AC-1) (OQ-1).
- **AC-11** *(invariant)* — IF any entry of `CORS_ALLOWED_ORIGINS` is `*` or does not match the
  grammar below, THEN the application SHALL fail to start with an error that names the setting. This
  is also what guarantees `Access-Control-Allow-Origin: *` is never sent, because `*` can never reach
  the CORS configuration (OQ-2, OQ-3). An accepted entry is exactly `scheme://host[:port]` where:
  `scheme` is lowercase `http` or `https`; `host` is one or more dot-separated labels, each of
  lowercase letters, digits and inner hyphens, starting and ending with a letter or digit (no
  userinfo, no IPv6 brackets, no empty label); `port`, if present, is 1–65535 with no leading zero
  and is not the scheme's default (`80` for http, `443` for https); there is no path, query,
  fragment, trailing slash or whitespace in the entry. The grammar is a necessary condition, not a
  proof that the host exists.
- **AC-12** — WHILE `CORS_ALLOWED_ORIGINS` is unset or empty and the configuration is valid
  (AC-11, AC-13), no route other than `/docs`, `/redoc` and `/openapi.json` SHALL change status or
  body. (With CORS configured, preflight `OPTIONS` requests are answered by the CORS layer on every
  path as AC-2, AC-3 and AC-5 describe, and responses gain headers as AC-6 and AC-14 describe.)
- **AC-14** — WHERE `CORS_ALLOWED_ORIGINS` is non-empty, WHEN a request from an allowed origin
  raises an unhandled exception, the system SHALL respond `500` with the same body it has without CORS (adb-004's
  `{"detail": "Internal server error."}`) and `Access-Control-Allow-Origin` equal to that origin, so the
  browser can read the failure instead of reporting an opaque CORS error (OQ-5).
- **AC-13** — IF `ENABLE_API_DOCS` is set to a value that is not one of the accepted boolean forms
  (case-insensitive `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off`, `t`/`f`, `y`/`n`; for example
  empty or `maybe` is not), THEN the application SHALL fail to start with an error that names the setting,
  rather than treating it as off or on.

## Open questions

### OQ-1 — How is the origin list written and parsed? — **Closed**

The ticket says "comma-separated list". pydantic-settings reads a `list[str]` field from the
environment as JSON by default, so `a,b` fails and an empty value can crash startup. Decide the
accepted format, including whitespace (`a, b`), empty entries (`a,,b`) and a trailing comma, and
whether a malformed value fails the app at startup or is ignored.

**Decision:** Tolerant CSV: split on commas, trim, drop empty entries; empty value = no CORS (AC-10).

### OQ-2 — Is an explicit `*` allowed? — **Closed**

"Never an implicit `*`" does not say whether an operator may write `CORS_ALLOWED_ORIGINS=*`. With
no credentials it is technically safe, but it opens the API to any origin and contradicts the
spirit of an explicit allowlist. Accept it, or reject it at startup?

**Decision:** Rejected at startup. The service is an explicit allowlist; `*` is never accepted (AC-11).

### OQ-3 — Origin validation and normalisation — **Closed**

Browsers send origins as `scheme://host[:port]` with no path or trailing slash. A configured
`https://site.com/` or a bare `site.com` would silently never match, and the operator would see only
a browser CORS error. Reject malformed entries at startup, normalise them, or take them verbatim?

**Decision:** Rejected at startup; only origins a browser can actually send are accepted (exact grammar in AC-11), so a typo fails loudly rather than as an opaque browser CORS error.

### OQ-4 — Preflight caching — **Closed**

Without `Access-Control-Max-Age` browsers re-preflight frequently, adding an extra Lambda
invocation per chat call. Starlette's default is 600 s. Keep the default, set an explicit value, or
leave it out of the contract?

**Decision:** Starlette's default is kept and is deliberately outside the contract: no AC states a Max-Age.

### OQ-5 — Responses to error paths — **Closed**

A `422` from validation and a handled exception pass through the CORS middleware, but an unhandled
`500` is emitted by Starlette's outermost error middleware, outside it, so a browser sees an opaque
CORS failure instead of the error.

**Decision:** First left to adb-004 (whose merged code, `app/api/errors.py`, also hands this case to adb-006); **reversed on 2026-12-15 at the requester's direction** (relayed
from the adb-004 session): adb-006 owns the CORS headers on an unhandled `500` (AC-14). adb-004 keeps
error-to-status mapping and response bodies; this spec changes neither the status nor the body of the
`500`.

### OQ-6 — Deployment configuration — **Closed**

`infra/terraform` has no Lambda environment block yet. Confirm that setting the production values
(`CORS_ALLOWED_ORIGINS`, and `ENABLE_API_DOCS` left unset) belongs to AWS-7, and that a safe default
(docs off) is what protects production if that block forgets the variable.

**Decision:** AWS-7 owns the Lambda environment (set `CORS_ALLOWED_ORIGINS`, leave `ENABLE_API_DOCS` unset). This change touches no terraform; the docs-off default is what protects production if AWS-7 omits the variable.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow, EARS and the observable-behavior test.
- `openspec/specs/` — capability specs; none currently describes CORS or the docs routes.
- No `CLAUDE.md`, `docs/architecture.md` or `docs/adr/` exist in this repo; the review leans on the
  generic checklist.
