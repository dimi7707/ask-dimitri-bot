from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_defaults_match_spec_values():
    settings = Settings(_env_file=None)

    assert settings.bedrock_model_id == "amazon.nova-micro-v1:0"
    assert settings.embedding_model_id == "amazon.titan-embed-text-v2:0"
    assert settings.similarity_threshold == 0.6
    assert settings.include_debug_context is False
    assert settings.chunk_size == 512
    assert settings.chunk_overlap == 50
    # Lambda serves one request per container at a time; the overflow is headroom, not concurrency.
    assert settings.db_pool_size == 1
    assert settings.db_max_overflow == 2
    # 2 attempts x (3 s connect + 8 s read) is ~22 s worst case, inside Lambda's 30 s timeout.
    assert settings.bedrock_connect_timeout == 3
    assert settings.bedrock_read_timeout == 8
    assert settings.bedrock_max_attempts == 2


def test_settings_defaults_select_current_providers():
    settings = Settings(_env_file=None)

    assert settings.storage_provider == "s3"
    assert settings.embedding_provider == "bedrock"
    assert settings.llm_provider == "bedrock"
    assert settings.vector_store_provider == "pgvector"
    assert settings.document_processor == "llamaindex"


def test_settings_honors_environment_variable_overrides(monkeypatch):
    monkeypatch.setenv("SIMILARITY_THRESHOLD", "0.75")
    monkeypatch.setenv("INCLUDE_DEBUG_CONTEXT", "true")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "anthropic.claude-haiku-v1")
    monkeypatch.setenv("DB_POOL_SIZE", "5")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "10")

    settings = Settings(_env_file=None)

    assert settings.similarity_threshold == 0.75
    assert settings.include_debug_context is True
    assert settings.bedrock_model_id == "anthropic.claude-haiku-v1"
    assert settings.db_pool_size == 5
    assert settings.db_max_overflow == 10


@pytest.mark.parametrize(
    ("variable", "value"),
    [("DB_POOL_SIZE", "0"), ("DB_MAX_OVERFLOW", "-1")],
)
def test_settings_rejects_pool_values_sqlalchemy_reads_as_unbounded(monkeypatch, variable, value):
    """SQLAlchemy treats pool_size=0 and max_overflow=-1 as *no limit* — the inverse of the intent."""
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_honors_bedrock_call_ceiling_overrides(monkeypatch):
    """The ceiling has to be tunable per runtime: the defaults are sized for Lambda's 30 s budget,
    and a batch job or a provisioned-concurrency runtime has a different one."""
    monkeypatch.setenv("BEDROCK_CONNECT_TIMEOUT", "5")
    monkeypatch.setenv("BEDROCK_READ_TIMEOUT", "20")
    monkeypatch.setenv("BEDROCK_MAX_ATTEMPTS", "4")

    settings = Settings(_env_file=None)

    assert settings.bedrock_connect_timeout == 5
    assert settings.bedrock_read_timeout == 20
    assert settings.bedrock_max_attempts == 4


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("BEDROCK_CONNECT_TIMEOUT", "0"),
        ("BEDROCK_CONNECT_TIMEOUT", "-1"),
        ("BEDROCK_READ_TIMEOUT", "0"),
        ("BEDROCK_READ_TIMEOUT", "-1"),
        ("BEDROCK_MAX_ATTEMPTS", "0"),
    ],
)
def test_settings_rejects_values_that_remove_the_bedrock_ceiling(monkeypatch, variable, value):
    """botocore reads a timeout of 0 as *no timeout*, so accepting it would silently remove the
    ceiling rather than tighten it — and a 0 attempt count would make no call at all. Validation
    runs before any provider is built, which is what makes this the chokepoint."""
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


# --- API exposure: CORS origins and the docs switch (adb-006) -----------------------------------

REJECTED_ORIGINS = [
    "*",
    "https://a.com,*",
    "site.com",
    "https://a.com/",
    "https://a.com/x",
    "ftp://a.com",
    "https://a.com?x=1",
    "https://user@a.com",
    "https://A.COM",
    "https://a.com:abc",
    "https://a.com:443",
    "http://a.com:80",
    "https://a.com:70000",
    "https://a.com:08080",
    "https://a.com:65536",
    "https://a.com:0",
    "http://[::1]:4321",
    "https://-",
    "http://.",
    "https://a..b",
    "https://-a.com",
]


def test_cors_and_docs_defaults_are_off():
    settings = Settings(_env_file=None)

    assert settings.cors_allowed_origins == []
    assert settings.enable_api_docs is False


