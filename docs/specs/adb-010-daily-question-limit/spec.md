# adb-010-daily-question-limit — Daily question limit (cost guardrail)

| | |
|---|---|
| **Status** | Implemented |
| **Ticket** | [ticket.md](./ticket.md) (adb-010, including its 2026-12-16 annex) |
| **Type** | feature |
| **Related** | adb-003 (per-question cap), adb-004 (provider errors → 429/503), adb-005 (request summary), adb-011 (cached-provider release) |

## Problem

`POST /chat` is public and has no login. adb-003 bounded the cost of **one** question
(`max_length=500`), but nothing bounds **how many** are processed, and each one costs up to three
Bedrock calls (scope classifier, embedding, generation). A bot or a traffic spike can therefore
spend without limit; the only brakes today are infrastructure ones (API Gateway throttling, the
Budgets alarm), which are not a product answer and not an absolute per-day cap.

Visible only on the AWS bill, after the fact.

## Goals

- Once a daily number of questions has been processed, `/chat` stops calling any AI provider and
  answers with a friendly, in-language message and HTTP 429.
- The cap holds across Lambda containers and under concurrency.
- The operator can change the cap with a single `UPDATE` on the database, with no redeploy.
- A failure of the counter never takes the bot down.

## Non-goals

- Per-IP or per-user limits, WAF, captcha, API keys (ticket; a future ticket).
- API Gateway throttling (AWS-7) and the Budgets alarm (AWS-0).
- A panel or endpoint to view, change or reset the counter. Editing the row by SQL is the
  supported way to change the cap; nothing in the application writes it.
- An audit trail of changes to the cap (annex: accepted for the MVP).
- Making `Retry-After` readable by browser scripts (OQ-3): no CORS change.
- Mapping Bedrock errors to 429/503 (adb-004): this 429 is the product's own, and its body differs
  from adb-004's on purpose.

## Decisions carried from the ticket

Not open: the ticket (and its annex) already settled these; the plan builds on them.

- **Store:** a table in the existing Aurora database, atomically incremented.
- **Scope:** one global counter for the whole site.
- **Window:** the calendar day in `QUESTION_LIMIT_TIMEZONE` (default `UTC`).
- **What counts:** every request that passed validation and was admitted for processing, even if a
  provider fails afterwards. A 422 does not count.
- **Naming:** the ticket's annex example `rate_limit_config` is implemented as
  `question_limit_config`; the operator's `UPDATE` targets that name (plan, README).
- **Where the cap lives:** a one-row table is the source of truth; `DAILY_QUESTION_LIMIT` (default
  50) is only the fallback.
- **Store failure:** fail-open. When the counter cannot be read or updated the request is admitted
  **uncounted**; the env-var fallback applies only when the cap row is *absent*, never because a
  read failed. (The single-statement design makes "read failed, use the env var" impossible: the
  same statement counts and reads the cap, so a failure loses both. The annex wording was
  reconciled to this.)

## Acceptance criteria

`L` is the cap in force (AC-8). "Today" is the calendar day in `QUESTION_LIMIT_TIMEZONE`.

- **AC-1** — WHILE the counter is available, WHEN a validated `/chat` request arrives and fewer
  than `L` questions have been counted today, the system SHALL process it exactly as it did before
  this change and count it. The `L`-th question of the day is processed.
- **AC-2** *(invariant)* — WHILE the counter is available, the system SHALL NOT admit a request when
  the number already counted today is at or above the cap in force at that moment, however many
  requests arrive concurrently and however many application instances serve them. AC-10 is the one
  sanctioned exception. Accepted limits, not violations: lowering the cap below the day's count
  leaves earlier admissions standing (AC-8); changing the zone mid-day or clock skew of seconds
  between instances at midnight can place a request on either side of the day boundary.
- **AC-3** — WHEN a validated `/chat` request arrives and `L` questions have already been counted
  today, the system SHALL answer HTTP **429** with a body `{"answer": <text>}` written in the
  language of the question (`es` or `en`, as for the other canned answers), and a `Retry-After`
  header holding the whole number of seconds until the next midnight in the configured zone (at
  least 1, at most 90 000, the longest possible day plus slack). The body has no `detail` key.
- **AC-4** *(invariant)* — WHEN a request is rejected under AC-3, the system SHALL NOT invoke the
  scope classifier, the embedder, the vector store search or the generator: **0** provider calls.
- **AC-5** — IF a request fails validation (HTTP 422), THEN the system SHALL NOT count it, and a
  full counter SHALL NOT turn it into a 429.
- **AC-6** *(invariant)* — WHEN a request is rejected under AC-3, the system SHALL leave the count
  unchanged: any number of rejections leaves it exactly where it was.
- **AC-7** — WHEN the calendar day in the configured zone changes, the system SHALL start counting
  from 0: the first question of the new day is processed even if the previous day reached `L`.
- **AC-8** — WHEN the stored cap is changed, the next `/chat` request SHALL be judged against the
  new value, with no restart or redeploy. Raising it from `L` to `L'` while the count is `L`
  admits exactly `L' − L` more questions that day; lowering it to or below the current count
  rejects the next request.
- **AC-9** — WHERE the cap row is absent, the system SHALL use `DAILY_QUESTION_LIMIT` as `L`.
- **AC-10** — IF the counter cannot be consulted (database unreachable, table missing, any error
  raised while consuming, or no answer within **3 seconds**, the default of
  `RATE_LIMIT_DB_TIMEOUT`, in each of the up-to-three phases: waiting for a pooled connection,
  connecting, and running the statement), THEN the system SHALL process the request as if under the cap,
  uncounted, and SHALL log the failure at **ERROR** with its traceback, once per affected request.
  The wait this adds is at most three times that timeout: **9 s** by default. A misconfigured provider selector is a deployment error that fails like every other
  selector in this repo and is outside this criterion.
