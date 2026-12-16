# adb-009-minimal-ci-pipeline — plan

## Context

- No `.github/workflows/` exists. `pyproject.toml` has no `[tool.ruff]`, and the `dev` group holds
  only `httpx`, `pytest`, `pytest-asyncio`, `python-docx`, `reportlab`.
- The architecture rule already exists as a test:
  `tests/architecture/test_integration_boundaries.py` parses every file under `app/` and
  `ingestion/` and fails on `boto3`, `botocore`, `langchain*`, `llama_index*` imports outside
  `app/integrations/*/*_provider.py` (precisely: a `*_provider.py` whose grandparent directory is named `integrations`). It only protects anyone if pytest runs.
- The skip conditions are import-time probes, not markers a runner can toggle:
  - `tests/integrations/vector_store/test_pgvector_provider.py:26` — `skipif` unless `SELECT 1`
    succeeds against `TEST_DATABASE_URL`
    (default `postgresql+psycopg://postgres:postgres@localhost:55432/askdimitri`).
  - `tests/integrations/storage/test_s3_provider.py:19` — `skipif` unless
    `GET {TEST_S3_ENDPOINT_URL}/_localstack/health` answers within 1 s
    (default `http://localhost:45660`).
  Meeting the condition means: services reachable at those two host ports. Using the same ports as
  `docker/docker-compose.yml` means no `TEST_*` override is needed.
- `alembic/env.py:20` takes the URL from `get_settings().database_url` (env var `DATABASE_URL`), and
  the first migration runs `CREATE EXTENSION IF NOT EXISTS vector`.
- Measured baseline (ruff 0.17.7, `--isolated`; the numbers depend on the ruff version `uv.lock`
  will resolve): ~47 findings at ruff's default rules. With `E,F,I,B,UP`, py312, 120 columns:
  26 findings, 21 autofixable; `E501` is ~800 at 88 columns, 159 at 100, 0 at 120. With bugbear's
  `extend-immutable-calls` for FastAPI `Depends` (4 `B008` in `app/api/routes/chat.py`) 22 remain:
  21 autofixable plus one non-fixable `UP047` at `app/integrations/_registry.py:6` (a PEP 695
  rewrite of business code, so it gets a narrow commented ignore, not a rewrite).

## Decisions

### One job, one workflow file

`.github/workflows/ci.yml`, single job `ci` on `ubuntu-latest`: checkout → `astral-sh/setup-uv@v5`
(cache on, Python 3.12) → `uv sync --locked` → `uv run ruff check .` → `uv run alembic upgrade head`
→ `uv run python -m pytest -p tests.fail_on_skip_plugin --cov=app --cov=ingestion --cov-report=term`. Lint runs before the services are
used so a style failure is reported fast. Triggers: `pull_request` and `push` on `main`, no path
filters (Q6). `timeout-minutes: 15` (AC-9). `concurrency` group per workflow+ref with
`cancel-in-progress` only when the event is `pull_request`, so a push to `main` never cancels the
previous `main` run (Q5). `permissions: contents: read`.
*Rejected:* separate lint and test jobs — they double checkout/install cost and the ticket needs one
reported status; a matrix — there is one Python version and no reason for more.

### Services as job `services:` on the compose ports

Postgres `pgvector/pgvector:pg16` (`55432:5432`, same env as compose, `pg_isready` health check) and
`localstack/localstack:3` (`45660:4566`, `SERVICES=s3`, health check on
`/_localstack/health`). Same images and ports as `docker/docker-compose.yml` (Q7). The job-level env
sets `DATABASE_URL`, `S3_ENDPOINT_URL`, `S3_BUCKET_NAME`, `AWS_REGION` as in `.env.example`, plus
dummy `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` (`test`) because boto3 signs LocalStack requests.
No real AWS credentials and no Bedrock access exist in CI.
*Rejected:* `docker compose up` in the job — it builds the API image, which tests do not need, and
costs minutes; the GitHub `services:` block starts only the two dependencies. The LocalStack init
script (bucket creation) is not mounted: the S3 tests create their own uniquely named bucket.

