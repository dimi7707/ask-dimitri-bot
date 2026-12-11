# adb-003-scope-verdict-visibility — plan

## Context

Today:

- `app/models/schemas.py:6-7` — `ChatRequest.question: str = Field(min_length=1, ...)`, followed by
  a `@field_validator` (`_reject_blank_question`, default `mode="after"`) that strips and rejects a
  blank result. No upper bound exists.
- `app/services/generation.py:20-28` — `classify_scope` calls `provider.generate(...)` with
  `SCOPE_CLASSIFIER_PROMPT`, then returns `verdict.strip().upper() != OUT_OF_SCOPE_LABEL`. Only
  `OUT_OF_SCOPE_LABEL` is imported from `app.core.prompts`; `IN_SCOPE_LABEL` is not.
- `app/main.py` registers no `logging.basicConfig` / `dictConfig`, and no module under `app/` calls
  the `logging` module today (confirmed by search) — this change introduces the first log call in
  the codebase.
- `classify_scope` has exactly one caller: `app/api/routes/chat.py:34` (confirmed by grep in the
  blindspot pass) — a single chokepoint for every AC below.

## Decisions

### Add `max_length=500` to the existing `Field(...)` on `ChatRequest.question`

Matches the pattern already in place for `min_length=1` — same field, same mechanism, FastAPI turns
a `pydantic.ValidationError` into a `422` automatically, so no new error-handling code is needed.

*Rejected:* a custom `field_validator` that checks `len(value) > 500` and raises manually. It would
duplicate what `Field(max_length=...)` already does for free, and would produce a different error
shape than the one `min_length` already produces on the same field — two validation mechanisms on
one field for no reason.

### `max_length` counts the raw (pre-strip) string, same as `min_length` does today

Pydantic v2 applies `Field` core constraints (`min_length`, `max_length`) before a `mode="after"`
`field_validator` runs, so `max_length=500` is checked on the value exactly as received, before
`_reject_blank_question`'s `.strip()`. A question of 500 real characters plus trailing whitespace
can therefore be rejected even though its stripped content is shorter.

*Rejected:* counting the stripped length instead (would require a `mode="before"` or a manual
length check inside `_reject_blank_question`). The ticket's own number (500) is explicitly "plenty"
for a professional-profile question, not a tight budget where a few whitespace characters at the
margin matter — and `min_length=1` already has the identical pre-strip-counting property today
(`" "` passes `min_length=1`, then gets rejected by the validator, not by the length constraint).
Changing only the upper bound's counting rule would make the two constraints on the same field
inconsistent with each other for no stated requirement.

### Use the standard-library `logging` module, with a module-level logger in `generation.py`

```python
import logging

logger = logging.getLogger(__name__)
```

No new dependency — `logging` is stdlib. This is the first logger in the codebase, so it also sets
the pattern roadmap item **C4** (RAG-wide structured logging) will either follow or deliberately
replace; this change does not attempt to anticipate C4's shape beyond that.

*Rejected:* adding `structlog` or another structured-logging library now. Nothing in `pyproject.toml`
depends on one today, introducing one is infrastructure the ticket did not ask for, and C4 — which
explicitly owns "logging estructurado del camino RAG" — is the place that decision belongs; doing it
here would make C4's choice for it by accident.

### `classify_scope` imports `IN_SCOPE_LABEL`, normalizes the verdict once, and logs on the
### unrecognized branch only

```python
from app.core.prompts import IN_SCOPE_LABEL, OUT_OF_SCOPE_LABEL, SCOPE_CLASSIFIER_PROMPT, SYSTEM_PROMPT

def classify_scope(question: str, *, provider: GenerationProvider) -> bool:
    verdict = provider.generate(system_prompt=SCOPE_CLASSIFIER_PROMPT, question=question, context=[])
    normalized_verdict = verdict.strip().upper()
    if normalized_verdict not in (OUT_OF_SCOPE_LABEL, IN_SCOPE_LABEL):
        logger.warning("classify_scope received an unrecognized verdict: %r", verdict)
    return normalized_verdict != OUT_OF_SCOPE_LABEL
```

The comparison normalizes once and reuses the result for both the log guard and the return value,
so AC-3/AC-4's guard and AC-5's return value can never disagree about which branch they are in.

### The log message carries the original `verdict`, not `normalized_verdict`

AC-3 says "that raw verdict string" — read as the literal provider output, not the
stripped/uppercased value used for comparison. Logging the original preserves exactly what the
model returned (trailing whitespace, casing, stray punctuation), which is the detail that would
tell an operator whether the model is drifting in a specific, fixable way (e.g. consistently
appending punctuation) versus answering something unrelated.

