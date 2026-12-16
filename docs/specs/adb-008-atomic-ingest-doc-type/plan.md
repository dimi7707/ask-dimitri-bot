# adb-008-atomic-ingest-doc-type — plan

## Context

Today (`main` ec66102):

- `ingest_document` (`ingestion/ingest.py:46-80`) loads and chunks, embeds every chunk (no DB
  touched yet — correct, keep), then calls three provider methods, each opening its own session and
  committing: `upsert_document` (`pgvector_provider.py:39`), `delete_by_document_id` (`:68`),
  `upsert_chunks` (`:48`, which itself starts with the same `delete`). A failure after the second
  commit leaves a registered document with no chunks.
- `upsert_document` does `session.get` then `add`: a read-then-write race, no lock.
- `doc_type=Path(key).suffix...` (`ingest.py:71`) stores `"pdf"`.
- `main` runs explicit keys through a bare list comprehension (`ingest.py:119`), so only the
  prefix path (`ingest_all`) skips unsupported files.
- `delete_by_document_id` has no caller outside `ingest_document`; it is also declared in the
  `VectorStoreProvider` Protocol (`base.py:25`) and re-implemented by 4 test fakes.

## Decisions

### One Protocol operation replaces the document, and nothing else writes

`VectorStoreProvider.replace_document(document_id, filename, doc_type, version, chunks)` does
registry upsert + chunk delete + chunk insert in **one session and one commit**; any exception
rolls back everything. `upsert_document`, `upsert_chunks` and `delete_by_document_id` are removed
from the Protocol, the provider, and every fake. `similarity_search` is unchanged.

Rejected: (a) keep `upsert_document` and widen only `upsert_chunks` to also write the registry —
leaves two write methods callers can mis-sequence, and `upsert_chunks` would own a document-level
concern; (b) keep `delete_by_document_id` "for later" — no real user, and it is the second deleter
the ticket wants gone; (c) a `unit_of_work` context manager on the Protocol — leaks the session into
ingestion and every fake for no second use case.

### Per-document serialization by upserting the registry row first (AC-7)

Inside the transaction the first statement is a PostgreSQL
`INSERT … ON CONFLICT (id) DO UPDATE SET filename, doc_type, version`. That takes the row lock on
`documents.id` and holds it until commit, so a concurrent `replace_document` for the same id
blocks at its own first statement, then (READ COMMITTED: each statement sees the latest committed
data) deletes the winner's chunks and inserts its own. It also covers first-time ingestion, where
the second `INSERT` waits on the first's uncommitted row. No new lock primitive, no schema change.

Rejected: `SELECT … FOR UPDATE` then `session.get`/`add` — does not lock a row that does not exist
yet; `pg_advisory_xact_lock` — works, but a second mechanism where a row lock already exists;
assuming one operator — rejected by the user (spec Q6).

### Key validation lives in ingestion, before any I/O (AC-4, AC-5)

