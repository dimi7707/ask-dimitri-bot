"""The chokepoint for adb-005 AC-5: no log line may carry the question, a chunk, or model text.

A promise about *values* cannot be checked statically, so the gate is on *where* logging happens: every
log call in `app/` must sit in a function listed below, each of which has been read for what it puts on
the line. A new `logger.info("...%s", question)` anywhere else fails here until someone adds the site
on purpose — which is the moment to ask whether it can carry user or model text.

What still passes: a change *inside* a listed site that adds text (each listed site has its own test),
and records from third-party loggers, which are not under `app/`.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "app"

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
LOGGER_NAMES = {"logger", "logging", "log"}

# (path relative to the repo, enclosing function) -> why it cannot carry question, chunk or model text.
ALLOWED_LOG_CALL_SITES = {
    ("app/services/request_summary.py", "emit"): "typed summary fields only, rendered via an allow-list",
    ("app/services/generation.py", "classify_scope"): "logs the length of an unrecognized verdict, never its text",
    ("app/core/logging_config.py", "configure_logging"): "the invalid LOG_LEVEL value, from the environment",
    ("app/api/errors.py", "_handle_throttled"): "fixed message; exc_info is the provider error (adb-004)",
    ("app/api/errors.py", "_handle_unavailable"): "fixed message; exc_info is the provider error (adb-004)",
    ("app/api/errors.py", "_handle_unexpected"): "fixed message; exc_info is the unhandled error (adb-004)",
    ("app/main.py", "lifespan"): "fixed message; exc_info of a failed provider release (adb-011)",
    ("app/services/question_limit.py", "check_daily_limit"): (
        "fixed message; exc_info is the limiter's own error, which never received a question (adb-010)"
    ),
}


def _is_logger_expression(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id.lstrip("_") in LOGGER_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr.lstrip("_") in LOGGER_NAMES
    if isinstance(node, ast.Call):
        callee = node.func
        return (isinstance(callee, ast.Attribute) and callee.attr == "getLogger") or (
            isinstance(callee, ast.Name) and callee.id == "getLogger"
        )
    return False


class _CallSiteFinder(ast.NodeVisitor):
    def __init__(self) -> None:
        self.sites: list[tuple[str, int]] = []
        self._function_stack: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function_stack.append(node.name)
        self.generic_visit(node)
        self._function_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        function = node.func
        # Any `<expr>.<log method>(...)` whose receiver is named like a logger, or comes from
        # `getLogger(...)`: covers `logger.x`, `self._logger.x`, `logging.getLogger(n).x`.
        is_log_call = (
            isinstance(function, ast.Attribute)
            and function.attr in LOG_METHODS
            and _is_logger_expression(function.value)
        )
        is_print = isinstance(function, ast.Name) and function.id == "print"
        if is_log_call or is_print:
            self.sites.append((self._function_stack[-1] if self._function_stack else "<module>", node.lineno))
        self.generic_visit(node)


def _found_call_sites() -> list[tuple[str, str, int]]:
    found = []
    for source_path in sorted(APP_ROOT.rglob("*.py")):
        finder = _CallSiteFinder()
        finder.visit(ast.parse(source_path.read_text(), filename=str(source_path)))
        relative = source_path.relative_to(REPO_ROOT).as_posix()
        found.extend((relative, function, line) for function, line in finder.sites)
    return found


def test_only_allow_listed_call_sites_log():
    violations = [
        f"{path}:{line} in {function}()"
        for path, function, line in _found_call_sites()
        if (path, function) not in ALLOWED_LOG_CALL_SITES
    ]

    assert not violations, (
        "Log (or print) calls outside the allow-listed sites in tests/architecture/test_log_call_sites.py. "
        "A log line must never carry the question, a chunk or model text; if the new call cannot, add "
        "its site to ALLOWED_LOG_CALL_SITES with the reason:\n" + "\n".join(violations)
    )


def test_every_allow_listed_site_still_logs():
    """A stale entry would leave a hole: the function could later gain a call nobody reviewed."""
    live = {(path, function) for path, function, _ in _found_call_sites()}

    stale = sorted(set(ALLOWED_LOG_CALL_SITES) - live)

    assert not stale, f"Allow-listed sites that no longer contain a log call: {stale}"


def test_the_scanner_catches_a_call_outside_the_allow_list(tmp_path):
    source = tmp_path / "leaky.py"
    source.write_text(
        "import logging\nlogger = logging.getLogger(__name__)\n\n"
        "class Handler:\n    def handle(self, q):\n        logger.info('q=%s', q)\n"
        "        self._logger.warning(q)\n        logging.getLogger('x').error(q)\n        print(q)\n"
    )
    finder = _CallSiteFinder()

    finder.visit(ast.parse(source.read_text()))

    assert [function for function, _ in finder.sites] == ["handle"] * 4
