"""Structured logging of the `/chat` path: the per-request summary and the shared `request_id`."""

import io
import json
import logging
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.core.config import Settings
from app.core.logging_config import JsonFormatter, RequestIdFilter
from app.main import app
from tests.api.fakes import (
    FakeEmbeddingProvider,
    FakeGenerationProvider,
    FakeVectorStore,
    chunk,
)

QUESTION = "¿Qué stack maneja Dimitri en su trabajo diario?"


class LogCapture:
    """Collects what the real filter and formatter would write to stdout, as parsed JSON lines."""

    def __init__(self):
        self.stream = io.StringIO()
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(JsonFormatter())
        self.handler.addFilter(RequestIdFilter())
        self.root = logging.getLogger()

    def __enter__(self):
        self.root.addHandler(self.handler)
        return self

    def __exit__(self, *exc):
        self.root.removeHandler(self.handler)

    @property
    def lines(self) -> list[dict]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def summaries(self) -> list[dict]:
        return [line for line in self.lines if line["message"] == "chat_request"]


@pytest.fixture
def capture():
    with LogCapture() as captured:
        yield captured


def build_client(
    *,
    chunks=None,
    in_scope: bool = True,
    scope_verdict: str | None = None,
    embedder=None,
    generator=None,
    **settings_overrides,
):
    embedder = embedder or FakeEmbeddingProvider()
    vector_store = FakeVectorStore(chunks)
    generator = generator or FakeGenerationProvider(in_scope=in_scope, scope_verdict=scope_verdict)
    settings = Settings(_env_file=None, **settings_overrides)

    app.dependency_overrides[deps.get_embedder] = lambda: embedder
    app.dependency_overrides[deps.get_vector_store] = lambda: vector_store
    app.dependency_overrides[deps.get_generator] = lambda: generator
    app.dependency_overrides[deps.get_app_settings] = lambda: settings
    return TestClient(app)


# --- request id (AC-6) -----------------------------------------------------------------------


def test_all_records_of_a_request_share_one_request_id(capture):
    client = build_client(chunks=[chunk("Python", 0.9)], scope_verdict="no estoy seguro")

    client.post("/chat", json={"question": QUESTION})

    lines = capture.lines
    assert any("unrecognized verdict" in line["message"] for line in lines)
    assert {line.get("request_id") for line in lines} != {None}
    assert len({line["request_id"] for line in lines}) == 1


def test_two_requests_get_distinct_ids(capture):
    client = build_client(chunks=[chunk("Python", 0.9)], scope_verdict="no estoy seguro")

    client.post("/chat", json={"question": QUESTION})
    client.post("/chat", json={"question": QUESTION})

    ids = [line["request_id"] for line in capture.lines]
    assert len(set(ids)) == 2


def test_request_id_is_a_32_character_lowercase_hex_string_without_lambda_context(capture):
    client = build_client(chunks=[chunk("Python", 0.9)], scope_verdict="no estoy seguro")

    client.post("/chat", json={"question": QUESTION})

    request_id = capture.lines[0]["request_id"]
    assert len(request_id) == 32
    assert request_id == request_id.lower()
    assert uuid.UUID(hex=request_id).hex == request_id


def test_lambda_context_request_id_is_used(capture):
    class LambdaContext:
        aws_request_id = "lambda-invocation-1"

    client = build_client(chunks=[chunk("Python", 0.9)], scope_verdict="no estoy seguro")

    # TestClient has no Lambda context, so inject it the way Mangum does: through the ASGI scope.
    inner = client.app

    async def with_aws_context(scope, receive, send):
        scope["aws.context"] = LambdaContext()
        await inner(scope, receive, send)

    client = TestClient(with_aws_context)
    client.post("/chat", json={"question": QUESTION})

    assert {line["request_id"] for line in capture.lines} == {"lambda-invocation-1"}


def test_a_missing_lambda_context_falls_back_to_a_generated_id(capture):
    client = build_client(chunks=[chunk("Python", 0.9)], scope_verdict="no estoy seguro")
    inner = client.app

    async def with_empty_context(scope, receive, send):
        scope["aws.context"] = None
        await inner(scope, receive, send)

    TestClient(with_empty_context).post("/chat", json={"question": QUESTION})

    assert len(capture.lines[0]["request_id"]) == 32


