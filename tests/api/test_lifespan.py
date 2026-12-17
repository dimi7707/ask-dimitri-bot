"""Provider release on application shutdown (adb-011).

The providers are cached for the life of the process (adb-001, adb-002) but nothing released them
when the process ended. The lifespan in `app.main` does, for runtimes that deliver an ASGI lifespan
(uvicorn, the test client) — and Lambda deliberately does not, or warm invocations would rebuild
every provider.

Providers are wired through the factory names `app.api.deps` binds, never `dependency_overrides`:
an override bypasses the cache these tests are about.
"""

import json
import logging

from fastapi.testclient import TestClient

from app.api import deps
from app.core.config import Settings
from app.main import app, handler
from tests.api.fakes import (
    FakeEmbeddingProvider,
    FakeGenerationProvider,
    FakeRateLimitProvider,
    FakeVectorStore,
    chunk,
)

CHAT_BODY = {"question": "¿Qué stack maneja Dimitri?"}


class SpyEmbedder(FakeEmbeddingProvider):
    def __init__(self, closes_badly: bool = False):
        super().__init__()
        self.close_calls = 0
        self._closes_badly = closes_badly

    def close(self) -> None:
        self.close_calls += 1
        if self._closes_badly:
            raise RuntimeError("embedder refused to close")


class SpyVectorStore(FakeVectorStore):
    def __init__(self, closes_badly: bool = False):
        super().__init__([chunk("Dimitri trabaja con Python", 0.9)])
        self.close_calls = 0
        self._closes_badly = closes_badly

    def close(self) -> None:
        self.close_calls += 1
        if self._closes_badly:
            raise RuntimeError("vector store refused to close")


class SpyGenerator(FakeGenerationProvider):
    def __init__(self):
        super().__init__()
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class SpyRateLimiter(FakeRateLimitProvider):
    def __init__(self):
        super().__init__()
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class Wiring:
    """Counts constructions and keeps every built provider, wired in through `deps`' factory names."""

    def __init__(self, monkeypatch, *, embedder_closes_badly=False, store_closes_badly=False):
        self.embedders: list[SpyEmbedder] = []
        self.stores: list[SpyVectorStore] = []
        self.generators: list[SpyGenerator] = []
        self.rate_limiters: list[SpyRateLimiter] = []

        def build(created, make):
            def factory():
                provider = make()
                created.append(provider)
                return provider

            return factory

        monkeypatch.setattr(
            deps, "get_embedding_provider", build(self.embedders, lambda: SpyEmbedder(embedder_closes_badly))
        )
        monkeypatch.setattr(
            deps, "get_vector_store_provider", build(self.stores, lambda: SpyVectorStore(store_closes_badly))
        )
        monkeypatch.setattr(deps, "get_generation_provider", build(self.generators, SpyGenerator))
        monkeypatch.setattr(deps, "get_rate_limit_provider", build(self.rate_limiters, SpyRateLimiter))
        # The API tests' autouse override would keep the real cached limiter out of these tests; these
        # are about the cached providers, so the limiter has to be resolved through `deps` like the rest.
        app.dependency_overrides.pop(deps.get_rate_limiter, None)
        # Settings are not a cached provider, so overriding them leaves the cache under test live.
        app.dependency_overrides[deps.get_app_settings] = lambda: Settings(
            _env_file=None, similarity_threshold=0.6
        )

    @property
    def constructions(self) -> int:
        return len(self.embedders) + len(self.stores) + len(self.generators) + len(self.rate_limiters)

    @property
    def providers(self) -> list:
        return [*self.embedders, *self.stores, *self.generators, *self.rate_limiters]


def every_cache_is_empty() -> bool:
    return all(dependency.cache_info().currsize == 0 for dependency in deps._CACHED_PROVIDER_DEPENDENCIES)


