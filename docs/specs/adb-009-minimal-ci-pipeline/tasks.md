# adb-009-minimal-ci-pipeline — tasks

Ordered so the suite stays green at every step. The workflow lands last, after lint passes locally,
so its first run is expected to be green. Each task is one commit in the implementing PR.

## 1. Baseline

- [ ] 1.1 With the local stack up (`make up`), run `uv run pytest` and record the passed count and
      that skipped is 0. This is the number to compare against at the end.
- [ ] 1.2 Run `uv run pytest` with the stack down and record the skipped count (the two provider
      suites): this is the silent-green defect the ticket describes.

## 2. Tooling and fail-on-skip hook

- [ ] 2.1 Add `ruff` and `pytest-cov` to the `dev` group in `pyproject.toml` and refresh `uv.lock`
      — **AC-6, AC-4**, `pyproject.toml`, `uv.lock`
- [ ] 2.2 Write `tests/ci/test_fail_on_skip.py` first, using the `pytester` fixture, covering: var
      set + a skipped test → non-zero exit; var set + only passing tests → zero exit; var unset + a
      skipped test → zero exit. Confirm it fails with no hook — **AC-3**
- [ ] 2.3 Add the env-gated `pytest_sessionfinish` hook to `tests/conftest.py` so 2.2 passes, and
      confirm the rest of the suite is unchanged — **AC-3**, `tests/conftest.py`

## 3. Ruff

- [ ] 3.1 Add `[tool.ruff]` / `[tool.ruff.lint]` (`E,F,I,B,UP`, 120 cols, py312, bugbear
      `extend-immutable-calls` for FastAPI `Depends`/`Query`) to `pyproject.toml`; run
      `uv run ruff check .` and list what remains — **AC-7**, `pyproject.toml`
- [ ] 3.2 Run `uv run ruff check --fix .` as **its own commit**, mechanical changes only. Review the
      diff: no behavior edits. Re-run the full suite; the passed count must equal task 1.1 plus the
      new hook tests — **AC-7**, existing `.py` files
- [ ] 3.3 Resolve any remaining non-fixable finding with a narrow, commented ignore (never a
      blanket rule ignore); `uv run ruff check .` exits 0 — **AC-4, AC-7**, `pyproject.toml`
- [ ] 3.4 Prove the lint gate: introduce an unused import locally, confirm `ruff check` exits
      non-zero, revert — **AC-4**

## 4. Workflow

- [ ] 4.1 Find where the LlamaIndex tests download tiktoken/NLTK data (run the document-processing
      tests with an empty cache and inspect new files). Record the directory; if it cannot be
      located reliably, record "uncached" and skip 4.3's cache step — **AC-9** (time budget)
- [ ] 4.2 Create `.github/workflows/ci.yml`: triggers, `permissions: contents: read`,
      `timeout-minutes: 15`, concurrency per ref cancelling only on `pull_request`, Postgres and
      LocalStack `services:` (compose images, ports 55432/45660, health checks), job env from
      `.env.example` plus dummy AWS credentials, steps `uv sync --locked` → `ruff check` →
      `alembic upgrade head` → `pytest --cov=app --cov=ingestion --cov-report=term` with
      `CI_FAIL_ON_SKIP=1` on the pytest step only — **AC-1, 2, 3, 4, 6, 9**,
      `.github/workflows/ci.yml`
- [ ] 4.3 Add the `actions/cache@v4` step for the directory from 4.1, keyed on `uv.lock`
      — **AC-9**, `.github/workflows/ci.yml`

## 5. Docs

- [ ] 5.1 Add a "Run what CI runs" section to `README.md`: `make up`, `uv run ruff check .`,
      `uv run alembic upgrade head` (or `make migrate`), and
      `CI_FAIL_ON_SKIP=1 uv run pytest --cov=app --cov=ingestion --cov-report=term`; note that
      without `CI_FAIL_ON_SKIP` the provider suites skip when the stack is down — **AC-8**,
      `README.md`

## 6. Verify in CI (evidence goes in the implementing PR description)

- [ ] 6.1 Open the implementing PR; the workflow is green; the log shows 0 skipped, the passed
      count from 1.1 plus the new hook tests, and a coverage percentage — **AC-1, 2, 3, 6**
- [ ] 6.2 On a throwaway branch/draft PR (not merged): add a stray `import ruff_unused` unused import
      → job red at the lint step — **AC-4**
- [ ] 6.3 On a throwaway draft PR: add `import boto3` to a module under `app/` outside a provider
      → job red on `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework` — **AC-5**
- [ ] 6.4 On a throwaway draft PR: remove the Postgres service from the workflow → job red because of
      skipped tests, not because of a pass — **AC-3**
- [ ] 6.5 Confirm the log reports a coverage percentage and the job does not fail on its value
      — **AC-6**
- [ ] 6.6 Close the throwaway PRs, run the README commands from a clean clone to confirm they
      reproduce CI, tick the ticket's acceptance criteria and close it — **AC-8**

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged. No test, lint, or build
run belongs to it.

**The implementing PR**: every task above checked; `uv run ruff check .` clean; full suite green
with 0 skipped against the local stack; the CI run itself green; throwaway-PR evidence for AC-3,
AC-4, AC-5 linked in the description; the autofix commit separate from the config and workflow
commits.

Not part of either PR: making the check required in `main` branch protection (manual GitHub setting,
ticket out of scope).

## AC coverage

| AC | Task | Test / evidence that proves it |
|---|---|---|
| AC-1 | 4.2, 6.1 | Green workflow run on the implementing PR and on `main` after merge |
| AC-2 | 4.2, 6.1 | `tests/integrations/vector_store/test_pgvector_provider.py` and `tests/integrations/storage/test_s3_provider.py` run, 0 skipped, in CI log |
| AC-3 | 2.2, 2.3, 6.4 | `tests/ci/test_fail_on_skip.py`; red run with Postgres service removed |
| AC-4 | 2.1, 3.3, 3.4, 6.2 | Local non-zero exit on injected violation; red run on throwaway PR |
| AC-5 | 6.3 | `tests/architecture/test_integration_boundaries.py` (existing) red on throwaway PR |
| AC-6 | 2.1, 4.2, 6.5 | Coverage percentage in the CI log; job green regardless of value |
| AC-7 | 3.1, 3.2, 3.3 | `uv run ruff check .` exits 0 on the PR head; autofix is a separate commit |
| AC-8 | 5.1, 6.6 | README section; commands reproduced from a clean clone |
| AC-9 | 4.1, 4.2, 4.3 | `timeout-minutes: 15` in the workflow; cold-run duration recorded in the PR |
