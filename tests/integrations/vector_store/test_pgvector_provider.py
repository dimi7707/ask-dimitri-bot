import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from app.integrations.vector_store.base import EmbeddedChunk
from app.models.documents import EMBEDDING_DIMENSIONS

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:55432/askdimitri",
)


def _database_reachable(url: str) -> bool:
    try:
        engine = create_engine(url)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _database_reachable(TEST_DATABASE_URL),
    reason=(
        "Postgres+pgvector test database not reachable at "
        f"{TEST_DATABASE_URL!r}. Start it (see design.md) or run `make dev`."
    ),
)


def _vector(*leading_values: float) -> list[float]:
    """Pad a few meaningful dimensions out to the real 1024-dim embedding width.

    Cosine similarity is unaffected by the trailing zeros since they're
    identical (zero) on both sides of every comparison in these tests.
    """
    return list(leading_values) + [0.0] * (EMBEDDING_DIMENSIONS - len(leading_values))


@pytest.fixture
def provider():
    from app.integrations.vector_store.pgvector_provider import PgVectorStoreProvider

    provider = PgVectorStoreProvider(database_url=TEST_DATABASE_URL)
    yield provider

    engine = create_engine(TEST_DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE document_chunks, documents CASCADE"))


def test_upsert_document_then_chunks_makes_them_searchable(provider):
    document_id = str(uuid.uuid4())
    provider.upsert_document(document_id, filename="cv.pdf", doc_type="cv", version="v1")
    provider.upsert_chunks(
        document_id,
        [EmbeddedChunk(chunk_text="Dimitri trabaja con Python", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0)],
    )

    results = provider.similarity_search(query_embedding=_vector(1.0, 0.0, 0.0), top_k=5)

    assert len(results) == 1
    assert results[0].chunk_text == "Dimitri trabaja con Python"
    assert results[0].document_id == document_id
    assert results[0].score == pytest.approx(1.0)


def test_similarity_search_ranks_closer_vectors_first(provider):
    document_id = str(uuid.uuid4())
    provider.upsert_document(document_id, filename="cv.pdf", doc_type="cv", version="v1")
    provider.upsert_chunks(
        document_id,
        [
            EmbeddedChunk(chunk_text="closer chunk", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0),
            EmbeddedChunk(chunk_text="farther chunk", embedding=_vector(0.0, 1.0, 0.0), chunk_index=1),
        ],
    )

    results = provider.similarity_search(query_embedding=_vector(0.9, 0.1, 0.0), top_k=5)

    assert [chunk.chunk_text for chunk in results] == ["closer chunk", "farther chunk"]


def test_similarity_search_respects_top_k(provider):
    document_id = str(uuid.uuid4())
    provider.upsert_document(document_id, filename="cv.pdf", doc_type="cv", version="v1")
    provider.upsert_chunks(
        document_id,
        [
            EmbeddedChunk(chunk_text="chunk one", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0),
            EmbeddedChunk(chunk_text="chunk two", embedding=_vector(0.9, 0.1, 0.0), chunk_index=1),
            EmbeddedChunk(chunk_text="chunk three", embedding=_vector(0.8, 0.2, 0.0), chunk_index=2),
        ],
    )

    results = provider.similarity_search(query_embedding=_vector(1.0, 0.0, 0.0), top_k=2)

    assert len(results) == 2


def test_delete_by_document_id_removes_only_that_documents_chunks(provider):
    document_a = str(uuid.uuid4())
    document_b = str(uuid.uuid4())
    provider.upsert_document(document_a, filename="a.pdf", doc_type="cv", version="v1")
    provider.upsert_document(document_b, filename="b.pdf", doc_type="cv", version="v1")
    provider.upsert_chunks(
        document_a, [EmbeddedChunk(chunk_text="from a", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0)]
    )
    provider.upsert_chunks(
        document_b, [EmbeddedChunk(chunk_text="from b", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0)]
    )

    provider.delete_by_document_id(document_a)
    results = provider.similarity_search(query_embedding=_vector(1.0, 0.0, 0.0), top_k=10)

    assert [chunk.chunk_text for chunk in results] == ["from b"]


def test_upsert_chunks_reindex_replaces_prior_chunks_for_the_same_document(provider):
    document_id = str(uuid.uuid4())
    provider.upsert_document(document_id, filename="cv.pdf", doc_type="cv", version="v1")
    provider.upsert_chunks(
        document_id, [EmbeddedChunk(chunk_text="old chunk", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0)]
    )

    provider.upsert_chunks(
        document_id, [EmbeddedChunk(chunk_text="new chunk", embedding=_vector(1.0, 0.0, 0.0), chunk_index=0)]
    )
    results = provider.similarity_search(query_embedding=_vector(1.0, 0.0, 0.0), top_k=10)

    assert [chunk.chunk_text for chunk in results] == ["new chunk"]


# --- replace_document: atomic replacement of one document (adb-008) ---------------------------------


def _chunk(text_value: str, *leading: float, index: int = 0) -> EmbeddedChunk:
    return EmbeddedChunk(chunk_text=text_value, embedding=_vector(*leading), chunk_index=index)


def _stored_chunk_texts(document_id: str) -> list[str]:
    engine = create_engine(TEST_DATABASE_URL)
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT chunk_text FROM document_chunks WHERE document_id = :id ORDER BY chunk_index"),
            {"id": document_id},
        )
        return [row[0] for row in rows]


