"""Unit tests for injectable Clock implementations."""

from datetime import datetime, timedelta, timezone
import pytest

from app.core.clock import Clock, FixedClock, SystemClock


def test_system_clock_returns_timezone_aware():
    clock = SystemClock()
    now = clock.now()
    assert isinstance(clock, Clock)
    assert now.tzinfo is not None
    assert now.tzinfo == timezone.utc


def test_fixed_clock_advance_and_set():
    ist = timezone(timedelta(hours=5, minutes=30))
    base = datetime(2026, 12, 1, 10, 30, tzinfo=ist)

    clock = FixedClock(base)
    assert isinstance(clock, Clock)
    assert clock.now() == base

    # Advance by 15 minutes
    clock.advance(timedelta(minutes=15))
    assert clock.now() == datetime(2026, 12, 1, 10, 45, tzinfo=ist)

    # Set to a new instant
    target = datetime(2026, 12, 1, 13, 0, tzinfo=ist)
    clock.set(target)
    assert clock.now() == target


def test_fixed_clock_rejects_naive_datetime():
    naive = datetime(2026, 12, 1, 10, 30)
    with pytest.raises(ValueError) as exc:
        FixedClock(naive)
    assert "offset-aware datetime" in str(exc.value)

    ist = timezone(timedelta(hours=5, minutes=30))
    clock = FixedClock(datetime(2026, 12, 1, 10, 30, tzinfo=ist))
    with pytest.raises(ValueError) as exc:
        clock.set(naive)
    assert "offset-aware datetime" in str(exc.value)
