"""The daily limiter against a real Postgres: the statement that is the whole limiter, and its bounds.

Skips like the other provider suites when the test database is not reachable (CI fails on skips).
Every test starts from an empty counter table and the seeded cap row, and restores both afterwards.
"""

import os
import threading
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, event, text

from app.integrations.errors import ProviderUnavailableError
from app.integrations.lifecycle import Closeable
from app.integrations.rate_limit import postgres_provider
from app.integrations.rate_limit.base import RateLimitProvider
from app.integrations.rate_limit.postgres_provider import PostgresRateLimitProvider, seconds_until_next_midnight

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:55432/askdimitri",
)
NOON_UTC = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


def _database_reachable(url: str) -> bool:
    try:
        with create_engine(url).connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _database_reachable(TEST_DATABASE_URL),
    reason=f"Postgres test database not reachable at {TEST_DATABASE_URL!r}. Start it with `make up`.",
)


@pytest.fixture
def admin():
    """A plain engine for arranging and inspecting state; leaves the cap at the seeded 50."""
    engine = create_engine(TEST_DATABASE_URL)

    def reset() -> None:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM daily_question_count"))
            connection.execute(text("DELETE FROM question_limit_config"))
            connection.execute(text("INSERT INTO question_limit_config (id, daily_limit) VALUES (true, 50)"))

    reset()
    yield engine
    reset()
    engine.dispose()


def _set_cap(admin, value: int) -> None:
    with admin.begin() as connection:
        connection.execute(text("UPDATE question_limit_config SET daily_limit = :value"), {"value": value})


def _stored_count(admin, day: str = "2026-06-15") -> int | None:
    with admin.connect() as connection:
        return connection.execute(
            text("SELECT count FROM daily_question_count WHERE day = :day"), {"day": day}
        ).scalar()


@pytest.fixture
def make_provider():
    built: list[PostgresRateLimitProvider] = []

    def build(**overrides) -> PostgresRateLimitProvider:
        options = {"clock": lambda: NOON_UTC} | overrides
        provider = PostgresRateLimitProvider(TEST_DATABASE_URL, **options)
        built.append(provider)
        return provider

    yield build
    for provider in built:
        provider.close()


def test_the_provider_satisfies_the_protocol_and_the_release_contract(make_provider, admin):
    provider = make_provider()

    assert isinstance(provider, RateLimitProvider)
    assert isinstance(provider, Closeable)


# --- AC-1, AC-3: the L-th question is admitted, the next is not ---------------------------------


def test_the_last_question_of_the_cap_is_admitted_and_the_next_is_refused(make_provider, admin):
    _set_cap(admin, 3)
    provider = make_provider()

    decisions = [provider.consume_daily_question().allowed for _ in range(4)]

    assert decisions == [True, True, True, False]
    assert _stored_count(admin) == 3


# --- AC-2: the cap holds under concurrency ------------------------------------------------------


def test_twenty_concurrent_requests_against_a_cap_of_five_admit_exactly_five(make_provider, admin):
    _set_cap(admin, 5)
    # A pool as large as the thread count, so the threads genuinely overlap on the database; with the
    # production pool of one they would queue in the client and serialise the race away.
    provider = make_provider(pool_size=20)
    barrier = threading.Barrier(20)
    results: list[bool] = []
    errors: list[BaseException] = []

    def ask() -> None:
        try:
            barrier.wait()
            results.append(provider.consume_daily_question().allowed)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=ask) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert results.count(True) == 5
    assert results.count(False) == 15
    assert _stored_count(admin) == 5


def test_one_call_runs_exactly_one_sql_statement(make_provider, admin):
    """A read followed by a write would reopen the race the single statement closes."""
    provider = make_provider()
    provider.consume_daily_question()  # warm up: the dialect's own first-connect statements are not ours

    statements: list[str] = []
    event.listen(
        provider._engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: statements.append(statement)
    )
    provider.consume_daily_question()

    assert len(statements) == 1


# --- AC-6, AC-8: refusals do not count; the cap is read on every call ---------------------------


def test_fifty_refusals_leave_the_count_where_it_was_and_raising_the_cap_admits_exactly_one_more(
    make_provider, admin
):
    _set_cap(admin, 2)
    provider = make_provider()
    for _ in range(2):
        provider.consume_daily_question()

    refusals = [provider.consume_daily_question().allowed for _ in range(50)]
    assert refusals == [False] * 50
    assert _stored_count(admin) == 2

    _set_cap(admin, 3)
    assert [provider.consume_daily_question().allowed for _ in range(3)] == [True, False, False]
    assert _stored_count(admin) == 3


def test_lowering_the_cap_to_the_current_count_refuses_the_next_call(make_provider, admin):
    _set_cap(admin, 10)
    provider = make_provider()
    for _ in range(4):
        provider.consume_daily_question()

    _set_cap(admin, 4)

    assert provider.consume_daily_question().allowed is False
    assert _stored_count(admin) == 4


# --- AC-9: the env-var fallback applies only when the row is absent -----------------------------


