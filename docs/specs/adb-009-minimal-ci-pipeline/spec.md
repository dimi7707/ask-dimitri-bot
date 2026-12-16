# adb-009-minimal-ci-pipeline — Minimal CI: lint and the full test suite on every PR

| | |
|---|---|
| **Status** | Proposed |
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
- "Green" means the provider suites **ran**, not that they were skipped.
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

- **AC-1** — WHEN a pull request is opened or updated, or a commit is pushed to `main`, the system
  SHALL run one CI workflow consisting of dependency install, lint, database migration, and the
  test suite, and report a single pass/fail status on the commit.
- **AC-2** — WHILE the workflow runs the test suite, the system SHALL provide a reachable
  Postgres with the pgvector extension and a reachable LocalStack S3, both configured as
  `.env.example` and `docker/docker-compose.yml` configure them, with migrations applied to the
  database first.
- **AC-3 (invariant)** — IF the pytest run in CI reports one or more skipped tests, THEN the
  workflow SHALL fail.
- **AC-4** — IF `ruff check` reports any violation, THEN the workflow SHALL fail.
- **AC-5 (invariant)** — IF a change makes production code outside `app/integrations/` import
  `boto3` (or another module the architecture test forbids), THEN the workflow SHALL fail.
- **AC-6** — WHEN the test suite finishes, the workflow SHALL print the total test coverage
  percentage to the job log, and SHALL NOT fail because of its value.
- **AC-7** — The repository SHALL configure ruff so that `ruff check` passes on `main` as merged,
  with any autofixes needed to get there committed separately from the configuration.
- **AC-8** — The README SHALL document the local commands that reproduce what CI runs (lint,
  migrate, full test suite against the local stack).
- **AC-9** — IF the workflow has not finished within **N minutes** (value fixed in Q5), THEN the
  system SHALL cancel it and report failure rather than hang.

## Open questions

1. **Ruff autofixes vs. in-flight branches.** The ticket says "no `app/` changes" and also allows
   trivial autofixes. Rules like import sorting and `UP` modernization touch ~34 fixable findings
   across existing files, and eight other `adb-*` branches are open right now. Autofixing `app/`
   risks merge conflicts for all of them; restricting to rules that need no fixes avoids that but
   weakens lint. Which trade?
2. **Rule set and line length.** At ruff's default width (88) there are ~800 `E501` findings; at
   100, 159; at 120, none. Which line length and which rule families (e.g. `E,F,I,B,UP`) form the
   initial set? Any non-fixable findings (B008 in FastAPI `Depends` defaults, etc.) need an
   explicit ignore or a fix.
3. **How is "no skipped test" enforced?** Relying on a human reading the pytest summary (the
   ticket's wording) means a service that fails to start silently turns the job green again.
   Should CI fail automatically on any skip (and if so, what about skips that are legitimate
   elsewhere), or is reading the summary acceptable?
4. **Where does the skip policy live?** Fail-on-skip can be a CI-only check, or a pytest option
   that also applies locally (where skipping without the stack is documented behavior in the
   README and `make test`). Local behavior must not change unless decided here.
5. **Job time limit and triggers.** What timeout (AC-9's N)? Should a newer push to the same PR
   cancel the in-progress run? Should PRs from forks run (they get no secrets, and none are
   needed)?
6. **Docs/spec-only PRs.** Should CI run on PRs that only change `docs/`? Skipping them via path
   filters is cheap but makes the status check absent — which breaks later "required check"
   protection for those PRs.
7. **Supply-chain pinning.** Pin GitHub Actions and the service images (`pgvector/pgvector:pg16`,
   `localstack/localstack:3`) to what, exactly: major tags, exact versions, or digests? Unpinned
   LocalStack in particular can break CI with no repo change.
8. **First-run downloads.** The LlamaIndex tests download tiktoken/NLTK data on first run (README).
   In CI that is network on every run unless cached; a flaky download looks like a code failure.
   Cache it, or accept it?
9. **Local parity entry point.** Is documenting the raw commands enough (AC-8), or should a
   `make lint` / `make ci` target be added so the local command is one word? A Makefile target is
   outside the ticket's component list.
10. **Coverage surface.** Log line only, or also an uploaded artifact / job summary? The ticket
    says "in the log".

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
