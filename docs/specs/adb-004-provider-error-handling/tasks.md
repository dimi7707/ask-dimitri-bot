# adb-004-provider-error-handling — tasks

Ordered so the suite stays green at every step. A thin end-to-end slice (domain errors + handlers +
the embeddings provider) lands first and proves the whole path; the other two providers and the gates
follow the same pattern. Nothing here adds infrastructure: no migration, flag, queue or setting.

## 1. Baseline

- [x] 1.1 Run the full suite and record the passing count — `uv run pytest -q`. Measured on `main`
      while drafting this spec: **171 passed, 8 skipped** (the skips are the pgvector tests needing a
      live database); re-measured at implementation time: **171 passed, 8 skipped**.
- [x] 1.2 Reproduce the defect: with the dependency overrides from `tests/api/test_chat.py`, make a fake
      embedder raise `RuntimeError("boom")` and, with `TestClient(app, raise_server_exceptions=False)`,
      record that `/chat` answers a bare `500` with a non-JSON `Internal Server Error` body and no
      fixed `detail`.
- [x] 1.3 Verify the Converse path: with the installed `langchain-aws`, make a stubbed
      `bedrock-runtime` client raise `ClientError({"Error": {"Code": "ThrottlingException"}}, "Converse")`
      under a real `ChatBedrock(model="amazon.nova-micro-v1:0", ...)` and record the exception that
      reaches the caller of `.invoke(...)` — `plan.md` Risks. If it is not the original `ClientError`,
      stop and widen the catch in the generation provider only (note the finding in the PR).
      *Recorded:* the original `botocore.exceptions.ClientError` reaches the caller unchanged, so the
      catch needed no widening.

## 2. Thin slice: domain errors, handlers, embeddings

- [x] 2.1 New `app/integrations/errors.py`: `ProviderThrottledError`, `ProviderUnavailableError`,
      `THROTTLING_ERROR_CODES` (`ThrottlingException`, `TooManyRequestsException`,
      `ServiceQuotaExceededException`). No imports beyond the stdlib — **AC-7**. Plus
      `test_throttling_error_codes_are_exactly_the_three_named_in_ac_1` in
      `tests/integrations/test_errors.py`, pinning the set's exact membership against three literals
      written in the test — **AC-1**
- [x] 2.2 New `app/api/errors.py`: three body constants, handlers for `ProviderThrottledError` (429),
      `ProviderUnavailableError` (503) and `Exception` (500), each logging
      `logger.error(..., exc_info=exc)` and never the question, and `register_exception_handlers(app)`.
      One-line call added in `app/main.py` — **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**
- [x] 2.3 `embeddings/bedrock_provider.py`: wrap `invoke_model(...)` and `response["body"].read()` in
      `try`; `ClientError` → throttled if the code is in `THROTTLING_ERROR_CODES` else unavailable;
      `BotoCoreError` → unavailable; every `raise ... from exc`. `json.loads` / `["embedding"]` stay
      outside — **AC-1**, **AC-2**, **AC-6**
- [x] 2.4 New `tests/api/test_chat_errors.py` (client built with `raise_server_exceptions=False`,
      providers overridden with fakes that raise the domain errors / `RuntimeError`):
      - `test_throttled_provider_error_returns_429_with_the_fixed_body` — **AC-1**, **AC-4**
      - `test_unavailable_provider_error_returns_503_with_the_fixed_body` — **AC-2**, **AC-4**
      - `test_unexpected_exception_returns_500_with_the_fixed_body` — **AC-3**, **AC-4**
      - `test_error_bodies_never_leak_the_exception_text_or_the_question` — **AC-4**, parametrized
        over the three statuses (429, 503, 500) with the **real** provider behind the override in
        each reachable cell (embeddings/generation for 429 and 503, vector store for 503, any for
        500), as `plan.md` states; the raised exception's message contains a fake ARN,
        `postgresql://user:secret@host/db` and the question; asserts the body equals the constant
        exactly, the sentinels are absent from `response.text`, and no `retry-after` header exists
      - `test_each_handled_failure_is_logged_at_error_with_its_original_cause` — **AC-5**, **AC-6**,
        parametrized over all three handlers (429, 503, 500) with the **real** provider behind the
        override, so the chain and the module named in the traceback are real; `caplog`: an `ERROR`
        record whose `exc_info` chain contains the original exception
      - `test_the_failure_log_never_contains_the_question` — **AC-5**, same parametrization,
        separate fixture: the question string is absent from every record the handler emits
      - `test_validation_unknown_route_and_wrong_method_keep_their_current_responses` — **AC-9**,
        asserts 422 shape (including its existing `input` field), 404 and 405 unchanged
