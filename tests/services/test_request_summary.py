import dataclasses
import json
import logging

import pytest

from app.core.logging_config import SUMMARY_FIELD_TYPES, JsonFormatter
from app.services import request_summary
from app.services.request_summary import AnsweredBy, RequestSummary


def _emitted(summary: RequestSummary, caplog) -> logging.LogRecord:
    with caplog.at_level(logging.INFO, logger="app.services.request_summary"):
        summary.emit()
    (record,) = [r for r in caplog.records if r.name == "app.services.request_summary"]
    return record


def _rendered(record: logging.LogRecord) -> dict:
    return json.loads(JsonFormatter().format(record))


def summary_fields(summary: RequestSummary) -> dict:
    records: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Collect()
    logger = logging.getLogger("app.services.request_summary")
    logger.addHandler(handler)
    previous = logger.level
    logger.setLevel(logging.INFO)
    try:
        summary.emit()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)
    return records[0].fields


def test_summary_has_exactly_the_documented_fields():
    """The key set is the log contract: CloudWatch queries depend on it, and a new field is a decision."""
    summary = RequestSummary(language="es", in_scope=True, answered_by=AnsweredBy.GENERATION)
    summary.record_retrieval(
        best_score=0.8, chunks_retrieved=3, chunks_over_threshold=2, similarity_threshold=0.6
    )
    for stage in ("classifier", "retrieval", "generation"):
        with summary.stage(stage):
            pass

    emitted_keys = set(summary_fields(summary))

    assert emitted_keys == set(SUMMARY_FIELD_TYPES)
    # And the dataclass itself offers no slot for free text beyond the two enum-like strings.
    typed = {f.name: f.type for f in dataclasses.fields(RequestSummary) if not f.name.startswith("_")}
    assert set(typed) == {
        "language",
        "in_scope",
        "answered_by",
        "best_score",
        "chunks_retrieved",
        "chunks_over_threshold",
        "similarity_threshold",
        "stage_ms",
    }


def test_stage_records_elapsed_milliseconds(monkeypatch):
    ticks = iter([10.0, 10.0042])
    monkeypatch.setattr(request_summary.time, "perf_counter", lambda: next(ticks))
    summary = RequestSummary.__new__(RequestSummary)
    summary.stage_ms = {}

    with summary.stage("retrieval"):
        pass

    assert summary.stage_ms == {"retrieval": 4.2}


def test_stage_is_recorded_even_when_it_raises():
    summary = RequestSummary(language="es")

    with pytest.raises(RuntimeError):
        with summary.stage("generation"):
            raise RuntimeError("provider down")

    assert "generation" in summary.stage_ms


def test_unrun_stages_and_retrieval_fields_are_absent_not_null(caplog):
    summary = RequestSummary(language="en", in_scope=False, answered_by=AnsweredBy.SCOPE_GUARD)
    with summary.stage("classifier"):
        pass

    parsed = _rendered(_emitted(summary, caplog))

    for absent in (
        "best_score",
        "chunks_retrieved",
        "chunks_over_threshold",
        "similarity_threshold",
        "retrieval_ms",
        "generation_ms",
    ):
        assert absent not in parsed
    assert parsed["in_scope"] is False
    assert "classifier_ms" in parsed


def test_emit_logs_one_info_record_named_chat_request(caplog):
    summary = RequestSummary(language="es", in_scope=True, answered_by=AnsweredBy.GENERATION)

    record = _emitted(summary, caplog)

    assert record.levelno == logging.INFO
    assert record.getMessage() == "chat_request"
    assert record.name == "app.services.request_summary"
    parsed = _rendered(record)
    assert parsed["answered_by"] == "generation"
    assert parsed["language"] == "es"
    assert parsed["latency_ms"] >= 0


def test_latency_is_the_span_from_handler_start_to_emit(monkeypatch, caplog):
    clock = iter([100.0, 100.25])
    monkeypatch.setattr(request_summary.time, "perf_counter", lambda: next(clock))
    summary = RequestSummary(language="es", answered_by=AnsweredBy.GENERATION)

    parsed = _rendered(_emitted(summary, caplog))

    assert parsed["latency_ms"] == 250.0
