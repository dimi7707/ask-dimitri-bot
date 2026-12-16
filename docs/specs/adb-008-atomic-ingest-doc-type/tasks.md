# adb-008-atomic-ingest-doc-type — tasks

Ordered so the suite stays green at every step: the new operation is **added beside** the old ones,
ingestion is switched over, and only then are the old methods and their fakes removed. No
infrastructure is needed (no migration, flag, queue or index); the pgvector tests need the local
stack (`make up`).

## 1. Baseline

- [x] 1.1 Start the local stack (`make up`) and run the full suite, including the pgvector tests
      (they skip when the database is unreachable — confirm none are skipped); record the passing
      count
- [x] 1.2 Reproduce the defect: with a fake store whose `upsert_chunks` raises, run
      `ingest_document` and record that the document row exists with zero chunks and the old chunks
      are gone

## 2. Atomic replace in the vector store (thin slice, old methods still present)

- [x] 2.1 Add `replace_document(document_id, filename, doc_type, version, chunks)` to the
      `VectorStoreProvider` Protocol and, in the same step, to the 4 fakes (`test_factory.py` asserts
      `isinstance(..., VectorStoreProvider)` on a `runtime_checkable` Protocol, so a fake without it
      turns red) — **AC-1, AC-2**, `base.py`, `tests/integrations/vector_store/test_factory.py`,
      `tests/api/fakes.py`, `tests/services/test_retrieval.py`, `tests/ingestion/test_ingest.py`.
      The ingestion `FakeVectorStore.replace_document` is all-or-nothing (a failure injected before
      commit leaves state unchanged); fake-level tests prove ingestion's control flow only — the
      real-database proof of AC-1 is in 2.3
- [x] 2.2 Implement it in `PgVectorStoreProvider`: one session; `INSERT … ON CONFLICT (id) DO UPDATE`
      on `documents` first, then `delete(DocumentChunk)`, then the chunk inserts, then one commit;
      explicit rollback on any exception — **AC-1, AC-2, AC-7**, `pgvector_provider.py`
