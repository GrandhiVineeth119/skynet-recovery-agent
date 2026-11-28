"""Unit tests for Pydantic domain models against real fixtures and edge cases."""

import json
from pathlib import Path
import pytest
from pydantic import ValidationError

from app.models.domain import (
    Aircraft,
    Disruption,
    Flight,
    Identity,
    Instructor,
    ObjectiveTuple,
    Policy,
    ReviewIssue,
    Snapshot,
    Student,
    Weather,
)

DATA_DIR = Path(__file__).parent.parent.parent / "candidate_kit" / "data"


def test_load_all_candidate_kit_fixtures():
    """Verify all real JSON fixtures in candidate_kit/data deserialize cleanly into Pydantic models."""
    # 1. snapshot.json
    snapshot_raw = json.loads((DATA_DIR / "snapshot.json").read_text())
    snapshot = Snapshot(**snapshot_raw)
    assert snapshot.school_id == "school_a"
    assert len(snapshot.aircraft) == 3
    assert len(snapshot.instructors) == 2
    assert len(snapshot.students) == 4
    assert len(snapshot.flights) == 4

    # Check original assignments initialized properly on Flight
    f1 = next(f for f in snapshot.flights if f.id == "F1")
    assert f1.original_aircraft_id == "A1"
    assert f1.original_instructor_id == "I1"

    # 2. weather.json
    weather_raw = json.loads((DATA_DIR / "weather.json").read_text())
    weather = Weather(**weather_raw)
    assert weather.evidence_id == "WX-1"
    assert weather.status == "clear"

    # 3. disruption.json
    disruption_raw = json.loads((DATA_DIR / "disruption.json").read_text())
    disruption = Disruption(**disruption_raw)
    assert disruption.id == "D1"
    assert disruption.affected_flight_ids == ["F1", "F2"]

    # 4. identities.json
    identities_raw = json.loads((DATA_DIR / "identities.json").read_text())
    identities = [Identity(**i) for i in identities_raw]
    assert len(identities) == 3
    assert identities[0].actor_id == "dispatcher-a"
    assert identities[0].role.value == "dispatcher"

    # 5. policies.json
    policies_raw = json.loads((DATA_DIR / "policies.json").read_text())
    policy = Policy(**policies_raw)
    assert policy.policy_id == "EXERCISE-OPS-1"
    assert policy.max_delay_minutes == 90
    assert policy.aircraft_buffer_minutes == 15


def test_objective_tuple_as_tuple():
    obj = ObjectiveTuple(
        deferred_count=0,
        weighted_delay_minutes=375.0,
        substitution_count=2,
    )
    assert obj.as_tuple() == (0, 375.0, 2)


def test_review_issue_requires_concrete_entity_ids():
    """ReviewIssue must fail validation if entity_ids is empty."""
    with pytest.raises(ValidationError) as exc:
        ReviewIssue(
            code="GENERIC_ERROR",
            entity_ids=[],  # Empty list should be rejected!
            requested_change="Please fix this",
        )
    assert "ReviewIssue must cite at least one concrete non-empty entity ID" in str(exc.value)

    # With concrete ID, passes
    issue = ReviewIssue(
        code="AIRCRAFT_CONFLICT",
        entity_ids=["A2", "F1"],
        requested_change="Reschedule F1 to avoid overlap on A2",
    )
    assert issue.entity_ids == ["A2", "F1"]
