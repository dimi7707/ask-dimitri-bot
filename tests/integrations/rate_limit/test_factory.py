import pytest

from app.core.config import Settings
from app.integrations.rate_limit import factory
from app.integrations.rate_limit.base import RateLimitProvider


def test_the_registry_builds_the_postgres_provider_from_settings(monkeypatch):
    settings = Settings(
        _env_file=None,
        question_limit_timezone="America/Bogota",
        daily_question_limit=7,
        rate_limit_db_timeout=2,
    )
    monkeypatch.setattr(factory, "get_settings", lambda: settings)
    captured: dict = {}

    from app.integrations.rate_limit import postgres_provider

    real = postgres_provider.PostgresRateLimitProvider

    class Capturing(real):
        def __init__(self, **kwargs):
            captured.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(postgres_provider, "PostgresRateLimitProvider", Capturing)

    provider = factory.get_rate_limit_provider(settings)
    try:
        assert isinstance(provider, RateLimitProvider)
        assert captured["database_url"] == settings.database_url
        assert captured["timezone"] == "America/Bogota"
        assert captured["fallback_limit"] == 7
        assert captured["timeout"] == 2
        # The counter's own pool is fixed, not tied to DB_POOL_SIZE / DB_MAX_OVERFLOW (spec OQ-4).
        assert captured["pool_size"] == 1
        assert captured["max_overflow"] == 0
    finally:
        provider.close()


def test_an_unknown_provider_name_raises_and_lists_the_available_ones():
    settings = Settings(_env_file=None, rate_limit_provider="redis")

    with pytest.raises(ValueError, match=r"Unknown rate limit provider 'redis'. Available: postgres"):
        factory.get_rate_limit_provider(settings)