def _registry_row(document_id: str):
    engine = create_engine(TEST_DATABASE_URL)
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT filename, doc_type, version, ingested_at FROM documents WHERE id = :id"),
            {"id": document_id},
        ).first()


def test_replace_document_registers_the_document_and_makes_chunks_searchable(provider):
    document_id = str(uuid.uuid4())

    provider.replace_document(
        document_id,
        filename="cv.pdf",
        doc_type="cv",
        version="v1",
        chunks=[_chunk("Dimitri trabaja con Python", 1.0, 0.0, 0.0)],
    )

    results = provider.similarity_search(query_embedding=_vector(1.0, 0.0, 0.0), top_k=5)
    assert [(chunk.chunk_text, chunk.document_id) for chunk in results] == [
        ("Dimitri trabaja con Python",
         document_id)
    ]
    row = _registry_row(document_id)
    assert (row.filename, row.doc_type, row.version) == ("cv.pdf", "cv", "v1")


def test_replace_document_twice_leaves_only_the_second_runs_chunks(provider):
    document_id = str(uuid.uuid4())
    provider.replace_document(
        document_id, "cv.pdf", "cv", "v1", [_chunk("old one", 1.0, index=0), _chunk("old two", 1.0, index=1)]
    )

    provider.replace_document(document_id, "cv.pdf", "cv", "v2", [_chunk("new one", 1.0, index=0)])

    assert _stored_chunk_texts(document_id) == ["new one"]
    assert _registry_row(document_id).version == "v2"


def test_replace_document_leaves_other_documents_untouched(provider):
    document_a, document_b = str(uuid.uuid4()), str(uuid.uuid4())
    provider.replace_document(document_a, "a.pdf", "cv", "v1", [_chunk("from a", 1.0)])
    provider.replace_document(document_b, "b.pdf", "cv", "v1", [_chunk("from b", 1.0)])

    provider.replace_document(document_a, "a.pdf", "cv", "v2", [_chunk("from a again", 1.0)])

    assert _stored_chunk_texts(document_a) == ["from a again"]
    assert _stored_chunk_texts(document_b) == ["from b"]


def test_replace_document_failure_keeps_previous_registry_row_and_chunks(provider):
    document_id = str(uuid.uuid4())
    provider.replace_document(document_id, "cv.pdf", "cv", "v1", [_chunk("old chunk", 1.0)])
    before = _registry_row(document_id)

    # The second chunk violates NOT NULL, so the database rejects it at flush — after the registry
    # upsert, the delete and the first insert have already run inside the transaction.
    broken = EmbeddedChunk(chunk_text=None, embedding=_vector(1.0), chunk_index=1)
    with pytest.raises(Exception):
        provider.replace_document(
            document_id, "renamed.pdf", "intereses", "v2", [_chunk("new chunk", 1.0, index=0), broken]
        )

    assert _stored_chunk_texts(document_id) == ["old chunk"]
    assert tuple(_registry_row(document_id)) == tuple(before)