- **AC-11** *(invariant)* — The system SHALL accept `DAILY_QUESTION_LIMIT` only as an integer of **1
  or more** (default **50**), `QUESTION_LIMIT_TIMEZONE` only as a valid IANA zone name (default
  `UTC`) and `RATE_LIMIT_DB_TIMEOUT` only as a number from **0.1 to 10** seconds, and SHALL fail to start on any
  other value rather than fall back. The database SHALL reject a stored cap of 0 or less and a
  second cap row.
- **AC-12** *(invariant)* — The system SHALL NOT store or log the text of a question as part of
  counting or rejecting it.
- **AC-13** — WHEN a request is rejected under AC-3, the system SHALL emit the per-request
  `chat_request` summary (adb-005) with `answered_by` equal to `rate_limit` and the question's
  `language`, and SHALL carry no other text.
- **AC-14** — The schema change SHALL be applicable and reversible without altering any existing
  table or its data: after applying it and then reverting it, the schema equals what it was before.
- **AC-15** — The system SHALL leave the behavior of every other route, every response to a request
  under the cap, and the HTTP 429 that adb-004 returns for a throttling provider (body
  `{"detail": …}`, no `Retry-After`) unchanged. The OpenAPI document, when the docs are enabled,
  gains the new 429 response and is the one intended difference.
- **AC-16** — WHEN a request has been admitted and counted, the system SHALL keep it counted for
  the rest of that day even if a provider then fails: within a day the count never goes down.

## Open questions

Raised by the blindspot pass. No plan is written while any is open.

### OQ-1 — What value does the migration put in the cap row, and does the row exist at all? — **Closed**

The annex says the migration seeds the row and `DAILY_QUESTION_LIMIT` is the fallback. But the
migration runs from outside the Lambda (AWS-3), so it has no reliable access to that env var: if it
seeds a literal, the literal and the env default are two numbers that can drift apart; if it reads
the env var, the migration's result depends on whoever's shell ran it. Left unanswered, the first
production cap is decided by accident. The other shape is no seed at all (row absent = env default,
AC-9), at the price that changing the cap becomes an `INSERT … ON CONFLICT` rather than a plain
`UPDATE`.

**Decision: the migration inserts the literal `50`.** Deterministic whoever runs `alembic`;
`DAILY_QUESTION_LIMIT` is the fallback only when the row is absent (AC-9), and its default is also
50. The two numbers can drift; the plan pins them with a test. *Rejected:* no seed (a plain
`UPDATE` is the whole point of the annex); the migration reading the env var (result depends on
the caller's shell).

### OQ-2 — Do the per-day counter rows ever get deleted? — **Closed**

One row per calendar day grows forever. At one row a day the volume is negligible (~365 a year), but
the choice decides whether the table is also the bot's usage history (useful for calibrating the
cap) or something a future cleanup job must handle.

**Decision: keep them.** No deletion, no cleanup job; the table doubles as usage history for
calibrating the cap. *Rejected:* pruning after N days — needs a job or opportunistic deletes and
discards the calibration data.

### OQ-3 — Can the browser frontend read `Retry-After`? — **Closed**

The ticket says clients detect the 429 and read `Retry-After`. A cross-origin browser script can
read only the CORS-safelisted response headers; `Retry-After` is not one, and the CORS middleware
(adb-006) sets no `expose_headers`. The frontend can still use the 429 status and the `answer`
body, so nothing breaks, but the header the ticket promises would be invisible to it. Exposing it
touches `create_app` and a CORS test, which the ticket did not list.

**Decision: out of scope.** The 429 sends `Retry-After` (AC-3) for any client that can read it; the
browser frontend relies on the status and the `answer` body, which it can read. CORS (adb-006) is
not touched. A later ticket can add `expose_headers` if the frontend wants a countdown.

### OQ-4 — Does the counter get its own database pool? — **Closed**

A new provider domain is its own cached provider with its own SQLAlchemy engine (the repo's rule:
one provider, one resource, one `close()`). Under Lambda's `pool_size=1` that doubles the
connections each warm container holds against Aurora's `max_connections` (the vector store's pool
plus the counter's). Sharing the vector store's engine would avoid it but would couple two
provider domains.

**Decision: its own provider, engine and pool, of fixed size 1 with no overflow**, not tied to
`DB_POOL_SIZE` / `DB_MAX_OVERFLOW`. One counter statement is a few milliseconds, so a single
connection serves a runtime far busier than Lambda's one-request-per-container. The cost is exactly
one extra connection per warm container, recorded as a risk in `plan.md`. *Rejected:* sharing the vector store's engine — couples two provider domains and breaks
"one provider, one resource, one `close()`".

## Constraints from the repo's own rules

- EARS phrasing, the observable-behavior test and the invariant → enforcement bridge follow
  [`docs/specs/README.md`](../README.md).
- The central rule of the repo: no SDK or framework outside `app/integrations/`, and a new
  external-facing capability is a provider domain (Protocol + factory + provider + fake), held to
  `tests/architecture/test_integration_boundaries.py` and to the release gate in
  `tests/integrations/test_registry.py` (every cached provider declares `close()`).
- Every `app/` log call site is listed in `tests/architecture/test_log_call_sites.py`; a new one is
  added there on purpose (adb-005 AC-5).
- `openspec/specs/rag-chat-api/spec.md` is the capability contract for `/chat`; `plan.md` names the
  requirement this change adds there.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or ADR directory exists in this repo; the
  authorities above are what exist.
