"""`/chat` with the *real* limiter on a real Postgres and fake AI providers (adb-010 AC-2, AC-8, AC-16).

The unit-level tests use an in-memory fake limiter; this is the one place the route, the service, the
provider, the SQL and the tables run together. Skips like the provider suites when the test database
is not reachable.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.api import deps
from app.core.config import Settings
from app.core.prompts import RATE_LIMIT_ANSWER
from app.integrations.errors import ProviderUnavailableError
from app.integrations.rate_limit.postgres_provider import PostgresRateLimitProvider
from app.main import app
from tests.api.fakes import FakeEmbeddingProvider, FakeGenerationProvider, FakeVectorStore, chunk

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:55432/askdimitri",
)
QUESTION = "¿Qué stack maneja Dimitri?"


def _database_reachable(url: str) -> bool:
    try:
        with create_engine(url).connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _database_reachable(TEST_DATABASE_URL),
    reason=f"Postgres test database not reachable at {TEST_DATABASE_URL!r}. Start it with `make up`.",
)


@pytest.fixture
def admin():
    engine = create_engine(TEST_DATABASE_URL)

    def reset() -> None:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM daily_question_count"))
            connection.execute(text("DELETE FROM question_limit_config"))
            connection.execute(text("INSERT INTO question_limit_config (id, daily_limit) VALUES (true, 50)"))

    reset()
    yield engine
    reset()
    engine.dispose()


@pytest.fixture
def real_limiter(admin):
    provider = PostgresRateLimitProvider(TEST_DATABASE_URL)
    yield provider
    provider.close()


def _wire(limiter, generator=None) -> TestClient:
    app.dependency_overrides[deps.get_rate_limiter] = lambda: limiter
    app.dependency_overrides[deps.get_embedder] = lambda: FakeEmbeddingProvider()
    app.dependency_overrides[deps.get_vector_store] = lambda: FakeVectorStore([chunk("Python", 0.9)])
    app.dependency_overrides[deps.get_generator] = lambda: generator or FakeGenerationProvider()
    app.dependency_overrides[deps.get_app_settings] = lambda: Settings(_env_file=None)
    # 5xx stay responses: a provider failure is mapped by the app's handlers, not re-raised here.
    return TestClient(app, raise_server_exceptions=False)


def _set_cap(admin, value: int) -> None:
    with admin.begin() as connection:
        connection.execute(text("UPDATE question_limit_config SET daily_limit = :value"), {"value": value})


def _stored_count(admin) -> int:
    with admin.connect() as connection:
        return connection.execute(text("SELECT COALESCE(SUM(count), 0) FROM daily_question_count")).scalar()


def test_the_cap_in_the_table_governs_and_a_hot_update_applies_with_no_restart(admin, real_limiter):
    _set_cap(admin, 2)
    client = _wire(real_limiter)

    first_three = [client.post("/chat", json={"question": QUESTION}) for _ in range(3)]

    assert [r.status_code for r in first_three] == [200, 200, 429]
    assert first_three[2].json() == {"answer": RATE_LIMIT_ANSWER["es"]}
    assert 1 <= int(first_three[2].headers["retry-after"]) <= 90_000
    assert _stored_count(admin) == 2

    _set_cap(admin, 3)  # an operator's UPDATE: the same provider, the same app, no restart

    after_the_update = [client.post("/chat", json={"question": QUESTION}) for _ in range(2)]
    assert [r.status_code for r in after_the_update] == [200, 429]
    assert _stored_count(admin) == 3


def test_an_admitted_request_stays_counted_when_a_provider_then_fails(admin, real_limiter):
    class FailingClassifier(FakeGenerationProvider):
        def generate(self, system_prompt, question, context):
            raise ProviderUnavailableError("bedrock down")

    client = _wire(real_limiter, generator=FailingClassifier())

    response = client.post("/chat", json={"question": QUESTION})

    assert response.status_code == 503
    assert _stored_count(admin) == 1, "a request that cost a provider call must stay counted"
