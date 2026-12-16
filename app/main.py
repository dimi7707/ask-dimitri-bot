import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mangum import Mangum

from app.api import deps
from app.api.errors import register_exception_handlers
from app.api.routes import chat, health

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


app = FastAPI(title="AskDimitri Backend", lifespan=lifespan)
register_exception_handlers(app)
app.include_router(health.router)
app.include_router(chat.router)

# Lambda opts out of the ASGI lifespan: Mangum would otherwise run startup and shutdown around every
# invocation, closing and rebuilding all providers each time and undoing the warm-environment cache.
handler = Mangum(app, lifespan="off")