### Fail-on-skip is an opt-in pytest plugin module

A plugin module `tests/fail_on_skip_plugin.py` whose `pytest_sessionfinish` hook sets
`session.exitstatus` to non-zero and prints the skip reasons when the terminal reporter's `skipped`
count is greater than 0. It is **not** loaded by default: the CI pytest command passes
`-p tests.fail_on_skip_plugin` (Q3/Q4), so a plain local `make test` is unchanged and there is no
environment variable to forget or rename. A hook rather than a shell `grep` of the summary: it reads
the structured count, not text that a pytest upgrade can reword. Because the plugin is a real
importable module, its test loads that same module into the pytester run (it never copies the hook),
so deleting or breaking the hook fails the test.

**Importability.** The project is not installed and has no pytest config, and the bare `pytest`
console script does not put the working directory on `sys.path`, so `pytest -p tests.fail_on_skip_plugin`
fails at startup with "No module named 'tests'". CI and the README therefore invoke
`python -m pytest -p tests.fail_on_skip_plugin ...` (which puts the working directory first on
`sys.path`). `tests/ci/test_fail_on_skip.py` also spawns that exact command line in a subprocess
(`sys.executable -m pytest -p tests.fail_on_skip_plugin --collect-only` on a trivial test file) and
asserts exit code 0, so an unloadable plugin fails the suite and not just a manual run.
*Rejected:* `-W error`/`--strict-markers` — neither affects `skipif`; parsing `-rs` output — brittle;
`pytest --runxfail` — unrelated.

### Ruff configured in `pyproject.toml`; autofix in its own commit

`[tool.ruff]` `line-length = 120`, `target-version = "py312"`; `[tool.ruff.lint]`
`select = ["E","F","I","B","UP"]`; `[tool.ruff.lint.flake8-bugbear]` `extend-immutable-calls` lists
the FastAPI `Depends`/`Query` callables so `B008` is silenced for the idiom it misfires on, with a
comment saying why (Q2). Any remaining finding gets a narrow per-line or per-file ignore with a
reason, never a blanket rule ignore. Order of commits in the implementation PR: add the dev
dependencies and the ruff config → mechanical `ruff check --fix` in its own commit (Q1) → workflow.
`ruff format` is not adopted; only `ruff check`.

### Coverage reported, never gated

`pytest-cov` (and `pyyaml`, for the workflow test) added to the `dev` group; the percentage comes
from the workflow's pytest flags, not
from `addopts`, so local runs do not change. No `--cov-fail-under` (AC-6, Q10).

### Caching

`setup-uv` caches the uv download/venv cache keyed on `uv.lock`. The tiktoken/NLTK data the
LlamaIndex tests download on first run is cached with `actions/cache@v4` (Q8); the exact directory
is determined empirically in task 4.1 rather than guessed here. If it cannot be located reliably, the
fallback is to leave it uncached and record that in the PR — the job still passes, only slower.

## Affected layers

No application layer changes. This change adds delivery configuration and one test-infrastructure
hook; dependency direction is untouched.

| Layer | File | Change |
|---|---|---|
| CI | `.github/workflows/ci.yml` | New workflow (AC-1, 2, 3, 4, 6, 9) |
| Tooling | `pyproject.toml`, `uv.lock` | `ruff`, `pytest-cov`, `pyyaml` in `dev`; `[tool.ruff]` config (AC-4, 6, 7) |
| Test infra | `tests/fail_on_skip_plugin.py` | Opt-in fail-on-skip hook (AC-3) |
| Test infra | `tests/ci/__init__.py`, `tests/ci/test_fail_on_skip.py` | Proves the hook via pytester; enables it with `pytest_plugins = ["pytester"]` in that module (AC-3) |
| Test infra | `tests/ci/test_workflow.py` | Parses `ci.yml` and asserts the pytest step passes `-p tests.fail_on_skip_plugin` (AC-3) |
| Source | existing `.py` files | Mechanical `ruff --fix` edits only, one commit (AC-7) |
| Docs | `README.md` | "Run what CI runs" section (AC-8) |