def test_records_from_any_route_carry_a_request_id(capture):
    from fastapi import FastAPI

    from app.api.middleware import RequestIdMiddleware

    probe_app = FastAPI()
    probe_app.add_middleware(RequestIdMiddleware)

    @probe_app.get("/probe")
    def probe():
        logging.getLogger("app.probe").warning("inside a route")
        return {}

    TestClient(probe_app).get("/probe")
    TestClient(app).get("/health")

    assert capture.lines[0]["message"] == "inside a route"
    assert capture.lines[0]["request_id"]


def test_request_id_is_not_returned_to_the_client():
    client = build_client(chunks=[chunk("Python", 0.9)])

    response = client.post("/chat", json={"question": QUESTION})

    assert not any("request" in name.lower() and "id" in name.lower() for name in response.headers)
    assert "request_id" not in response.text


def test_request_id_is_reset_after_the_request(capture):
    from app.core.logging_config import request_id_var

    client = build_client(chunks=[chunk("Python", 0.9)])

    client.post("/chat", json={"question": QUESTION})

    assert request_id_var.get() is None


# --- the summary record (AC-1..AC-4, AC-7) ---------------------------------------------------

SENTINEL_CHUNK = "CHUNK-SENTINEL-4d1f"
SENTINEL_QUESTION = "QUESTION-SENTINEL-9b2e: ¿qué stack maneja Dimitri?"


def _one_summary(capture) -> dict:
    (summary,) = capture.summaries()
    return summary


def test_scope_guard_summary(capture):
    client = build_client(in_scope=False, chunks=[chunk("Python", 0.9)])

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert summary["answered_by"] == "scope_guard"
    assert summary["in_scope"] is False
    assert "classifier_ms" in summary
    for absent in (
        "best_score",
        "chunks_retrieved",
        "chunks_over_threshold",
        "similarity_threshold",
        "retrieval_ms",
        "generation_ms",
    ):
        assert absent not in summary


def test_threshold_guard_summary(capture):
    client = build_client(chunks=[chunk("ruido", 0.31)], similarity_threshold=0.6)

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert summary["answered_by"] == "threshold_guard"
    assert summary["in_scope"] is True
    assert summary["best_score"] == 0.31
    assert summary["chunks_retrieved"] == 1
    assert summary["chunks_over_threshold"] == 0
    assert summary["similarity_threshold"] == 0.6
    assert "retrieval_ms" in summary
    assert "generation_ms" not in summary


def test_generation_summary(capture):
    client = build_client(
        chunks=[chunk("relevante", 0.82), chunk("ruido", 0.31)], similarity_threshold=0.6
    )

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert summary["answered_by"] == "generation"
    assert summary["best_score"] == 0.82
    assert summary["chunks_retrieved"] == 2
    assert summary["chunks_over_threshold"] == 1
    assert {"classifier_ms", "retrieval_ms", "generation_ms"} <= set(summary)


def test_summary_contains_the_required_fields_and_valid_json(capture):
    client = build_client(chunks=[chunk("relevante", 0.82)])

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert {
        "request_id",
        "language",
        "in_scope",
        "answered_by",
        "latency_ms",
        "best_score",
        "chunks_retrieved",
        "chunks_over_threshold",
        "similarity_threshold",
    } <= set(summary)
    assert summary["language"] == "es"
    assert summary["latency_ms"] >= summary["generation_ms"]


@pytest.mark.parametrize(
    "chunks, in_scope",
    [([chunk("x", 0.9)], True), ([chunk("x", 0.1)], True), ([chunk("x", 0.9)], False)],
    ids=["generation", "threshold_guard", "scope_guard"],
)
def test_each_completed_request_emits_exactly_one_summary(capture, chunks, in_scope):
    client = build_client(chunks=chunks, in_scope=in_scope)

    client.post("/chat", json={"question": QUESTION})

    assert len(capture.summaries()) == 1