- [x] 2.3 Tests in `tests/integrations/vector_store/test_pgvector_provider.py` (written first,
      watched failing):
  - `test_replace_document_registers_the_document_and_makes_chunks_searchable` — AC-2
  - `test_replace_document_twice_leaves_only_the_second_runs_chunks` — AC-2
  - `test_replace_document_leaves_other_documents_untouched` — AC-2
  - `test_replace_document_failure_keeps_previous_registry_row_and_chunks` — AC-1 (second chunk has
    `chunk_text=None`, a `NOT NULL` violation raised at flush after the upsert, delete and first
    insert ran; assert filename, `doc_type`, version, `ingested_at` and chunks unchanged), plus a
    case with the failure injected in the delete step (a test that wraps `Session.exec` to raise
    when the statement is the chunk `DELETE`), plus a **first-time** case: a new document whose
    chunk write fails leaves no `documents` row
  - `test_replace_document_refreshes_ingested_at_and_registers_a_new_document` — AC-2 (registry row
    describes the latest run): first-time registration succeeds and a replace refreshes `ingested_at`
  - `test_replace_document_waits_for_a_held_lock_on_the_registry_row` — AC-7, the proof: a second
    session holds the row via `SELECT … FOR UPDATE`; `replace_document` must still be blocked after
    a short wait and complete only after the lock is released
  - `test_concurrent_replace_document_leaves_exactly_one_runs_chunks` — AC-7, smoke only (≤ 3
    threads, one id, distinct chunk sets; stored set equals exactly one thread's set)
- [x] 2.4 Port `test_pgvector_errors.py::test_write_path_errors_are_not_translated` from
      `upsert_document` to `replace_document` (an `OperationalError` still propagates untranslated),
      extending its `RaisingSession` double with whatever `replace_document` calls (`execute`,
      `add`, `commit`, `rollback`) so it fails with `OperationalError` and not `AttributeError`.
      This guards error propagation in the provider; the run-level exit status of AC-8 is proven in 3.5

## 3. Ingestion: semantic `doc_type`, skip rules, empty documents

- [x] 3.1 Add `DOC_TYPES`, `doc_type_for(key)`, `UnrecognizedDocumentKeyError` and
      `EmptyDocumentError` to `ingestion/ingest.py` — **AC-4, AC-5, AC-6**
- [x] 3.2 `ingest_document`: validate the key first, raise on empty chunks before embedding, then a
      single `vector_store.replace_document(...)` call with the semantic `doc_type`; delete the
      three old calls — **AC-1, AC-3, AC-4, AC-6**. Land this in one commit with 3.4: validating the
      key first turns the existing `documents/cv.pdf` tests red until their keys are migrated
- [x] 3.3 Extract `_ingest_keys` (skip `UnsupportedDocumentTypeError` and
      `UnrecognizedDocumentKeyError` with a warning, propagate everything else) and use it from
      both `ingest_all` and `main`'s explicit-keys path — **AC-5, AC-8, AC-9**
- [x] 3.4 Migrate the existing ingestion tests' keys to the convention: `documents/cv.pdf` →
      `documents/cv/cv.pdf` with expected `doc_type` `cv`, and the unsupported-extension tests
      `test_ingest_document_rejects_an_unsupported_file_type_without_persisting_anything`
      (`documents/notes.txt`) and `test_ingest_all_skips_unsupported_files_and_still_ingests_the_supported_ones`
      (`documents/readme.txt`) to well-formed keys such as `documents/cv/notes.txt`, so they keep
      exercising the extension path rather than the key-shape path
- [x] 3.5 New tests in `tests/ingestion/test_ingest.py`:
  - `test_doc_type_is_taken_from_the_type_folder` (parametrized over `cv`, `perfil_tecnico`,
    `intereses`) — AC-4
  - `test_key_with_unknown_folder_is_skipped_with_a_warning` and parametrized
    `test_malformed_keys_are_skipped` (every key AC-5 lists: `documents/cv.pdf`, `documents/CV/x.pdf`,
    `documents/cv/old/x.pdf`, `documents/otros/x.pdf`, `documents/cv/`; plus `other/cv/x.pdf`):
    nothing downloaded, embedded or written, warning names the key — AC-5
  - `test_ingest_all_continues_after_an_unrecognized_key` — AC-5
  - `test_unsupported_extension_is_skipped_on_both_the_prefix_and_explicit_paths` — AC-9
  - `test_main_skips_unrecognized_explicit_keys_and_exits_zero` — AC-5, AC-9 (calls `main([...])`
    with the four `get_*_provider` names in `ingestion.ingest` monkeypatched to fakes; asserts it
    returns 0)
  - `test_failed_replace_leaves_the_previous_document_intact` — AC-1
  - `test_embedding_failure_writes_nothing` — AC-3
  - `test_zero_chunks_fails_and_keeps_the_previous_version` — AC-6
  - `test_reingesting_leaves_exactly_the_latest_chunks` (replaces today's reindex test) — AC-2
  - `test_a_non_key_failure_aborts_the_run_and_earlier_documents_stay_complete` — AC-8, parametrized
    over a failing embedder, `replace_document` raising, and a zero-chunk document (through
    `main([...])` with the same monkeypatching). The exception propagating out of `main` is the
    accepted proxy for the non-zero process exit status; the earlier document's chunks are still in
    the fake, and keys after the failing one are never processed. Also asserts the zero-chunk error
    names the key — AC-6

## 4. Remove the old write path

- [x] 4.1 Remove `upsert_document`, `upsert_chunks` and `delete_by_document_id` from the Protocol,
      `PgVectorStoreProvider`, and all 4 fakes; delete or port their tests (the old
      `delete_by_document_id` and `upsert_chunks` pgvector tests are superseded by 2.3). Port,
      by name: `test_pgvector_provider.py::test_similarity_search_ranks_closer_vectors_first` and
      `::test_similarity_search_respects_top_k` (seed through `replace_document`),
      `test_factory.py::test_fake_vector_store_upsert_delete_and_similarity_search` — **AC-2**
- [x] 4.2 Add the single-deleter gate in `tests/architecture/` exactly as specified in `plan.md`
      ("Gates this change adds": allow-list, one deletion lexically inside
      `PgVectorStoreProvider.replace_document`, all listed call forms and `DELETE`/`TRUNCATE`
      strings). Self-test: each bypass variant (aliased import, `sqlalchemy.delete`,
      `delete(models.DocumentChunk)`, `.query(...).delete()`, `__table__.delete()`, `session.delete`,
      raw and f-string `DELETE`/`TRUNCATE`, a second delete in another method of the provider) is
      flagged in a synthetic module, and the one permitted deletion is not — **AC-2**

## 5. Contract and docs

- [x] 5.1 Update `openspec/specs/document-ingestion/spec.md`: `doc_type` scenario, the "Unsupported
      file type is rejected" scenario (now skip-with-warning and continue, AC-9), atomic-replace
      wording in "Idempotent reindexing", scenarios for key convention, skip with warning, and
      rollback on failure
- [x] 5.2 Update `README.md` (local-ingest example, `make ingest` example, the "Upload the profile
      documents under a `documents/` prefix" paragraph, the production `--prefix documents/`
      example) and the `Makefile` `ingest` comment: the `documents/<doc_type>/<file>` convention and
      closed set, examples become `documents/cv/cv.pdf` and `documents/perfil_tecnico/profile.pdf`, skip-with-warning behavior,
      the paragraph describing delete-then-insert reindexing and skipped extensions, and the orphan
      limitation (moving a file creates a new document; delete the old one by hand)
- [ ] 5.3 Update `Guía de configuración AWS` in the second brain with the same convention (via the
      second-brain skill; outside this repo and this PR)

## 6. Verify nothing else regressed

- [x] 6.1 Confirm each new test fails against the unfixed code (revert the change locally, or check
      the failing run from 2.3 / 3.5), so it guards the regression instead of passing vacuously.
      Exempt: `test_embedding_failure_writes_nothing` (AC-3), which guards behavior that already
      holds today (embeddings are computed before any write) and passes unfixed by design. For AC-7,
      split the transaction (commit after the registry upsert) and confirm the concurrent smoke
      test and the AC-1 tests fail — the lock-wait test is a necessary condition only and still
      passes (recorded in the PR)
- [x] 6.2 Run the full suite with the local stack up and confirm it is green at the baseline count
      plus the new tests, with **no** pgvector test skipped (the pgvector module skips silently when
      Postgres is unreachable and the repo has no CI, so this manual check is the gate for AC-1,
      AC-2 and AC-7)
- [x] 6.3 No linter or formatter is configured in `pyproject.toml` or the `Makefile` today; there is
      nothing to run here beyond the suite
- [x] 6.4 Smoke test (run with an explicit malformed key only; no Bedrock call was made, see PR): `make ingest ARGS="documents/cv/cv.pdf documents/cv.pdf"` ingests the first as
      `doc_type=cv` and warns on the second with exit 0
- [ ] 6.5 Tick the ticket's acceptance criteria and close it

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked (except 5.3, done in the second brain after
merge), every AC covered by a named test, suite green including the pgvector tests.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.2, 3.2 | `test_replace_document_failure_keeps_previous_registry_row_and_chunks` (database failure and delete-step failure cases); `test_failed_replace_leaves_the_previous_document_intact` |
| AC-2 | 2.2, 4.1, 4.2 | `test_replace_document_refreshes_ingested_at_and_registers_a_new_document`; `test_replace_document_twice_leaves_only_the_second_runs_chunks`; `test_replace_document_leaves_other_documents_untouched`; `test_reingesting_leaves_exactly_the_latest_chunks`; the single-deleter gate |
| AC-3 | 3.2 | `test_embedding_failure_writes_nothing` |
| AC-4 | 3.1, 3.2 | `test_doc_type_is_taken_from_the_type_folder` |
| AC-5 | 3.1, 3.3 | `test_key_with_unknown_folder_is_skipped_with_a_warning`; `test_malformed_keys_are_skipped`; `test_ingest_all_continues_after_an_unrecognized_key`; `test_main_skips_unrecognized_explicit_keys_and_exits_zero` |
| AC-6 | 3.1, 3.2 | `test_zero_chunks_fails_and_keeps_the_previous_version` |
| AC-7 | 2.2 | `test_replace_document_waits_for_a_held_lock_on_the_registry_row` (proof); `test_concurrent_replace_document_leaves_exactly_one_runs_chunks` (smoke) |
| AC-8 | 3.3 | `test_a_non_key_failure_aborts_the_run_and_earlier_documents_stay_complete` (via `main`); `test_pgvector_errors.py` write-path case guards error propagation (2.4) |
| AC-9 | 3.3, 3.5 | `test_unsupported_extension_is_skipped_on_both_the_prefix_and_explicit_paths`; `test_main_skips_unrecognized_explicit_keys_and_exits_zero` |
