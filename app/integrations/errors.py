"""SDK-free errors the providers raise, so the API layer never has to know an SDK.

A provider translates its SDK's failures into one of these at the boundary and chains the original
with `raise ... from exc`; `app.api.errors` maps them to HTTP responses. Neither class carries a
payload: the response body must never be built from an exception, so there is nothing here to build
it from.
"""


class ProviderThrottledError(Exception):
    """The upstream service refused the call because of rate or quota limits; retrying shortly may work."""


class ProviderUnavailableError(Exception):
    """The upstream service could not be reached or failed: service error, timeout, connection, DB."""


# The Bedrock error codes that mean "throttled" rather than "unavailable". Plain strings on purpose,
# so this module imports no SDK and both Bedrock providers share one definition instead of two
# copies that can drift. See spec OQ-1.
THROTTLING_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceQuotaExceededException",
    }
)
