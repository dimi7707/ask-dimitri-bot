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

## Acceptance criteria

- **AC-1** (invariant) — IF writing the new chunks of a document fails, THEN the system SHALL leave
  that document's previous registry row (filename, `doc_type`, version) and previous chunks exactly
  as they were before the run.
- **AC-2** (invariant) — WHEN a document is ingested again, the system SHALL leave it with exactly
  the chunks of the latest run — no chunk from an earlier run, no duplicates.
- **AC-3** — IF computing any embedding for a document fails, THEN the system SHALL write nothing
  to the vector store for that document (registry row and chunks unchanged).
- **AC-4** — WHEN a document is ingested from a key of the form `documents/<doc_type>/<file>` with
  `<doc_type>` in the closed set {`cv`, `perfil_tecnico`, `intereses`}, the system SHALL store that
  document with `doc_type` equal to `<doc_type>`.
- **AC-5** — IF a key does not match `documents/<doc_type>/<file>` with a recognized `<doc_type>`,
  THEN the system SHALL log a warning naming the key, ingest nothing for it (no download, no
  embedding, no write), and continue with the remaining keys of the batch.

> The ticket also asks for "a single place that deletes previous chunks". That is an internal
> structure, not observable behavior (fails the observable-behavior test); it is realized in
> `plan.md` and proven by AC-2 plus the Protocol change. Likewise "the test suite is green" is a
> definition-of-done item (see `tasks.md`), not an AC.

## Open questions

1. **Zero-chunk documents.** *(open)* If a document yields 0 chunks (empty/unreadable PDF), an
   atomic replace would wipe the previous version and leave the document registered with nothing —
   the exact "disappears without notice" state this ticket exists to prevent. Options: treat 0
   chunks as a failure that leaves the previous version intact; or accept it as a legitimate empty
   replace.
2. **Explicit keys on the command line.** *(open)* `make ingest ARGS="documents/cv.pdf …"` today
   calls `ingest_document` per key with no skip logic, so one bad key aborts the whole run, while
   the prefix mode skips unsupported ones. AC-5 says "continue with the remaining keys". Does that
   apply to explicit keys too, and what exit status results when something was skipped?
3. **Failure of one document in a batch.** *(open)* AC-1 guarantees data safety, but what happens
   to the *rest* of the batch when one document fails on a database or embedding error (not an
   unrecognized key)? Today it aborts the whole run.
4. **Key shape.** *(open)* Is the `documents/` prefix mandatory, or any key whose parent folder is a
   recognized type? What about deeper nesting (`documents/cv/old/x.pdf`) and folder case
   (`documents/CV/x.pdf`)? Existing README examples use `documents/cv.pdf` (no type folder), which
   AC-5 now skips.
5. **Moving a file between type folders.** *(open)* The document id derives from the full key, so
   moving `documents/cv/a.pdf` to `documents/intereses/a.pdf` creates a second document and leaves
   the first one's chunks in retrieval. Is orphan cleanup in scope or deferred?
6. **Concurrent runs on the same document.** *(open)* Two ingestions of the same key at once could
   interleave and break AC-2. Is serializing them required, or is a single operator assumed?

## Constraints from the repo's own rules

- [`docs/specs/README.md`](../README.md) — spec workflow and EARS rules.
- [`openspec/specs/document-ingestion/spec.md`](../../../openspec/specs/document-ingestion/spec.md) —
  the capability contract; its "Idempotent reindexing" and "Ingesting a supported document"
  requirements are affected (see `plan.md`).
- [`tests/architecture/test_integration_boundaries.py`](../../../tests/architecture/test_integration_boundaries.py)
  — integration layering rules.
- No `CLAUDE.md`, `AGENTS.md`, `docs/architecture.md` or ADRs exist in this repo; the review leans on
  the generic checklist for those.