def test_with_the_cap_row_deleted_the_fallback_limit_applies(make_provider, admin):
    with admin.begin() as connection:
        connection.execute(text("DELETE FROM question_limit_config"))
    provider = make_provider(fallback_limit=2)

    assert [provider.consume_daily_question().allowed for _ in range(3)] == [True, True, False]


def test_a_present_cap_row_wins_over_the_fallback(make_provider, admin):
    _set_cap(admin, 1)
    provider = make_provider(fallback_limit=99)

    assert [provider.consume_daily_question().allowed for _ in range(2)] == [True, False]


# --- AC-7: the count restarts when the day changes in the configured zone -----------------------


def test_the_count_restarts_at_local_midnight_in_the_configured_zone(make_provider, admin):
    _set_cap(admin, 1)
    now = [datetime(2026, 6, 15, 4, 59, tzinfo=UTC)]  # 23:59 on the 14th in Bogota (UTC-5)
    provider = make_provider(timezone="America/Bogota", clock=lambda: now[0])

    assert provider.consume_daily_question().allowed is True
    assert provider.consume_daily_question().allowed is False

    now[0] = datetime(2026, 6, 15, 5, 0, tzinfo=UTC)  # midnight in Bogota: a new day, still the 14th in UTC
    assert provider.consume_daily_question().allowed is True
    assert _stored_count(admin, "2026-06-14") == 1
    assert _stored_count(admin, "2026-06-15") == 1


# --- AC-3: Retry-After is the seconds to the next local midnight --------------------------------


@pytest.mark.parametrize(
    ("now", "zone", "expected"),
    [
        (datetime(2026, 6, 1, 23, 59, 30, tzinfo=UTC), "UTC", 30),
        (datetime(2026, 6, 2, 0, 0, 0, tzinfo=UTC), "UTC", 86_400),
        (datetime(2026, 6, 2, 23, 59, 59, 500_000, tzinfo=UTC), "UTC", 1),
        # DST ends on 2026-11-01: that New York day is 25 hours long, the longest a day gets.
        (datetime(2026, 11, 1, 4, 0, tzinfo=UTC), "America/New_York", 90_000),
        # DST begins at midnight in Havana on 2026-03-08: 00:00 does not exist, the day starts at 01:00.
        (datetime(2026, 3, 7, 17, 0, tzinfo=UTC), "America/Havana", 43_200),
    ],
)
def test_seconds_until_next_midnight(now, zone, expected):
    seconds = seconds_until_next_midnight(now, ZoneInfo(zone))

    assert seconds == expected
    assert 1 <= seconds <= 90_000


def test_a_decision_carries_the_seconds_to_the_next_midnight(make_provider, admin):
    provider = make_provider(clock=lambda: datetime(2026, 6, 15, 23, 59, 30, tzinfo=UTC))

    assert provider.consume_daily_question().retry_after_seconds == 30


# --- AC-10: a database that stops answering costs a bounded wait, not a hang --------------------


def test_a_locked_counter_table_makes_the_call_fail_within_the_timeout(make_provider, admin):
    holder = admin.connect()
    holder.execute(text("BEGIN"))
    holder.execute(text("LOCK TABLE daily_question_count IN ACCESS EXCLUSIVE MODE"))
    try:
        provider = make_provider(timeout=0.5)
        started = time.monotonic()
        with pytest.raises(ProviderUnavailableError):
            provider.consume_daily_question()
        assert time.monotonic() - started < 2
    finally:
        holder.execute(text("ROLLBACK"))
        holder.close()


def test_an_unreachable_database_makes_the_call_fail_within_the_connect_timeout():
    # A non-routable address: the connect either hangs until `connect_timeout` or is refused at once.
    provider = PostgresRateLimitProvider(
        "postgresql+psycopg://postgres:postgres@10.255.255.1:5432/askdimitri", timeout=0.5
    )
    try:
        started = time.monotonic()
        with pytest.raises(ProviderUnavailableError):
            provider.consume_daily_question()
        assert time.monotonic() - started < 3
    finally:
        provider.close()


def test_the_engine_is_bounded_in_every_phase_by_the_timeout(monkeypatch):
    """The stale-connection case cannot be reproduced in a test; what can be pinned is the wiring."""
    captured: dict = {}

    def capture(url, **kwargs):
        captured.update(kwargs)
        return create_engine(TEST_DATABASE_URL)

    monkeypatch.setattr(postgres_provider, "create_engine", capture)
    PostgresRateLimitProvider(TEST_DATABASE_URL, timeout=2.5, pool_size=1, max_overflow=0).close()

    assert captured["pool_timeout"] == 2.5
    assert captured["pool_size"] == 1
    assert captured["max_overflow"] == 0
    assert captured["pool_pre_ping"] is True
    assert captured["connect_args"] == {
        "connect_timeout": 3,  # whole seconds for libpq, rounded up
        "options": "-c statement_timeout=2500",
        "tcp_user_timeout": 2500,
    }
