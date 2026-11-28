"""Tests for missing validator edge cases, security validations, and hashing."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from pydantic import ValidationError

from app.core.clock import FixedClock
from app.engine.canonical import compute_canonical_hash, compute_proposal_hash
from app.engine.comparator import rank_proposals
from app.engine.validator import validate_plan
from app.models.domain import (
    AircraftState,
    Flight,
    FlightChange,
    FlightStatus,
    ObjectiveTuple,
    Proposal,
    ReviewIssue,
    Weather,
)
from tests.unit.test_validator import load_policy, load_snapshot, load_weather

IST = timezone(timedelta(hours=5, minutes=30))
FIXED_NOW = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


def test_naive_datetime_auto_normalized():
    """Verify offset-naive datetime string parses without crashing validator comparisons."""
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    # Pass an offset-naive datetime string
    naive_str = "2026-12-01T12:15:00"
    ch = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I1",
        start=naive_str,
        end="2026-12-01T13:15:00",
        reason="Naive datetime test",
    )
    assert ch.start.tzinfo is not None

    res = validate_plan(
        snapshot,
        policy,
        weather,
        [ch, FlightChange(flight_id="F2", status=FlightStatus.deferred)],
        ["F1", "F2"],
        clock,
    )
    # Does not crash with TypeError!
    assert res.valid is True


def test_review_issue_rejects_whitespace_entity_ids():
    with pytest.raises(ValidationError) as exc:
        ReviewIssue(
            code="TEST_CODE",
            entity_ids=["   ", ""],
            requested_change="Fix something",
        )
    assert "ReviewIssue must cite at least one concrete non-empty entity ID" in str(exc.value)


def test_inverted_flight_durations_rejected():
    start = datetime(2026, 12, 1, 13, 0, tzinfo=IST)
    end = datetime(2026, 12, 1, 12, 0, tzinfo=IST)

    with pytest.raises(ValidationError) as exc:
        Flight(
            id="F_BAD",
            school_id="school_a",
            base_id="base_1",
            aircraft_id="A1",
            instructor_id="I1",
            student_id="S1",
            module="NAV",
            start=start,
            end=end,
        )
    assert "strictly after start" in str(exc.value)

    with pytest.raises(ValidationError) as exc:
        FlightChange(
            flight_id="F1",
            status=FlightStatus.scheduled,
            start=start,
            end=end,
        )
    assert "strictly after start" in str(exc.value)


def test_canonical_proposal_hash():
    p1 = Proposal(
        proposal_id="PROP-1",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[
            FlightChange(flight_id="F1", status=FlightStatus.deferred),
        ],
        objective=ObjectiveTuple(deferred_count=1, weighted_delay_minutes=0.0, substitution_count=0),
        decision_summary="Test",
    )
    h1 = compute_proposal_hash(p1)
    assert len(h1) == 64

    # Proposal hash should be identical even if proposal_hash field is changed
    p2 = p1.model_copy(update={"proposal_hash": "existing-hash"})
    assert compute_proposal_hash(p2) == h1

    # But changing content changes the hash
    p3 = p1.model_copy(update={"snapshot_revision": 2})
    assert compute_proposal_hash(p3) != h1


def test_rank_proposals_prioritizes_validity_over_objective():
    """Invalid plan with low delay must NEVER sort ahead of compliant plan."""
    invalid_plan = Proposal(
        proposal_id="P_INVALID",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[],
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=15.0, substitution_count=0),
        is_valid=False,  # Has violations!
    )
    valid_plan = Proposal(
        proposal_id="P_VALID",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[],
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=375.0, substitution_count=2),
        is_valid=True,
    )

    ranked = rank_proposals([invalid_plan, valid_plan])
    assert ranked[0].proposal_id == "P_VALID"
    assert ranked[1].proposal_id == "P_INVALID"


def test_student_and_aircraft_and_instructor_unavailable():
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    # 1. Aircraft availability: A2 ends at 17:00. Schedule flight extending to 17:15
    ch1 = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I1",
        start=datetime(2026, 12, 1, 16, 15, tzinfo=IST),
        end=datetime(2026, 12, 1, 17, 15, tzinfo=IST),
    )
    res = validate_plan(snapshot, policy, weather, [ch1, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert any(v.code == "AIRCRAFT_UNAVAILABLE" for v in res.violations)
    # Also instructor I1 is only available till 16:00!
    assert any(v.code == "INSTRUCTOR_UNAVAILABLE" for v in res.violations)


def test_student_and_instructor_conflicts():
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    # Force F1 to use S3 (who is already flying F3 from 11:00-12:00)
    # And F1 scheduled at 11:30-12:30 overlapping F3
    orig_f1 = next(f for f in snapshot.flights if f.id == "F1")
    orig_f1.student_id = "S3"
    orig_f1.instructor_id = "I2"  # I2 is also on F3!

    ch = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I2",
        start=datetime(2026, 12, 1, 11, 30, tzinfo=IST),
        end=datetime(2026, 12, 1, 12, 30, tzinfo=IST),
    )
    res = validate_plan(snapshot, policy, weather, [ch, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    codes = [v.code for v in res.violations]
    assert "STUDENT_CONFLICT" in codes
    assert "INSTRUCTOR_CONFLICT" in codes


def test_weather_interval_insufficient():
    snapshot = load_snapshot()
    policy = load_policy()
    clock = FixedClock(FIXED_NOW)

    # Weather only valid until 13:00, but flight ends at 13:15
    weather = Weather(
        school_id="school_a",
        base_id="base_1",
        evidence_id="WX-SHORT",
        version=1,
        observed_at=datetime(2026, 12, 1, 10, 25, tzinfo=IST),
        valid_from=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
        valid_to=datetime(2026, 12, 1, 13, 0, tzinfo=IST),  # stops at 13:00
        status="clear",
    )
    ch = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I1",
        start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
        end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
    )
    res = validate_plan(snapshot, policy, weather, [ch, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert any(v.code == "WEATHER_INTERVAL_INSUFFICIENT" for v in res.violations)


def test_scope_violation_foreign_aircraft():
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    # Add foreign aircraft to snapshot.aircraft list manually
    from app.models.domain import Aircraft
    snapshot.aircraft.append(
        Aircraft(
            id="B-A1",
            school_id="school_b",  # foreign school!
            base_id="base_1",
            version=1,
            state=AircraftState.operational,
            modules=["NAV", "BASIC"],
            available_from=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
            available_to=datetime(2026, 12, 1, 17, 0, tzinfo=IST),
        )
    )
    ch = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="B-A1",
        instructor_id="I1",
        start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
        end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
    )
    res = validate_plan(snapshot, policy, weather, [ch, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert any(v.code == "SCOPE_VIOLATION" for v in res.violations)


def test_unknown_entities_and_duplicate_changes():
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    ch_unknown_ac = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A999",  # Unknown
        instructor_id="I1",
        start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
        end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
    )
    res = validate_plan(snapshot, policy, weather, [ch_unknown_ac, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert any(v.code == "UNKNOWN_AIRCRAFT" for v in res.violations)

    # Duplicate change for F1
    res_dup = validate_plan(snapshot, policy, weather, [ch_unknown_ac, ch_unknown_ac], ["F1", "F2"], clock)
    assert any(v.code == "DUPLICATE_FLIGHT_CHANGE" for v in res_dup.violations)

    # Affected flight unresolved
    res_unresolved = validate_plan(snapshot, policy, weather, [ch_unknown_ac], ["F1", "F2"], clock)
    assert any(v.code == "AFFECTED_FLIGHT_UNRESOLVED" for v in res_unresolved.violations)


def test_turnaround_buffer_exact_boundary():
    """14-minute gap fails with AIRCRAFT_CONFLICT, while 15-minute gap passes."""
    snapshot = load_snapshot()
    policy = load_policy()
    weather = load_weather()
    clock = FixedClock(FIXED_NOW)

    # F3 ends at 12:00 on A2
    # 14-minute buffer: starts at 12:14 -> FAILS
    ch_14 = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I1",
        start=datetime(2026, 12, 1, 12, 14, tzinfo=IST),
        end=datetime(2026, 12, 1, 13, 14, tzinfo=IST),
    )
    res_14 = validate_plan(snapshot, policy, weather, [ch_14, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert any(v.code == "AIRCRAFT_CONFLICT" for v in res_14.violations)

    # 15-minute buffer: starts at 12:15 -> PASSES
    ch_15 = FlightChange(
        flight_id="F1",
        status=FlightStatus.scheduled,
        aircraft_id="A2",
        instructor_id="I1",
        start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
        end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
    )
    res_15 = validate_plan(snapshot, policy, weather, [ch_15, FlightChange(flight_id="F2", status=FlightStatus.deferred)], ["F1", "F2"], clock)
    assert not any(v.code == "AIRCRAFT_CONFLICT" for v in res_15.violations)