- [x] 2.5 In `tests/integrations/embeddings/test_bedrock_provider.py`:
      - `test_embed_translates_a_throttling_client_error` — **AC-1**, **AC-6** (each code in
        of the three literals `ThrottlingException`, `TooManyRequestsException`,
        `ServiceQuotaExceededException`, written in the test and not read from
        `THROTTLING_ERROR_CODES`; asserts `__cause__ is original`)
      - `test_embed_translates_other_client_errors_and_botocore_errors_to_unavailable` — **AC-2**,
        **AC-6** (`AccessDeniedException`, `ReadTimeoutError`, `EndpointConnectionError`)
      - `test_embed_translates_a_failure_while_reading_the_response_body` — **AC-2** (the stream read)
      - `test_embed_does_not_translate_a_malformed_response` — **AC-3**, `JSONDecodeError` / `KeyError`
        escape as themselves
      - `test_a_client_error_with_a_degenerate_response_is_unavailable_not_a_key_error` — **AC-2**,
        `ClientError({}, "InvokeModel")` becomes `ProviderUnavailableError`
      - The existing `test_embed_propagates_errors_from_bedrock` (a `RuntimeError`) stays as is: it
        now documents that an untranslated error is not swallowed.
- [x] 2.6 End-to-end proof, in `tests/api/test_chat_errors.py`: real `BedrockEmbeddingProvider` with a
      fake client raising a throttling `ClientError`, wired through `dependency_overrides`, returns
      `429` — **AC-1** through the real translation and the real handler together

## 3. Generation provider

- [x] 3.1 `generation/bedrock_provider.py`: wrap `self._get_chat_model().invoke([...])` (so a failure
      building `ChatBedrock` is covered) with the same mapping as 2.3; `message.content` stays outside —
      **AC-1**, **AC-2**, **AC-6**
- [x] 3.2 In `tests/integrations/generation/test_bedrock_provider.py`:
      - `test_generate_translates_a_throttling_client_error` — **AC-1**, **AC-6**, parametrized over
        the same three literal codes
      - `test_generate_translates_other_client_errors_and_botocore_errors_to_unavailable` — **AC-2**,
        **AC-6**
      - `test_generate_translates_a_botocore_error_raised_while_building_the_chat_model` — **AC-2**
        (`NoCredentialsError`)
      - `test_generate_does_not_translate_an_untranslatable_failure` — **AC-3**, a non-transport
        exception raised by the chat model (e.g. `ValueError`) escapes as itself
      - The existing `RuntimeError` propagation tests (`:149`, `:319`) stay green unchanged.
- [x] 3.3 In `tests/api/test_chat_errors.py`: the scope-classifier call and the answer call each
      throttled via the real generation provider return `429`, and a non-throttling `ClientError` via
      the real generation provider returns `503` — **AC-1**, **AC-2** (two call sites, one provider).
      The vector store has no 429 path by decision (spec OQ-8); no test asserts one.

## 4. Vector-store provider

- [x] 4.1 `vector_store/pgvector_provider.py`: wrap the `similarity_search` session block;
      `sqlalchemy.exc.OperationalError` and `sqlalchemy.exc.TimeoutError` → unavailable, `from exc`.
      Write-path methods untouched — **AC-2**, **AC-6**
- [x] 4.2 New `tests/integrations/vector_store/test_pgvector_errors.py`, using a session double so
      the tests run **without** the live database (the existing `test_pgvector_provider.py` skips
      itself wholesale when Postgres is unreachable, so these must not live there):
      - `test_similarity_search_translates_an_operational_error` — **AC-2**, **AC-6**
      - `test_similarity_search_translates_pool_exhaustion` — **AC-2**, **AC-6**
      - `test_similarity_search_does_not_translate_a_programming_error` — **AC-3**
      - `test_write_path_errors_are_not_translated` — Non-goal guard: `upsert_document` still raises the
        raw `OperationalError`
