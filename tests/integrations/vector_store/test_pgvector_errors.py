"""Failure translation for the vector store, tested with a session double so it needs no database.

`test_pgvector_provider.py` skips itself wholesale when Postgres is unreachable, so these live apart
and always run.
"""

from contextlib import contextmanager

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.integrations.errors import ProviderUnavailableError
from app.integrations.vector_store.pgvector_provider import PgVectorStoreProvider


class RaisingSession:
    def __init__(self, error: Exception):
        self._error = error

    def exec(self, statement):
        raise self._error

    def get(self, *args, **kwargs):
        raise self._error

    def rollback(self) -> None: ...


def _provider_failing_with(error: Exception) -> PgVectorStoreProvider:
    # create_engine is lazy: no connection is attempted until a session uses it.
    provider = PgVectorStoreProvider(database_url="postgresql+psycopg://u:p@localhost:1/none")

    @contextmanager
    def failing_session():
        yield RaisingSession(error)

    provider._session = failing_session
    return provider


def _operational_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception("connection to server failed: postgresql://u:secret@h/db"))


@pytest.mark.parametrize(
    "original",
    [_operational_error(), PoolTimeoutError("QueuePool limit of size 1 overflow 2 reached")],
    ids=["operational-error", "pool-exhausted"],
)
def test_similarity_search_translates_outages_to_unavailable(original):
    with pytest.raises(ProviderUnavailableError) as raised:
        _provider_failing_with(original).similarity_search([0.1, 0.2], top_k=3)

    assert raised.value.__cause__ is original


def test_similarity_search_does_not_translate_a_programming_error():
    with pytest.raises(ProgrammingError):
        _provider_failing_with(ProgrammingError("SELECT", {}, Exception("no such table"))).similarity_search(
            [0.1, 0.2], top_k=3
        )


def test_write_path_errors_are_not_translated():
    with pytest.raises(OperationalError):
        _provider_failing_with(_operational_error()).replace_document(
            "00000000-0000-0000-0000-000000000001", "f.pdf", "cv", "1", []
        )
