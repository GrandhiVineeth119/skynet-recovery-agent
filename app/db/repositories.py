"""Database repositories providing clean, scoped domain objects from ORM records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ScopeError
from app.models.db_models import (
    AircraftORM,
    DisruptionORM,
    FlightORM,
    InstructorORM,
    SnapshotORM,
    StudentORM,
    WeatherEvidenceORM,
)
from app.models.domain import (
    Aircraft,
    AircraftState,
    Disruption,
    Flight,
    FlightStatus,
    Instructor,
    Policy,
    Snapshot,
    Student,
    Weather,
)

DEFAULT_DATA_DIR = Path(__file__).parent.parent.parent / "candidate_kit" / "data"


def get_scoped_snapshot(session: Session, school_id: str, base_id: str) -> Snapshot:
    """
    Retrieve snapshot for the requested tenant scope.
    Strictly filters all resources by (school_id, base_id).
    Raises ScopeError if no snapshot exists for that school/base.
    """
    snap_orm = session.get(SnapshotORM, (school_id, base_id))
    if snap_orm is None:
        raise ScopeError(f"No snapshot found for scope {school_id}/{base_id}")

    # Query scoped resources
    aircraft_orms = session.scalars(
        select(AircraftORM).where(
            AircraftORM.school_id == school_id,
            AircraftORM.base_id == base_id,
        )
    ).all()

    instructor_orms = session.scalars(
        select(InstructorORM).where(
            InstructorORM.school_id == school_id,
            InstructorORM.base_id == base_id,
        )
    ).all()

    student_orms = session.scalars(
        select(StudentORM).where(
            StudentORM.school_id == school_id,
            StudentORM.base_id == base_id,
        )
    ).all()

    flight_orms = session.scalars(
        select(FlightORM).where(
            FlightORM.school_id == school_id,
            FlightORM.base_id == base_id,
        )
    ).all()

    # Convert to pure domain models
    aircraft = [
        Aircraft(
            id=a.id,
            school_id=a.school_id,
            base_id=a.base_id,
            version=a.version,
            state=AircraftState(a.state),
            modules=a.modules,
            available_from=a.available_from,
            available_to=a.available_to,
        )
        for a in aircraft_orms
    ]

    instructors = [
        Instructor(
            id=i.id,
            school_id=i.school_id,
            base_id=i.base_id,
            version=i.version,
            modules=i.modules,
            max_daily_flight_minutes=i.max_daily_flight_minutes,
            previous_flight_minutes=i.previous_flight_minutes,
            available_from=i.available_from,
            available_to=i.available_to,
        )
        for i in instructor_orms
    ]

    students = [
        Student(
            id=s.id,
            school_id=s.school_id,
            base_id=s.base_id,
            version=s.version,
            completed_prerequisites=s.completed_prerequisites,
            available_from=s.available_from,
            available_to=s.available_to,
        )
        for s in student_orms
    ]

    flights = [
        Flight(
            id=f.id,
            school_id=f.school_id,
            base_id=f.base_id,
            version=f.version,
            aircraft_id=f.aircraft_id,
            instructor_id=f.instructor_id,
            original_aircraft_id=f.original_aircraft_id,
            original_instructor_id=f.original_instructor_id,
            student_id=f.student_id,
            module=f.module,
            start=f.start,
            end=f.end,
            priority=f.priority,
            status=FlightStatus(f.status),
        )
        for f in flight_orms
    ]

    return Snapshot(
        school_id=school_id,
        base_id=base_id,
        snapshot_revision=snap_orm.revision,
        policy_revision=snap_orm.policy_revision,
        clock_now=snap_orm.updated_at,
        aircraft=aircraft,
        instructors=instructors,
        students=students,
        flights=flights,
    )


def get_scoped_weather(session: Session, school_id: str, base_id: str) -> Weather:
    """
    Retrieve latest weather evidence for the requested scope.
    """
    wx_orm = session.scalars(
        select(WeatherEvidenceORM).where(
            WeatherEvidenceORM.school_id == school_id,
            WeatherEvidenceORM.base_id == base_id,
        )
    ).first()

    if wx_orm is None:
        raise NotFoundError(f"No weather evidence found for scope {school_id}/{base_id}")

    return Weather(
        school_id=wx_orm.school_id,
        base_id=wx_orm.base_id,
        evidence_id=wx_orm.evidence_id,
        version=wx_orm.version,
        observed_at=wx_orm.observed_at,
        valid_from=wx_orm.valid_from,
        valid_to=wx_orm.valid_to,
        status=wx_orm.status,
    )


def get_disruption(session: Session, disruption_id: str, school_id: str, base_id: str) -> Disruption:
    """
    Retrieve disruption event, asserting it belongs to the caller's verified scope.
    """
    dis_orm = session.get(DisruptionORM, disruption_id)
    if dis_orm is None:
        raise NotFoundError(f"Disruption {disruption_id} not found")

    if dis_orm.school_id != school_id or dis_orm.base_id != base_id:
        raise ScopeError(
            f"Access denied: Disruption {disruption_id} belongs to {dis_orm.school_id}/{dis_orm.base_id}, not {school_id}/{base_id}"
        )

    return Disruption(
        school_id=dis_orm.school_id,
        base_id=dis_orm.base_id,
        id=dis_orm.id,
        version=dis_orm.version,
        aircraft_id=dis_orm.aircraft_id,
        affected_flight_ids=dis_orm.affected_flight_ids,
        occurred_at=dis_orm.occurred_at,
        estimated_return=dis_orm.estimated_return,
        note=dis_orm.note,
    )


def get_policy(data_dir: Path = DEFAULT_DATA_DIR) -> Policy:
    """Load authoritative operational policy from policies.json."""
    raw = json.loads((data_dir / "policies.json").read_text())
    return Policy(**raw)
