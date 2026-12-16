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
