from collections.abc import Callable

from app.core.config import Settings, get_settings
from app.integrations._registry import resolve_provider
from app.integrations.rate_limit.base import RateLimitProvider


def _build_postgres_provider() -> RateLimitProvider:
    from app.integrations.rate_limit.postgres_provider import PostgresRateLimitProvider

    settings = get_settings()
    # The pool is deliberately not DB_POOL_SIZE / DB_MAX_OVERFLOW: one counter statement is a few
    # milliseconds, so a single connection serves it, and the cost to Aurora is exactly one extra
    # connection per warm container rather than a figure that grows with a tuning knob.
    return PostgresRateLimitProvider(
        database_url=settings.database_url,
        timezone=settings.question_limit_timezone,
        fallback_limit=settings.daily_question_limit,
        timeout=settings.rate_limit_db_timeout,
        pool_size=1,
        max_overflow=0,
    )


PROVIDERS: dict[str, Callable[[], RateLimitProvider]] = {
    "postgres": _build_postgres_provider,
}


def get_rate_limit_provider(settings: Settings | None = None) -> RateLimitProvider:
    """Deliberately uncached, like the other factories: `Settings` is unhashable, so reuse is the job
    of `app.api.deps.get_rate_limiter`, which takes no arguments.
    """
    settings = settings or get_settings()
    return resolve_provider("rate limit", settings.rate_limit_provider, PROVIDERS)
