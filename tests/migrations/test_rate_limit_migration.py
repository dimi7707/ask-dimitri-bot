"""adb-010 migration: reversible, seeded, constrained, and free of text columns.

Runs against the test database (`TEST_DATABASE_URL`, the stack `make up` starts), like the provider
suites, and skips when it is not reachable. Alembic reads `DATABASE_URL`, so the test points it there
and clears the settings cache around each run, then restores the schema to head whatever happens.
"""

import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.core.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:55432/askdimitri",
)
NEW_TABLES = {"question_limit_config", "daily_question_count"}
PREVIOUS_REVISION = "23317ecb9ea0"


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
def engine(monkeypatch):
    """An engine on the test database, with alembic pointed at it and the schema left at head."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()
    engine = create_engine(TEST_DATABASE_URL)
    try:
        command.upgrade(_alembic_config(), "head")
        yield engine
    finally:
        command.upgrade(_alembic_config(), "head")
        engine.dispose()
        get_settings.cache_clear()


def _alembic_config() -> Config:
    """Built without `alembic.ini` on purpose.

    `alembic/env.py` calls `logging.config.fileConfig` whenever the config has a file, which disables
    every existing logger, `app.*` included, for the rest of the process: the logging tests that run
    after this module would capture nothing. With no file, env.py skips it, and the one setting alembic
    needs from the ini, where the scripts live, is set directly.
    """
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return config


def _schema(engine) -> dict:
    """Tables, columns (name, type, nullability) and constraints, for an equality comparison."""
    inspector = inspect(engine)
    schema = {}
    for table in sorted(inspector.get_table_names()):
        schema[table] = {
            "columns": [
                (column["name"], str(column["type"]), column["nullable"])
                for column in inspector.get_columns(table)
            ],
            "primary_key": inspector.get_pk_constraint(table)["constrained_columns"],
            "checks": sorted((c["name"], c["sqltext"]) for c in inspector.get_check_constraints(table)),
            "foreign_keys": sorted(
                (fk["constrained_columns"][0], fk["referred_table"]) for fk in inspector.get_foreign_keys(table)
            ),
        }
    return schema


def test_the_migration_creates_both_tables(engine):
    assert NEW_TABLES <= set(inspect(engine).get_table_names())


def test_downgrade_removes_the_tables_and_a_new_upgrade_restores_the_exact_schema(engine):
    before = _schema(engine)

    command.downgrade(_alembic_config(), PREVIOUS_REVISION)
    assert not NEW_TABLES & set(inspect(engine).get_table_names())

    command.upgrade(_alembic_config(), "head")
    assert _schema(engine) == before


def test_the_cap_row_is_seeded_with_fifty(engine):
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT id, daily_limit FROM question_limit_config")).all()

    assert rows == [(True, 50)]


@pytest.fixture
def restored_config(engine):
    """Tests below write to the config table inside a rolled-back transaction, so nothing leaks."""
    return engine


def test_a_cap_of_zero_or_less_is_rejected(restored_config):
    for bad_value in (0, -5):
        with pytest.raises(IntegrityError), restored_config.begin() as connection:
            connection.execute(text("UPDATE question_limit_config SET daily_limit = :value"), {"value": bad_value})


def test_a_second_config_row_is_rejected(restored_config):
    with pytest.raises(IntegrityError), restored_config.begin() as connection:
        connection.execute(text("INSERT INTO question_limit_config (id, daily_limit) VALUES (false, 10)"))
    with pytest.raises(IntegrityError), restored_config.begin() as connection:
        connection.execute(text("INSERT INTO question_limit_config (id, daily_limit) VALUES (true, 10)"))


def test_a_negative_count_is_rejected(restored_config):
    with pytest.raises(IntegrityError), restored_config.begin() as connection:
        connection.execute(text("INSERT INTO daily_question_count (day, count) VALUES ('2026-01-01', -1)"))


def test_neither_new_table_has_a_text_column(engine):
    """AC-12: nothing here can hold a question, because no column could hold text."""
    inspector = inspect(engine)
    text_like = {"TEXT", "VARCHAR", "CHAR", "JSON", "JSONB", "BYTEA"}
    for table in NEW_TABLES:
        for column in inspector.get_columns(table):
            assert str(column["type"]).split("(")[0].upper() not in text_like, (table, column["name"])
