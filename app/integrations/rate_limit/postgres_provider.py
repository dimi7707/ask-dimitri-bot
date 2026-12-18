import math
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Integer, create_engine, func, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.integrations.errors import ProviderUnavailableError
from app.integrations.rate_limit.base import QuotaDecision
from app.models.rate_limit import DailyQuestionCount, QuestionLimitConfig


def _utc_now() -> datetime:
    return datetime.now(UTC)


def seconds_until_next_midnight(now: datetime, zone: ZoneInfo) -> int:
    """Whole seconds from `now` to the start of the next calendar day in `zone`, at least 1.

    Both ends are converted to UTC before subtracting: two aware datetimes that share a `ZoneInfo`
    subtract as wall-clock times, which is an hour wrong across a DST change. Where DST begins at
    midnight the local midnight does not exist; `zoneinfo` resolves it with the offset from before
    the gap, which lands on the first instant that does exist (01:00 local).
    """
    next_day = now.astimezone(zone).date() + timedelta(days=1)
    next_midnight = datetime.combine(next_day, time.min, tzinfo=zone)
    return max(1, math.ceil((next_midnight.astimezone(UTC) - now.astimezone(UTC)).total_seconds()))


class PostgresRateLimitProvider:
    def __init__(
        self,
        database_url: str,
        *,
        timezone: str = "UTC",
        fallback_limit: int = 50,
        timeout: float = 3,
        pool_size: int = 1,
        max_overflow: int = 0,
        clock: Callable[[], datetime] = _utc_now,
    ):
        """One engine of its own, bounded in every phase by `timeout`.

        The defaults describe Lambda: a single pooled connection and no overflow, because one counter
        statement is a few milliseconds and one request runs per container at a time. `clock` is
        injectable so a day boundary is a test input, not a `sleep`. `timeout` bounds the three places
        a request could otherwise wait on a database that stopped answering:

        - `pool_timeout` — waiting for the pooled connection;
        - libpq `connect_timeout` — connecting (whole seconds, so rounded up);
        - `statement_timeout` — running the statement, enforced by the *server*; and
          `tcp_user_timeout` — the same bound enforced by the *client's* kernel, because the server
          cannot cancel anything when packets never reach it, which is exactly a frozen Lambda's
          stale pooled connection. (Linux only; elsewhere it is a no-op and only the server bound
          applies.)
        """
        self._zone = ZoneInfo(timezone)
        self._fallback_limit = fallback_limit
        self._clock = clock
        timeout_ms = math.ceil(timeout * 1000)
        self._engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=timeout,
            connect_args={
                "connect_timeout": math.ceil(timeout),
                "options": f"-c statement_timeout={timeout_ms}",
                "tcp_user_timeout": timeout_ms,
            },
        )

    def close(self) -> None:
        """Dispose the engine, releasing its pooled connection now instead of at GC time."""
        self._engine.dispose()

    def consume_daily_question(self) -> QuotaDecision:
        """Admit one question, or refuse it, with one statement that both reads the cap and counts.

        A row comes back only when the day's count was below the cap, so no row means refused and the
        count was not touched. The first insert of a day needs no guard: the cap is at least 1.
        Under READ COMMITTED a concurrent updater waits on the row lock and re-evaluates the `WHERE`
        against the latest row, which is what keeps the cap from being exceeded.
        """
        now = self._clock()
        today: date = now.astimezone(self._zone).date()
        cap_in_force = func.coalesce(
            select(QuestionLimitConfig.daily_limit).scalar_subquery(),
            literal(self._fallback_limit, Integer),
        )
        statement = (
            pg_insert(DailyQuestionCount)
            .values(day=today, count=1)
            .on_conflict_do_update(
                index_elements=[DailyQuestionCount.day],
                set_={"count": DailyQuestionCount.count + 1},
                where=DailyQuestionCount.count < cap_in_force,
            )
            .returning(DailyQuestionCount.count)
        )

        # Only an outage is translated; anything else, a missing table included, propagates as itself
        # and the caller's fail-open treats it like any other failure.
        try:
            with self._engine.begin() as connection:
                admitted = connection.execute(statement).first() is not None
        except (OperationalError, PoolTimeoutError) as exc:
            raise ProviderUnavailableError("Rate limit store query failed") from exc

        return QuotaDecision(allowed=admitted, retry_after_seconds=seconds_until_next_midnight(now, self._zone))
