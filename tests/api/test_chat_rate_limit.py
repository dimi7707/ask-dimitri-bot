"""The daily question limit as `/chat` serves it (adb-010): the 429, its body, and what it never touches."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.errors import THROTTLED_DETAIL
from app.core.config import Settings
from app.core.prompts import RATE_LIMIT_ANSWER
from app.integrations.errors import ProviderThrottledError
from app.main import app
from tests.api.fakes import (
    GENERATED_ANSWER,
    FakeEmbeddingProvider,
    FakeGenerationProvider,
    FakeRateLimitProvider,
    FakeVectorStore,
    chunk,
)

SPANISH_QUESTION = "¿Qué stack maneja Dimitri? SENTINEL-ES-7f3a"
ENGLISH_QUESTION = "What stack does Dimitri work with? SENTINEL-EN-7f3a"


class ForbiddenProvider:
    """Every method fails the test: proof that a rejected request reached no AI provider."""

    def __getattr__(self, name):
        def forbidden(*args, **kwargs):
            raise AssertionError(f"a rejected request called {name}()")

        return forbidden


def wire(*, limiter, generator=None, embedder=None, vector_store=None) -> TestClient:
    app.dependency_overrides[deps.get_rate_limiter] = lambda: limiter
    app.dependency_overrides[deps.get_embedder] = lambda: embedder or FakeEmbeddingProvider()
    app.dependency_overrides[deps.get_vector_store] = lambda: vector_store or FakeVectorStore(
        [chunk("Python, FastAPI y AWS", 0.9)]
    )
    app.dependency_overrides[deps.get_generator] = lambda: generator or FakeGenerationProvider()
    app.dependency_overrides[deps.get_app_settings] = lambda: Settings(_env_file=None)
    return TestClient(app)


def ask(client: TestClient, question: str = SPANISH_QUESTION):
    return client.post("/chat", json={"question": question})


# --- AC-1, AC-3 ---------------------------------------------------------------------------------


def test_the_last_question_of_the_cap_is_answered_and_the_next_is_a_429():
    client = wire(limiter=FakeRateLimitProvider(limit=2, retry_after_seconds=1234))

    statuses = [ask(client).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]


def test_the_429_body_is_only_the_answer_and_the_header_is_whole_seconds():
    client = wire(limiter=FakeRateLimitProvider(limit=0, retry_after_seconds=1234))

    response = ask(client)

    assert response.status_code == 429
    assert response.json() == {"answer": RATE_LIMIT_ANSWER["es"]}
    assert "detail" not in response.json()
    assert response.headers["retry-after"] == "1234"
    assert 1 <= int(response.headers["retry-after"]) <= 90_000


@pytest.mark.parametrize(
    ("question", "language"),
    [(SPANISH_QUESTION, "es"), (ENGLISH_QUESTION, "en")],
)
def test_the_429_answer_is_in_the_language_of_the_question(question, language):
    client = wire(limiter=FakeRateLimitProvider(limit=0))

    assert ask(client, question).json() == {"answer": RATE_LIMIT_ANSWER[language]}


# --- AC-4: a rejected request calls no AI provider ----------------------------------------------


def test_a_rejected_request_calls_no_classifier_embedder_vector_store_or_generator():
    embedder, vector_store, generator = FakeEmbeddingProvider(), FakeVectorStore(), FakeGenerationProvider()
    client = wire(
        limiter=FakeRateLimitProvider(limit=0), embedder=embedder, vector_store=vector_store, generator=generator
    )

    assert ask(client).status_code == 429

    assert generator.calls == []
    assert embedder.embedded_texts == []
    assert vector_store.searches == []


def test_a_rejected_request_would_fail_loudly_if_any_provider_were_touched():
    client = wire(
        limiter=FakeRateLimitProvider(limit=0),
        embedder=ForbiddenProvider(),
        vector_store=ForbiddenProvider(),
        generator=ForbiddenProvider(),
    )

    assert ask(client).status_code == 429


# --- AC-5: a validation failure consumes nothing, even against a full counter -------------------


@pytest.mark.parametrize("body", [{"question": ""}, {"question": "x" * 501}, {"question": "   "}, {}])
def test_a_request_that_fails_validation_is_a_422_and_never_reaches_the_limiter(body):
    limiter = FakeRateLimitProvider(limit=0)
    client = wire(limiter=limiter)

    response = client.post("/chat", json=body)

    assert response.status_code == 422
    assert limiter.calls == 0


# --- AC-13: the per-request summary ------------------------------------------------------------


def _summaries(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == "chat_request"]


def test_a_rejection_emits_one_summary_with_answered_by_and_language_only(caplog):
    client = wire(limiter=FakeRateLimitProvider(limit=0))

    with caplog.at_level(logging.INFO):
        ask(client, ENGLISH_QUESTION)

    (summary,) = _summaries(caplog)
    fields = summary.fields
    assert fields["answered_by"] == "rate_limit"
    assert fields["language"] == "en"
    assert set(fields) <= {"answered_by", "language", "latency_ms"}


# --- AC-10: the counter failing never stops a request ------------------------------------------


@pytest.mark.parametrize("error", [RuntimeError("store down"), ConnectionError("refused")])
def test_a_failing_limiter_admits_the_request_and_logs_the_failure(error, caplog):
    limiter = FakeRateLimitProvider(error=error)
    client = wire(limiter=limiter)

    with caplog.at_level(logging.INFO):
        response = ask(client)

    assert response.status_code == 200
    assert response.json() == {"answer": GENERATED_ANSWER}
    assert limiter.calls == 1
    (failure,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert failure.name == "app.services.question_limit"
    assert failure.exc_info[1] is error


# --- AC-12: no log record, on either path, carries the question --------------------------------


def _everything_logged(caplog) -> str:
    formatter = logging.Formatter()
    return "\n".join(formatter.format(record) + repr(getattr(record, "fields", "")) for record in caplog.records)


def test_no_record_on_the_rejection_path_carries_the_question(caplog):
    client = wire(limiter=FakeRateLimitProvider(limit=0))

    with caplog.at_level(logging.DEBUG):
        ask(client)

    assert "SENTINEL" not in _everything_logged(caplog)


def test_no_record_on_the_fail_open_path_carries_the_question(caplog):
    client = wire(limiter=FakeRateLimitProvider(error=RuntimeError("store down")))

    with caplog.at_level(logging.DEBUG):
        ask(client)

    assert "SENTINEL" not in _everything_logged(caplog)


# --- AC-15: nothing else changes ----------------------------------------------------------------


def test_a_response_under_the_cap_is_exactly_the_answer_with_no_retry_after():
    client = wire(limiter=FakeRateLimitProvider(limit=5))

    response = ask(client)

    assert response.status_code == 200
    assert response.json() == {"answer": GENERATED_ANSWER}
    assert "retry-after" not in response.headers


def test_the_429_for_a_throttling_provider_keeps_its_own_body_and_has_no_retry_after():
    class Throttled(FakeGenerationProvider):
        def generate(self, system_prompt, question, context):
            raise ProviderThrottledError("slow down")

    client = wire(limiter=FakeRateLimitProvider(limit=5), generator=Throttled())

    response = ask(client)

    assert response.status_code == 429
    assert response.json() == {"detail": THROTTLED_DETAIL}
    assert "retry-after" not in response.headers


def test_health_does_not_consult_the_limiter():
    limiter = FakeRateLimitProvider(limit=0)
    client = wire(limiter=limiter)

    assert client.get("/health").status_code == 200
    assert limiter.calls == 0
