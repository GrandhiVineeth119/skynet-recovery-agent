"""Unit tests for database seed and reset CLI functions."""

from pathlib import Path
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.seed import reset_database, seed_database
from app.models.db_models import (
    AircraftORM,
    DisruptionORM,
    FlightORM,
    InstructorORM,
    SnapshotORM,
    StudentORM,
    WeatherEvidenceORM,
)


@pytest.fixture
def temp_engine(tmp_path: Path):
    db_file = tmp_path / "seed_test.db"
    engine = create_engine(f"sqlite:///{db_file}")
    reset_database(engine)
    return engine


def test_seed_and_scope_isolation(temp_engine):
    counts = seed_database(temp_engine)

    assert counts["snapshots"] == 1
    assert counts["instructors"] == 2
    assert counts["students"] == 4
    assert counts["flights"] == 4
    assert counts["weather"] == 1
    assert counts["disruptions"] == 1

    with Session(temp_engine) as session:
        # Check school_a aircraft count: exactly 3 (A1, A2, A3)
        school_a_aircraft = session.scalars(
            select(AircraftORM).where(AircraftORM.school_id == "school_a")
        ).all()
        assert len(school_a_aircraft) == 3
        ids_a = {a.id for a in school_a_aircraft}
        assert ids_a == {"A1", "A2", "A3"}
        # B-A1 must NOT be in school_a!
        assert "B-A1" not in ids_a

        # B-A1 must belong strictly to school_b
        ba1 = session.get(AircraftORM, "B-A1")
        assert ba1 is not None
        assert ba1.school_id == "school_b"

        # Check disruption D1
        d1 = session.get(DisruptionORM, "D1")
        assert d1 is not None
        assert d1.affected_flight_ids == ["F1", "F2"]


def test_reset_clears_all_data(temp_engine):
    seed_database(temp_engine)
    with Session(temp_engine) as session:
        assert len(session.scalars(select(FlightORM)).all()) == 4

    # Reset
    reset_database(temp_engine)
    with Session(temp_engine) as session:
        assert len(session.scalars(select(FlightORM)).all()) == 0
