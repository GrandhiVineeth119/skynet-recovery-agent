"""Injectable clock protocol and implementations for time-controlled testing and production."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Protocol for time sources."""

    def now(self) -> datetime:
        """Return the current offset-aware datetime."""
        ...


class SystemClock:
    """Production clock using real system UTC time."""

    def now(self) -> datetime:
        """Return current real UTC datetime."""
        return datetime.now(timezone.utc)


class FixedClock:
    """Deterministic test clock initialized at a fixed instant with explicit advancement."""

    def __init__(self, initial_time: datetime):
        if initial_time.tzinfo is None:
            raise ValueError("FixedClock requires an offset-aware datetime (tzinfo cannot be None)")
        self._current_time: datetime = initial_time

    def now(self) -> datetime:
        """Return the current simulated instant."""
        return self._current_time

    def advance(self, delta: timedelta) -> None:
        """Advance the simulated clock by delta."""
        self._current_time += delta

    def set(self, new_time: datetime) -> None:
        """Set the simulated clock to a specific offset-aware datetime."""
        if new_time.tzinfo is None:
            raise ValueError("FixedClock requires an offset-aware datetime (tzinfo cannot be None)")
        self._current_time = new_time