def api_gateway_chat_event() -> dict:
    return {
        "version": "2.0",
        "routeKey": "POST /chat",
        "rawPath": "/chat",
        "rawQueryString": "",
        "headers": {"content-type": "application/json", "host": "example.execute-api.local"},
        "requestContext": {
            "http": {
                "method": "POST",
                "path": "/chat",
                "protocol": "HTTP/1.1",
                "sourceIp": "127.0.0.1",
                "userAgent": "pytest",
            },
            "stage": "$default",
        },
        "body": json.dumps(CHAT_BODY),
        "isBase64Encoded": False,
    }


# --- AC-5: Lambda never releases between invocations ---------------------------------------


def test_a_warm_lambda_invocation_reuses_the_previous_providers(monkeypatch):
    wiring = Wiring(monkeypatch)

    first = handler(api_gateway_chat_event(), None)
    second = handler(api_gateway_chat_event(), None)

    assert first["statusCode"] == 200
    assert second["statusCode"] == 200
    assert (len(wiring.embedders), len(wiring.stores), len(wiring.generators), len(wiring.rate_limiters)) == (
        1,
        1,
        1,
        1,
    )
    assert [provider.close_calls for provider in wiring.providers] == [0, 0, 0, 0]
    assert len(wiring.stores[0].searches) == 2, "both invocations must have used the same vector store"
    assert wiring.rate_limiters[0].calls == 2, "both invocations must have used the same rate limiter"


# --- AC-1, AC-2, AC-3, AC-4, AC-6: shutdown releases the providers -------------------------


def test_shutdown_closes_every_cached_provider_and_empties_the_caches(monkeypatch):
    wiring = Wiring(monkeypatch)
    before_lifespan = TestClient(app).post("/chat", json=CHAT_BODY)
    deps.reset_providers()
    wiring.embedders.clear()
    wiring.stores.clear()
    wiring.generators.clear()
    wiring.rate_limiters.clear()

    with TestClient(app) as client:
        response = client.post("/chat", json=CHAT_BODY)

    # AC-4: the lifespan changes nothing about what a request returns.
    assert response.status_code == before_lifespan.status_code == 200
    assert response.json() == before_lifespan.json()
    assert [provider.close_calls for provider in wiring.providers] == [1, 1, 1, 1]
    assert every_cache_is_empty()


def test_starting_the_app_constructs_no_provider(monkeypatch):
    wiring = Wiring(monkeypatch)

    with TestClient(app):
        assert wiring.constructions == 0
        assert every_cache_is_empty()


def test_shutdown_with_no_traffic_constructs_nothing_and_does_not_raise(monkeypatch):
    wiring = Wiring(monkeypatch)

    with TestClient(app):
        pass

    assert wiring.constructions == 0


def test_a_failing_release_is_logged_and_does_not_propagate(monkeypatch, caplog):
    def explode() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(deps, "reset_providers", explode)

    with caplog.at_level(logging.ERROR):
        with TestClient(app):
            pass

    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert isinstance(errors[0].exc_info[1], RuntimeError)


def test_a_provider_whose_close_raises_is_logged_and_every_cache_is_still_emptied(monkeypatch, caplog):
    wiring = Wiring(monkeypatch, store_closes_badly=True)

    with caplog.at_level(logging.ERROR):
        with TestClient(app) as client:
            client.post("/chat", json=CHAT_BODY)

    assert len([record for record in caplog.records if record.levelno == logging.ERROR]) == 1
    assert wiring.stores[0].close_calls == 1
    assert every_cache_is_empty()


def test_two_failing_closes_are_logged_once_and_do_not_propagate(monkeypatch, caplog):
    Wiring(monkeypatch, embedder_closes_badly=True, store_closes_badly=True)

    with caplog.at_level(logging.ERROR):
        with TestClient(app) as client:
            client.post("/chat", json=CHAT_BODY)

    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert isinstance(errors[0].exc_info[1], ExceptionGroup)
    assert every_cache_is_empty()
