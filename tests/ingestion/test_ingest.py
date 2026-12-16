import logging
from pathlib import Path

import pytest

from app.integrations.document_processing.base import DocumentChunk, UnsupportedDocumentTypeError
from ingestion import ingest as ingest_module
from ingestion.ingest import (
    EmptyDocumentError,
    UnrecognizedDocumentKeyError,
    doc_type_for,
    document_id_for,
    ingest_all,
    ingest_document,
    main,
)

CV_BYTES = b"Dimitri Avila\nDesarrollador backend\nPython, FastAPI y AWS"
CV_KEY = "documents/cv/cv.pdf"


class FakeStorage:
    def __init__(self, objects: dict[str, bytes]):
        self._objects = dict(objects)
        self.downloaded: list[str] = []

    def upload(self, key: str, data: bytes) -> None:
        self._objects[key] = data

    def download(self, key: str) -> bytes:
        self.downloaded.append(key)
        return self._objects[key]

    def list(self, prefix: str = "") -> list[str]:
        return sorted(key for key in self._objects if key.startswith(prefix))

    def delete(self, key: str) -> None:
        del self._objects[key]


class FakeDocumentProcessor:
    """Chunks the file line by line, so tests can assert the downloaded bytes reached disk."""

    SUPPORTED = {".pdf", ".docx", ".pptx"}

    def load_and_chunk(self, path: str) -> list[DocumentChunk]:
        source = Path(path)
        if source.suffix.lower() not in self.SUPPORTED:
            raise UnsupportedDocumentTypeError(f"unsupported extension {source.suffix!r}")
        return [
            DocumentChunk(chunk_text=line, chunk_index=index, metadata={"file_name": source.name})
            for index, line in enumerate(source.read_bytes().decode().splitlines())
        ]


class FakeEmbeddingProvider:
    def __init__(self, fail_on: str | None = None):
        self.embedded_texts: list[str] = []
        self._fail_on = fail_on

    def embed(self, text: str) -> list[float]:
        if self._fail_on is not None and text == self._fail_on:
            raise RuntimeError("embedding provider is down")
        self.embedded_texts.append(text)
        return [float(len(text)), 0.0, 1.0]


class FakeVectorStore:
    """All-or-nothing like the real store: a failing replace leaves the previous state untouched."""

    def __init__(self, fail_replace: bool = False):
        self.documents: dict[str, dict] = {}
        self.chunks: list[tuple[str, object]] = []
        self.replace_calls = 0
        self._fail_replace = fail_replace

    def replace_document(self, document_id: str, filename: str, doc_type: str, version: str, chunks: list) -> None:
        self.replace_calls += 1
        if self._fail_replace:
            raise RuntimeError("database write failed")
        self.documents[document_id] = {"filename": filename, "doc_type": doc_type, "version": version}
        self.chunks = [row for row in self.chunks if row[0] != document_id]
        self.chunks.extend((document_id, chunk) for chunk in chunks)

    def similarity_search(self, query_embedding: list[float], top_k: int) -> list:
        return []

    def chunks_for(self, document_id: str) -> list:
        return [chunk for owner_id, chunk in self.chunks if owner_id == document_id]


@pytest.fixture
def providers():
    return {
        "storage": FakeStorage({CV_KEY: CV_BYTES}),
        "processor": FakeDocumentProcessor(),
        "embedder": FakeEmbeddingProvider(),
        "vector_store": FakeVectorStore(),
    }


def _patch_providers(monkeypatch, providers: dict) -> None:
    monkeypatch.setattr(ingest_module, "get_storage_provider", lambda: providers["storage"])
    monkeypatch.setattr(ingest_module, "get_document_processor", lambda: providers["processor"])
    monkeypatch.setattr(ingest_module, "get_embedding_provider", lambda: providers["embedder"])
    monkeypatch.setattr(ingest_module, "get_vector_store_provider", lambda: providers["vector_store"])


def _assert_nothing_touched(providers: dict) -> None:
    assert providers["storage"].downloaded == []
    assert providers["embedder"].embedded_texts == []
    assert providers["vector_store"].replace_calls == 0
    assert providers["vector_store"].documents == {}


def test_ingest_document_records_the_document_metadata():
    vector_store = FakeVectorStore()

    result = ingest_document(
        CV_KEY,
        storage=FakeStorage({CV_KEY: CV_BYTES}),
        processor=FakeDocumentProcessor(),
        embedder=FakeEmbeddingProvider(),
        vector_store=vector_store,
        version="2026-08-25",
    )

    assert vector_store.documents[result.document_id] == {
        "filename": "cv.pdf",
        "doc_type": "cv",
        "version": "2026-08-25",
    }


@pytest.mark.parametrize("doc_type", ["cv", "perfil_tecnico", "intereses"])
def test_doc_type_is_taken_from_the_type_folder(doc_type, providers):
    key = f"documents/{doc_type}/archivo.pdf"
    providers["storage"].upload(key, CV_BYTES)

    result = ingest_document(key, **providers)

    assert providers["vector_store"].documents[result.document_id]["doc_type"] == doc_type
    assert doc_type_for(key) == doc_type


