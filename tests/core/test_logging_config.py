import io
import json
import logging

import pytest

from app.core.logging_config import (
    JsonFormatter,
    RequestIdFilter,
    configure_logging,
    request_id_var,
)


def _bare_root() -> logging.Logger:
    """The root logger with no handlers, as it is locally; the autouse fixture restores the original.

    Called inside the test body, not from a fixture: pytest attaches its own capture handlers to the
    root when the test's call phase starts, after fixtures have run.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    return root


def _record(message="hello", *, fields=None, exc_info=None, name="app.test") -> logging.LogRecord:
    record = logging.LogRecord(name, logging.INFO, __file__, 1, message, None, exc_info)
    if fields is not None:
        record.fields = fields
    return record


def test_record_is_one_line_of_valid_json():
    line = JsonFormatter().format(_record("hello"))

    parsed = json.loads(line)
    assert "\n" not in line
    assert parsed["message"] == "hello"
    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "app.test"
    assert "timestamp" in parsed


def test_fields_extra_is_flattened_into_the_json_object():
    record = _record("chat_request", fields={"answered_by": "generation", "best_score": 0.8})

    parsed = json.loads(JsonFormatter().format(record))

    assert parsed["answered_by"] == "generation"
    assert parsed["best_score"] == 0.8


def test_formatter_drops_unlisted_and_mistyped_fields():
    record = _record(
        "chat_request",
        fields={
            "question": "¿Qué stack maneja Dimitri?",
            "language": "x" * 17,
            "in_scope": "yes",
            "chunks_retrieved": True,
            "best_score": "0.8",
            "latency_ms": float("nan"),
            "classifier_ms": float("inf"),
            "answered_by": "generation",
        },
    )

    parsed = json.loads(JsonFormatter().format(record))

    assert parsed["answered_by"] == "generation"
    for dropped in (
        "question",
        "language",
        "in_scope",
        "chunks_retrieved",
        "best_score",
        "latency_ms",
        "classifier_ms",
    ):
        assert dropped not in parsed


def test_exception_is_serialized_into_the_exception_key():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = _record("failed", exc_info=sys.exc_info())

    parsed = json.loads(JsonFormatter().format(record))

    assert "ValueError: boom" in parsed["exception"]


def test_request_id_is_included_when_set_and_absent_otherwise():
    log_filter = RequestIdFilter()

    outside = _record()
    log_filter.filter(outside)
    token = request_id_var.set("abc123")
    try:
        inside = _record()
        log_filter.filter(inside)
    finally:
        request_id_var.reset(token)

    assert "request_id" not in json.loads(JsonFormatter().format(outside))
    assert json.loads(JsonFormatter().format(inside))["request_id"] == "abc123"


def test_configure_adds_one_stdout_handler_when_root_has_none(capsys):
    bare_root = _bare_root()
    configure_logging("INFO")

    logging.getLogger("app.test").info("hello")

    assert len(bare_root.handlers) == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert json.loads(lines[-1])["message"] == "hello"


def test_configure_reformats_an_existing_root_handler_without_adding_another():
    bare_root = _bare_root()
    stream = io.StringIO()
    runtime_handler = logging.StreamHandler(stream)
    runtime_handler.setFormatter(logging.Formatter("[%(levelname)s]\t%(message)s"))
    bare_root.addHandler(runtime_handler)

    configure_logging("INFO")
    logging.getLogger("app.test").info("hello")

    assert bare_root.handlers == [runtime_handler]
    assert json.loads(stream.getvalue().strip())["message"] == "hello"


def test_configure_is_idempotent(capsys):
    bare_root = _bare_root()
    configure_logging("INFO")
    configure_logging("INFO")

    logging.getLogger("app.test").info("once")

    assert len(bare_root.handlers) == 1
    assert len(bare_root.handlers[0].filters) == 1
    assert capsys.readouterr().out.count('"once"') == 1


def test_log_level_is_applied_to_the_app_logger_only():
    bare_root = _bare_root()
    configure_logging("DEBUG")

    assert logging.getLogger("app").level == logging.DEBUG
    assert bare_root.level == logging.WARNING


@pytest.mark.parametrize("value, expected", [("info", logging.INFO), ("Debug", logging.DEBUG)])
def test_log_level_is_case_insensitive(value, expected):
    _bare_root()
    configure_logging(value)

    assert logging.getLogger("app").level == expected


def test_level_above_info_suppresses_info_records(capsys):
    _bare_root()
    configure_logging("WARNING")

    logging.getLogger("app.test").info("hidden")
    logging.getLogger("app.test").warning("shown")

    out = capsys.readouterr().out
    assert "hidden" not in out
    assert "shown" in out


@pytest.mark.parametrize("value", ["verbose", "", "20", "WARN"])
def test_invalid_log_level_falls_back_to_info_and_warns(capsys, value):
    _bare_root()
    configure_logging(value)

    assert logging.getLogger("app").level == logging.INFO
    warning = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert warning["level"] == "WARNING"
    assert "invalid LOG_LEVEL" in warning["message"]


def test_root_logger_stays_at_warning_and_non_app_debug_is_dropped(capsys):
    _bare_root()
    configure_logging("DEBUG")

    third_party = logging.getLogger("botocore.endpoint")
    third_party.debug("Making request with params: SECRET-BODY")
    third_party.info("also hidden")
    third_party.warning("shown as json")

    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert [line["message"] for line in lines] == ["shown as json"]
    assert logging.getLogger("app.test").isEnabledFor(logging.DEBUG)
