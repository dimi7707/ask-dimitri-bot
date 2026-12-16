# adb-008-atomic-ingest-doc-type — Atomic document replacement and semantic `doc_type`

| | |
|---|---|
| **Status** | Proposed |
| **Ticket** | [ticket.md](./ticket.md) (adb-008) |
| **Type** | bug (data loss on failure) / feature |
| **Related** | adb-001 (ingestion pipeline), AWS-8 (production ingestion — blocked by this) |

## Problem

Verified against `main` (ec66102):

- `ingest_document` (`ingestion/ingest.py:46-80`) persists a document in three separately committed
  steps: `upsert_document` → `delete_by_document_id` → `upsert_chunks`. If the last step fails, the
  document row is committed with **zero chunks** and the previous chunks are already gone. The
  document silently disappears from retrieval; nothing signals it.
- Chunk deletion happens twice: `delete_by_document_id` in ingestion, and again inside
  `upsert_chunks` (`pgvector_provider.py:48`).
- `doc_type` is stored as the file extension (`"pdf"`), not the semantic type (`cv`,
  `perfil_tecnico`, `intereses`) the product defines. Nothing can tell a CV from an interests
  document.
- Embeddings are already computed before any database write, so a Bedrock failure touches no data.
  That behavior is correct and must be preserved.
- The real PDFs do not exist yet (ticket C9); the folder convention must be fixed now so they are
  written and uploaded consistently.

## Goals

- Re-ingesting a document either fully replaces its previous version or leaves the previous version
  untouched. There is no in-between state visible to retrieval.
- Every ingested document carries a semantic `doc_type` taken from its storage key.
- A bad key in a batch is skipped with a warning and does not stop the rest.

## Non-goals

- Writing or uploading the PDFs (ticket C9).
- Filtering or weighting retrieval by `doc_type`.
- Migrating rows in an already-populated database, or any schema change (none exists in AWS yet;
  the `doc_type` column is already a free `String`).
- An HNSW index.
- Orphan cleanup: moving a file between type folders yields a new document (the id derives from
  the full key) and leaves the old one's chunks in retrieval. Documented in the README; deleting
  by key is a separate ticket.

## Acceptance criteria

- **AC-1** (invariant) — IF writing the new chunks of a document fails, THEN the system SHALL leave
  that document's previous registry row (filename, `doc_type`, version) and previous chunks exactly
  as they were before the run.
- **AC-2** (invariant) — WHEN a document is ingested again, the system SHALL leave it with exactly
  the chunks of the latest run — no chunk from an earlier run, no duplicates.
- **AC-3** — IF computing any embedding for a document fails, THEN the system SHALL write nothing
  to the vector store for that document (registry row and chunks unchanged).
- **AC-4** — WHEN a document is ingested from a key of exactly the form `documents/<doc_type>/<file>`
  (three `/`-separated segments, lowercase `<doc_type>`) with `<doc_type>` in the closed set {`cv`,
  `perfil_tecnico`, `intereses`}, the system SHALL store that document with `doc_type` equal to
  `<doc_type>`.
- **AC-5** — IF a key is not of that exact form or its `<doc_type>` is not in the closed set (e.g.
  `documents/cv.pdf`, `documents/CV/x.pdf`, `documents/cv/old/x.pdf`, `documents/otros/x.pdf`), THEN
  the system SHALL log a warning naming the key, ingest nothing for it (no download, no embedding,
  no write), and continue with the remaining keys. This applies to keys found under a prefix and to
  keys given explicitly on the command line, and a run that only skipped keys still exits with
  status 0.
- **AC-6** — IF a document yields zero chunks, THEN the system SHALL fail that document with an
  error naming the key and write nothing, leaving any previous registry row and chunks intact.
- **AC-7** (invariant) — WHILE two ingestions of the same document run concurrently, the system
  SHALL leave the document with exactly the chunks of one of the two runs (never a mix, never both).
- **AC-8** — IF a document fails for a reason other than AC-5 (embedding, database, zero chunks),
  THEN the system SHALL stop the run with a non-zero exit status, and documents ingested earlier in
  the same run SHALL remain complete.

> The ticket also asks for "a single place that deletes previous chunks". That is an internal
> structure, not observable behavior (fails the observable-behavior test); it is realized in
> `plan.md` and proven by AC-2 plus the Protocol change. Likewise "the test suite is green" is a
> definition-of-done item (see `tasks.md`), not an AC.

## Open questions

1. **Zero-chunk documents.** **Closed.** Treated as a failure that leaves the previous version
   intact (AC-6): an empty replace would recreate the "document vanishes unnoticed" state this
   ticket exists to prevent.
2. **Explicit keys on the command line.** **Closed.** Same skip-and-continue behavior as prefix mode,
   exit status 0 (AC-5). Rationale: one consistent rule; a warning in the log is the signal.
3. **Failure of one document in a batch.** **Closed.** A non-key failure aborts the run loudly
   (AC-8). Data is safe by AC-1, and earlier documents are already complete.
4. **Key shape.** **Closed.** Strict `documents/<doc_type>/<file>`, lowercase, no deeper nesting
   (AC-4/AC-5). README examples using `documents/cv.pdf` are updated.
5. **Moving a file between type folders.** **Closed.** Out of scope; documented as a known
   limitation (Non-goals). A deletion-by-key ticket can follow.
6. **Concurrent runs on the same document.** **Closed.** Serialized per document in the database
   (AC-7), so AC-2 holds without assuming a single operator.

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS rules.
- [`openspec/specs/document-ingestion/spec.md`](../../../openspec/specs/document-ingestion/spec.md) —
  the capability contract; its "Idempotent reindexing" and "Ingesting a supported document"
  requirements are affected (see `plan.md`).
- [`tests/architecture/test_integration_boundaries.py`](../../../tests/architecture/test_integration_boundaries.py)
  — integration layering rules.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or ADRs exist in this repo; the review leans on
  the generic checklist for those.
