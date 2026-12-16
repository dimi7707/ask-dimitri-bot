import re
from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# An origin exactly as a browser sends it: lowercase scheme, dot-separated labels of lowercase
# letters, digits and inner hyphens, and an optional port with no leading zero. `fullmatch`, because
# `$` would let a trailing newline through. The port ceiling and the scheme defaults are checked
# separately in `_check_origin`, where they read as rules rather than as regex.
_ORIGIN = re.compile(
    r"(?P<scheme>https?)://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*"
    r"(:(?P<port>[1-9][0-9]{0,4}))?"
)
_DEFAULT_PORTS = {"http": "80", "https": "443"}


def _check_origin(origin: str) -> str:
    match = _ORIGIN.fullmatch(origin)
    if match is None:
        raise ValueError(f"{origin!r} is not an origin a browser can send (scheme://host[:port])")
    port = match.group("port")
    if port is not None and (int(port) > 65535 or port == _DEFAULT_PORTS[match.group("scheme")]):
        raise ValueError(f"{origin!r} has a port a browser never sends (above 65535 or the scheme default)")
    return origin


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Generation / embeddings (Bedrock) — swappable via env var without code changes.
    bedrock_model_id: str = "amazon.nova-micro-v1:0"
    embedding_model_id: str = "amazon.titan-embed-text-v2:0"

    # Ceiling on a single Bedrock call, applied to every client the providers build. The defaults
    # are sized for Lambda's 30 s timeout: 2 attempts x (3 s connect + 8 s read) is ~22 s worst
    # case, where botocore's own defaults (60 s read, legacy mode's 5 attempts) let one hung call
    # consume the whole budget. The tighter ceiling costs retries, which is the deliberate trade.
    # Bounded because botocore reads a timeout of 0 or None as *no timeout* — the inverse of the
    # intent here, and one `.env` typo away.
    bedrock_connect_timeout: float = Field(default=3, gt=0)
    bedrock_read_timeout: float = Field(default=8, gt=0)
    bedrock_max_attempts: int = Field(default=2, ge=1)

    # RAG retrieval tuning.
    similarity_threshold: float = 0.6
    similarity_top_k: int = 5
    include_debug_context: bool = False

    # Level of the application loggers (`app.*`) only; the root logger stays at WARNING so third-party
    # SDKs never log request bodies. Parsed by `app.core.logging_config.configure_logging`, which
    # falls back to INFO on an invalid value rather than failing a cold start over a typo.
    log_level: str = "INFO"

    # Document chunking (tokens), applied at ingestion time.
    chunk_size: int = 512
    chunk_overlap: int = 50

    # Provider selectors resolved by app/integrations/*/factory.py.
    storage_provider: str = "s3"
    embedding_provider: str = "bedrock"
    llm_provider: str = "bedrock"
    vector_store_provider: str = "pgvector"
    document_processor: str = "llamaindex"

    # Vector store. The pool defaults match Lambda, which serves one request per container at a
    # time; a runtime that handles concurrency in-process (uvicorn, provisioned concurrency) should
    # raise them via env vars rather than queueing requests behind a single connection.
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/askdimitri"
    # Bounded because SQLAlchemy reads the low end as "no limit": a `pool_size` of 0 and a
    # `max_overflow` of -1 both mean *unbounded* connections, which is the inverse of the intent
    # here and is one `.env` typo away.
    db_pool_size: int = Field(default=1, ge=1)
    db_max_overflow: int = Field(default=2, ge=0)

    # API exposure. CORS is an explicit allowlist, empty (= no CORS middleware) by default; the value
    # is a comma-separated list, so NoDecode stops pydantic-settings from JSON-decoding it first. `*`
    # is rejected on purpose: no credentials are involved, but the service is meant to name its
    # callers. The interactive docs are off unless an operator opts in, because behind the API
    # Gateway proxy they would be public.
    cors_allowed_origins: Annotated[list[str], NoDecode] = []
    enable_api_docs: bool = False

    # Object storage (S3 in prod, LocalStack locally via s3_endpoint_url).
    aws_region: str = "us-east-1"
    s3_bucket_name: str = "askdimitri-documents"
    s3_endpoint_url: str | None = None

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [entry.strip() for entry in value.split(",") if entry.strip()]
        return value

    @field_validator("cors_allowed_origins", mode="after")
    @classmethod
    def _validate_origins(cls, origins: list[str]) -> list[str]:
        return [_check_origin(origin) for origin in origins]


@lru_cache
def get_settings() -> Settings:
    return Settings()