def test_ingest_document_persists_one_chunk_per_chunk_produced(providers):
    result = ingest_document(CV_KEY, **providers)

    stored = providers["vector_store"].chunks_for(result.document_id)
    assert [chunk.chunk_text for chunk in stored] == [
        "Dimitri Avila",
        "Desarrollador backend",
        "Python, FastAPI y AWS",
    ]
    assert [chunk.chunk_index for chunk in stored] == [0, 1, 2]
    assert result.chunks_ingested == 3


def test_ingest_document_embeds_every_chunk_and_stores_the_vector(providers):
    result = ingest_document(CV_KEY, **providers)

    assert providers["embedder"].embedded_texts == [
        "Dimitri Avila",
        "Desarrollador backend",
        "Python, FastAPI y AWS",
    ]
    stored = providers["vector_store"].chunks_for(result.document_id)
    assert stored[0].embedding == [float(len("Dimitri Avila")), 0.0, 1.0]


def test_ingest_document_carries_the_processor_metadata_into_the_stored_chunks(providers):
    result = ingest_document(CV_KEY, **providers)

    stored = providers["vector_store"].chunks_for(result.document_id)
    assert all(chunk.metadata["file_name"] == "cv.pdf" for chunk in stored)


def test_ingest_document_rejects_an_unsupported_file_type_without_persisting_anything():
    vector_store = FakeVectorStore()

    with pytest.raises(UnsupportedDocumentTypeError, match=".txt"):
        ingest_document(
            "documents/cv/notes.txt",
            storage=FakeStorage({"documents/cv/notes.txt": b"plain text"}),
            processor=FakeDocumentProcessor(),
            embedder=FakeEmbeddingProvider(),
            vector_store=vector_store,
        )

    assert vector_store.documents == {}
    assert vector_store.chunks == []


@pytest.mark.parametrize(
    "key",
    [
        "documents/cv.pdf",
        "documents/CV/x.pdf",
        "documents/cv/old/x.pdf",
        "documents/otros/x.pdf",
        "documents/cv/",
        "documents/cv/..",
        "documents/cv/.",
        "other/cv/x.pdf",
    ],
)
def test_malformed_keys_are_skipped(key, providers, caplog):
    providers["storage"] = FakeStorage({key: CV_BYTES})

    with pytest.raises(UnrecognizedDocumentKeyError, match=key):
        ingest_document(key, **providers)

    _assert_nothing_touched(providers)

    providers["storage"].downloaded.clear()
    with caplog.at_level(logging.WARNING):
        ingest_all(prefix=key, **providers)
    assert key in caplog.text
    _assert_nothing_touched(providers)


def test_key_with_unknown_folder_is_skipped_with_a_warning(providers, caplog):
    providers["storage"].upload("documents/otros/x.pdf", CV_BYTES)

    with caplog.at_level(logging.WARNING):
        results = ingest_all(prefix="documents/otros/", **providers)

    assert results == []
    assert "documents/otros/x.pdf" in caplog.text
    _assert_nothing_touched(providers)


def test_ingest_all_continues_after_an_unrecognized_key(providers):
    providers["storage"].upload("documents/aaa-bad.pdf", CV_BYTES)

    results = ingest_all(prefix="documents/", **providers)

    assert [result.key for result in results] == [CV_KEY]


def test_unsupported_extension_is_skipped_on_both_the_prefix_and_explicit_paths(providers, monkeypatch, caplog):
    providers["storage"].upload("documents/cv/aaa-notes.txt", b"not a document")

    with caplog.at_level(logging.WARNING):
        by_prefix = ingest_all(prefix="documents/", **providers)
        _patch_providers(monkeypatch, providers)
        exit_status = main(["documents/cv/aaa-notes.txt", CV_KEY])

    assert [result.key for result in by_prefix] == [CV_KEY]
    assert exit_status == 0
    assert "documents/cv/aaa-notes.txt" in caplog.text
    assert len(providers["vector_store"].documents) == 1


def test_main_skips_unrecognized_explicit_keys_and_exits_zero(providers, monkeypatch, caplog):
    _patch_providers(monkeypatch, providers)

    with caplog.at_level(logging.WARNING):
        exit_status = main(["documents/cv.pdf", CV_KEY])

    assert exit_status == 0
    assert "documents/cv.pdf" in caplog.text
    assert list(providers["vector_store"].documents.values())[0]["filename"] == "cv.pdf"
    assert providers["storage"].downloaded == [CV_KEY]


