from app.integrations.errors import THROTTLING_ERROR_CODES


def test_throttling_error_codes_are_exactly_the_three_named_in_ac_1():
    """Literals written here, not read from the constant, so shrinking the set fails this test."""
    assert THROTTLING_ERROR_CODES == {
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceQuotaExceededException",
    }
