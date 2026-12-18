"""The one structured record `/chat` emits per request, built from typed fields only.

The summary carries ids, flags, counts, scores and timings — never the question, a chunk, or any text
a model produced — so the calibration data it exists for (which guard acted, how close the best score
came to the threshold) can sit in CloudWatch without the PII policy that would govern the question.
There is deliberately no free-text field: the formatter's allow-list drops anything outside the
typed keys, and a test pins this class's field set to that list.

Timing lives here, in the route's own layer, so the providers' `Protocol`s stay untouched.
"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum

logger = logging.getLogger(__name__)


class AnsweredBy(StrEnum):
    SCOPE_GUARD = "scope_guard"
    THRESHOLD_GUARD = "threshold_guard"
    GENERATION = "generation"
    RATE_LIMIT = "rate_limit"


@dataclass
class RequestSummary:
    language: str
    in_scope: bool | None = None
    answered_by: AnsweredBy | None = None
    best_score: float | None = None
    chunks_retrieved: int | None = None
    chunks_over_threshold: int | None = None
    similarity_threshold: float | None = None
    stage_ms: dict[str, float] = field(default_factory=dict)
    _started: float = field(default_factory=lambda: time.perf_counter(), repr=False)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Time one stage (`classifier`, `retrieval`, `generation`); it is recorded even if it raises."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.stage_ms[name] = round((time.perf_counter() - started) * 1000, 1)

    def record_retrieval(
        self,
        *,
        best_score: float,
        chunks_retrieved: int,
        chunks_over_threshold: int,
        similarity_threshold: float,
    ) -> None:
        self.best_score = best_score
        self.chunks_retrieved = chunks_retrieved
        self.chunks_over_threshold = chunks_over_threshold
        self.similarity_threshold = similarity_threshold

    def emit(self) -> None:
        """Log the summary as one INFO record.

        `latency_ms` runs from the start of the `/chat` handler to here, so it excludes Lambda cold
        start and HTTP parsing: it is the handler's own cost, not the client's end-to-end wait. Keys
        of anything that did not happen (no retrieval, a stage that never ran) are absent, not null.
        """
        fields: dict[str, object] = {
            "language": self.language,
            "in_scope": self.in_scope,
            "answered_by": str(self.answered_by) if self.answered_by else None,
            "best_score": self.best_score,
            "chunks_retrieved": self.chunks_retrieved,
            "chunks_over_threshold": self.chunks_over_threshold,
            "similarity_threshold": self.similarity_threshold,
            "latency_ms": round((time.perf_counter() - self._started) * 1000, 1),
        }
        fields.update({f"{name}_ms": elapsed for name, elapsed in self.stage_ms.items()})
        logger.info("chat_request", extra={"fields": {k: v for k, v in fields.items() if v is not None}})
