"""JSON logging for the API: one object per line on stdout, with a per-request id on every record.

Three pieces, wired once by `configure_logging`:

- `request_id_var` — a `ContextVar` that only `RequestIdMiddleware` writes, so every record emitted
  while a request is handled can be stamped with the same id (read by `RequestIdFilter`).
- `JsonFormatter` — renders a record as a single JSON line. Structured values reach the line only
  through `SUMMARY_FIELD_TYPES`, an allow-list of keys and types: anything else attached via
  `extra={"fields": ...}` is dropped, so a free-text value cannot ride along by accident.
- `configure_logging` — applies `LOG_LEVEL` to the `app` loggers and pins the root at WARNING, so
  third-party SDKs (botocore logs whole request bodies at DEBUG) never emit below WARNING.

Under Lambda the runtime has already installed a handler on the root logger; the formatter and filter
are put on *that* handler, which replaces the runtime's text prefix and leaves pure JSON lines for
CloudWatch to index. Locally, with no handler present, one stdout handler is added.
"""

import json
import logging
import math
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# The only structured keys a record may carry, and the type each must have. Strings are capped so a
# slice of free text cannot pass as a `language` or `answered_by` value.
SUMMARY_FIELD_TYPES: dict[str, type] = {
    "answered_by": str,
    "language": str,
    "in_scope": bool,
    "best_score": float,
    "similarity_threshold": float,
    "latency_ms": float,
    "classifier_ms": float,
    "retrieval_ms": float,
    "generation_ms": float,
    "chunks_retrieved": int,
    "chunks_over_threshold": int,
}
MAX_STRING_FIELD_LENGTH = 16

DEFAULT_LEVEL = "INFO"
VALID_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

logger = logging.getLogger(__name__)


def _matches_type(value: object, expected: type) -> bool:
    # bool is an int subclass, so it is excluded from the numeric types explicitly.
    if expected is bool:
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False
    if expected is str:
        return isinstance(value, str) and len(value) <= MAX_STRING_FIELD_LENGTH
    if expected is float:
        # A NaN or inf would be written as a bare `NaN`/`Infinity` token, which is not valid JSON.
        return isinstance(value, (int, float)) and math.isfinite(value)
    return isinstance(value, expected)


class RequestIdFilter(logging.Filter):
    """Stamps each record with the id of the request being handled, when there is one."""

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = request_id_var.get()
        if request_id is not None:
            record.request_id = request_id
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id is not None:
            payload["request_id"] = request_id

        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            for key, value in fields.items():
                expected = SUMMARY_FIELD_TYPES.get(key)
                if expected is not None and _matches_type(value, expected):
                    payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            payload["exception"] = record.exc_text
        return json.dumps(payload, default=str)


def _resolve_level(level: str) -> tuple[int, bool]:
    """Return (numeric level, whether `level` was valid); an invalid value resolves to INFO."""
    name = level.strip().upper()
    if name in VALID_LEVELS:
        return logging.getLevelNamesMapping()[name], True
    return logging.INFO, False


def configure_logging(level: str = DEFAULT_LEVEL) -> None:
    """Apply `level` to the `app` loggers, pin the root at WARNING, and make every line JSON.

    Idempotent: a handler that already carries our formatter or filter is left alone, so a re-import
    does not duplicate output. An invalid `level` falls back to INFO and logs a warning — after the
    handler is configured, so the warning is itself a JSON line.
    """
    numeric_level, valid = _resolve_level(level)

    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    logging.getLogger("app").setLevel(numeric_level)

    if not root.handlers:
        root.addHandler(logging.StreamHandler(sys.stdout))
    for handler in root.handlers:
        if not isinstance(handler.formatter, JsonFormatter):
            handler.setFormatter(JsonFormatter())
        if not any(isinstance(existing, RequestIdFilter) for existing in handler.filters):
            handler.addFilter(RequestIdFilter())

    if not valid:
        logger.warning("invalid LOG_LEVEL %r; falling back to %s", level, DEFAULT_LEVEL)
