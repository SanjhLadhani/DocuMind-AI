class TransientError(Exception):
    """Retryable failure (rate limit, timeout, network)."""

    def __init__(self, message: str, retry_after: float | None = None, code: str = "transient"):
        super().__init__(message)
        self.retry_after = retry_after
        self.code = code


class PermanentError(Exception):
    """Non-retryable failure (corrupt page, invalid input)."""

    def __init__(self, message: str, code: str = "permanent"):
        super().__init__(message)
        self.code = code


class RateLimited(TransientError):
    def __init__(self, message: str = "rate limited", retry_after: float | None = None):
        super().__init__(message, retry_after, code="rate_limited")
