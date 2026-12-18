from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class QuotaDecision:
    """The outcome of asking for one question's worth of the day's allowance."""

    allowed: bool
    # Whole seconds until the next midnight in the configured zone, at least 1. Meaningful when
    # `allowed` is False; computed either way, because it is a clock reading and costs nothing.
    retry_after_seconds: int


@runtime_checkable
class RateLimitProvider(Protocol):
    """The daily allowance of questions, counted in a store shared by every application instance."""

    def consume_daily_question(self) -> QuotaDecision:
        """Count one question against today's allowance, or refuse it, in a single atomic step.

        Takes no argument: the provider cannot receive the question, so it can neither store nor log
        it. An admitted call is counted for good; a refused one leaves the count where it was.
        """
        ...