- [x] 4.3 In `tests/api/test_chat_errors.py`: real `PgVectorStoreProvider` whose session raises
      `OperationalError`, wired through overrides, returns `503` — **AC-2**

## 5. Gates and capability spec

- [x] 5.1 New test in `tests/architecture/test_integration_boundaries.py`: an AST scan of every
      `*_provider.py` rejecting `raise ProviderThrottledError(...)` / `raise ProviderUnavailableError(...)`
      with no `from`, or `from None` — **AC-6**. Add a self-check that the scanner flags a synthetic bad
      source, so the gate cannot pass by finding nothing.
- [x] 5.2 Confirm the existing `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework`
      is green with the two new files and unmodified — **AC-7**
- [x] 5.3 Mangum path: in `tests/api/test_chat_errors.py`, invoke `app.main.handler` with an API Gateway
      event for `POST /chat` while a provider raises `RuntimeError`; assert statusCode 500 and the fixed
      body — **AC-3** (`plan.md`: behavior under Mangum is proven, not assumed). If Mangum replaces
      the body, stop and take the finding back to the spec.
- [x] 5.4 Success-path guard in `tests/api/test_chat.py` (existing suite must pass unmodified) and one
      added assertion that a normal request still returns 200 with the same body after the handlers
      are registered — **AC-8**
- [x] 5.5 `openspec/specs/rag-chat-api/spec.md`: add a "Provider failure responses" requirement with
      scenarios for 429, 503 and 500 and the fixed bodies, noting that an error body never contains
      provider text or the question — **AC-1**..**AC-4**

## 6. Verify nothing else regressed

- [x] 6.1 Confirm each new test fails against the unfixed code (stash the production change, or run
      the new tests on `main`), so it guards the regression instead of passing vacuously
- [x] 6.2 Run the full suite and lint (`uv run pytest -q`, repo lint command from `Makefile` /
      `pyproject.toml`) and confirm green at the baseline count plus the new tests
- [ ] 6.3 Tick the ticket's acceptance criteria in the second brain and close adb-004, noting that its
      first criterion is closed in the Bedrock-only form decided in spec OQ-8 (a throttled vector
      store has no 429); tell adb-006's owner that 500-with-CORS is theirs; record the two
      follow-ups noted by the spec (the `422` echoing `input`, the missing DB connect timeout) as new
      tickets

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged. No test, lint or build is run
as part of it.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green, lint
clean, the capability spec updated.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.2, 2.3, 3.1 | `test_throttled_provider_error_returns_429_with_the_fixed_body`; `test_embed_translates_a_throttling_client_error`; `test_generate_translates_a_throttling_client_error`; end-to-end 2.6, 3.3 (Bedrock providers only, per spec OQ-8) |
| AC-2 | 2.2, 2.3, 3.1, 4.1 | `test_unavailable_provider_error_returns_503_with_the_fixed_body`; the `*_translates_other_client_errors_*`, `*_botocore_error_*`, pool/operational tests; end-to-end 4.3 |
| AC-3 | 2.2, 2.5, 3.2, 4.2, 5.3 | `test_unexpected_exception_returns_500_with_the_fixed_body`; `test_embed_does_not_translate_a_malformed_response`; Mangum test 5.3 |
| AC-4 | 2.2, 2.4 | `test_error_bodies_never_leak_the_exception_text_or_the_question` |
| AC-5 | 2.2, 2.4 | `test_each_handled_failure_is_logged_at_error_with_its_original_cause`; `test_the_failure_log_never_contains_the_question` |
| AC-6 | 2.3, 3.1, 4.1, 5.1 | the three providers' `__cause__ is original` assertions (the enforcement); the AST gate in 5.1 (backstop); the log-chain test above |
| AC-7 | 2.1, 5.2 | existing `test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework` |
| AC-8 | 5.4 | the existing `tests/api/test_chat.py` suite, unmodified, plus the 5.4 assertion |
| AC-9 | 2.4 | `test_validation_unknown_route_and_wrong_method_keep_their_current_responses` |
