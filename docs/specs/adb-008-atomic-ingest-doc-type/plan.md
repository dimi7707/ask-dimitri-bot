# adb-008-atomic-ingest-doc-type — plan

## Context

Today (`origin/main` a6baef6, re-checked after 96326b1; symbols are cited by name because line numbers drift):

- `ingest_document` (`ingestion/ingest.py`) loads and chunks, embeds every chunk (no DB
  touched yet — correct, keep), then calls three provider methods, each opening its own session and
  committing: `upsert_document`, `delete_by_document_id` and
  `upsert_chunks` (all in `pgvector_provider.py`; `upsert_chunks` itself starts with the same `delete`). A failure after the second
  commit leaves a registered document with no chunks.
- `upsert_document` does `session.get` then `add`: a read-then-write race, no lock.
- `doc_type=Path(key).suffix...` in `ingest_document` stores `"pdf"`.
- `main` runs explicit keys through a bare list comprehension, so only the
  prefix path (`ingest_all`) skips unsupported files.
- `delete_by_document_id` has no caller outside `ingest_document`; it is also declared in the
  `VectorStoreProvider` Protocol (`base.py`) and re-implemented by 4 test fakes.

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
`INSERT … ON CONFLICT (id) DO UPDATE SET filename, doc_type, version, ingested_at`. The statement is
Core; the INSERT supplies `id` and `ingested_at` (UTC now) explicitly (the model's column defaults
would also apply, but the conflict branch needs the value to refresh it), and the conflict branch **refreshes** `ingested_at`, so the registry always describes the run whose chunks
are stored (today a re-ingest leaves it unchanged; this is a deliberate, small change). That takes the row lock on
`documents.id` and holds it until commit, so a concurrent `replace_document` for the same id
blocks at its own first statement, then (READ COMMITTED: each statement sees the latest committed
data) deletes the winner's chunks and inserts its own. It also covers first-time ingestion, where
the second `INSERT` waits on the first's uncommitted row. No new lock primitive, no schema change.

Rejected: `SELECT … FOR UPDATE` then `session.get`/`add` — does not lock a row that does not exist
yet; `pg_advisory_xact_lock` — works, but a second mechanism where a row lock already exists;
assuming one operator — rejected by the user (spec Q6).

### Key validation lives in ingestion, before any I/O (AC-4, AC-5)

