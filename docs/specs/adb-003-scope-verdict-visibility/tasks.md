# adb-003-scope-verdict-visibility — tasks

Ordered so the suite stays green at every step: the schema ceiling (independent, no shared state)
lands first, then the classifier logging (touches a second file, needs the new import).

## 1. Baseline

- [x] 1.1 Run the full suite and record the passing count to compare against — `uv run pytest -q`
      → **163 passed, 8 skipped**, recorded 2026-12-10.
- [x] 1.2 Confirm the two gaps reproduce today: `ChatRequest(question="x" * 10_000)` constructs
      without error, and a `classify_scope` call fed an unrecognized verdict (e.g. `"banana"`)
      produces no log output under `caplog` at any level.

## 2. Question length ceiling

- [x] 2.1 Add `max_length=500` to `ChatRequest.question`'s existing `Field(...)` — **AC-1**,
      `app/models/schemas.py`
- [x] 2.2 New `tests/models/test_schemas.py`:
      - `test_question_over_500_characters_is_rejected` — **AC-1**, asserts
        `ChatRequest(question="x" * 501)` raises `pydantic.ValidationError`
      - `test_question_at_exactly_500_characters_is_accepted` — **AC-1** (boundary), 500 is the
        ceiling, not the first rejected length
      - `test_question_well_under_the_limit_is_accepted_and_stripped` — **AC-2**, a normal short
        question still constructs and still gets the existing whitespace-stripping behavior from
        `_reject_blank_question`, unaffected by the new constraint
- [x] 2.3 Add a scenario to `openspec/specs/rag-chat-api/spec.md`'s "Chat endpoint contract"
      requirement for the new 422 path (see `plan.md`'s "Affected layers" section for the exact
      scenario text) — **AC-1**, keeps the capability spec from going stale the moment this ships,
      following the precedent `adb-002`'s OQ-7 set for the same situation

## 3. Scope-verdict logging

- [x] 3.1 In `app/services/generation.py`: import `IN_SCOPE_LABEL` alongside the existing
      `OUT_OF_SCOPE_LABEL` import; add `import logging` and a module-level
      `logger = logging.getLogger(__name__)` — `plan.md` "Use the standard-library `logging`
      module"
- [x] 3.2 In `classify_scope`: normalize the verdict once into `normalized_verdict`, log the
      **original** `verdict` at `WARNING` when `normalized_verdict` is neither `OUT_OF_SCOPE_LABEL`
      nor `IN_SCOPE_LABEL`, and return based on `normalized_verdict` — **AC-3**, **AC-4**, **AC-5**,
      `app/services/generation.py`
- [x] 3.3 In `tests/services/test_generation.py`:
      - `test_classify_scope_logs_the_raw_verdict_when_unrecognized` — **AC-3**, provider answers
        `"no estoy seguro"`, assert it appears in `caplog.text` at `WARNING` level or above
      - `test_classify_scope_does_not_log_an_explicit_in_scope_verdict` — **AC-4**, provider
        answers `"IN_SCOPE"`, assert `caplog` captured nothing
      - `test_classify_scope_does_not_log_an_explicit_out_of_scope_verdict` — **AC-4**, provider
        answers `"OUT_OF_SCOPE"`, assert `caplog` captured nothing (the existing fallback path is
        not an anomaly either)
      - `test_classify_scope_log_never_contains_the_question_text` — **AC-6**, use a distinctive
        `QUESTION` value and an unrecognized verdict, assert the question string is not a substring
        of `caplog.text`
- [x] 3.4 Run `test_classify_scope_falls_back_to_in_scope_on_an_unexpected_classifier_answer`
      (existing, `tests/services/test_generation.py:83`) unmodified and confirm it still passes —
      **AC-5**'s direct proof that the fallback's return value is untouched

## 4. Verify nothing else regressed

- [x] 4.1 Confirm each new test from tasks 2.2 and 3.3 fails against the pre-task-2/3 code, so each
      one guards its regression instead of passing vacuously
- [x] 4.2 Run the full suite and confirm it is green at **163 passed + 7 new, 8 skipped**
- [x] 4.3 Tick the ticket's acceptance criteria in `ticket.md` and close it; update the roadmap note
      in the second brain (`Projects/Ask Dimitri Bot/Docs/Estado actual - Pasos a seguir.md`, item
      **C3**) from "pendiente" to done, the way `adb-001`/`adb-002` are marked there today

---

## Definition of done

**This spec PR** (docs only): `spec.md`, `plan.md`, and `tasks.md` reviewed and merged.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green
at 170 passed / 8 skipped, no new lint or type errors (none configured in this repo today — see
roadmap item C7), and `openspec/specs/rag-chat-api/spec.md` updated per task 2.3.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.1, 2.2, 2.3 | `test_question_over_500_characters_is_rejected`, `test_question_at_exactly_500_characters_is_accepted`, `tests/api/test_chat.py::test_question_over_the_length_ceiling_returns_422_without_calling_any_provider` (HTTP-layer proof, added after independent review) |
| AC-2 | 2.1, 2.2 | `test_question_well_under_the_limit_is_accepted_and_stripped` |
| AC-3 | 3.1, 3.2, 3.3 | `test_classify_scope_logs_the_raw_verdict_when_unrecognized` |
| AC-4 | 3.2, 3.3 | `test_classify_scope_does_not_log_an_explicit_in_scope_verdict`, `test_classify_scope_does_not_log_an_explicit_out_of_scope_verdict` |
| AC-5 | 3.2, 3.4 | `test_classify_scope_falls_back_to_in_scope_on_an_unexpected_classifier_answer` (existing, unmodified) |
| AC-6 | 3.2, 3.3 | `test_classify_scope_log_never_contains_the_question_text` |
