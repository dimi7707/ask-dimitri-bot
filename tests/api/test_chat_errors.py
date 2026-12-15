"""The /chat error contract: provider failures become short, generic, stable responses (adb-004).

Most cases put a *real* provider behind the dependency override, with a double standing in for its
SDK, so the whole chain — translation in the provider, mapping in the handler — is what is asserted,
not either half alone.
"""

import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.api import deps
from app.api.errors import INTERNAL_ERROR_DETAIL, THROTTLED_DETAIL, UNAVAILABLE_DETAIL
from app.core.config import Settings
from app.core.prompts import IN_SCOPE_LABEL
from app.integrations.embeddings.bedrock_provider import BedrockEmbeddingProvider
from app.integrations.errors import ProviderThrottledError, ProviderUnavailableError
from app.integrations.generation.bedrock_provider import BedrockGenerationProvider
from app.integrations.vector_store.pgvector_provider import PgVectorStoreProvider
from app.main import app, handler
from tests.api.fakes import FakeEmbeddingProvider, FakeGenerationProvider, FakeVectorStore, chunk

QUESTION = "¿Qué stack usa Dimitri? QUESTION-SENTINEL"
CALL_CEILING = {"connect_timeout": 1, "read_timeout": 2, "max_attempts": 2}
SECRET_ARN = "arn:aws:bedrock:us-east-1:123456789012:model/secret-model"
SECRET_DSN = "postgresql://user:secret@host/db"
LEAKY_MESSAGE = f"{SECRET_ARN} {SECRET_DSN} {QUESTION}"


def wire(*, embedder=None, vector_store=None, generator=None) -> TestClient:
    """Override the three providers (fakes where not given) and return a client that keeps 500s as responses."""
    app.dependency_overrides[deps.get_embedder] = lambda: embedder or FakeEmbeddingProvider()
    app.dependency_overrides[deps.get_vector_store] = lambda: vector_store or FakeVectorStore(
        [chunk("Python, FastAPI y AWS", 0.9)]
    )
    app.dependency_overrides[deps.get_generator] = lambda: generator or FakeGenerationProvider()
    settings = Settings(_env_file=None, similarity_threshold=0.6)
    app.dependency_overrides[deps.get_app_settings] = lambda: settings
    return TestClient(app, raise_server_exceptions=False)


# --- doubles standing in for each provider's SDK -------------------------------------------


class RaisingEmbeddingClient:
    def __init__(self, error: Exception):
        self._error = error

    def invoke_model(self, **kwargs):
        raise self._error


class ScriptedChatModel:
    """Answers `IN_SCOPE` to the classifier, then raises on the answer call (or on the first call)."""

    def __init__(self, error: Exception, *, fail_on_call: int):
        self._error = error
        self._fail_on_call = fail_on_call
        self._calls = 0

    def invoke(self, messages):
        self._calls += 1
        if self._calls == self._fail_on_call:
            raise self._error
        return SimpleNamespace(content=IN_SCOPE_LABEL)


class RaisingSession:
    def __init__(self, error: Exception):
        self._error = error

    def exec(self, statement):
        raise self._error


def real_embedder(error: Exception) -> BedrockEmbeddingProvider:
    return BedrockEmbeddingProvider(
        model_id="m", region="us-east-1", client=RaisingEmbeddingClient(error), **CALL_CEILING
    )


def real_generator(error: Exception, *, fail_on_call: int) -> BedrockGenerationProvider:
    return BedrockGenerationProvider(
        model_id="m",
        region="us-east-1",
        chat_model=ScriptedChatModel(error, fail_on_call=fail_on_call),
        **CALL_CEILING,
    )


def real_vector_store(error: Exception) -> PgVectorStoreProvider:
    provider = PgVectorStoreProvider(database_url="postgresql+psycopg://u:p@localhost:1/none")

    @contextmanager
    def failing_session():
        yield RaisingSession(error)

    provider._session = failing_session
    return provider


def client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": LEAKY_MESSAGE}}, "InvokeModel")


def operational_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception(LEAKY_MESSAGE))


# Each scenario: (id, expected status, expected detail, builder returning (client, original error,
# name of the provider module expected in the traceback)).
def _embedder_case(error):
    return lambda: (wire(embedder=real_embedder(error)), error, "bedrock_provider.py")


def _generator_case(error, call):
    return lambda: (wire(generator=real_generator(error, fail_on_call=call)), error, "bedrock_provider.py")


def _store_case(error):
    return lambda: (wire(vector_store=real_vector_store(error)), error, "pgvector_provider.py")


