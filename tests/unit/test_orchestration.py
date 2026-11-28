"""Unit tests for Level 1 autonomous recovery and Level 2 coordinator workflows."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from sqlalchemy.orm import Session

from app.adapters.base import ToolCall
from app.adapters.scripted import ScriptedModelAdapter, ScriptedTurn
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import FixedClock
from app.db.seed import reset_database, seed_database
from app.db.session import get_sqlite_engine
from app.models.db_models import ProposalORM, RunORM, TraceEventORM
from app.models.domain import Identity, Role
from app.orchestration.budget import RunBudget
from app.orchestration.coordinator import RecoveryCoordinator
from app.orchestration.level1 import Level1Agent

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def test_db(tmp_path: Path):
    db_file = tmp_path / "orchestration_test.db"
    db_url = f"sqlite:///{db_file}"
    engine = get_sqlite_engine(db_url)
    reset_database(engine)
    seed_database(engine)
    session = Session(engine)
    yield db_file, engine, session
    session.close()
    engine.dispose()


@pytest.fixture
def dispatcher_identity():
    return Identity(
        token="test_token",
        actor_id="dispatcher-1",
        school_id="school_a",
        base_id="base_1",
        role=Role.dispatcher,
    )


def test_level1_investigation_finds_and_ranks_proposals(test_db, dispatcher_identity):
    db_file, _, _ = test_db
    tool_registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # Valid sequential plan changes (Option 1)
    option_1 = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    # Valid deferred plan changes (Option 2)
    option_2 = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "deferred", "reason": "Fleet capacity constrained"},
    ]

    adapter = ScriptedModelAdapter()
    adapter.enqueue_tool_call("read_snapshot", {})
    adapter.enqueue_tool_call("read_weather", {})
    adapter.enqueue_tool_call("validate_plan", {"changes": option_2})
    adapter.enqueue_tool_call("validate_plan", {"changes": option_1})
    adapter.enqueue_text("Completed investigation and identified viable recovery options.")

    agent = Level1Agent(adapter, tool_registry, db_path=db_file)
    budget = RunBudget()
    budget.initialize(clock)

    result = agent.run(
        run_id="run-l1-test-01",
        actor=dispatcher_identity,
        clock=clock,
        disruption_id="D1",
        budget=budget,
    )

    assert result.status == "completed"
    assert len(result.proposals) == 2

    # Option 1 (0 deferrals) must rank ahead of Option 2 (1 deferral)
    assert result.proposals[0].objective.deferred_count == 0
    assert result.proposals[1].objective.deferred_count == 1


def test_level2_coordinator_happy_path(test_db, dispatcher_identity):
    db_file, _, session = test_db
    tool_registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    valid_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    planner_adapter = ScriptedModelAdapter()
    # Planner calls tool validate_plan, then outputs final proposal JSON
    planner_adapter.enqueue_tool_call("validate_plan", {"changes": valid_changes})
    planner_adapter.enqueue_text(json.dumps({
        "changes": valid_changes,
        "decision_summary": "Sequential recovery on A2 with I1",
    }))

    reviewer_adapter = ScriptedModelAdapter()
    # Reviewer accepts
    reviewer_adapter.enqueue_text(json.dumps({
        "decision": "accept",
        "issues": [],
    }))

    coordinator = RecoveryCoordinator(
        planner_adapter=planner_adapter,
        reviewer_adapter=reviewer_adapter,
        tool_registry=tool_registry,
        db_path=db_file,
    )

    run = coordinator.start_run(
        run_id="run-l2-happy-01",
        level=2,
        actor=dispatcher_identity,
        clock=clock,
        disruption_id="D1",
    )

    assert run.current_step == "awaiting_approval"

    # Verify ProposalORM persisted in DB
    session.expire_all()
    proposals = session.query(ProposalORM).filter_by(run_id="run-l2-happy-01").all()
    assert len(proposals) == 1
    assert proposals[0].is_valid is True

    # Verify trace events recorded
    traces = session.query(TraceEventORM).filter_by(run_id="run-l2-happy-01").all()
    event_types = [t.event_type for t in traces]
    assert "run_started" in event_types
    assert "proposal_validated" in event_types
    assert "proposal_accepted_by_reviewer" in event_types


def test_level2_coordinator_revision_cycle(test_db, dispatcher_identity):
    """Scenario C09: Invalid first proposal with grounded A1; Reviewer cites A1; Planner corrects; Accepted."""
    db_file, _, session = test_db
    tool_registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # Round 1: Planner proposes grounded A1
    r1_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A1", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    # Round 2: Corrected plan using operational A2
    r2_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    planner_adapter = ScriptedModelAdapter()
    # Round 1 Planner text
    planner_adapter.enqueue_text(json.dumps({"changes": r1_changes, "decision_summary": "Attempting A1"}))
    # Round 2 Planner text
    planner_adapter.enqueue_text(json.dumps({"changes": r2_changes, "decision_summary": "Corrected plan using A2"}))

    reviewer_adapter = ScriptedModelAdapter()
    # Round 1 Reviewer: cites A1 grounded with concrete entity citation
    reviewer_adapter.enqueue_text(json.dumps({
        "decision": "revise",
        "issues": [
            {
                "code": "AIRCRAFT_GROUNDED",
                "entity_ids": ["A1"],
                "evidence_refs": [],
                "requested_change": "Aircraft A1 is grounded; move F1 to operational aircraft A2.",
            }
        ],
    }))
    # Round 2 Reviewer: accepts
    reviewer_adapter.enqueue_text(json.dumps({
        "decision": "accept",
        "issues": [],
    }))

    coordinator = RecoveryCoordinator(
        planner_adapter=planner_adapter,
        reviewer_adapter=reviewer_adapter,
        tool_registry=tool_registry,
        db_path=db_file,
    )

    budget = RunBudget()
    budget.initialize(clock)

    run = coordinator.start_run(
        run_id="run-l2-revision-01",
        level=2,
        actor=dispatcher_identity,
        clock=clock,
        disruption_id="D1",
        budget=budget,
    )

    assert run.current_step == "awaiting_approval"
    assert budget.revision_rounds_used == 1

    session.expire_all()
    traces = session.query(TraceEventORM).filter_by(run_id="run-l2-revision-01").all()
    event_types = [t.event_type for t in traces]
    assert "revision_requested" in event_types
    assert "proposal_accepted_by_reviewer" in event_types


def test_level2_coordinator_budget_exhaustion(test_db, dispatcher_identity):
    """Scenario C16: Planner/Reviewer cycle until max revision rounds exhausted."""
    db_file, _, _ = test_db
    tool_registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    bad_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A1", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A1", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    planner_adapter = ScriptedModelAdapter()
    for _ in range(5):
        planner_adapter.enqueue_text(json.dumps({"changes": bad_changes, "decision_summary": "Still using A1"}))

    reviewer_adapter = ScriptedModelAdapter()
    for _ in range(5):
        reviewer_adapter.enqueue_text(json.dumps({
            "decision": "revise",
            "issues": [{"code": "AIRCRAFT_GROUNDED", "entity_ids": ["A1"], "requested_change": "Do not use A1"}],
        }))

    coordinator = RecoveryCoordinator(
        planner_adapter=planner_adapter,
        reviewer_adapter=reviewer_adapter,
        tool_registry=tool_registry,
        db_path=db_file,
    )

    budget = RunBudget(max_revision_rounds=2)
    budget.initialize(clock)

    run = coordinator.start_run(
        run_id="run-l2-exhaust-01",
        level=2,
        actor=dispatcher_identity,
        clock=clock,
        disruption_id="D1",
        budget=budget,
    )

    assert run.current_step == "rejected"
    assert "Revision round budget exhausted" in run.terminal_reason
    assert budget.revision_rounds_used == 2


def test_level2_coordinator_restart_recovery(test_db, dispatcher_identity):
    """Scenario C15: Coordinator resumes an existing run without repeating execution."""
    db_file, _, session = test_db
    tool_registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # Insert pre-existing run awaiting approval
    run = RunORM(
        id="run-c15-restart-01",
        school_id="school_a",
        base_id="base_1",
        actor_id="dispatcher-1",
        level=2,
        disruption_id="D1",
        current_step="awaiting_approval",
        snapshot_revision_at_start=1,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    session.add(run)
    session.commit()

    dummy_adapter = ScriptedModelAdapter()
    coordinator = RecoveryCoordinator(
        planner_adapter=dummy_adapter,
        tool_registry=tool_registry,
        db_path=db_file,
    )

    resumed = coordinator.resume_run("run-c15-restart-01", dispatcher_identity, clock)
    assert resumed.id == "run-c15-restart-01"
    assert resumed.current_step == "awaiting_approval"
    assert dummy_adapter.calls_count == 0  # No redundant model execution!
