"""Process-wide logging state, restored around every test.

`app.main` configures logging when it is imported, which happens during collection — before any
fixture runs — so the root logger's level and handlers are shared by every test. A test that calls
`configure_logging` (or any test that raises a logger's level) would otherwise decide what the next
one sees.
"""

import logging

import pytest

from app.core.config import get_settings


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
