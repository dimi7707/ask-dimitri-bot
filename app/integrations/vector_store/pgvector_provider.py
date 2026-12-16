import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeoutError
from sqlmodel import Session

from app.integrations.errors import ProviderUnavailableError
from app.integrations.vector_store.base import EmbeddedChunk, RetrievedChunk
from app.models.documents import Document, DocumentChunk


class PgVectorStoreProvider:
    def __init__(self, database_url: str, pool_size: int = 1, max_overflow: int = 2):
        """Pool sizing is caller-supplied because it describes the runtime, not the store.

        The defaults describe Lambda — one request per container at a time, the overflow being
        headroom rather than concurrency. A runtime that serves requests concurrently in one process
        passes larger values (see `DB_POOL_SIZE` / `DB_MAX_OVERFLOW`), otherwise requests queue
        behind `pool_timeout` instead of running.
        """
        self._engine = create_engine(
            database_url,
            # A Lambda container freezes between invocations and Aurora may close the connection on
            # its own, so ping before handing a pooled connection to the caller.
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
        )

    def close(self) -> None:
        """Dispose the engine, releasing its pooled connections now instead of at GC time.

        This is the `Closeable` half of the provider's lifecycle: the cache calls it before dropping
        the provider, which is the only moment a replaced pool can be released deterministically.
        """
        self._engine.dispose()

    @contextmanager
    def _session(self):
        with Session(self._engine) as session:
            yield session

    def replace_document(
        self, document_id: str, filename: str, doc_type: str, version: str, chunks: list[EmbeddedChunk]
    ) -> None:
        """Register the document and replace its chunks in one transaction.

        The registry upsert goes first on purpose: it takes the row lock on `documents.id` and holds
        it until commit, so a concurrent replacement of the same document waits here instead of
        interleaving its delete and insert with ours. Any failure rolls the whole transaction back,
        leaving the previous registry row and chunks exactly as they were.
        """
        document_uuid = uuid.UUID(document_id)
        ingested_at = datetime.now(timezone.utc)
        with self._session() as session:
            try:
                registry_row = {
                    "id": document_uuid,
                    "filename": filename,
                    "doc_type": doc_type,
                    "version": version,
                    "ingested_at": ingested_at,
                }
                session.exec(
                    pg_insert(Document)
                    .values(**registry_row)
                    .on_conflict_do_update(
                        index_elements=[Document.id],
                        set_={key: value for key, value in registry_row.items() if key != "id"},
                    )
                )
                session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_uuid))
                for chunk in chunks:
                    session.add(
                        DocumentChunk(
                            document_id=document_uuid,
                            chunk_text=chunk.chunk_text,
                            embedding=chunk.embedding,
                            chunk_index=chunk.chunk_index,
                            metadata_=chunk.metadata,
                        )
                    )
                session.commit()
            except BaseException:
                session.rollback()
                raise

    def upsert_document(self, document_id: str, filename: str, doc_type: str, version: str) -> None:
        document_uuid = uuid.UUID(document_id)
        with self._session() as session:
            document = session.get(Document, document_uuid)
            if document is None:
                document = Document(id=document_uuid, filename=filename, doc_type=doc_type, version=version)
            else:
                document.filename = filename
                document.doc_type = doc_type
                document.version = version
            session.add(document)
            session.commit()

    def upsert_chunks(self, document_id: str, chunks: list[EmbeddedChunk]) -> None:
        document_uuid = uuid.UUID(document_id)
        with self._session() as session:
            session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_uuid))
            for chunk in chunks:
                session.add(
                    DocumentChunk(
                        document_id=document_uuid,
                        chunk_text=chunk.chunk_text,
                        embedding=chunk.embedding,
                        chunk_index=chunk.chunk_index,
                        metadata_=chunk.metadata,
                    )
                )
            session.commit()

    def delete_by_document_id(self, document_id: str) -> None:
        document_uuid = uuid.UUID(document_id)
        with self._session() as session:
            session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_uuid))
            session.commit()

    def similarity_search(self, query_embedding: list[float], top_k: int) -> list[RetrievedChunk]:
        distance = DocumentChunk.embedding.cosine_distance(query_embedding)
        statement = select(DocumentChunk, distance.label("distance")).order_by(distance).limit(top_k)

        # Only `OperationalError` (the database is unreachable or dropped the connection) and the
        # pool's `TimeoutError` (every connection busy past `pool_timeout`) are outages. Anything
        # else, a `ProgrammingError` from a schema bug included, is a defect and stays a 500.
        try:
            with self._session() as session:
                rows = session.exec(statement).all()
        except (OperationalError, PoolTimeoutError) as exc:
            raise ProviderUnavailableError("Vector store query failed") from exc

        return [
            RetrievedChunk(
                chunk_text=chunk.chunk_text,
                score=1.0 - distance_value,
                document_id=str(chunk.document_id),
            )
            for chunk, distance_value in rows
        ]
