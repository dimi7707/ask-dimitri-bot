import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mangum import Mangum

from app.api import deps
from app.api.errors import catch_unhandled, register_exception_handlers
from app.api.middleware import RequestIdMiddleware
from app.api.routes import chat, health
from app.core.config import Settings, get_settings
from app.core.logging_config import configure_logging

# Configured at import because Lambda gives no earlier hook: the first log line of a cold start must
# already be JSON, and Mangum runs with the ASGI lifespan off.
configure_logging(get_settings().log_level)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Release the cached providers when the server stops.

    Startup is deliberately empty: providers are built lazily on first use, so a cold start pays
    for nothing it may never need. Shutdown must never block the process from exiting, so a failed
    release is logged and swallowed. `Exception`, not `BaseException`: a KeyboardInterrupt or
    SystemExit means stop now and passes through.
    """
    yield
    try:
        deps.reset_providers()
    except Exception:
        logger.exception("releasing cached providers at shutdown failed")


def create_app(settings: Settings) -> FastAPI:
    """Build the application. CORS and the docs URLs are fixed at construction, hence a factory."""
    docs = settings.enable_api_docs
    app = FastAPI(
        title="AskDimitri Backend",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(chat.router)

    if settings.cors_allowed_origins:
        # Order matters: the last middleware added is the outermost. The catch-all goes first so it
        # sits inside CORS and an unhandled 500 still gets CORS headers. Methods, headers and the
        # absence of credentials are fixed by the ticket (there is no login), so they are literals.
        app.middleware("http")(catch_unhandled)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
        )
    # Added last, so outermost: every log line of the request, including the one the catch-all above
    # writes for an unhandled exception, carries the request id.
    app.add_middleware(RequestIdMiddleware)
    return app


app = create_app(get_settings())

# Lambda opts out of the ASGI lifespan: Mangum would otherwise run startup and shutdown around every
# invocation, closing and rebuilding all providers each time and undoing the warm-environment cache.
handler = Mangum(app, lifespan="off")
