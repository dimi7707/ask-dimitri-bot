"""Turns provider failures into short, generic HTTP errors; the detail goes to the log only.

Every body is built from the three constants below and never from the exception, so SDK text, model
ids, connection strings and the user's question cannot reach a response by construction. The API
layer knows only the SDK-free errors in `app.integrations.errors`; providers do the translation.

The catch-all `Exception` handler is served by Starlette's `ServerErrorMiddleware`: it sends this
response and then re-raises, so the server logs the traceback a second time, and the response carries
no CORS headers because that middleware sits outside any CORS middleware. That is the behavior while
CORS is off. With CORS on, `catch_unhandled` (below) answers first from inside the CORS middleware, with
this same handler, so the response carries the CORS headers and the traceback is logged once (adb-006).
`HTTPException` and request-validation errors are served by an inner handler first and keep their
current responses.
"""

import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.integrations.errors import ProviderThrottledError, ProviderUnavailableError

logger = logging.getLogger(__name__)

THROTTLED_DETAIL = "Too many requests, please try again shortly."
UNAVAILABLE_DETAIL = "Service temporarily unavailable."
INTERNAL_ERROR_DETAIL = "Internal server error."


def _error_response(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


async def _handle_throttled(request: Request, exc: ProviderThrottledError) -> JSONResponse:
    logger.error("Provider throttled the request", exc_info=exc)
    return _error_response(429, THROTTLED_DETAIL)


async def _handle_unavailable(request: Request, exc: ProviderUnavailableError) -> JSONResponse:
    logger.error("Provider unavailable", exc_info=exc)
    return _error_response(503, UNAVAILABLE_DETAIL)


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception", exc_info=exc)
    return _error_response(500, INTERNAL_ERROR_DETAIL)


async def catch_unhandled(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Answer an unhandled exception from *inside* the CORS middleware, with the same response.

    The `Exception` handler above is served by Starlette's outermost middleware, so its response never
    passes through `CORSMiddleware` and a browser reports an opaque CORS failure instead of the 500.
    Registered before the CORS middleware, this sits inside it: the response is built here, by the same
    handler, and CORS then decorates it. Used only when CORS is on, so without CORS nothing changes.
    """
    try:
        return await call_next(request)
    except Exception as exc:
        return await _handle_unexpected(request, exc)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ProviderThrottledError, _handle_throttled)
    app.add_exception_handler(ProviderUnavailableError, _handle_unavailable)
    app.add_exception_handler(Exception, _handle_unexpected)
