# adb-008-atomic-ingest-doc-type — tasks

Ordered so the suite stays green at every step: the new operation is **added beside** the old ones,
ingestion is switched over, and only then are the old methods and their fakes removed. No
infrastructure is needed (no migration, flag, queue or index); the pgvector tests need the local
stack (`make up`).

## 1. Baseline

- [ ] 1.1 Start the local stack (`make up`) and run the full suite, including the pgvector tests
      (they skip when the database is unreachable — confirm none are skipped); record the passing
      count
- [ ] 1.2 Reproduce the defect: with a fake store whose `upsert_chunks` raises, run
      `ingest_document` and record that the document row exists with zero chunks and the old chunks
      are gone

## 2. Atomic replace in the vector store (thin slice, old methods still present)

- [ ] 2.1 Add `replace_document(document_id, filename, doc_type, version, chunks)` to the
      `VectorStoreProvider` Protocol — **AC-1, AC-2**, `base.py`
- [ ] 2.2 Implement it in `PgVectorStoreProvider`: one session; `INSERT … ON CONFLICT (id) DO UPDATE`
      on `documents` first, then `delete(DocumentChunk)`, then the chunk inserts, then one commit;
      explicit rollback on any exception — **AC-1, AC-2, AC-7**, `pgvector_provider.py`
