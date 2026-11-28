"""Custom exceptions for Skynet agent and database operations."""

class SkynetError(Exception):
    """Base exception for Skynet application."""
    pass


class ScopeError(SkynetError):
    """Raised when cross-tenant access is attempted or scope verification fails."""
    pass


class NotFoundError(SkynetError):
    """Raised when an entity, disruption, or snapshot cannot be found."""
    pass


class ConflictError(SkynetError):
    """Raised during optimistic locking conflict, stale revisions, or idempotency payload mismatch."""
    pass


class BudgetExceededError(SkynetError):
    """Raised when model calls, tool calls, or revision rounds are exceeded."""
    pass


class DeadlineExceededError(BudgetExceededError):
    """Raised when the 90-second planning deadline is exceeded."""
    pass


class UnknownToolError(SkynetError):
    """Raised when an unmapped or invalid tool is called by an agent."""
    pass


class InvalidToolArgumentsError(SkynetError):
    """Raised when tool arguments fail schema validation."""
    pass


class ProviderError(SkynetError):
    """Base class for model provider errors."""
    def __init__(self, message: str, status_code: int = 500):
        super().__init__(message)
        self.status_code = status_code


class ProviderRateLimitError(ProviderError):
    """Raised on HTTP 429 rate limit with Retry-After duration."""
    def __init__(self, message: str = "Provider rate limit exceeded", retry_after: float = 1.0):
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


class ProviderAuthError(ProviderError):
    """Raised on HTTP 401 or 403 permanent authentication/authorization failure."""
    def __init__(self, message: str = "Provider authentication failed", status_code: int = 403):
        super().__init__(message, status_code=status_code)


class ProviderUnavailableError(ProviderError):
    """Raised on HTTP 503 service unavailable or transient downstream outage."""
    def __init__(self, message: str = "Provider service unavailable", status_code: int = 503):
        super().__init__(message, status_code=status_code)
