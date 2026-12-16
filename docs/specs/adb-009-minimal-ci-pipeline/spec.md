# adb-009-minimal-ci-pipeline — Minimal CI: lint and the full test suite on every PR

| | |
|---|---|
| **Status** | Implemented |
| **Ticket** | [ticket.md](./ticket.md) (adb-009) |
| **Type** | chore (delivery safety net) |
| **Related** | n/a (protects every in-flight ticket; touches no `app/` code) |

## Problem

Nothing runs automatically on a pull request. There is no `.github/workflows/`, no linter
configured, and the guarantees the project relies on — chiefly the architecture test that forbids
`boto3` and friends outside `app/integrations/` — hold only if someone remembers to run
`make test`.

Worse, the two provider suites (`tests/integrations/vector_store/test_pgvector_provider.py`,
`tests/integrations/storage/test_s3_provider.py`) are guarded by `skipif` on Postgres and
LocalStack being reachable. On a machine without the stack they are silently skipped and the run is
green. Observable to the developer launching several agents in parallel: a PR can merge with the
real-dependency tests never having run.

## Goals

- Every PR, and every push to `main`, gets lint and the full test suite run for it with no human
  action.
- "Green" means no test was skipped, in particular not the two provider suites for want of Postgres
  or LocalStack. (Deleting or deselecting a suite is outside what CI detects.)
- Lint starts at a rule set that passes today, without rewriting business logic.
- Coverage is visible, never a gate.
- A developer can run the same checks locally from documented commands.

## Non-goals

- Type checking (`mypy`/`pyright`) — ticket.
- A minimum-coverage threshold as a gate — ticket.
- CD: building or pushing images to ECR, deploying — ticket.
- Making the check *required* on `main` — a manual GitHub setting, not code (ticket).
- Any change to `app/` behavior (ticket coordination note). Mechanical lint autofixes are the only
  permitted source edits; see Q1.
- Calling Bedrock from CI: no automated test calls it today and none will start.

## Acceptance criteria

- **AC-1** — WHEN a mergeable pull request is opened or updated, or a commit is pushed to `main`, the system
  SHALL run one CI workflow consisting of dependency install, lint, database migration, and the
  test suite, and report a single pass/fail status on the latest commit (a run superseded by a
  newer push to the same PR is cancelled and reports no result for the older commit).
- **AC-2** — WHILE the workflow runs the test suite, the system SHALL provide a reachable
  Postgres with the pgvector extension and a reachable LocalStack S3, both configured as
  `.env.example` and `docker/docker-compose.yml` configure them, with migrations applied to the
  database first.
- **AC-3 (invariant)** — IF the pytest run in CI reports one or more skipped tests, THEN the
  workflow SHALL fail.
- **AC-4** — IF `ruff check` reports any violation, THEN the workflow SHALL fail.
- **AC-5 (invariant)** — IF a change makes any module under `app/` or `ingestion/` other than a
  provider module (a `*_provider.py` file whose grandparent directory is named `integrations`) import `boto3`,
  `botocore`, `langchain*` or `llama_index*`, THEN the workflow SHALL fail.
- **AC-6** — WHEN the test suite finishes, the workflow SHALL print the total test coverage
  percentage to the job log, and SHALL NOT fail because of its value.
- **AC-7** — The repository SHALL configure ruff so that `ruff check` passes on the commit that merges this change.
- **AC-8** — The README SHALL document the local commands that reproduce what CI runs (lint,
  migrate, full test suite against the local stack).
- **AC-9** — IF the workflow has not finished within **15 minutes**, THEN the
  system SHALL cancel it and report failure rather than hang.

## Open questions

All **Closed** after the blindspot pass.

1. **Ruff autofixes vs. in-flight branches — Closed.** Apply the trivial autofixes in their own
   commit, as the ticket allows. Rationale: lint at full strength outweighs a few easily rebased
   import/typing conflicts in the eight open `adb-*` branches. Only mechanical, rule-driven edits;
   no business-logic rewrites.
2. **Rule set and line length — Closed.** Rule families `E,F,I,B,UP`, `line-length = 120` (zero
   `E501` findings at 120 today). Findings that cannot be autofixed (e.g. `B008` on FastAPI
   `Depends` defaults) are handled by an explicit, commented config entry, not by rewriting code.
3. **How "no skipped test" is enforced — Closed.** CI fails automatically on any skip; it does not
   depend on someone reading the summary. A downed service can no longer turn the job green.
4. **Where the skip policy lives — Closed.** CI only. Local `make test` keeps skipping the provider
   suites when the stack is down, as the README documents; local behavior does not change.
5. **Job limit and triggers — Closed.** 15-minute timeout (AC-9: N = 15); a newer push to the same
   PR cancels the in-progress run; PRs from forks run (no secrets are used or needed); workflow
   permissions limited to `contents: read`.
6. **Docs/spec-only PRs — Closed.** CI always runs; no path filters, so the check reports on every
   PR and can later be made required on `main` without blocking docs PRs. Limitation: GitHub does not
   start `pull_request` runs on a PR with merge conflicts; such a PR shows no check until resolved.
7. **Pinning — Closed.** Actions pinned to major tags; service images identical to
   `docker/docker-compose.yml` (`pgvector/pgvector:pg16`, `localstack/localstack:3`) so local and CI
   match.
8. **First-run downloads — Closed.** Cache the tiktoken/NLTK data alongside the uv cache to cut
   network dependence and flakiness.
9. **Local parity entry point — Closed.** Document the raw commands in the README (AC-8); no new
   Makefile target (outside the ticket's components).
10. **Coverage surface — Closed.** Job log only, terminal report; no artifact or step summary.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow, EARS, invariant → enforcement rule.
- `tests/architecture/test_integration_boundaries.py` — the boundary rule AC-5 depends on; this
  change must not weaken or bypass it.
- [`.env.example`](../../../.env.example) and
  [`docker/docker-compose.yml`](../../../docker/docker-compose.yml) — the service configuration
  AC-2 must match.
- `openspec/specs/` — no capability's observable contract changes; no entry affected.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or `docs/adr/` exist in this repo; the review
  leans on the generic checklist plus the above.
