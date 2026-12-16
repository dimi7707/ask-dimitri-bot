# document-ingestion Specification

## Purpose

The standalone ingestion pipeline that turns source documents (CV, profile PDFs) stored in S3 into chunked, embedded rows in the vector store, with idempotent reindexing by `document_id`.

## Requirements

### Requirement: Standalone ingestion script
The system SHALL provide a standalone script (not exposed as a public API endpoint) that reads a source document from object storage, splits it into chunks, generates an embedding per chunk, and persists the chunks and embeddings to the vector store.

#### Scenario: Ingesting a supported document
- **WHEN** the ingestion script is run against a `.pdf`, `.docx`, or `.pptx` file present in object storage under a key of the form `documents/<doc_type>/<file>`
- **THEN** the script creates one `documents` row (with `filename`, `doc_type` equal to `<doc_type>`, `version`, `ingested_at`) and one or more `document_chunks` rows, each with `chunk_text`, a 1024-dimension `embedding`, `chunk_index`, and `metadata`, linked via `document_id`

#### Scenario: Unsupported file type is skipped
- **WHEN** the ingestion script reaches a file, under a prefix or given explicitly, whose extension is not `.pdf`, `.docx`, or `.pptx`
- **THEN** the script logs a warning naming the key, persists no `documents` or `document_chunks` rows for that file, continues with the remaining keys, and exits with status 0 if nothing else failed

### Requirement: Semantic doc_type from the storage key
The system SHALL derive a document's `doc_type` from its storage key, which MUST be exactly `documents/<doc_type>/<file>` with three non-empty, case-sensitive segments and `<doc_type>` in the closed set `cv`, `perfil_tecnico`, `intereses`.

#### Scenario: Recognized type folder
- **WHEN** a supported file is ingested from `documents/perfil_tecnico/profile.pdf`
- **THEN** its `documents` row has `doc_type` `perfil_tecnico`

#### Scenario: Key outside the convention is skipped
- **WHEN** the ingestion script reaches a key such as `documents/cv.pdf`, `documents/CV/x.pdf`, `documents/cv/old/x.pdf` or `documents/otros/x.pdf`
- **THEN** the script logs a warning naming the key, downloads, embeds and persists nothing for it, and continues with the remaining keys

### Requirement: Failures stop the run without losing data
The system SHALL stop the run with a non-zero exit status when a document fails for any reason other than a skipped key (embedding provider, database, or a document that yields no chunks), leaving documents ingested earlier in the run complete and the failing document's previous version intact.

#### Scenario: Document yields no chunks
- **WHEN** a document produces zero chunks
- **THEN** the script fails with an error naming the key and the document's previous registry row and chunks, if any, are left unchanged

### Requirement: Idempotent, atomic reindexing by document_id
When re-ingesting a document that was previously ingested, the system SHALL replace the document's `documents` row and all of its `document_chunks` in a single transaction, so that reindexing never leaves duplicate chunks, and a failure at any step leaves the previous version exactly as it was. Concurrent ingestions of the same `document_id` are serialized by a lock on its `documents` row.

#### Scenario: Re-ingesting an already-ingested document replaces its chunks
- **WHEN** the ingestion script is run for a `document_id` that already has `document_chunks` rows from a prior run
- **THEN** all prior `document_chunks` rows for that `document_id` are replaced by the new chunks in one transaction, leaving only the chunks from the latest run and a `documents` row that describes that run (including a refreshed `ingested_at`)

#### Scenario: A failure while replacing keeps the previous version
- **WHEN** writing the new chunks of an already-ingested document fails
- **THEN** the document's previous `documents` row and `document_chunks` are left unchanged, and a document being ingested for the first time leaves no `documents` row

#### Scenario: Ingesting a new document does not affect other documents
- **WHEN** the ingestion script processes a document with a `document_id` that has no prior chunks
- **THEN** existing `document_chunks` rows belonging to other `document_id` values are left unchanged