def test_failed_replace_leaves_the_previous_document_intact(providers):
    first = ingest_document(CV_KEY, **providers)
    before_documents = dict(providers["vector_store"].documents)
    before_chunks = list(providers["vector_store"].chunks)
    providers["storage"].upload(CV_KEY, b"Contenido nuevo")
    providers["vector_store"]._fail_replace = True

    with pytest.raises(RuntimeError, match="database write failed"):
        ingest_document(CV_KEY, **providers)

    assert providers["vector_store"].documents == before_documents
    assert providers["vector_store"].chunks == before_chunks
    assert len(providers["vector_store"].chunks_for(first.document_id)) == 3


def test_embedding_failure_writes_nothing(providers):
    providers["embedder"] = FakeEmbeddingProvider(fail_on="Desarrollador backend")

    with pytest.raises(RuntimeError, match="embedding provider is down"):
        ingest_document(CV_KEY, **providers)

    assert providers["vector_store"].replace_calls == 0
    assert providers["vector_store"].documents == {}
    assert providers["vector_store"].chunks == []


def test_zero_chunks_fails_and_keeps_the_previous_version(providers):
    first = ingest_document(CV_KEY, **providers)
    providers["storage"].upload(CV_KEY, b"")
    calls_before = providers["vector_store"].replace_calls

    with pytest.raises(EmptyDocumentError, match=CV_KEY):
        ingest_document(CV_KEY, **providers)

    assert providers["vector_store"].replace_calls == calls_before
    assert len(providers["vector_store"].chunks_for(first.document_id)) == 3


def test_reingesting_leaves_exactly_the_latest_chunks(providers):
    ingest_document(CV_KEY, **providers)
    providers["storage"].upload(CV_KEY, b"Dimitri Avila\nAhora tambien con Terraform")

    result = ingest_document(CV_KEY, **providers)

    stored = providers["vector_store"].chunks_for(result.document_id)
    assert [chunk.chunk_text for chunk in stored] == [
        "Dimitri Avila",
        "Ahora tambien con Terraform",
    ]


def test_ingesting_one_document_leaves_other_documents_chunks_untouched(providers):
    providers["storage"].upload("documents/perfil_tecnico/profile.pptx", b"Perfil profesional")
    profile = ingest_document("documents/perfil_tecnico/profile.pptx", **providers)
    cv = ingest_document(CV_KEY, **providers)

    ingest_document(CV_KEY, **providers)

    assert [chunk.chunk_text for chunk in providers["vector_store"].chunks_for(profile.document_id)] == [
        "Perfil profesional"
    ]
    assert len(providers["vector_store"].chunks_for(cv.document_id)) == 3


@pytest.mark.parametrize("failure", ["embedding", "replace", "zero-chunks"])
def test_a_non_key_failure_aborts_the_run_and_earlier_documents_stay_complete(failure, providers, monkeypatch):
    first_key, failing_key, never_key = "documents/cv/a.pdf", "documents/cv/b.pdf", "documents/cv/c.pdf"
    storage = providers["storage"]
    storage.upload(first_key, CV_BYTES)
    storage.upload(never_key, CV_BYTES)
    if failure == "zero-chunks":
        storage.upload(failing_key, b"")
    else:
        storage.upload(failing_key, b"Texto que falla")
    if failure == "embedding":
        providers["embedder"] = FakeEmbeddingProvider(fail_on="Texto que falla")
    if failure == "replace":
        original = providers["vector_store"].replace_document

        def fail_for_the_failing_document(document_id, *args, **kwargs):
            if document_id == document_id_for(failing_key):
                raise RuntimeError("database write failed")
            return original(document_id, *args, **kwargs)

        monkeypatch.setattr(providers["vector_store"], "replace_document", fail_for_the_failing_document)
    _patch_providers(monkeypatch, providers)

    with pytest.raises((RuntimeError, EmptyDocumentError)) as raised:
        main([first_key, failing_key, never_key])

    if failure == "zero-chunks":
        assert failing_key in str(raised.value)
    assert len(providers["vector_store"].chunks_for(document_id_for(first_key))) == 3
    assert providers["vector_store"].chunks_for(document_id_for(failing_key)) == []
    assert never_key not in storage.downloaded


def test_document_id_is_derived_deterministically_from_the_storage_key():
    assert document_id_for(CV_KEY) == document_id_for(CV_KEY)
    assert document_id_for(CV_KEY) != document_id_for("documents/cv/profile.pdf")


def test_ingest_all_ingests_every_object_under_the_prefix(providers):
    providers["storage"].upload("documents/perfil_tecnico/profile.pptx", b"Perfil profesional")

    results = ingest_all(prefix="documents/", **providers)

    assert sorted(result.key for result in results) == [CV_KEY, "documents/perfil_tecnico/profile.pptx"]
    assert len(providers["vector_store"].documents) == 2


def test_ingest_all_skips_unsupported_files_and_still_ingests_the_supported_ones(providers):
    providers["storage"].upload("documents/cv/readme.txt", b"not a document")

    results = ingest_all(prefix="documents/", **providers)

    assert [result.key for result in results] == [CV_KEY]
    assert len(providers["vector_store"].documents) == 1
