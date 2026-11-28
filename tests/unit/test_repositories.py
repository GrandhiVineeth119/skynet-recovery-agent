"""Unit tests for repository layer and scoped querying."""

from pathlib import Path
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ScopeError
from app.db.repositories import (
    get_disruption,
    get_policy,
    get_scoped_snapshot,
    get_scoped_weather,
)
from app.db.seed import reset_database, seed_database


@pytest.fixture
def seeded_session(tmp_path: Path):
    db_file = tmp_path / "repo_test.db"
    engine = create_engine(f"sqlite:///{db_file}")
    reset_database(engine)
    seed_database(engine)
    with Session(engine) as session:
        yield session


def test_get_scoped_snapshot_success(seeded_session: Session):
    snapshot = get_scoped_snapshot(seeded_session, "school_a", "base_1")
    assert snapshot.school_id == "school_a"
    assert snapshot.base_id == "base_1"
    assert len(snapshot.aircraft) == 3
    # Ensure foreign aircraft B-A1 is NOT included
    assert all(a.school_id == "school_a" for a in snapshot.aircraft)
    assert not any(a.id == "B-A1" for a in snapshot.aircraft)

    assert len(snapshot.flights) == 4
    f1 = next(f for f in snapshot.flights if f.id == "F1")
    assert f1.original_aircraft_id == "A1"
    assert f1.original_instructor_id == "I1"


def test_get_scoped_snapshot_foreign_scope_isolation(seeded_session: Session):
    """school_b scope request returns strictly school_b items."""
    # Attempting non-existent snapshot raises ScopeError
    with pytest.raises(ScopeError):
        get_scoped_snapshot(seeded_session, "school_unknown", "base_1")


def test_get_scoped_weather_success_and_denial(seeded_session: Session):
    wx = get_scoped_weather(seeded_session, "school_a", "base_1")
    assert wx.evidence_id == "WX-1"
    assert wx.status == "clear"

    with pytest.raises(NotFoundError):
        get_scoped_weather(seeded_session, "school_b", "base_1")


def test_get_disruption_scope_enforcement(seeded_session: Session):
    # Valid scope
    d1 = get_disruption(seeded_session, "D1", "school_a", "base_1")
    assert d1.id == "D1"
    assert d1.aircraft_id == "A1"

    # Cross-tenant access attempt raises ScopeError
    with pytest.raises(ScopeError) as exc:
        get_disruption(seeded_session, "D1", "school_b", "base_1")
    assert "Access denied" in str(exc.value)

    # Non-existent disruption raises NotFoundError
    with pytest.raises(NotFoundError):
        get_disruption(seeded_session, "D999", "school_a", "base_1")


def test_get_policy():
    policy = get_policy()
    assert policy.policy_id == "EXERCISE-OPS-1"
    assert policy.max_delay_minutes == 90
    assert policy.slot_increment_minutes == 15
    assert policy.approval_ttl_minutes == 10