`doc_type_for(key)` in `ingestion/ingest.py` parses `documents/<doc_type>/<file>` (exactly three
segments, case-sensitive, each non-empty) against `DOC_TYPES = frozenset({"cv", "perfil_tecnico", "intereses"})` and
raises `UnrecognizedDocumentKeyError` otherwise. `ingest_document` calls it **first**, so a bad key
is never downloaded, chunked, or embedded. It is a new exception defined in `ingestion/ingest.py`
(ingestion code, not a provider, so the repo's domain-error cause-chaining gate does not apply).

A shared `_ingest_keys(keys, …)` loop catches `UnsupportedDocumentTypeError` and
`UnrecognizedDocumentKeyError`, logs a warning, and continues. `ingest_all` and `main` (explicit
keys) both use it, so the rule is the same on both paths (AC-5, AC-9). The unsupported-*extension*
skip is a stated behavior (AC-9), not a side effect: an explicit key with an unsupported extension
used to abort the run while the same key under a prefix was skipped. The extension is only known
to be unsupported after the processor sees the file, so AC-9 (unlike AC-5) may download it. Any other exception propagates; `main` exits non-zero via the uncaught
error and earlier documents are already committed (AC-8).

Rejected: validating in the vector store (it should not know S3 key conventions); catching a broad
`Exception` in the loop (would hide AC-8 failures).

### Zero chunks fail before the write (AC-6)

After chunking, `ingest_document` raises `EmptyDocumentError(key)` when the list is empty, before
embedding and before `replace_document`. One check, in ingestion, so the provider stays a plain
store. Rejected: also guarding in the provider — a second place for the same rule.

### Convention is documented where operators read it

README (the local-ingest example, the `make ingest` example, the paragraph after it that says
prior chunks are deleted before new ones are inserted and unsupported extensions are skipped, the
"Upload the profile documents under a `documents/` prefix" paragraph and the `--prefix documents/`
production example), the
`Makefile` `ingest` comment, and `Guía de configuración AWS` (second brain, outside this repo —
updated after merge by the second-brain skill, not in this PR) gain the
`documents/<doc_type>/<file>` convention, the closed set, the skip-with-warning behavior, and the
orphan limitation (moving a file creates a new document; delete the old one by hand). Examples
become `documents/cv/cv.pdf` and `documents/perfil_tecnico/profile.pdf` (the old `profile.pdf`
example maps to `perfil_tecnico`).

## Affected layers

| Layer | File | Change |
|---|---|---|
| Ingestion | `ingestion/ingest.py` | `DOC_TYPES`, `doc_type_for`, two new exceptions, empty-document check, single `replace_document` call, shared `_ingest_keys` skip loop used by `ingest_all` and `main` |
| Integration (port) | `app/integrations/vector_store/base.py` | Protocol: add `replace_document`; remove `upsert_document`, `upsert_chunks`, `delete_by_document_id` |
| Integration (adapter) | `app/integrations/vector_store/pgvector_provider.py` | Implement `replace_document` (one session, upsert-first, delete, insert, one commit, rollback on error); remove the three old methods |
| Capability spec | `openspec/specs/document-ingestion/spec.md` | Reword "Ingesting a supported document" (doc_type), "Unsupported file type is rejected" (now skip-with-warning and continue, AC-9, instead of "fails with a clear error"), "Idempotent reindexing" (atomic replace, not delete-then-insert), add scenarios for key convention, skip, and rollback |
| Docs | `README.md`, `Makefile` (comment) | Convention, examples, limitation |
| Tests | see `tasks.md` | `test_ingest.py`, `test_pgvector_provider.py`, `test_pgvector_errors.py`, `test_factory.py`, `tests/api/fakes.py`, `tests/services/test_retrieval.py` |

Dependency direction is unchanged: ingestion → integration port; the adapter imports models; the
port imports nothing from ingestion. No schema change, no migration (`doc_type` is already a free
`String`).

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-1 | Failed replace leaves previous document intact | The single transaction in `PgVectorStoreProvider.replace_document` (one commit; rollback on any exception) | `test_pgvector_provider.py`: seed a document, then call `replace_document` with a new `doc_type`/version and two chunks, the second with `chunk_text=None` (violates `NOT NULL` when the insert flushes — a database-side failure raised **after** the registry upsert, the delete and the first insert ran in the same transaction); assert the old registry row (including `ingested_at`) and chunks are unchanged. A second case injects the failure in the delete step. (The wrong-dimension route is not used: pgvector may reject it client-side before any statement runs.) Ingest level: fake store raising in `replace_document` leaves the fake's prior state (fake mirrors all-or-nothing) |
| AC-2 | Exactly the latest run's chunks | The `delete(DocumentChunk)` inside `replace_document`, the only one in `app/` and `ingestion/` | `test_pgvector_provider.py` reindex test (replace twice with different chunk sets, search returns only the second) + the single-deleter gate below |
| AC-4, AC-5 | Only well-formed keys with a closed-set `doc_type` reach the store | `doc_type_for`, called first in `ingest_document` (before download, chunking, embedding). The store itself accepts any `str` `doc_type` — nothing below ingestion enforces the closed set, deliberately (it must not know S3 key conventions) | `test_ingest.py`: `test_doc_type_is_taken_from_the_type_folder`, `test_malformed_keys_are_skipped` (every key AC-5 lists, asserting the fake store, storage and embedder were never touched) |
| AC-7 | Concurrent runs never mix or double | The registry upsert at the top of `replace_document` (row lock until commit) | **Deterministic:** `test_pgvector_provider.py` holds the document's registry row locked from a second session (`SELECT … FOR UPDATE`), starts `replace_document` for the same id in a thread, asserts it has **not** finished after a short wait, releases the lock, and asserts it then finishes — a necessary condition only: any design that touches the registry row passes it, including the old non-atomic one. **Discriminating:** at most 3 threads (the provider pool is 1 + 2 overflow) replace one id with distinct chunk sets; stored chunks equal exactly one thread's set. Measured at implementation time: with the transaction split (commit after the registry upsert) this test failed 6 of 6 runs, and so did all three AC-1 tests; the lock-wait test still passed. The smoke test is probabilistic by nature, but it is the one that catches interleaving |

## Gates this change adds

- **Single-deleter gate** (`tests/architecture/`), an allow-list: in every module under `app/` and
  `ingestion/` that references `DocumentChunk` or the string `document_chunks`, any call named
  `delete` (bare, aliased import, `sqlalchemy.delete`, `.delete(...)`, `query(...).delete()`,
  `__table__.delete()`, `session.delete(...)`) or any string constant matching `DELETE` / `TRUNCATE`
  (a string constant, docstrings excluded, that contains `\b(DELETE|TRUNCATE)\b` anywhere — so a
  `WITH … DELETE FROM document_chunks` passes no better — case-insensitive; f-string literal pieces
  are checked individually) counts as a deletion. A module "references" the model if it imports
  `DocumentChunk` from `app.models.documents` (so the unrelated `DocumentChunk` dataclass in
  `document_processing` is out of scope) and uses a `Name` or an `Attribute` ending in
  `DocumentChunk`, or if it has a string constant containing `document_chunks`. Exactly one is allowed and it
  must sit lexically inside `PgVectorStoreProvider.replace_document`; anything else fails. Migrations
  and tests are excluded. **Not caught:** a deletion in a module that never names the model or the
  table (dynamic `getattr`/`metadata.tables[...]` access, a database-level cascade or trigger), and
  SQL assembled from non-literal parts. The self-test must flag each bypass variant above and accept
  the one permitted deletion.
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
recorded here; the single-deleter gate enforces the deletion half only (its limits are stated
above), the all-or-nothing half is proven by the AC-1 tests. The capability-level contract change is made
in `openspec/specs/document-ingestion/spec.md` as listed above.
