"""Standalone ingestion: object storage -> chunks -> embeddings -> vector store.

Run via `make ingest` (all documents under the configured prefix) or
`uv run python -m ingestion.ingest <key> [<key> ...]` for specific objects.
"""

import argparse
import logging
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.integrations.document_processing.base import UnsupportedDocumentTypeError
from app.integrations.document_processing.factory import get_document_processor
from app.integrations.embeddings.factory import get_embedding_provider
from app.integrations.storage.factory import get_storage_provider
from app.integrations.vector_store.base import EmbeddedChunk
from app.integrations.vector_store.factory import get_vector_store_provider

logger = logging.getLogger(__name__)

# Fixed namespace so the same storage key always maps to the same document_id — that is what
# makes re-ingesting a document a reindex rather than a duplicate insert.
DOCUMENT_ID_NAMESPACE = uuid.UUID("6f5a0c1e-9b3d-4f2a-8c7e-1d0b4a9f3e21")


# Storage keys follow `documents/<doc_type>/<file>`; the folder is the document's semantic type.
KEY_ROOT = "documents"
DOC_TYPES = frozenset({"cv", "perfil_tecnico", "intereses"})


class UnrecognizedDocumentKeyError(ValueError):
    """The storage key does not follow `documents/<doc_type>/<file>` with a recognized doc_type."""


class EmptyDocumentError(ValueError):
    """The document produced no chunks; replacing the stored version with nothing would erase it."""


@dataclass
class IngestionResult:
    key: str
    document_id: str
    chunks_ingested: int


def document_id_for(key: str) -> str:
    return str(uuid.uuid5(DOCUMENT_ID_NAMESPACE, key))


def doc_type_for(key: str) -> str:
    """The semantic doc_type encoded in `key`, or UnrecognizedDocumentKeyError."""
    parts = key.split("/")
    if (
        len(parts) != 3
        or not all(parts)
        or parts[2] in (".", "..")
        or parts[0] != KEY_ROOT
        or parts[1] not in DOC_TYPES
    ):
        raise UnrecognizedDocumentKeyError(
            f"{key!r} does not match {KEY_ROOT}/<doc_type>/<file> with doc_type in {sorted(DOC_TYPES)}"
        )
    return parts[1]


def ingest_document(
    key: str,
    *,
    storage,
    processor,
    embedder,
    vector_store,
    version: str | None = None,
) -> IngestionResult:
    """Ingest a single stored object, atomically replacing the document from a previous run.

    Raises, before anything is persisted: UnrecognizedDocumentKeyError for a key outside the
    `documents/<doc_type>/<file>` convention (checked first, so nothing is downloaded),
    UnsupportedDocumentTypeError for unsupported file types, and EmptyDocumentError when no chunks
    come out. Embeddings are computed before the single write, so a provider failure touches no data.
    """
    doc_type = doc_type_for(key)
    filename = Path(key).name
    chunks = _load_and_chunk(key, storage=storage, processor=processor)
    if not chunks:
        raise EmptyDocumentError(f"{key} produced no chunks; keeping the previous version, if any")
    embedded_chunks = [
        EmbeddedChunk(
            chunk_text=chunk.chunk_text,
            embedding=embedder.embed(chunk.chunk_text),
            chunk_index=chunk.chunk_index,
            metadata=chunk.metadata,
        )
        for chunk in chunks
    ]

    document_id = document_id_for(key)
    vector_store.replace_document(
        document_id=document_id,
        filename=filename,
        doc_type=doc_type,
        version=version or _default_version(),
        chunks=embedded_chunks,
    )

    return IngestionResult(key=key, document_id=document_id, chunks_ingested=len(embedded_chunks))


def ingest_all(
    *,
    storage,
    processor,
    embedder,
    vector_store,
    prefix: str = "",
    version: str | None = None,
) -> list[IngestionResult]:
    """Ingest every supported object under `prefix`, skipping keys outside the convention and unsupported types."""
    return _ingest_keys(
        storage.list(prefix=prefix),
        storage=storage,
        processor=processor,
        embedder=embedder,
        vector_store=vector_store,
        version=version,
    )


def _ingest_keys(keys, *, storage, processor, embedder, vector_store, version: str | None) -> list[IngestionResult]:
    """Ingest `keys` in order; a key that cannot be ingested by its shape or type is skipped with a warning.

    Any other failure propagates and stops the run: documents ingested before it are already complete.
    """
    results = []
    for key in keys:
        try:
            results.append(
                ingest_document(
                    key,
                    storage=storage,
                    processor=processor,
                    embedder=embedder,
                    vector_store=vector_store,
                    version=version,
                )
            )
        except (UnsupportedDocumentTypeError, UnrecognizedDocumentKeyError) as exc:
            logger.warning("Skipping %s: %s", key, exc)
    return results


def _load_and_chunk(key: str, *, storage, processor):
    """Materialize the stored object under its original name so chunk metadata keeps that name."""
    with tempfile.TemporaryDirectory() as temp_dir:
        local_path = Path(temp_dir) / Path(key).name
        local_path.write_bytes(storage.download(key))
        return processor.load_and_chunk(str(local_path))


def _default_version() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("keys", nargs="*", help="storage keys to ingest (default: everything under --prefix)")
    parser.add_argument("--prefix", default="", help="storage key prefix to ingest when no keys are given")
    parser.add_argument("--version", default=None, help="version label recorded on the documents row")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    providers = {
        "storage": get_storage_provider(),
        "processor": get_document_processor(),
        "embedder": get_embedding_provider(),
        "vector_store": get_vector_store_provider(),
    }

    if args.keys:
        results = _ingest_keys(args.keys, version=args.version, **providers)
    else:
        results = ingest_all(prefix=args.prefix, version=args.version, **providers)

    for result in results:
        logger.info("Ingested %s as %s (%d chunks)", result.key, result.document_id, result.chunks_ingested)
    logger.info("Ingested %d document(s)", len(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
