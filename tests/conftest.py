"""Process-wide test isolation.

Real environment variables outrank the env file in pydantic-settings, so a shell that exports either
variable below would silently flip every default-based assertion. Clearing them for every test keeps
the results independent of the machine; a test that needs a value sets it explicitly.

Deliberately built on `os.environ` and not on the `monkeypatch` fixture: an autouse fixture that
requests `monkeypatch` pulls it in ahead of every other fixture, so its `setattr` undo would then run
*after* their teardown — and a test that patches something their teardown calls (the lifespan tests
patch `deps.reset_providers`) would see its own patch still active.
"""

import os
from collections.abc import Iterator
from unittest import mock

import pytest

_EXPOSURE_VARIABLES = ("CORS_ALLOWED_ORIGINS", "ENABLE_API_DOCS")


@pytest.fixture(autouse=True)
def clean_exposure_env() -> Iterator[None]:
    with mock.patch.dict(os.environ):
        for name in _EXPOSURE_VARIABLES:
            os.environ.pop(name, None)
        yield
