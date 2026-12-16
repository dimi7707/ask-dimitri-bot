"""Opt-in pytest plugin: fail the run if any test was skipped (adb-009 AC-3).

The provider suites skip themselves when Postgres or LocalStack is unreachable, which turns a
missing service into a green run. CI loads this plugin (`python -m pytest -p
tests.fail_on_skip_plugin`) so a skip there is a failure. It is never loaded by default, so a local
`make test` without the stack still skips and passes, as the README documents.
"""

import pytest


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    skipped = reporter.stats.get("skipped", []) if reporter else []
    if not skipped:
        return

    reporter.write_sep("=", "fail-on-skip: skipped tests are not allowed in this run", red=True)
    for report in skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        reporter.write_line(f"skipped {report.nodeid}: {reason}")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