*Rejected:* logging `normalized_verdict`. It is what the comparison uses, but normalizing before
logging throws away the one piece of information — the exact shape of the unexpected answer — that
AC-3 exists to capture.

## Affected layers

| Layer | File | Change |
|---|---|---|
| Schema / API contract | `app/models/schemas.py` | Add `max_length=500` to `ChatRequest.question`'s existing `Field(...)` |
| Service | `app/services/generation.py` | Import `IN_SCOPE_LABEL`; add a module-level `logger`; normalize the verdict once in `classify_scope` and log on the unrecognized branch |
| Tests (new) | `tests/models/test_schemas.py` | AC-1, AC-2 |
| Tests (existing, extended) | `tests/services/test_generation.py` | AC-3, AC-4, AC-5 (re-confirm unchanged), AC-6 |

No change to the dependency direction: `app/api/routes/chat.py` imports both `app.models.schemas`
and `app.services.generation` today; neither of those two modules imports the other, and this
change does not introduce such an import.

## Invariant → enforcement

| AC | Invariant | Chokepoint | Proof |
|---|---|---|---|
| AC-1 | `question` has a hard length ceiling | `Field(max_length=500)` on `ChatRequest.question`, `app/models/schemas.py` | `tests/models/test_schemas.py::test_question_over_500_characters_is_rejected` (new) |
| AC-5 | `classify_scope`'s fallback decision is unchanged | the single `return normalized_verdict != OUT_OF_SCOPE_LABEL` statement, `app/services/generation.py` | existing `tests/services/test_generation.py::test_classify_scope_falls_back_to_in_scope_on_an_unexpected_classifier_answer`, run unmodified |
| AC-6 | the log record never carries the question text | the single `logger.warning(...)` call site inside `classify_scope` | `tests/services/test_generation.py::test_classify_scope_logs_the_raw_verdict_without_the_question` (new) — asserts the question string is not a substring of `caplog.text` |

## Gates this change adds

None. `Field(max_length=500)` is enforcement via Pydantic's own validation, not a new static gate,
and the logging behavior is proven by targeted unit tests rather than a lint rule or architecture
test. There is nothing here for `tests/architecture/test_integration_boundaries.py` to check —
`logging` is stdlib, not one of the forbidden SDK prefixes.

## Risks / trade-offs

- **The log could itself carry injected text.** `verdict` is the provider's raw output, and
  `SCOPE_CLASSIFIER_PROMPT` already instructs the model to ignore instructions embedded in the
  question — but a sufficiently successful injection could still make the model echo question
  content back as its "verdict". Accepted: the existing injection-resistance tests
  (`tests/api/test_chat.py`, §11.4) cover the question and retrieved chunks being treated as data,
  and the worst case here is an odd string landing in CloudWatch, not a security boundary being
  crossed. Not defended against further — doing so would be speculative hardening beyond what the
  ticket asks for.
- **500 could reject a legitimate question.** Accepted per the ticket's own number, which states
  it is generous for a question about Dimitri's professional profile; no mechanism is planned to
  tune it beyond editing the literal (deliberately not configurable — see `spec.md` non-goals).
- **`WARNING` could prove noisy if the classifier drifts often.** If `SCOPE_CLASSIFIER_PROMPT`
  changes later and the model stops answering in the expected format reliably, this would produce a
  `WARNING` on a large fraction of requests. Accepted as the correct failure mode: a noisy log is
  exactly the signal that the prompt (not this guard) needs attention, and silence would be the
  worse outcome `spec.md`'s OQ-1 was written to avoid.

## Rollout & rollback

- **Rollout:** ships in the normal PR merge-and-deploy cycle. No feature flag — both changes are
  additive for every input already inside the new bounds (a question ≤ 500 chars behaves
  identically; an `IN_SCOPE`/`OUT_OF_SCOPE` verdict is never logged, only the previously-silent
  unrecognized case now is).
- **Rollback:** revert the commit. Both changes are localized to two files with no migration and no
  persisted state to unwind.
- **Post-deploy signal:** a `WARNING`-level log line matching "unrecognized verdict" appearing in
  CloudWatch Logs Insights is the signal this change exists to produce — its absence does not mean
  failure, it means the classifier has not drifted yet. A spike in `422` responses right after
  deploy would be the signal for AC-1, though none is expected under normal traffic.

## ADR impact

None. No architectural rule is established or changed. This repo keeps no ADR directory (same
finding `adb-002`'s plan recorded) — the EARS/invariant conventions in `docs/specs/README.md` are
the only governing document, and nothing here revises it.
