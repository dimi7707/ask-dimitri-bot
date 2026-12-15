# adb-005-structured-rag-logging — tasks

Ordered so the suite stays green at every step: the logging primitives first (nothing calls them
yet), then the request-id slice wired end to end, then the summary object, then the route wiring
that finally emits it. Merge after adb-004 or rebase (OQ-8).

## 1. Baseline

- [ ] 1.1 Run the full suite and record the passing count to compare against — `uv run pytest -q`
- [ ] 1.2 Confirm the gap reproduces today: a `/chat` call under `caplog` (INFO) yields no record
      from `app.api.routes.chat`, and no module configures logging for the app

## 2. Logging primitives (no behavior change yet)

- [ ] 2.1 Add `log_level: str = "INFO"` to `Settings` — **AC-8**, `app/core/config.py`; document
      `LOG_LEVEL` wherever the other env vars are documented (README / `.env.example` if present)
- [ ] 2.2 New `app/core/logging_config.py`: `request_id_var`, `RequestIdFilter`, `JsonFormatter`,
      `configure_logging(level)` per `plan.md` — **AC-8**
- [ ] 2.3 New `tests/core/test_logging_config.py` (root-logger state saved and restored by a
      fixture, so pytest's own handlers and other tests are unaffected):
      - `test_record_is_one_line_of_valid_json` — **AC-1/AC-8**, formats a record and `json.loads`
        the single line
      - `test_fields_extra_is_flattened_into_the_json_object` — **AC-2/AC-3**
      - `test_request_id_is_included_when_set_and_absent_otherwise` — **AC-6**
      - `test_configure_adds_one_stdout_handler_when_root_has_none` — **AC-8**, asserted through
        `capsys` output being JSON
      - `test_configure_reformats_an_existing_root_handler_without_adding_another` — **AC-8**,
        simulates the Lambda-installed handler
      - `test_configure_is_idempotent` — **AC-8**, calling twice yields one handler and one line
        per record
      - `test_log_level_is_applied` and `test_level_above_info_suppresses_info_records` — **AC-8**
      - `test_invalid_log_level_falls_back_to_info_and_warns` — **AC-8**
- [ ] 2.4 `tests/core/test_config.py::test_log_level_defaults_to_info_and_reads_env` — **AC-8**

## 3. Request id, end to end

- [ ] 3.1 New `app/api/middleware.py`: pure-ASGI `RequestIdMiddleware` (HTTP scopes only; Lambda id
      from `scope["aws.context"]`, else `uuid4().hex`; reset in `finally`) — **AC-6**
- [ ] 3.2 `app/main.py`: call `configure_logging(get_settings().log_level)` and
      `app.add_middleware(RequestIdMiddleware)` — **AC-6/AC-8**
- [ ] 3.3 New `tests/api/test_chat_logging.py` (first half; shared fixture capturing records with
      the real filter + formatter attached):
      - `test_all_records_of_a_request_share_one_request_id` — **AC-6**, includes the
        `classify_scope` warning, forced by a fake generator returning an unrecognized verdict
      - `test_two_requests_get_distinct_ids` — **AC-6**
      - `test_lambda_context_request_id_is_used` — **AC-6**, ASGI call with a scope carrying a fake
        `aws.context.aws_request_id`
      - `test_health_records_carry_a_request_id` — **AC-6** (OQ-7, app-wide)
      - `test_request_id_is_not_returned_to_the_client` — **AC-6/AC-9**, no id header in the
        response

## 4. The summary object

- [ ] 4.1 New `app/services/request_summary.py`: `AnsweredBy` enum, `RequestSummary` dataclass,
      `stage(name)` timing context manager over `time.perf_counter`, `emit()` building the dict
      from non-`None` fields only — **AC-1/AC-2/AC-3/AC-5**
- [ ] 4.2 New `tests/services/test_request_summary.py`:
      - `test_summary_has_exactly_the_documented_fields` — **AC-5**, asserts the closed set of
        field names (a new free-text field fails here)
      - `test_stage_records_elapsed_milliseconds` — **AC-2**, with a patched clock
      - `test_unrun_stages_and_retrieval_fields_are_absent_not_null` — **AC-2/AC-3**
      - `test_emit_logs_one_info_record_named_chat_request` — **AC-1**

## 5. Wire the route

- [ ] 5.1 `app/api/routes/chat.py`: wrap the classifier, `retrieve`, and `generate_answer` in
      `summary.stage(...)`; set `language`, `in_scope`, `best_score`, `chunks_retrieved`,
      `chunks_over_threshold` (same `>=` predicate the route already uses), and
      `similarity_threshold`; call `emit()` on each of the three success exits with the matching
      `AnsweredBy` — **AC-1..AC-4, AC-7, AC-9**. Response construction is untouched.
- [ ] 5.2 Second half of `tests/api/test_chat_logging.py`:
      - `test_scope_guard_summary` / `test_threshold_guard_summary` / `test_generation_summary` —
        **AC-4**, one each; the scope-guard one asserts `best_score`, `chunks_retrieved`,
        `chunks_over_threshold`, `similarity_threshold`, `retrieval_ms`, `generation_ms` are absent
        (**AC-3**); the threshold-guard one asserts `generation_ms` is absent and
        `chunks_over_threshold == 0` (**AC-2**)
      - `test_each_completed_request_emits_exactly_one_summary` — **AC-1**, over all three paths
      - `test_provider_failure_emits_no_summary` — **AC-1**, a fake that raises
      - `test_summary_contains_the_required_fields_and_valid_json` — **AC-2**
      - `test_summary_is_independent_of_include_debug_context` — **AC-7**, same request with the
        flag on and off, records equal after dropping `request_id`, `timestamp` and latencies
      - `test_no_log_contains_question_or_chunk_text` — **AC-5**, sentinel question and chunk text,
        all three paths, every captured record including `exc_text`
- [ ] 5.3 Confirm `tests/api/test_chat.py` passes unmodified — **AC-9**

## 6. Verify nothing else regressed

- [ ] 6.1 Confirm each new test fails against the pre-change code (stash-free: check out `main`'s
      `chat.py`/`main.py` in a scratch worktree or temporarily revert 5.1/3.2), so it guards the
      behavior instead of passing vacuously
- [ ] 6.2 Run the full suite and confirm it is green at the baseline count plus the new tests;
      lint clean
- [ ] 6.3 Local smoke: run the app, `POST /chat` once, check one JSON `chat_request` line on stdout
- [ ] 6.4 Tick the ticket's acceptance criteria and mark `spec.md` Status `Implemented`

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green,
lint clean. Post-deploy (outside the PR): the Logs Insights check in `plan.md` returns rows.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 4.1, 5.1 | `test_each_completed_request_emits_exactly_one_summary`, `test_provider_failure_emits_no_summary`, `test_emit_logs_one_info_record_named_chat_request` |
| AC-2 | 4.1, 5.1 | `test_summary_contains_the_required_fields_and_valid_json`, `test_stage_records_elapsed_milliseconds`, `test_unrun_stages_and_retrieval_fields_are_absent_not_null` |
| AC-3 | 4.1, 5.1 | `test_scope_guard_summary`, `test_threshold_guard_summary`, `test_generation_summary` |
| AC-4 | 5.1 | the three `*_summary` tests |
| AC-5 | 4.1, 5.1 | `test_no_log_contains_question_or_chunk_text`, `test_summary_has_exactly_the_documented_fields` |
| AC-6 | 2.2, 3.1, 3.2 | the five request-id tests in 3.3 |
| AC-7 | 5.1 | `test_summary_is_independent_of_include_debug_context` |
| AC-8 | 2.1, 2.2, 3.2 | the `test_logging_config.py` tests, `test_log_level_defaults_to_info_and_reads_env` |
| AC-9 | 5.1, 5.3 | `tests/api/test_chat.py` unmodified, `test_request_id_is_not_returned_to_the_client` |
