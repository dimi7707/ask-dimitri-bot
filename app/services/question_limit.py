"""The daily question limit as `/chat` uses it: ask the limiter, and never let it take the bot down.

This is the one place the limiter fails open. The counter protects against cost; it must not become
the thing that breaks the product, so any error from it admits the request, uncounted, and says so in
the log. The log line is fixed text plus the traceback of the *limiter's* error, which carries the SQL
and the day, never a question: the limiter is never handed one.
"""

import logging

from app.integrations.rate_limit.base import QuotaDecision, RateLimitProvider

logger = logging.getLogger(__name__)


def check_daily_limit(limiter: RateLimitProvider) -> QuotaDecision | None:
    """Count one question against today's allowance; return the decision, or `None` to admit unchecked.

    `Exception`, not just the provider's outage error: a missing table is a `ProgrammingError`, and
    the rule is that no failure of the counter stops a request. `BaseException` is left alone: a
    `KeyboardInterrupt` or `SystemExit` means stop now.
    """
    try:
        return limiter.consume_daily_question()
    except Exception:
        logger.exception("daily question limit unavailable; admitting the request uncounted")
        return None
