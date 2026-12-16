"""Proves the CI fail-on-skip plugin (adb-009 AC-3).

The plugin is a real module, loaded here exactly as CI loads it (`-p tests.fail_on_skip_plugin`), so
removing or breaking the hook fails these tests instead of passing against a copy.
"""

import subprocess
import sys
from pathlib import Path

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = "tests.fail_on_skip_plugin"

SKIPPING_TEST = """
import pytest

@pytest.mark.skip(reason="dependency down")
def test_skipped():
    pass
"""

PASSING_TEST = """
def test_passes():
    assert True
"""


def test_a_run_with_a_skipped_test_fails_when_the_plugin_is_loaded(pytester):
    pytester.makepyfile(SKIPPING_TEST)

    result = pytester.runpytest_inprocess("-p", PLUGIN)

    assert result.ret != 0
    result.stdout.fnmatch_lines(["*skipped*dependency down*"])


def test_a_run_of_only_passing_tests_succeeds_when_the_plugin_is_loaded(pytester):
    pytester.makepyfile(PASSING_TEST)

    result = pytester.runpytest_inprocess("-p", PLUGIN)

    assert result.ret == 0


def test_a_skipped_test_does_not_fail_the_run_without_the_plugin(pytester):
    pytester.makepyfile(SKIPPING_TEST)

    result = pytester.runpytest_inprocess()

    assert result.ret == 0


def test_the_ci_command_line_can_load_the_plugin(tmp_path):
    trivial = tmp_path / "test_trivial.py"
    trivial.write_text(PASSING_TEST)

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", PLUGIN, "--collect-only", "-q", str(trivial)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
