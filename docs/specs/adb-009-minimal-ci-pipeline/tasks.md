# adb-009-minimal-ci-pipeline — tasks

Ordered so the suite stays green at every step. The workflow lands last, after lint passes locally,
so its first run is expected to be green. Each task that changes files is one commit in the implementing PR; verification tasks (1.x, 3.4, 6.x) produce no commit.

## 1. Baseline

- [ ] 1.1 With the local stack up (`make up`), run `uv run pytest` and record the passed count and
      that skipped is 0. This is the number to compare against at the end.
- [x] 1.2 Run `uv run pytest` with the stack down and record the skipped count (the two provider
      suites): this is the silent-green defect the ticket describes.

> Recorded baselines: stack down, 395 passed / 8 skipped (task 1.2). Task 1.1 (stack up) was not run:
> the Docker daemon was not available. The tiktoken/NLTK directories are `NLTK_DATA` / `TIKTOKEN_CACHE_DIR`
> overrides (task 4.1), so the workflow caches `.cache/llama-data`. Final local count: 405 passed, 8 skipped.

## 2. Tooling and fail-on-skip hook

- [x] 2.1 Add `ruff`, `pytest-cov` and `pyyaml` to the `dev` group in `pyproject.toml` and refresh
      `uv.lock` — **AC-6, AC-4**, `pyproject.toml`, `uv.lock`
- [x] 2.2 Write `tests/ci/__init__.py` and `tests/ci/test_fail_on_skip.py` (pytester, enabled with
      `pytest_plugins = ["pytester"]` in the module; each case loads the real
      `tests.fail_on_skip_plugin`): a run with a skip exits non-zero; a run of only passing tests
      exits 0; without the plugin a skip exits 0; and a subprocess run of
      `python -m pytest -p tests.fail_on_skip_plugin --collect-only` on a trivial file exits 0
      (proves the real command loads the plugin). Add `tests/fail_on_skip_plugin.py` in the same
      commit. Before committing, confirm locally that the test goes red when the hook body is
      removed — **AC-3**, `tests/fail_on_skip_plugin.py`, `tests/ci/`

## 3. Ruff

- [x] 3.1 Add `[tool.ruff]` / `[tool.ruff.lint]` (`E,F,I,B,UP`, 120 cols, py312, bugbear
      `extend-immutable-calls` for FastAPI `Depends`/`Query`) to `pyproject.toml`; run
      `uv run ruff check .` and list what remains — **AC-7**, `pyproject.toml`
- [x] 3.2 Run `uv run ruff check --fix .` as **its own commit**, mechanical changes only. Review the
      diff: no behavior edits. Re-run the full suite; the passed count must equal task 1.1 plus the
      tests added under `tests/ci/` so far — **AC-7**, existing `.py` files
- [x] 3.3 Resolve any remaining non-fixable finding (expected: `UP047` at
      `app/integrations/_registry.py:6`) with a narrow, commented ignore (never a
      blanket rule ignore); `uv run ruff check .` exits 0 — **AC-4, AC-7**, `pyproject.toml`
- [x] 3.4 Prove the lint gate: introduce an unused import locally, confirm `ruff check` exits
      non-zero, revert — **AC-4**

## 4. Workflow

- [x] 4.1 Find where the LlamaIndex tests download tiktoken/NLTK data (run the document-processing
      tests with an empty cache and inspect new files). Record the directory; if it cannot be
      located reliably, record "uncached" and skip 4.3's cache step (run-time optimisation only)
- [x] 4.2 Create `.github/workflows/ci.yml`: triggers, `permissions: contents: read`,
      `timeout-minutes: 15`, concurrency per ref cancelling only on `pull_request`, Postgres and
      LocalStack `services:` (compose images, ports 55432/45660, health checks), job env from
      `.env.example` plus dummy AWS credentials, steps `uv sync --locked` → `ruff check` →
      `alembic upgrade head` → `python -m pytest --cov=app --cov=ingestion --cov-report=term` with
      the pytest step passing `-p tests.fail_on_skip_plugin` — **AC-1, 2, 3, 4, 6, 9**,
      `.github/workflows/ci.yml`
- [x] 4.3 Add the `actions/cache@v4` step for the directory from 4.1, keyed on `uv.lock`
      (optimisation; not tied to an AC), `.github/workflows/ci.yml`
- [x] 4.4 Write `tests/ci/test_workflow.py`: parse `.github/workflows/ci.yml` and assert the pytest
      step runs `python -m pytest` with `-p tests.fail_on_skip_plugin`, no step sets `continue-on-error` or ends in `|| true`, the job has `timeout-minutes: 15`, and both
      services are declared — **AC-3, AC-9**, `tests/ci/test_workflow.py`

## 5. Docs

- [x] 5.1 Add a "Run what CI runs" section to `README.md`: `cp .env.example .env`,
      `docker compose -f docker/docker-compose.yml up -d --wait postgres localstack`, `make migrate`,
      `uv run ruff check .`, and
      `uv run python -m pytest -p tests.fail_on_skip_plugin --cov=app --cov=ingestion --cov-report=term`; note
      that without the `-p` flag the provider suites skip when the stack is down — **AC-8**,
      `README.md`

## 6. Verify in CI (evidence goes in the implementing PR description)

- [ ] 6.1 Open the implementing PR; the workflow is green; the log shows 0 skipped, the passed
      count from 1.1 plus all tests added under `tests/ci/`, and a coverage percentage — **AC-1, 2, 3, 6**
- [ ] 6.2 On a throwaway branch/draft PR (not merged): add a stray `import ruff_unused` unused import
      → job red at the lint step — **AC-4**
- [ ] 6.3 On a throwaway draft PR: add `import boto3` to a module under `app/` outside a provider
      → job red on `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework` — **AC-5**
- [ ] 6.4 On a throwaway draft PR: remove the **LocalStack** service from the workflow (Postgres stays,
      so `alembic upgrade head` still succeeds) → job red at the pytest step because of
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
| AC-3 | 2.2, 4.2, 4.4, 6.4 | `tests/ci/test_fail_on_skip.py`; `tests/ci/test_workflow.py`; red run with LocalStack service removed |
| AC-4 | 2.1, 3.3, 3.4, 6.2 | Local non-zero exit on injected violation; red run on throwaway PR |
| AC-5 | 6.3 | `tests/architecture/test_integration_boundaries.py` (existing) red on throwaway PR |
| AC-6 | 2.1, 4.2, 6.5 | Coverage percentage in the CI log; job green regardless of value |
| AC-7 | 3.1, 3.2, 3.3 | `uv run ruff check .` exits 0 on the PR head; autofix is a separate commit |
| AC-8 | 5.1, 6.6 | README section; commands reproduced from a clean clone |
| AC-9 | 4.2, 4.4, 6.1 | `tests/ci/test_workflow.py` asserts `timeout-minutes: 15`; cold-run duration from 6.1 recorded in the PR |