`doc_type_for(key)` in `ingestion/ingest.py` parses `documents/<doc_type>/<file>` (exactly three
segments, case-sensitive) against `DOC_TYPES = frozenset({"cv", "perfil_tecnico", "intereses"})` and
raises `UnrecognizedDocumentKeyError` otherwise. `ingest_document` calls it **first**, so a bad key
is never downloaded, chunked, or embedded. It is a new exception defined in `ingestion/ingest.py`
(ingestion code, not a provider, so the repo's domain-error cause-chaining gate does not apply).

A shared `_ingest_keys(keys, …)` loop catches `UnsupportedDocumentTypeError` and
`UnrecognizedDocumentKeyError`, logs a warning, and continues. `ingest_all` and `main` (explicit
keys) both use it, so the rule is the same on both paths (AC-5). Side effect, deliberate: an
explicit key with an unsupported *extension* is now also skipped rather than aborting the run — it
was the same inconsistency. Any other exception propagates; `main` exits non-zero via the uncaught
error and earlier documents are already committed (AC-8).

Rejected: validating in the vector store (it should not know S3 key conventions); catching a broad
`Exception` in the loop (would hide AC-8 failures).

### Zero chunks fail before the write (AC-6)

After chunking, `ingest_document` raises `EmptyDocumentError(key)` when the list is empty, before
embedding and before `replace_document`. One check, in ingestion, so the provider stays a plain
store. Rejected: also guarding in the provider — a second place for the same rule.

### Convention is documented where operators read it

README and `Guía de configuración AWS` (second brain, outside this repo — updated at implementation
time by the second-brain skill, not in this PR) gain the `documents/<doc_type>/<file>` convention,
the closed set, the skip-with-warning behavior, and the orphan limitation (moving a file creates a
new document; delete the old one by hand). The README's `documents/cv.pdf` examples become
`documents/cv/cv.pdf`.

## Affected layers

| Layer | File | Change |
|---|---|---|
| Ingestion | `ingestion/ingest.py` | `DOC_TYPES`, `doc_type_for`, two new exceptions, empty-document check, single `replace_document` call, shared `_ingest_keys` skip loop used by `ingest_all` and `main` |
| Integration (port) | `app/integrations/vector_store/base.py` | Protocol: add `replace_document`; remove `upsert_document`, `upsert_chunks`, `delete_by_document_id` |
| Integration (adapter) | `app/integrations/vector_store/pgvector_provider.py` | Implement `replace_document` (one session, upsert-first, delete, insert, one commit, rollback on error); remove the three old methods |
| Capability spec | `openspec/specs/document-ingestion/spec.md` | Reword "Ingesting a supported document" (doc_type), "Idempotent reindexing" (atomic replace, not delete-then-insert), add scenarios for key convention, skip, and rollback |
| Docs | `README.md` | Convention, examples, limitation |
| Tests | see `tasks.md` | `test_ingest.py`, `test_pgvector_provider.py`, `test_pgvector_errors.py`, `test_factory.py`, `tests/api/fakes.py`, `tests/services/test_retrieval.py` |

Dependency direction is unchanged: ingestion → integration port; the adapter imports models; the
port imports nothing from ingestion. No schema change, no migration (`doc_type` is already a free
`String`).

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-1 | Failed write leaves previous document intact | The single transaction in `PgVectorStoreProvider.replace_document` (one commit; rollback on any exception) | `test_pgvector_provider.py`: seed a document, then call `replace_document` with a chunk whose embedding has the wrong dimension (the database rejects the insert — a real failure, not a mock); assert the old registry row and chunks are unchanged. Ingest level: fake store raising in `replace_document` leaves the fake's prior state (fake mirrors all-or-nothing) |
| AC-2 | Exactly the latest run's chunks | The `delete(DocumentChunk)` inside `replace_document`, the only one in `app/` and `ingestion/` | `test_pgvector_provider.py` reindex test (replace twice with different chunk sets, search returns only the second) + the single-deleter gate below |
| AC-7 | Concurrent runs never mix or double | The registry upsert at the top of `replace_document` (row lock until commit) | `test_pgvector_provider.py`: N threads call `replace_document` for one id with distinct chunk sets; afterwards the stored chunks equal exactly one thread's set. Probabilistic by nature, so the test also asserts count == one set's size, which any interleaving that duplicates would violate |

## Gates this change adds

- **Single-deleter gate** (`tests/architecture/`): scans `app/` and `ingestion/` for
  `delete(DocumentChunk` (AST: a call to `delete` with `DocumentChunk` as its first argument) and
  asserts exactly one occurrence, in `pgvector_provider.py`. Rejects a second delete path written
  with SQLAlchemy `delete()`. It does **not** catch raw SQL strings (`DELETE FROM document_chunks`)
  or `session.delete(obj)`; the gate also fails on those two patterns by name so they are not a
  silent bypass. Migrations and tests are excluded from the scan.
- No new lint rule or type. The Protocol is `runtime_checkable`; `isinstance` only checks method
  *names*, so a fake missing `replace_document` fails the factory/fake tests, a fake with the wrong
  signature does not — accepted, same as today.

## Risks / trade-offs

- **Lost-update on version metadata under concurrency**: the later transaction's registry values win,
  consistent with its chunks (the registry and chunks of one run always commit together). Accepted.
- **Removing three Protocol methods is a breaking change** for any out-of-tree provider: there is
  none (the repo ships one adapter); only 4 in-repo fakes, updated in the same PR.
- **Long transaction** holds a row lock while inserting all chunks; the document set is a handful of
  PDFs and ingestion is an offline script, so contention is only the deliberate AC-7 case.
- **Existing rows with `doc_type="pdf"`** persist until their key is reingested (the key is stable,
  so a reingest overwrites it). The old `documents/cv.pdf` style keys are now skipped, so such
  rows would never be refreshed. There is no populated base (ticket), so this is accepted.

## Rollout & rollback

Code-only; no migration, no flag. Merge before AWS-8 (production ingestion). Revert is a plain
`git revert` of the implementing PR: nothing persisted depends on the new code. Post-deploy signal:
run `make ingest` locally against the stack with `documents/cv/<file>.pdf` and check
`SELECT filename, doc_type FROM documents` shows `cv`, and the skip warning for a key outside the
convention.

## ADR impact

None — the repo keeps no ADRs. The one architectural rule this establishes ("the vector store is
written through a single all-or-nothing operation, and only that operation deletes chunks") is
recorded here and enforced by the single-deleter gate. The capability-level contract change is made
in `openspec/specs/document-ingestion/spec.md` as listed above.
