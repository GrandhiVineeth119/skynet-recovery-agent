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
    """Raised when model calls, tool calls, revision rounds, or planning deadline are exceeded."""
    pass