- [ ] 2.3 Tests in `tests/integrations/vector_store/test_pgvector_provider.py` (written first,
      watched failing):
  - `test_replace_document_registers_the_document_and_makes_chunks_searchable` — AC-2
  - `test_replace_document_twice_leaves_only_the_second_runs_chunks` — AC-2
  - `test_replace_document_leaves_other_documents_untouched` — AC-2
  - `test_replace_document_failure_keeps_previous_registry_row_and_chunks` — AC-1 (wrong-dimension
    embedding makes the insert fail; assert filename, `doc_type`, version and chunks unchanged)
  - `test_concurrent_replace_document_leaves_exactly_one_runs_chunks` — AC-7 (threads, one id,
    distinct chunk sets; assert the stored set equals exactly one thread's set)
- [ ] 2.4 Add a write-path case for `replace_document` to
      `test_pgvector_errors.py::test_write_path_errors_are_not_translated` (an `OperationalError`
      still propagates untranslated) — **AC-8**

## 3. Ingestion: semantic `doc_type`, skip rules, empty documents

- [ ] 3.1 Add `DOC_TYPES`, `doc_type_for(key)`, `UnrecognizedDocumentKeyError` and
      `EmptyDocumentError` to `ingestion/ingest.py` — **AC-4, AC-5, AC-6**
- [ ] 3.2 `ingest_document`: validate the key first, raise on empty chunks before embedding, then a
      single `vector_store.replace_document(...)` call with the semantic `doc_type`; delete the
      three old calls — **AC-1, AC-3, AC-4, AC-6**
- [ ] 3.3 Extract `_ingest_keys` (skip `UnsupportedDocumentTypeError` and
      `UnrecognizedDocumentKeyError` with a warning, propagate everything else) and use it from
      both `ingest_all` and `main`'s explicit-keys path — **AC-5, AC-8**
- [ ] 3.4 Update the ingestion fakes in `tests/ingestion/test_ingest.py`: `FakeVectorStore` gains
      all-or-nothing `replace_document` (a failure injected before commit leaves state unchanged);
      migrate the existing tests' keys to `documents/cv/cv.pdf` and the expected `doc_type` to `cv`
- [ ] 3.5 New tests in `tests/ingestion/test_ingest.py`:
  - `test_doc_type_is_taken_from_the_type_folder` (parametrized over `cv`, `perfil_tecnico`,
    `intereses`) — AC-4
  - `test_key_with_unknown_folder_is_skipped_with_a_warning` and parametrized
    `test_malformed_keys_are_skipped` (`documents/cv.pdf`, `documents/CV/x.pdf`,
    `documents/cv/old/x.pdf`, `other/cv/x.pdf`): nothing downloaded, embedded or written,
    warning names the key — AC-5
  - `test_ingest_all_continues_after_an_unrecognized_key` — AC-5
  - `test_main_skips_unrecognized_explicit_keys_and_exits_zero` — AC-5
  - `test_failed_replace_leaves_the_previous_document_intact` — AC-1
  - `test_embedding_failure_writes_nothing` — AC-3
  - `test_zero_chunks_fails_and_keeps_the_previous_version` — AC-6
  - `test_reingesting_leaves_exactly_the_latest_chunks` (replaces today's reindex test) — AC-2
  - `test_a_non_key_failure_aborts_the_run_and_earlier_documents_stay_complete` — AC-8
- [ ] 3.6 Update `tests/integrations/vector_store/test_factory.py`, `tests/api/fakes.py` and
      `tests/services/test_retrieval.py` fakes to also implement `replace_document` (old methods
      still present here, so the suite stays green)

## 4. Remove the old write path

- [ ] 4.1 Remove `upsert_document`, `upsert_chunks` and `delete_by_document_id` from the Protocol,
      `PgVectorStoreProvider`, and all 4 fakes; delete or port their tests (the old
      `delete_by_document_id` and `upsert_chunks` pgvector tests are superseded by 2.3) — **AC-2**
- [ ] 4.2 Add the single-deleter gate in `tests/architecture/`: AST scan of `app/` and `ingestion/`
      for `delete(DocumentChunk …)` calls — exactly one, in `pgvector_provider.py` — and for raw
      `DELETE FROM document_chunks` strings and `session.delete(` calls — none. Include a
      self-test that a second `delete(DocumentChunk)` in a synthetic module is flagged and the
      permitted one is not — **AC-2**

## 5. Contract and docs

- [ ] 5.1 Update `openspec/specs/document-ingestion/spec.md`: `doc_type` scenario, atomic-replace
      wording in "Idempotent reindexing", scenarios for key convention, skip with warning, and
      rollback on failure
- [ ] 5.2 Update `README.md`: the `documents/<doc_type>/<file>` convention and closed set, examples
      become `documents/cv/cv.pdf`, skip-with-warning behavior, and the orphan limitation (moving a
      file creates a new document; delete the old one by hand)
- [ ] 5.3 Update `Guía de configuración AWS` in the second brain with the same convention (via the
      second-brain skill; outside this repo and this PR)

## 6. Verify nothing else regressed

- [ ] 6.1 Confirm each new test fails against the unfixed code (revert the change locally, or check
      the failing run from 2.3 / 3.5), so it guards the regression instead of passing vacuously
- [ ] 6.2 Run the full suite with the local stack up and confirm it is green at the baseline count
      plus the new tests, with **no** pgvector test skipped
- [ ] 6.3 Run the linter/formatter the repo defines in `pyproject.toml` and `Makefile` and confirm clean
- [ ] 6.4 Smoke test: `make ingest ARGS="documents/cv/cv.pdf documents/cv.pdf"` ingests the first as
      `doc_type=cv` and warns on the second with exit 0
- [ ] 6.5 Tick the ticket's acceptance criteria and close it

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked (except 5.3, done in the second brain after
merge), every AC covered by a named test, suite green including the pgvector tests, lint clean.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.2, 3.2 | `test_replace_document_failure_keeps_previous_registry_row_and_chunks`; `test_failed_replace_leaves_the_previous_document_intact` |
| AC-2 | 2.2, 4.1, 4.2 | `test_replace_document_twice_leaves_only_the_second_runs_chunks`; `test_replace_document_leaves_other_documents_untouched`; `test_reingesting_leaves_exactly_the_latest_chunks`; the single-deleter gate |
| AC-3 | 3.2 | `test_embedding_failure_writes_nothing` |
| AC-4 | 3.1, 3.2 | `test_doc_type_is_taken_from_the_type_folder` |
| AC-5 | 3.1, 3.3 | `test_key_with_unknown_folder_is_skipped_with_a_warning`; `test_malformed_keys_are_skipped`; `test_ingest_all_continues_after_an_unrecognized_key`; `test_main_skips_unrecognized_explicit_keys_and_exits_zero` |
| AC-6 | 3.1, 3.2 | `test_zero_chunks_fails_and_keeps_the_previous_version` |
| AC-7 | 2.2 | `test_concurrent_replace_document_leaves_exactly_one_runs_chunks` |
| AC-8 | 2.4, 3.3 | `test_a_non_key_failure_aborts_the_run_and_earlier_documents_stay_complete`; the `test_pgvector_errors.py` write-path case |
