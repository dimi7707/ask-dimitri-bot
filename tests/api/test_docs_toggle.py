"""The interactive docs are off unless an operator opts in (adb-006, AC-7, AC-8, AC-12).

Apps are built with `create_app(Settings(_env_file=None, ...))` so a developer's `.env` (which enables
the docs locally) cannot decide the result. The production entrypoint, `app.main.app`, is exercised
in a subprocess because it is built at import time from the real environment.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.core.config import Settings
from app.main import create_app
from tests.api.fakes import FakeEmbeddingProvider, FakeGenerationProvider, FakeVectorStore, chunk

DOCS_ROUTES = ("/docs", "/redoc", "/openapi.json")
REPO_ROOT = Path(__file__).resolve().parents[2]


def client_for(**settings) -> TestClient:
    app = create_app(Settings(_env_file=None, **settings))
    app.dependency_overrides[deps.get_embedder] = lambda: FakeEmbeddingProvider()
    app.dependency_overrides[deps.get_vector_store] = lambda: FakeVectorStore([chunk("Python", 0.9)])
    app.dependency_overrides[deps.get_generator] = lambda: FakeGenerationProvider()
    app.dependency_overrides[deps.get_app_settings] = lambda: Settings(_env_file=None)
    return TestClient(app)


@pytest.mark.parametrize("route", DOCS_ROUTES)
def test_docs_routes_return_404_by_default(route):
    assert client_for().get(route).status_code == 404


@pytest.mark.parametrize("route", DOCS_ROUTES)
def test_docs_routes_return_200_when_enabled(route):
    assert client_for(enable_api_docs=True).get(route).status_code == 200


@pytest.mark.parametrize("docs", [False, True])
def test_health_and_chat_unaffected_by_docs_toggle(docs):
    client = client_for(enable_api_docs=docs)

    health = client.get("/health")
    chat = client.post("/chat", json={"question": "¿Qué stack maneja Dimitri?"})

    assert (health.status_code, health.json()) == (200, {"status": "healthy"})
    assert chat.status_code == 200
    assert set(chat.json()) >= {"answer"}


def run_entrypoint(cwd: Path, script: str, **extra_env: str) -> subprocess.CompletedProcess:
    """Import the production app in a clean interpreter: no `.env` (cwd is a temp dir), minimal env."""
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(REPO_ROOT), **extra_env}
    return subprocess.run(
        [sys.executable, "-c", script], cwd=cwd, env=env, capture_output=True, text=True, timeout=120
    )


STATUSES_SCRIPT = """
from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)
print([client.get(route).status_code for route in ("/docs", "/redoc", "/openapi.json")])
"""


def test_module_level_app_follows_environment(tmp_path):
    off = run_entrypoint(tmp_path, STATUSES_SCRIPT)
    on = run_entrypoint(tmp_path, STATUSES_SCRIPT, ENABLE_API_DOCS="true")

    assert off.returncode == 0, off.stderr
    assert off.stdout.strip() == "[404, 404, 404]"
    assert on.returncode == 0, on.stderr
    assert on.stdout.strip() == "[200, 200, 200]"


@pytest.mark.parametrize(
    ("variable", "value"),
    [("CORS_ALLOWED_ORIGINS", "https://a.com/"), ("ENABLE_API_DOCS", "maybe")],
)
def test_module_level_app_fails_to_start_on_invalid_settings(tmp_path, variable, value):
    result = run_entrypoint(tmp_path, "import app.main", **{variable: value})

    assert result.returncode != 0
    assert variable.lower() in result.stderr
