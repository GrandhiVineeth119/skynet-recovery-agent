"""Unit tests for SQLAlchemy ORM models."""

from datetime import datetime, timezone
from pathlib import Path
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.session import Base
from app.models.db_models import (
    AircraftORM,
    ApprovalORM,
    DisruptionORM,
    FlightORM,
    IdempotencyRecordORM,
    InstructorORM,
    ProposalORM,
    RunORM,
    SnapshotORM,
    StudentORM,
    TraceEventORM,
    WeatherEvidenceORM,
)


@pytest.fixture
def test_db_session(tmp_path: Path):
    db_file = tmp_path / "orm_test.db"
    engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_create_and_query_snapshot(test_db_session: Session):
    now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
    snap = SnapshotORM(
        school_id="school_a",
        base_id="base_1",
        revision=1,
        policy_revision=1,
        updated_at=now,
    )
    test_db_session.add(snap)
    test_db_session.commit()

    saved = test_db_session.get(SnapshotORM, ("school_a", "base_1"))
    assert saved is not None
    assert saved.revision == 1


def test_flight_with_original_assignments(test_db_session: Session):
    now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
    flight = FlightORM(
        id="F1",
        school_id="school_a",
        base_id="base_1",
        version=1,
        aircraft_id="A1",
        instructor_id="I1",
        original_aircraft_id="A1",
        original_instructor_id="I1",
        student_id="S1",
        module="NAV",
        start=now,
        end=now,
        priority=3,
        status="scheduled",
    )
    test_db_session.add(flight)
    test_db_session.commit()

    saved = test_db_session.get(FlightORM, "F1")
    assert saved is not None
    assert saved.original_aircraft_id == "A1"
    assert saved.original_instructor_id == "I1"


def test_idempotency_composite_key(test_db_session: Session):
    now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
    rec1 = IdempotencyRecordORM(
        actor_id="actor_1",
        tenant_id="school_a",
        operation="apply",
        idempotency_key="key-uuid-1",
        payload_hash="hash1",
        status="completed",
        created_at=now,
    )
    # Same key-uuid-1, but different actor_id: must succeed due to composite PK!
    rec2 = IdempotencyRecordORM(
        actor_id="actor_2",
        tenant_id="school_a",
        operation="apply",
        idempotency_key="key-uuid-1",
        payload_hash="hash2",
        status="completed",
        created_at=now,
    )
    test_db_session.add_all([rec1, rec2])
    test_db_session.commit()

    records = test_db_session.scalars(select(IdempotencyRecordORM)).all()
    assert len(records) == 2


def test_trace_event_composite_key(test_db_session: Session):
    now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
    ev1 = TraceEventORM(
        trace_id="trace_abc",
        seq=1,
        run_id="run_1",
        occurred_at=now,
        event_type="disruption_loaded",
        actor="coordinator",
        scope="school_a/base_1",
        summary="A1 grounded",
        reference_ids=["A1"],
        payload={"reason": "maintenance"},
        redactions_applied=[],
    )
    ev2 = TraceEventORM(
        trace_id="trace_abc",
        seq=2,
        run_id="run_1",
        occurred_at=now,
        event_type="tool_call",
        actor="coordinator",
        scope="school_a/base_1",
        summary="read_snapshot",
        reference_ids=[],
        payload={"tool": "read_snapshot"},
        redactions_applied=[],
    )
    test_db_session.add_all([ev1, ev2])
    test_db_session.commit()

    events = test_db_session.scalars(
        select(TraceEventORM).where(TraceEventORM.trace_id == "trace_abc").order_by(TraceEventORM.seq)
    ).all()
    assert len(events) == 2
    assert events[0].seq == 1
    assert events[1].seq == 2
