import logging

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.integrations.errors import ProviderUnavailableError
from app.integrations.rate_limit.base import QuotaDecision
from app.services.question_limit import check_daily_limit


class _Limiter:
    def __init__(self, outcome):
        self._outcome = outcome
        self.calls = 0

    def consume_daily_question(self) -> QuotaDecision:
        self.calls += 1
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome


def test_a_decision_is_returned_as_it_is():
    decision = QuotaDecision(allowed=False, retry_after_seconds=30)

    assert check_daily_limit(_Limiter(decision)) is decision


@pytest.mark.parametrize(
    "error",
    [
        ProviderUnavailableError("down"),
        ProgrammingError("INSERT INTO daily_question_count", {}, Exception("relation does not exist")),
        OperationalError("INSERT", {}, Exception("connection refused")),
        RuntimeError("anything at all"),
    ],
    ids=["outage", "missing-table", "operational", "unexpected"],
)
def test_any_error_admits_the_request_and_logs_one_error_with_its_traceback(error, caplog):
    limiter = _Limiter(error)

    with caplog.at_level(logging.ERROR, logger="app.services.question_limit"):
        decision = check_daily_limit(limiter)

    assert decision is None
    assert limiter.calls == 1
    (record,) = [r for r in caplog.records if r.name == "app.services.question_limit"]
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None and record.exc_info[1] is error


@pytest.mark.parametrize("signal", [KeyboardInterrupt, SystemExit])
def test_a_request_to_stop_is_not_swallowed(signal):
    with pytest.raises(signal):
        check_daily_limit(_Limiter(signal()))
