# adb-007-normalize-message-content — tasks

Ordered so the suite is green at every commit (a red test and the code that turns it green land
together, 2.2 + 2.3): a thin end-to-end slice (list of text blocks through
`generate`) before the edge cases. No infrastructure is assumed — no migration, flag, queue or index.

## 1. Baseline

- [x] 1.1 Run the full suite and record the passing count to compare against
- [x] 1.2 Reproduce the defect: with a fake chat model whose `content` is
      `[{"type": "text", "text": "hi"}]`, call `BedrockGenerationProvider.generate` and
      `classify_scope`, and record that `generate` returns a list and `classify_scope` raises
      `AttributeError`

## 2. Thin slice: list of text blocks

- [x] 2.1 Let the fake chat model in `test_bedrock_provider.py` take any `content` (today it always
      wraps a `str`) — test helper only, existing assertions untouched — **AC-9**,
      `tests/integrations/generation/test_bedrock_provider.py`
- [x] 2.2 Add the failing test: list of two text blocks returns their text concatenated in order with
      no separator — **AC-2**, `tests/integrations/generation/test_bedrock_provider.py`
- [x] 2.3 Add `_extract_text` handling `str` and list-of-text-blocks, wired into the single `return`
      of `generate`; 2.2 turns green — **AC-1, AC-2**, `app/integrations/generation/bedrock_provider.py`

## 3. Breadth: remaining shapes and the no-text error

- [x] 3.1 Tests: a non-blank `str` is returned verbatim (including leading/trailing whitespace, not
      stripped); a list of bare `str` elements; a mixed list (text blocks, `str` elements, an
      `{"type": "image"}` block) returns only the text, with no exception and no log record
      (`caplog` empty, captured under `caplog.at_level(logging.DEBUG)` so a debug log cannot hide);
      a zero-width-space `str` (`"\u200b"`) is returned, not raised (AC-4's "whitespace is what
      `strip()` removes") — **AC-1, AC-2, AC-3**, `tests/integrations/generation/test_bedrock_provider.py`
- [x] 3.2 Tests: `{"type": "text"}` with no `text`, `{"type": "text", "text": 5}`, and list elements
      that are neither `str` nor `dict` (`None`, `7`) are ignored like non-text blocks when other text
      is present, with no exception and an empty `caplog` (DEBUG) — **AC-3**, same file
- [x] 3.3 Tests: parametrized no-text inputs `""`, `"  \n"`, `[]`, `[{"type": "image"}]`,
      `[{"type": "text"}]`, `[{"type": "text", "text": 5}]`, `[{"type": "text", "text": "  "}]`,
      `None`, `{}`, `7` each raise `EmptyGenerationError`; the message names the content's type (and a list's
      length) only; extra cases carry a sentinel that must not appear in it —
      `[{"type": "image", "x": "SENTINEL"}]`, `[{"type": "text", "text": 5, "x": "SENTINEL"}]`,
      `[{"type": "SENTINEL"}]` — **AC-4, AC-5**, same file
- [x] 3.4 Test: for every valid shape in 3.1 `isinstance(result, str)` and non-blank — **AC-5**, same
      file
- [x] 3.5 Add `EmptyGenerationError` and the blank/unexpected-type branch in `_extract_text`; 3.1–3.4
      go green — **AC-3, AC-4, AC-5**, `app/integrations/generation/bedrock_provider.py`

## 4. Service level

- [x] 4.1 Tests in `tests/services/test_generation.py` with a real `BedrockGenerationProvider` over the
      fake chat model: `generate_answer` returns the same string for list content as for the
      equivalent `str`; `classify_scope` returns `False` for `[{"type": "text", "text": "OUT_OF_SCOPE"}]`
      and `True` for `IN_SCOPE` — **AC-6**
- [x] 4.2 Test: `classify_scope` and `generate_answer` over the **real** `BedrockGenerationProvider`
      (fake chat model) whose content has no text raise
      `EmptyGenerationError`, and `classify_scope` does not log the adb-003 unrecognized-verdict
      warning nor return `True` — **AC-7**
- [x] 4.3 Test: a non-blank unrecognized verdict (`"MAYBE"`) still returns `True` and still logs the
      adb-003 warning — **AC-7** (unchanged fallback)

## 5. Verify nothing else regressed

- [x] 5.1 Confirm the list-content and no-text tests (2.2, 3.1 mixed/list cases, 3.2, 3.3, 3.4, 4.1,
      4.2) fail against the unfixed provider — set the `bedrock_provider.py` change aside in a WIP
      commit and check it out from `origin/main`, never `git stash` — so they guard the regression
      instead of passing vacuously. The verbatim-`str` case (3.1) and 4.3 pass on unfixed code by design:
      they are regression guards for behavior that must not change
- [x] 5.2 Run `tests/architecture/` and confirm green — **AC-8**
- [x] 5.3 Confirm the implementing PR's changed files are only `app/integrations/generation/bedrock_provider.py`
      under `app/`, plus tests and the spec status/ticket ticks — the ticket's confinement constraint
      (a process check; not an AC, since no gate can enforce it)
- [x] 5.4 Run the full suite and confirm it is green at the 1.1 count plus the new tests, with no
      existing assertion edited — **AC-9** (the repo defines no lint command)
- [x] 5.5 Set the spec Status to `Implemented`. `ticket.md` stays verbatim as the original request; the
      live ticket (second brain) is ticked and closed after this PR merges

---

## Definition of done

**This spec PR** (docs only): spec, plan, and tasks reviewed and merged.

**The implementing PR**: every task above checked, every AC covered by a named test, suite green,
`tests/architecture/` green.

## AC coverage

| AC | Task | Test that proves it |
|---|---|---|
| AC-1 | 2.3, 3.1 | `test_bedrock_provider.py`: non-blank `str` returned verbatim, unstripped |
| AC-2 | 2.2, 2.3, 3.1 | `test_bedrock_provider.py`: ordered concatenation, no separator; bare `str` elements |
| AC-3 | 3.1, 3.2, 3.5 | `test_bedrock_provider.py`: mixed and malformed blocks ignored, `caplog` empty |
| AC-4 | 3.3, 3.5 | `test_bedrock_provider.py`: parametrized no-text inputs raise `EmptyGenerationError` |
| AC-5 | 3.3, 3.4, 3.5 | `test_bedrock_provider.py`: raises for every no-text input incl. `None`/`{}`/`7`; `str` and non-blank for valid ones |
| AC-6 | 4.1 | `test_generation.py`: list content gives the same results as `str` content |
| AC-7 | 4.2, 4.3 | `test_generation.py`: no-text raises through `classify_scope`; `"MAYBE"` keeps the adb-003 fallback |
| AC-8 | 5.2 | `tests/architecture/test_integration_boundaries.py` |
| AC-9 | 2.1, 5.4 | Existing suite unchanged and green |