def test_cors_origins_parsed_from_env_csv(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://a.com, http://localhost:4321")

    settings = Settings(_env_file=None)

    assert settings.cors_allowed_origins == ["https://a.com", "http://localhost:4321"]


def test_cors_origins_ignore_empty_entries(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://a.com,,http://localhost:4321,")
    assert Settings(_env_file=None).cors_allowed_origins == ["https://a.com", "http://localhost:4321"]

    for blank in ("", " , "):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", blank)
        assert Settings(_env_file=None).cors_allowed_origins == []


@pytest.mark.parametrize("value", REJECTED_ORIGINS)
def test_cors_origins_reject_wildcard_and_unmatchable(monkeypatch, value):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", value)

    with pytest.raises(ValidationError, match="cors_allowed_origins"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost:4321",
        "https://a.com",
        "https://a.com:8443",
        "http://127.0.0.1:3000",
        "http://a.com:1",
        "http://a.com:65535",
    ],
)
def test_cors_origins_accept_valid_origins(monkeypatch, value):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", value)

    assert Settings(_env_file=None).cors_allowed_origins == [value]


def test_cors_origins_validate_a_list_passed_directly():
    with pytest.raises(ValidationError, match="cors_allowed_origins"):
        Settings(_env_file=None, cors_allowed_origins=["https://a.com/"])


def test_enable_api_docs_reads_env_bool(monkeypatch):
    monkeypatch.setenv("ENABLE_API_DOCS", "true")

    assert Settings(_env_file=None).enable_api_docs is True


@pytest.mark.parametrize("value", ["", "maybe"])
def test_enable_api_docs_rejects_invalid_value(monkeypatch, value):
    monkeypatch.setenv("ENABLE_API_DOCS", value)

    with pytest.raises(ValidationError, match="enable_api_docs"):
        Settings(_env_file=None)


def test_env_example_loads_and_enables_docs_and_the_local_astro_origin():
    """The template is copied to `.env` by every developer, so it must always be a valid configuration."""
    template = Path(__file__).resolve().parents[2] / ".env.example"

    settings = Settings(_env_file=template)

    assert settings.enable_api_docs is True
    assert settings.cors_allowed_origins == ["http://localhost:4321"]


def test_log_level_defaults_to_info_and_reads_env(monkeypatch):
    assert Settings(_env_file=None).log_level == "INFO"

    monkeypatch.setenv("LOG_LEVEL", "debug")

    assert Settings(_env_file=None).log_level == "debug"


# --- adb-010: the daily question limit ----------------------------------------------------------


def test_rate_limit_settings_defaults():
    settings = Settings(_env_file=None)

    assert settings.daily_question_limit == 50
    assert settings.question_limit_timezone == "UTC"
    assert settings.rate_limit_provider == "postgres"
    assert settings.rate_limit_db_timeout == 3


def test_rate_limit_settings_honor_environment_overrides(monkeypatch):
    monkeypatch.setenv("DAILY_QUESTION_LIMIT", "120")
    monkeypatch.setenv("QUESTION_LIMIT_TIMEZONE", "America/Bogota")
    monkeypatch.setenv("RATE_LIMIT_DB_TIMEOUT", "0.5")

    settings = Settings(_env_file=None)

    assert settings.daily_question_limit == 120
    assert settings.question_limit_timezone == "America/Bogota"
    assert settings.rate_limit_db_timeout == 0.5


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5"])
def test_daily_question_limit_rejects_values_below_one_or_not_integers(monkeypatch, value):
    monkeypatch.setenv("DAILY_QUESTION_LIMIT", value)

    with pytest.raises(ValidationError, match="daily_question_limit"):
        Settings(_env_file=None)


# `America` is a directory in the zone database: ZoneInfo raises IsADirectoryError (an OSError) for
# it, which is neither of the two errors one would think to catch.
@pytest.mark.parametrize("value", ["Nowhere/Land", "", "America", "../etc/passwd"])
def test_question_limit_timezone_rejects_names_that_are_not_zones(monkeypatch, value):
    monkeypatch.setenv("QUESTION_LIMIT_TIMEZONE", value)

    with pytest.raises(ValidationError, match="question_limit_timezone"):
        Settings(_env_file=None)


@pytest.mark.parametrize("value", ["0", "0.05", "11", "-1", "inf", "nan"])
def test_rate_limit_db_timeout_rejects_values_outside_the_bound(monkeypatch, value):
    monkeypatch.setenv("RATE_LIMIT_DB_TIMEOUT", value)

    with pytest.raises(ValidationError, match="rate_limit_db_timeout"):
        Settings(_env_file=None)


def test_the_migration_seed_equals_the_settings_default():
    """Two literals 50 that must not drift: the one the migration inserts and the env-var default.

    The migration cannot read the setting (it runs outside the Lambda), so this test is what keeps
    the fallback and the seeded cap the same number. Runtime edits of the row are unaffected.
    """
    import importlib.util

    (path,) = Path(__file__).resolve().parents[2].glob("alembic/versions/*_create_rate_limit_tables.py")
    spec = importlib.util.spec_from_file_location("rate_limit_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.SEEDED_DAILY_LIMIT == Settings.model_fields["daily_question_limit"].default