def test_replace_document_failure_in_the_delete_step_keeps_previous_state(provider, monkeypatch):
    from sqlalchemy.orm import Session as SqlAlchemySession
    from sqlalchemy.sql.dml import Delete

    document_id = str(uuid.uuid4())
    provider.replace_document(document_id, "cv.pdf", "cv", "v1", [_chunk("old chunk", 1.0)])
    before = _registry_row(document_id)

    real_execute = SqlAlchemySession.execute

    def execute_failing_on_delete(self, statement, *args, **kwargs):
        if isinstance(statement, Delete):
            raise RuntimeError("injected failure in the delete step")
        return real_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemySession, "execute", execute_failing_on_delete)

    with pytest.raises(RuntimeError, match="injected"):
        provider.replace_document(document_id, "cv.pdf", "perfil_tecnico", "v2", [_chunk("new chunk", 1.0)])

    monkeypatch.undo()
    assert _stored_chunk_texts(document_id) == ["old chunk"]
    assert tuple(_registry_row(document_id)) == tuple(before)


def test_replace_document_failure_for_a_new_document_leaves_no_registry_row(provider):
    document_id = str(uuid.uuid4())
    broken = EmbeddedChunk(chunk_text=None, embedding=_vector(1.0), chunk_index=0)

    with pytest.raises(Exception):
        provider.replace_document(document_id, "cv.pdf", "cv", "v1", [broken])

    assert _registry_row(document_id) is None
    assert _stored_chunk_texts(document_id) == []


def test_replace_document_refreshes_ingested_at_and_registers_a_new_document(provider):
    document_id = str(uuid.uuid4())

    provider.replace_document(document_id, "cv.pdf", "cv", "v1", [_chunk("first", 1.0)])
    first = _registry_row(document_id)
    provider.replace_document(document_id, "cv.pdf", "cv", "v2", [_chunk("second", 1.0)])
    second = _registry_row(document_id)

    assert first.ingested_at is not None
    assert second.ingested_at > first.ingested_at


def test_replace_document_waits_for_a_held_lock_on_the_registry_row(provider):
    import threading
    import time

    document_id = str(uuid.uuid4())
    provider.replace_document(document_id, "cv.pdf", "cv", "v1", [_chunk("old", 1.0)])

    finished = threading.Event()
    errors: list[BaseException] = []

    def replace():
        try:
            provider.replace_document(document_id, "cv.pdf", "cv", "v2", [_chunk("new", 1.0)])
        except BaseException as exc:  # noqa: BLE001 - surfaced through the assertion below
            errors.append(exc)
        finally:
            finished.set()

    engine = create_engine(TEST_DATABASE_URL)
    with engine.connect() as holder:
        holder.execute(text("SELECT 1 FROM documents WHERE id = :id FOR UPDATE"), {"id": document_id})
        worker = threading.Thread(target=replace)
        worker.start()
        time.sleep(0.5)
        still_blocked = not finished.is_set()
        holder.rollback()

    worker.join(timeout=10)
    assert still_blocked, "replace_document did not wait for the lock held on the registry row"
    assert finished.is_set() and not errors
    assert _stored_chunk_texts(document_id) == ["new"]


def test_concurrent_replace_document_leaves_exactly_one_runs_chunks(provider):
    import threading

    document_id = str(uuid.uuid4())
    runs = {
        name: [_chunk(f"{name}-{index}", 1.0, index=index) for index in range(size)]
        for name, size in {"a": 3, "b": 2, "c": 4}.items()
    }
    barrier = threading.Barrier(len(runs))
    errors: list[BaseException] = []

    def replace(name: str):
        try:
            barrier.wait()
            provider.replace_document(document_id, "cv.pdf", "cv", name, runs[name])
        except BaseException as exc:  # noqa: BLE001 - surfaced through the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=replace, args=(name,)) for name in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not errors
    stored = _stored_chunk_texts(document_id)
    assert stored in [[chunk.chunk_text for chunk in chunks] for chunks in runs.values()]
