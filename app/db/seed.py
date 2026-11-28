"""Database seed and reset functions loading authoritative candidate kit fixtures."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.db.session import Base
from app.models.db_models import (
    AircraftORM,
    DisruptionORM,
    FlightORM,
    InstructorORM,
    SnapshotORM,
    StudentORM,
    WeatherEvidenceORM,
)

DEFAULT_DATA_DIR = Path(__file__).parent.parent.parent / "candidate_kit" / "data"


def reset_database(engine: Engine) -> None:
    """Drop all tables and recreate clean schema."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def seed_database(engine: Engine, data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, int]:
    """
    Seed database with fixture data.
    Enforces tenant isolation by stripping foreign_scope from school_a.
    """
    counts = {
        "snapshots": 0,
        "aircraft": 0,
        "instructors": 0,
        "students": 0,
        "flights": 0,
        "weather": 0,
        "disruptions": 0,
    }

    with Session(engine) as session:
        # 1. Load snapshot.json
        snapshot_raw = json.loads((data_dir / "snapshot.json").read_text())

        snap_orm = SnapshotORM(
            school_id=snapshot_raw["school_id"],
            base_id=snapshot_raw["base_id"],
            revision=snapshot_raw.get("snapshot_revision", 1),
            policy_revision=snapshot_raw.get("policy_revision", 1),
            updated_at=datetime.fromisoformat(snapshot_raw["clock_now"]),
        )
        session.merge(snap_orm)
        counts["snapshots"] += 1

        # Fleet aircraft (school_a)
        for ac in snapshot_raw["aircraft"]:
            ac_orm = AircraftORM(
                id=ac["id"],
                school_id=ac["school_id"],
                base_id=ac["base_id"],
                version=ac.get("version", 1),
                state=ac["state"],
                modules=ac["modules"],
                available_from=datetime.fromisoformat(ac["available_from"]),
                available_to=datetime.fromisoformat(ac["available_to"]),
            )
            session.merge(ac_orm)
            counts["aircraft"] += 1

        # Optional: Seed foreign_scope under school_b scope to verify cross-tenant isolation
        if "foreign_scope" in snapshot_raw and "aircraft" in snapshot_raw["foreign_scope"]:
            foreign_school = snapshot_raw["foreign_scope"]["school_id"]
            foreign_base = snapshot_raw["foreign_scope"]["base_id"]
            for ac in snapshot_raw["foreign_scope"]["aircraft"]:
                ac_orm = AircraftORM(
                    id=ac["id"],
                    school_id=foreign_school,
                    base_id=foreign_base,
                    version=ac.get("version", 1),
                    state=ac["state"],
                    modules=ac["modules"],
                    available_from=datetime.fromisoformat(snapshot_raw["clock_now"]),
                    available_to=datetime.fromisoformat(snapshot_raw["clock_now"]),
                )
                session.merge(ac_orm)
                counts["aircraft"] += 1

        # Instructors
        for inst in snapshot_raw["instructors"]:
            inst_orm = InstructorORM(
                id=inst["id"],
                school_id=inst["school_id"],
                base_id=inst["base_id"],
                version=inst.get("version", 1),
                modules=inst["modules"],
                max_daily_flight_minutes=inst.get("max_daily_flight_minutes", 240),
                previous_flight_minutes=inst.get("previous_flight_minutes", 0),
                available_from=datetime.fromisoformat(inst["available_from"]),
                available_to=datetime.fromisoformat(inst["available_to"]),
            )
            session.merge(inst_orm)
            counts["instructors"] += 1

        # Students
        for stu in snapshot_raw["students"]:
            stu_orm = StudentORM(
                id=stu["id"],
                school_id=stu["school_id"],
                base_id=stu["base_id"],
                version=stu.get("version", 1),
                completed_prerequisites=stu["completed_prerequisites"],
                available_from=datetime.fromisoformat(stu["available_from"]),
                available_to=datetime.fromisoformat(stu["available_to"]),
            )
            session.merge(stu_orm)
            counts["students"] += 1

        # Flights
        for fl in snapshot_raw["flights"]:
            fl_orm = FlightORM(
                id=fl["id"],
                school_id=fl["school_id"],
                base_id=fl["base_id"],
                version=fl.get("version", 1),
                aircraft_id=fl["aircraft_id"],
                instructor_id=fl["instructor_id"],
                original_aircraft_id=fl["aircraft_id"],
                original_instructor_id=fl["instructor_id"],
                student_id=fl["student_id"],
                module=fl["module"],
                start=datetime.fromisoformat(fl["start"]),
                end=datetime.fromisoformat(fl["end"]),
                priority=fl.get("priority", 1),
                status=fl.get("status", "scheduled"),
            )
            session.merge(fl_orm)
            counts["flights"] += 1

        # 2. Load weather.json
        weather_raw = json.loads((data_dir / "weather.json").read_text())
        wx_orm = WeatherEvidenceORM(
            evidence_id=weather_raw["evidence_id"],
            school_id=weather_raw["school_id"],
            base_id=weather_raw["base_id"],
            version=weather_raw.get("version", 1),
            observed_at=datetime.fromisoformat(weather_raw["observed_at"]),
            valid_from=datetime.fromisoformat(weather_raw["valid_from"]),
            valid_to=datetime.fromisoformat(weather_raw["valid_to"]),
            status=weather_raw["status"],
        )
        session.merge(wx_orm)
        counts["weather"] += 1

        # 3. Load disruption.json
        disruption_raw = json.loads((data_dir / "disruption.json").read_text())
        dis_orm = DisruptionORM(
            id=disruption_raw["id"],
            school_id=disruption_raw["school_id"],
            base_id=disruption_raw["base_id"],
            version=disruption_raw.get("version", 1),
            aircraft_id=disruption_raw["aircraft_id"],
            affected_flight_ids=disruption_raw["affected_flight_ids"],
            occurred_at=datetime.fromisoformat(disruption_raw["occurred_at"]),
            estimated_return=datetime.fromisoformat(disruption_raw["estimated_return"]),
            note=disruption_raw["note"],
        )
        session.merge(dis_orm)
        counts["disruptions"] += 1

        session.commit()

    return counts
