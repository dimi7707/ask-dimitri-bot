"""ASGI middleware that gives every HTTP request an id for the log lines it produces."""

import uuid

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.logging_config import request_id_var


class RequestIdMiddleware:
    """Sets `request_id_var` for the duration of one HTTP request.

    Pure ASGI rather than `BaseHTTPMiddleware`, which runs the app in a separate task and has
    known contextvar pitfalls. Under Lambda, Mangum puts the invocation context in
    `scope["aws.context"]`; its `aws_request_id` is used so the log lines join CloudWatch's own
    request records. Anywhere else (local, tests) a fresh uuid4 hex is used.

    The id is never written to the response: the HTTP contract does not change.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        aws_context = scope.get("aws.context")
        request_id = getattr(aws_context, "aws_request_id", None) or uuid.uuid4().hex
        token = request_id_var.set(str(request_id))
        try:
            await self.app(scope, receive, send)
        finally:
            request_id_var.reset(token)