SCENARIOS = [
    ("embeddings-throttled", 429, THROTTLED_DETAIL, _embedder_case(client_error("ThrottlingException"))),
    ("embeddings-quota", 429, THROTTLED_DETAIL, _embedder_case(client_error("ServiceQuotaExceededException"))),
    ("classifier-throttled", 429, THROTTLED_DETAIL, _generator_case(client_error("ThrottlingException"), 1)),
    ("answer-throttled", 429, THROTTLED_DETAIL, _generator_case(client_error("TooManyRequestsException"), 2)),
    ("embeddings-unavailable", 503, UNAVAILABLE_DETAIL, _embedder_case(client_error("AccessDeniedException"))),
    ("classifier-unavailable", 503, UNAVAILABLE_DETAIL, _generator_case(client_error("ModelTimeoutException"), 1)),
    ("answer-unavailable", 503, UNAVAILABLE_DETAIL, _generator_case(client_error("AccessDeniedException"), 2)),
    ("vector-store-unavailable", 503, UNAVAILABLE_DETAIL, _store_case(operational_error())),
    ("embeddings-unexpected", 500, INTERNAL_ERROR_DETAIL, _embedder_case(RuntimeError(LEAKY_MESSAGE))),
    ("generation-unexpected", 500, INTERNAL_ERROR_DETAIL, _generator_case(ValueError(LEAKY_MESSAGE), 2)),
    (
        "vector-store-unexpected",
        500,
        INTERNAL_ERROR_DETAIL,
        _store_case(ProgrammingError("SELECT", {}, Exception(LEAKY_MESSAGE))),
    ),
]
scenarios = pytest.mark.parametrize(
    "status, detail, build", [s[1:] for s in SCENARIOS], ids=[s[0] for s in SCENARIOS]
)


# --- AC-1, AC-2, AC-3: the status, through the real translation and the real handler --------


@scenarios
def test_provider_failures_map_to_the_status_and_fixed_body(status, detail, build):
    client, _, _ = build()

    response = client.post("/chat", json={"question": QUESTION})

    assert response.status_code == status
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize(
    "error, status, detail",
    [
        (ProviderThrottledError("x"), 429, THROTTLED_DETAIL),
        (ProviderUnavailableError("x"), 503, UNAVAILABLE_DETAIL),
        (RuntimeError("x"), 500, INTERNAL_ERROR_DETAIL),
    ],
    ids=["throttled", "unavailable", "unexpected"],
)
def test_the_handlers_map_each_error_type_to_its_fixed_body(error, status, detail):
    class Failing:
        def embed(self, text):
            raise error

    response = wire(embedder=Failing()).post("/chat", json={"question": QUESTION})

    assert response.status_code == status
    assert response.json() == {"detail": detail}


# --- AC-4: nothing from the exception, the SDK or the question reaches the body -------------


@scenarios
def test_error_bodies_never_leak_the_exception_text_or_the_question(status, detail, build):
    client, _, _ = build()

    response = client.post("/chat", json={"question": QUESTION})

    assert response.json() == {"detail": detail}
    for sentinel in (SECRET_ARN, SECRET_DSN, "QUESTION-SENTINEL", "Traceback", "bedrock", "postgresql"):
        assert sentinel not in response.text
    assert "retry-after" not in response.headers


# --- AC-5, AC-6: the detail is logged at ERROR, with the original cause, without the question


def _handler_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.api.errors" and r.levelno == logging.ERROR]


def _chained(error: BaseException | None):
    while error is not None:
        yield error
        error = error.__cause__


@scenarios
def test_each_handled_failure_is_logged_at_error_with_its_original_cause(caplog, status, detail, build):
    client, original, provider_module = build()

    with caplog.at_level(logging.ERROR):
        client.post("/chat", json={"question": QUESTION})

    records = _handler_records(caplog)
    assert len(records) == 1
    logged = records[0].exc_info[1]
    assert original in list(_chained(logged))
    assert provider_module in logging.Formatter().formatException(records[0].exc_info)


@scenarios
def test_the_failure_log_never_contains_the_question(caplog, status, detail, build):
    client, _, _ = build()

    with caplog.at_level(logging.DEBUG):
        client.post("/chat", json={"question": QUESTION})

    handler_text = "".join(r.getMessage() for r in _handler_records(caplog))
    assert "QUESTION-SENTINEL" not in handler_text


# --- AC-9: responses the handlers must not capture ------------------------------------------


def test_validation_unknown_route_and_wrong_method_keep_their_current_responses():
    client = wire()

    validation = client.post("/chat", json={})
    unknown = client.get("/nope")
    wrong_method = client.get("/chat")

    assert validation.status_code == 422
    assert validation.json()["detail"][0]["input"] == {}
    assert unknown.status_code == 404
    assert unknown.json() == {"detail": "Not Found"}
    assert wrong_method.status_code == 405
    assert wrong_method.json() == {"detail": "Method Not Allowed"}


# --- AC-8: a request that succeeds is untouched ---------------------------------------------


def test_a_successful_request_still_returns_200_with_the_generated_answer():
    response = wire().post("/chat", json={"question": QUESTION})

    assert response.status_code == 200
    assert response.json() == {"answer": FakeGenerationProvider()._answer}


# --- AC-3 on the Lambda path: the 500 survives Mangum ---------------------------------------


def test_the_500_response_survives_the_mangum_adapter():
    class Failing:
        def embed(self, text):
            raise RuntimeError(LEAKY_MESSAGE)

    wire(embedder=Failing())
    event = {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": "/chat",
        "rawQueryString": "",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "http": {"method": "POST", "path": "/chat", "protocol": "HTTP/1.1", "sourceIp": "1.2.3.4"},
            "stage": "$default",
        },
        "body": json.dumps({"question": QUESTION}),
        "isBase64Encoded": False,
    }

    result = handler(event, SimpleNamespace())

    assert result["statusCode"] == 500
    assert json.loads(result["body"]) == {"detail": INTERNAL_ERROR_DETAIL}
