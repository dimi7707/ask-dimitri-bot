"""Process-wide test isolation: the environment and the logging state.

Environment. Real environment variables outrank the env file in pydantic-settings, so a shell that
exports either variable below would silently flip every default-based assertion. Clearing them for
every test keeps the results independent of the machine; a test that needs a value sets it
explicitly. This fixture is deliberately built on `os.environ` and not on the `monkeypatch` fixture:
an autouse fixture that requests `monkeypatch` pulls it in ahead of every other fixture, so its
`setattr` undo would then run *after* their teardown — and a test that patches something their
teardown calls (the lifespan tests patch `deps.reset_providers`) would see its own patch still active.

Logging. `app.main` configures logging when it is imported, which happens during collection — before
any fixture runs — so the root logger's level and handlers are shared by every test. A test that
calls `configure_logging` (or any test that raises a logger's level) would otherwise decide what the
next one sees.
"""

import logging
import os
from collections.abc import Iterator
from unittest import mock

import pytest

from app.core.config import get_settings

_EXPOSURE_VARIABLES = ("CORS_ALLOWED_ORIGINS", "ENABLE_API_DOCS")


@pytest.fixture(autouse=True)
def clean_exposure_env() -> Iterator[None]:
    with mock.patch.dict(os.environ):
        for name in _EXPOSURE_VARIABLES:
            os.environ.pop(name, None)
        yield


@pytest.fixture(autouse=True)
def isolate_logging_state():
    root = logging.getLogger()
    app_logger = logging.getLogger("app")
    saved_levels = (root.level, app_logger.level)
    saved_handlers = [(h, h.formatter, list(h.filters)) for h in root.handlers]
    get_settings.cache_clear()

    yield

    root.setLevel(saved_levels[0])
    app_logger.setLevel(saved_levels[1])
    for handler in list(root.handlers):
        if handler not in [saved[0] for saved in saved_handlers]:
            root.removeHandler(handler)
    for handler, formatter, filters in saved_handlers:
        handler.setFormatter(formatter)
        handler.filters[:] = filters
    get_settings.cache_clear()