def test_level_above_info_suppresses_the_summary(capture):
    logging.getLogger("app").setLevel(logging.WARNING)
    client = build_client(chunks=[chunk("x", 0.9)])

    client.post("/chat", json={"question": QUESTION})

    assert capture.summaries() == []


def test_empty_retrieval_logs_best_score_zero(capture):
    client = build_client(chunks=[])

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert summary["answered_by"] == "threshold_guard"
    assert summary["best_score"] == 0.0
    assert summary["chunks_retrieved"] == 0
    assert summary["chunks_over_threshold"] == 0


def test_best_score_equal_to_threshold_is_generation(capture):
    client = build_client(chunks=[chunk("justo", 0.6)], similarity_threshold=0.6)

    client.post("/chat", json={"question": QUESTION})

    summary = _one_summary(capture)
    assert summary["answered_by"] == "generation"
    assert summary["chunks_over_threshold"] == 1


class _Boom(Exception):
    pass


class _RaisingEmbedder(FakeEmbeddingProvider):
    def embed(self, text):
        raise _Boom("embedding failed")


class _RaisingGenerator(FakeGenerationProvider):
    def __init__(self, fail_on: str):
        super().__init__()
        self._fail_on = fail_on

    def generate(self, system_prompt, question, context):
        from app.core.prompts import SYSTEM_PROMPT

        is_answer_call = system_prompt == SYSTEM_PROMPT
        if (self._fail_on == "generation") == is_answer_call:
            raise _Boom("generation failed")
        return super().generate(system_prompt, question, context)


@pytest.mark.parametrize("stage", ["classifier", "retrieval", "generation"])
def test_provider_failure_emits_no_summary(capture, stage):
    kwargs = {"chunks": [chunk("x", 0.9)]}
    if stage == "retrieval":
        kwargs["embedder"] = _RaisingEmbedder()
    else:
        kwargs["generator"] = _RaisingGenerator(fail_on=stage)
    client = build_client(**kwargs)
    client = TestClient(client.app, raise_server_exceptions=False)

    response = client.post("/chat", json={"question": QUESTION})

    assert response.status_code == 500
    assert capture.summaries() == []


def test_summary_is_independent_of_include_debug_context(capture):
    def run(flag: bool) -> dict:
        capture.stream.seek(0)
        capture.stream.truncate()
        client = build_client(chunks=[chunk("relevante", 0.82)], include_debug_context=flag)
        client.post("/chat", json={"question": QUESTION})
        summary = _one_summary(capture)
        return {k: v for k, v in summary.items() if not k.endswith("_ms") and k not in ("request_id", "timestamp")}

    assert run(True) == run(False)


def test_response_headers_and_body_match_the_pre_change_shape():
    client = build_client(chunks=[chunk("relevante", 0.82)])

    response = client.post("/chat", json={"question": QUESTION})

    assert set(response.headers) == {"content-length", "content-type"}
    assert set(response.json()) == {"answer"}


# --- AC-5: no question or chunk text in any record -------------------------------------------


@pytest.mark.parametrize(
    "chunks, in_scope",
    [([chunk(SENTINEL_CHUNK, 0.9)], True), ([chunk(SENTINEL_CHUNK, 0.1)], True), ([chunk(SENTINEL_CHUNK, 0.9)], False)],
    ids=["generation", "threshold_guard", "scope_guard"],
)
def test_no_log_contains_question_or_chunk_text(capture, caplog, chunks, in_scope):
    # The classifier answers with the question itself, the worst case for the verdict warning.
    client = build_client(chunks=chunks, in_scope=in_scope, scope_verdict=SENTINEL_QUESTION)
    logging.getLogger("app").setLevel(logging.DEBUG)

    with caplog.at_level(logging.DEBUG):
        client.post("/chat", json={"question": SENTINEL_QUESTION})

    everything = capture.stream.getvalue() + caplog.text
    assert SENTINEL_QUESTION not in everything
    assert SENTINEL_CHUNK not in everything
    assert "QUESTION-SENTINEL" not in everything
