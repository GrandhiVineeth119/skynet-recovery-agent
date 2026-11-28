"""Unit tests for deterministic validation engine (app/engine/validator.py)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from app.core.clock import FixedClock
from app.engine.validator import validate_plan
from app.models.domain import (
    AircraftState,
    FlightChange,
    FlightStatus,
    Policy,
    Snapshot,
    Weather,
)

DATA_DIR = Path(__file__).parent.parent.parent / "candidate_kit" / "data"
IST = timezone(timedelta(hours=5, minutes=30))
FIXED_NOW = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


def load_snapshot() -> Snapshot:
    raw = json.loads((DATA_DIR / "snapshot.json").read_text())
    return Snapshot(**raw)


def load_weather() -> Weather:
    raw = json.loads((DATA_DIR / "weather.json").read_text())
    return Weather(**raw)


def load_policy() -> Policy:
    raw = json.loads((DATA_DIR / "policies.json").read_text())
    return Policy(**raw)


class TestBasicRecovery:
    def setup_method(self):
        self.snapshot = load_snapshot()
        self.weather = load_weather()
        self.policy = load_policy()
        self.clock = FixedClock(FIXED_NOW)
        self.affected = ["F1", "F2"]

    def test_valid_sequential_recovery_a2(self):
        """
        Verify the canonical sequential recovery plan:
        - F1 on A2 after F3 (12:15–13:15, delay 75m)
        - 15m turnaround buffer on A2 (13:15–13:30)
        - F2 on A2 after F1 (13:30–14:30, delay 75m)
        Objective: (0, 375.0, 2)
        """
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
                reason="Rescheduled to A2 after F3",
            ),
            FlightChange(
                flight_id="F2",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 13, 30, tzinfo=IST),
                end=datetime(2026, 12, 1, 14, 30, tzinfo=IST),
                reason="Rescheduled to A2 after F1 + 15m turnaround buffer",
            ),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is True
        assert len(res.violations) == 0
        assert res.objective is not None
        assert res.objective.deferred_count == 0
        assert res.objective.weighted_delay_minutes == 375.0  # (3*75) + (2*75)
        assert res.objective.substitution_count == 2  # F1: A1->A2, F2: A1->A2

    def test_valid_recovery_defer_f2(self):
        """Recover F1 on A2 and explicitly defer F2."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
                reason="Rescheduled to A2",
            ),
            FlightChange(
                flight_id="F2",
                status=FlightStatus.deferred,
                reason="Explicitly deferred due to capacity",
            ),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is True
        assert res.objective.deferred_count == 1
        assert res.objective.weighted_delay_minutes == 225.0  # 3*75
        assert res.objective.substitution_count == 1

    def test_grounded_aircraft_rejected(self):
        """Assigning grounded A1 must be rejected with AIRCRAFT_GROUNDED."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A1",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 11, 0, tzinfo=IST),
                end=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
                reason="Attempted original A1",
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        codes = [v.code for v in res.violations]
        assert "AIRCRAFT_GROUNDED" in codes

    def test_turnaround_buffer_conflict(self):
        """Scheduling F1 on A2 at 12:00 overlapping F3's 15m turnaround buffer must fail."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 0, tzinfo=IST),  # F3 ends at 12:00, needs buffer till 12:15
                end=datetime(2026, 12, 1, 13, 0, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        codes = [v.code for v in res.violations]
        assert "AIRCRAFT_CONFLICT" in codes


class TestEligibilityConstraints:
    def setup_method(self):
        self.snapshot = load_snapshot()
        self.weather = load_weather()
        self.policy = load_policy()
        self.clock = FixedClock(FIXED_NOW)
        self.affected = ["F1", "F2"]

    def test_instructor_module_ineligibility(self):
        """Instructor I1 with BASIC only cannot instruct NAV flight F1."""
        for inst in self.snapshot.instructors:
            if inst.id == "I1":
                inst.modules = ["BASIC"]
                inst.version += 1
        self.snapshot.snapshot_revision += 1

        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "INSTRUCTOR_NOT_QUALIFIED" for v in res.violations)

    def test_aircraft_module_ineligibility(self):
        """Aircraft A3 (BASIC only) cannot fly NAV flight F1."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A3",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 11, 0, tzinfo=IST),
                end=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "AIRCRAFT_MODULE_UNSUPPORTED" for v in res.violations)

    def test_student_prerequisite_missing(self):
        """Student lacking NAV_CLEARANCE cannot fly NAV flight F1."""
        for s in self.snapshot.students:
            if s.id == "S1":
                s.completed_prerequisites = ["BASIC_CLEARANCE"]  # Missing NAV_CLEARANCE
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "PREREQUISITE_MISSING" for v in res.violations)

    def test_instructor_duty_hours_exceeded(self):
        """Instructor exceeding 240m daily limit must be rejected."""
        # Set I1 previous minutes to 200m. F1 (60m) would take it to 260m > 240m cap
        for inst in self.snapshot.instructors:
            if inst.id == "I1":
                inst.previous_flight_minutes = 200
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "INSTRUCTOR_HOURS_EXCEEDED" for v in res.violations)


class TestTimingAndWeatherConstraints:
    def setup_method(self):
        self.snapshot = load_snapshot()
        self.weather = load_weather()
        self.policy = load_policy()
        self.clock = FixedClock(FIXED_NOW)
        self.affected = ["F1", "F2"]

    def test_early_start_rejected(self):
        """Flight scheduled earlier than original start must fail."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 10, 45, tzinfo=IST),  # earlier than 11:00
                end=datetime(2026, 12, 1, 11, 45, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "EARLY_START" for v in res.violations)

    def test_duration_change_rejected(self):
        """Changing flight duration must fail."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
                end=datetime(2026, 12, 1, 13, 30, tzinfo=IST),  # 75m instead of 60m
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "DURATION_CHANGED" for v in res.violations)

    def test_delay_exceeds_90m_rejected(self):
        """Delay > 90m must fail."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 45, tzinfo=IST),  # 105m delay
                end=datetime(2026, 12, 1, 13, 45, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "EXCEEDS_MAX_DELAY" for v in res.violations)

    def test_invalid_delay_slot_rejected(self):
        """Delay not a multiple of 15m must fail."""
        changes = [
            FlightChange(
                flight_id="F1",
                status=FlightStatus.scheduled,
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 12, 20, tzinfo=IST),  # 80m delay
                end=datetime(2026, 12, 1, 13, 20, tzinfo=IST),
            ),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, self.weather, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "INVALID_DELAY_INCREMENT" for v in res.violations)

    def test_stale_weather_rejected(self):
        """Weather observed > 15m ago at validation time must fail."""
        # Fixed clock is 10:30. Weather observed at 10:00 (30m old)
        weather_stale = Weather(
            school_id="school_a",
            base_id="base_1",
            evidence_id="WX-STALE",
            version=1,
            observed_at=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
            valid_from=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
            valid_to=datetime(2026, 12, 1, 17, 0, tzinfo=IST),
            status="clear",
        )
        changes = [
            FlightChange(flight_id="F1", status=FlightStatus.deferred),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, weather_stale, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "WEATHER_STALE" for v in res.violations)

    def test_non_clear_weather_rejected(self):
        """Weather with status other than 'clear' must fail."""
        weather_adverse = Weather(
            school_id="school_a",
            base_id="base_1",
            evidence_id="WX-BAD",
            version=1,
            observed_at=datetime(2026, 12, 1, 10, 25, tzinfo=IST),
            valid_from=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
            valid_to=datetime(2026, 12, 1, 17, 0, tzinfo=IST),
            status="rain",
        )
        changes = [
            FlightChange(flight_id="F1", status=FlightStatus.deferred),
            FlightChange(flight_id="F2", status=FlightStatus.deferred),
        ]
        res = validate_plan(self.snapshot, self.policy, weather_adverse, changes, self.affected, self.clock)
        assert res.valid is False
        assert any(v.code == "WEATHER_NOT_CLEAR" for v in res.violations)
