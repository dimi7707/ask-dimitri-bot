"""Guards the CI workflow's load-bearing wiring (adb-009 AC-1, AC-3, AC-9).

The workflow cannot be executed from a test, so these assertions pin the parts whose silent removal
would bring back the defect the workflow exists to fix: skipped provider suites reported as green.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOW_PATH = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(WORKFLOW_PATH.read_text())


@pytest.fixture(scope="module")
def job(workflow):
    return workflow["jobs"]["ci"]


def _step_running(job, fragment):
    matches = [step for step in job["steps"] if fragment in step.get("run", "")]
    assert len(matches) == 1, f"expected exactly one step running {fragment!r}, found {len(matches)}"
    return matches[0]


def test_workflow_runs_on_pull_requests_and_pushes_to_main(workflow):
    # PyYAML reads the bare key `on` as the boolean True.
    triggers = workflow.get("on", workflow.get(True))

    assert "pull_request" in triggers
    assert triggers["push"]["branches"] == ["main"]


def test_pytest_step_loads_the_fail_on_skip_plugin_through_python_dash_m(job):
    step = _step_running(job, "pytest")

    assert "python -m pytest" in step["run"]
    assert "-p tests.fail_on_skip_plugin" in step["run"]


def test_pytest_step_reports_coverage_without_a_threshold(job):
    run = _step_running(job, "pytest")["run"]

    assert "--cov-report=term" in run
    assert "--cov-fail-under" not in run


def test_no_step_can_swallow_a_failure(job):
    for step in job["steps"]:
        assert not step.get("continue-on-error"), f"step {step.get('name')!r} sets continue-on-error"
        assert "|| true" not in step.get("run", ""), f"step {step.get('name')!r} ignores its exit code"


def test_lint_and_migrations_run_before_the_tests(job):
    runs = [step.get("run", "") for step in job["steps"]]
    lint = next(i for i, run in enumerate(runs) if "ruff check" in run)
    migrate = next(i for i, run in enumerate(runs) if "alembic upgrade head" in run)
    tests = next(i for i, run in enumerate(runs) if "pytest" in run)

    assert lint < tests
    assert migrate < tests


def test_job_declares_both_services_and_a_fifteen_minute_timeout(job):
    assert job["timeout-minutes"] == 15
    assert set(job["services"]) == {"postgres", "localstack"}