`app/` behavior is not modified; the only `app/` edits permissible are the autofix commit's
rule-driven rewrites (import order, typing modernization), reviewed as such.
`openspec/specs/` is unaffected: no capability's observable contract changes.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-3 | A CI run with any skipped test fails | `pytest_sessionfinish` hook in `tests/fail_on_skip_plugin.py`, loaded by the workflow's `-p tests.fail_on_skip_plugin` | `tests/ci/test_fail_on_skip.py` (a subprocess run of the real command line loads the plugin; pytester loading the real module: a run with a skip exits non-zero; a run of only passing tests exits 0; without the plugin a skip exits 0). `tests/ci/test_workflow.py` asserts the workflow's pytest step runs `python -m pytest` with the `-p tests.fail_on_skip_plugin` flag and that no step has `continue-on-error` or a `|| true` suffix, so the wiring cannot be dropped or neutralised silently. End-to-end: a throwaway PR with the **LocalStack** service removed (Postgres kept, so migration still succeeds) goes red at the pytest step with the skip message. |
| AC-5 | No raw SDK/framework import in `app/` or `ingestion/` outside `*_provider.py` modules whose grandparent directory is named `integrations` | `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework` in `tests/architecture/test_integration_boundaries.py` (existing, unchanged) | That test itself; CI's contribution is that pytest always runs. End-to-end: a throwaway PR adding `import boto3` to a non-provider module under `app/` shows a red job. |

The workflow is deliberately *not* a second enforcement point for AC-5: it only guarantees the
existing test runs.

## Gates this change adds

- **`ruff check` (E,F,I,B,UP, 120 cols).** Rejects syntax/pyflakes errors, unused imports, unsorted
  imports, bugbear patterns, and pre-3.12 idioms. Still passes: formatting/whitespace style (no
  `ruff format`), type errors, any code under a documented ignore, and lines up to 120 columns.
- **Fail-on-skip.** Rejects *any* skipped test, whatever the reason; a future legitimate skip (e.g.
  an OS-specific test) would fail CI until handled — accepted, since silence was the defect. Still
  passes: `xfail`, deselected tests, and a provider test that is *deleted* (a vanished suite is not a
  skip).
- **Architecture test (existing).** Unchanged; rejects forbidden imports in `app/` and
  `ingestion/` only. Still passes: forbidden imports in `tests/`, `alembic/`, or new top-level
  packages not in `SCANNED_ROOTS`; dynamic imports (`importlib.import_module("boto3")`,
  `__import__`), since the check reads import statements only.
- **Coverage.** Not a gate.

## Risks / trade-offs

- **The provider skip probes are import-time with a 1 s timeout** (`test_s3_provider.py`). A
  LocalStack that is up but slow to answer yields a skip, which fail-on-skip turns into a red job:
  safe (fails closed) but possibly flaky. Mitigation: the services declare health checks, and the
  job does not start steps until they are healthy; if flakiness appears, add an explicit readiness
  step before pytest.
- **Autofix conflicts** with the eight open `adb-*` branches (Q1). Mitigation: keep the autofix
  commit mechanical and small; land it early; branch owners rebase.
- **Unpinned LocalStack `:3`** may change behavior between runs (Q7, matches compose by design). If
  it flakes, pin a minor version in both places in a follow-up.
- **Tiktoken/NLTK cache path** is unknown until measured (task 4.1); worst case the job is slower.
- **15-minute timeout** is a guess; if a cold run approaches it, raise it in a follow-up rather than
  retrying.
- **The check is not required** on `main` until the owner enables branch protection (ticket,
  out of scope); until then CI is advisory.
