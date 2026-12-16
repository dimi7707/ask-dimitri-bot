"""CORS is an explicit allowlist, off unless configured (adb-006, AC-1 to AC-6, AC-12, AC-14).

Every app is built with `create_app(Settings(_env_file=None, ...))` so neither a developer's `.env`
nor the process-wide `app` decides the result.
"""

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.errors import INTERNAL_ERROR_DETAIL
from app.core.config import Settings
from app.main import create_app
from tests.api.fakes import FakeEmbeddingProvider, FakeGenerationProvider, FakeVectorStore, chunk

ALLOWED = "http://localhost:4321"
OTHER_ALLOWED = "https://dimitri.example"
UNLISTED = "https://evil.example"
QUESTION = {"question": "¿Qué stack maneja Dimitri?"}


def build_app(*origins: str):
    app = create_app(Settings(_env_file=None, cors_allowed_origins=list(origins)))
    app.dependency_overrides[deps.get_embedder] = lambda: FakeEmbeddingProvider()
    app.dependency_overrides[deps.get_vector_store] = lambda: FakeVectorStore([chunk("Python", 0.9)])
    app.dependency_overrides[deps.get_generator] = lambda: FakeGenerationProvider()
    app.dependency_overrides[deps.get_app_settings] = lambda: Settings(_env_file=None)
    return app


def preflight(client, path="/chat", *, origin=ALLOWED, method="POST", headers="content-type"):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": headers,
        },
    )


def cors_headers(response) -> dict[str, str]:
    return {k: v for k, v in response.headers.items() if k.lower().startswith("access-control-")}


def test_no_origins_configured_emits_no_cors_headers():
    client = TestClient(build_app())
    origin = {"Origin": ALLOWED}

    preflight_response = preflight(client)
    health = client.get("/health", headers=origin)
    chat = client.post("/chat", json=QUESTION, headers=origin)

    assert preflight_response.status_code == 405
    assert health.status_code == chat.status_code == 200
    for response in (preflight_response, health, chat):
        assert cors_headers(response) == {}


def test_preflight_from_allowed_origin_returns_cors_headers():
    client = TestClient(build_app(ALLOWED))

    for path in ("/chat", "/health"):
        response = preflight(client, path)

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ALLOWED
        assert "POST" in response.headers["access-control-allow-methods"]
        assert "Content-Type" in response.headers["access-control-allow-headers"]


def test_unlisted_origin_gets_no_allow_origin():
    client = TestClient(build_app(ALLOWED))

    for path in ("/chat", "/health"):
        denied = preflight(client, path, origin=UNLISTED)
        assert denied.status_code == 400
        assert "access-control-allow-origin" not in denied.headers

    simple = client.get("/health", headers={"Origin": UNLISTED})
    assert simple.status_code == 200
    assert "access-control-allow-origin" not in simple.headers


def test_credentials_header_never_sent():
    client = TestClient(build_app(ALLOWED))
    responses = [
        preflight(client),
        preflight(client, origin=UNLISTED),
        client.get("/health", headers={"Origin": ALLOWED}),
        client.post("/chat", json=QUESTION, headers={"Origin": ALLOWED}),
        client.get("/health", headers={"Origin": UNLISTED}),
    ]

    for response in responses:
        assert "access-control-allow-credentials" not in response.headers
        assert response.headers.get("access-control-allow-origin") != "*"


def test_preflight_rejects_other_methods_and_headers():
    client = TestClient(build_app(ALLOWED))

    allowed = preflight(client)
    assert allowed.headers["access-control-allow-methods"] == "GET, POST, OPTIONS"
    assert preflight(client, method="DELETE").status_code == 400
    assert preflight(client, headers="authorization").status_code == 400


def test_preflight_accepts_safelisted_request_headers():
    assert preflight(TestClient(build_app(ALLOWED)), headers="accept").status_code == 200


def test_simple_requests_from_allowed_origin_carry_allow_origin():
    client = TestClient(build_app(ALLOWED))
    origin = {"Origin": ALLOWED}

    health = client.get("/health", headers=origin)
    chat = client.post("/chat", json=QUESTION, headers=origin)
    invalid = client.post("/chat", json={"question": ""}, headers=origin)

    assert (health.status_code, chat.status_code, invalid.status_code) == (200, 200, 422)
    for response in (health, chat, invalid):
        assert response.headers["access-control-allow-origin"] == ALLOWED


def test_multiple_origins_each_allowed_and_others_not():
    client = TestClient(build_app(ALLOWED, OTHER_ALLOWED))

    for origin in (ALLOWED, OTHER_ALLOWED):
        response = client.get("/health", headers={"Origin": origin})
        assert response.headers["access-control-allow-origin"] == origin
    assert "access-control-allow-origin" not in client.get("/health", headers={"Origin": UNLISTED}).headers


@pytest.mark.parametrize("origins", [(), (ALLOWED,)])
def test_unhandled_exception_returns_500_with_cors_headers_only_when_cors_is_on(origins):
    app = build_app(*origins)

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret detail that must not leak")

    response = TestClient(app, raise_server_exceptions=False).get("/boom", headers={"Origin": ALLOWED})

    assert response.status_code == 500
    assert response.json() == {"detail": INTERNAL_ERROR_DETAIL}
    assert "secret detail" not in response.text
    if origins:
        assert response.headers["access-control-allow-origin"] == ALLOWED
    else:
        assert cors_headers(response) == {}
