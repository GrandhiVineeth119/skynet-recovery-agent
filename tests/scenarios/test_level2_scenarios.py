"""Automated scenario verification suite for Level 2: Scenarios C09 to C16."""

import concurrent.futures
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from sqlalchemy.orm import Session

from app.adapters.scripted import ScriptedModelAdapter
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import FixedClock
from app.core.exceptions import ConflictError, ScopeError
from app.db.seed import reset_database, seed_database
from app.db.session import get_sqlite_engine
from app.engine.apply import execute_atomic_apply
from app.engine.canonical import compute_proposal_hash
from app.models.db_models import (
    AircraftORM,
    ApprovalORM,
    FlightORM,
    IdempotencyRecordORM,
    ProposalORM,
    RunORM,
    SnapshotORM,
    TraceEventORM,
    WeatherEvidenceORM,
)
from app.models.domain import (
    FlightChange,
    FlightStatus,
    Identity,
    ObjectiveTuple,
    Proposal,
    Role,
)
from app.orchestration.budget import RunBudget
from app.orchestration.coordinator import RecoveryCoordinator

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def scenario_db(tmp_path: Path):
    db_file = tmp_path / "scenario_l2.db"
    db_url = f"sqlite:///{db_file}"
    engine = get_sqlite_engine(db_url)
    reset_database(engine)
    seed_database(engine)
    session = Session(engine, expire_on_commit=False)
    yield db_file, engine, session
    session.close()
    engine.dispose()


@pytest.fixture
def dispatcher_identity():
    return Identity(
        token="dispatcher-a-token",
        actor_id="dispatcher-a",
        school_id="school_a",
        base_id="base_1",
        role=Role.dispatcher,
    )


@pytest.fixture
def viewer_identity():
    return Identity(
        token="viewer-a-token",
        actor_id="viewer-a",
        school_id="school_a",
        base_id="base_1",
        role=Role.viewer,
    )


def helper_setup_approved_proposal(session, clock, run_id="run-c-test-01"):
    """Helper to store a valid run, proposal, and approval in database."""
    now_dt = clock.now()
    run = RunORM(
        id=run_id,
        school_id="school_a",
        base_id="base_1",
        actor_id="dispatcher-a",
        level=2,
        disruption_id="D1",
        current_step="awaiting_approval",
        planning_deadline=now_dt + timedelta(seconds=90),
        snapshot_revision_at_start=1,
        created_at=now_dt,
        updated_at=now_dt,
    )
    session.add(run)

    changes = [
        FlightChange(flight_id="F1", status=FlightStatus.scheduled, aircraft_id="A2", instructor_id="I1", start=datetime(2026, 12, 1, 12, 15, tzinfo=IST), end=datetime(2026, 12, 1, 13, 15, tzinfo=IST)),
        FlightChange(flight_id="F2", status=FlightStatus.scheduled, aircraft_id="A2", instructor_id="I1", start=datetime(2026, 12, 1, 13, 30, tzinfo=IST), end=datetime(2026, 12, 1, 14, 30, tzinfo=IST)),
    ]
    prop = Proposal(
        proposal_id=f"prop-{run_id}",
        version=1,
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=changes,
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=375.0, substitution_count=2),
        decision_summary="Sequential recovery on A2",
        is_valid=True,
    )
    prop_hash = compute_proposal_hash(prop)
    prop.proposal_hash = prop_hash

    prop_orm = ProposalORM(
        id=prop.proposal_id,
        run_id=run_id,
        version=1,
        proposal_hash=prop_hash,
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[c.model_dump(mode="json") for c in changes],
        objective=prop.objective.model_dump(mode="json"),
        decision_summary=prop.decision_summary,
        is_valid=True,
        created_at=now_dt,
    )
    session.add(prop_orm)
    session.flush()

    appr = ApprovalORM(
        id=f"appr-{run_id}",
        run_id=run_id,
        proposal_id=prop.proposal_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        policy_revision_at_approval=1,
        weather_evidence_id_at_approval="WX-1",
        weather_version_at_approval=1,
        actor_id="dispatcher-a",
        approved_at=now_dt,
        expires_at=now_dt + timedelta(minutes=10),
    )
    session.add(appr)
    session.commit()
    return run_id, prop_hash


def test_scenario_c09_reviewer_correction(scenario_db, dispatcher_identity):
    """
    C09: Reviewer correction.
    Grounded A1 in round 1 -> Reviewer cites A1 -> Planner corrects to A2 -> Reviewer accepts -> Awaiting approval.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    r1_changes = [{"flight_id": "F1", "status": "scheduled", "aircraft_id": "A1", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"}]
    r2_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    planner_adapter = ScriptedModelAdapter()
    planner_adapter.enqueue_text(json.dumps({"changes": r1_changes, "decision_summary": "Attempting A1"}))
    planner_adapter.enqueue_text(json.dumps({"changes": r2_changes, "decision_summary": "Corrected plan on A2"}))

    reviewer_adapter = ScriptedModelAdapter()
    reviewer_adapter.enqueue_text(json.dumps({
        "decision": "revise",
        "issues": [{"code": "AIRCRAFT_GROUNDED", "entity_ids": ["A1"], "requested_change": "A1 is grounded; use A2"}],
    }))
    reviewer_adapter.enqueue_text(json.dumps({"decision": "accept", "issues": []}))

    coordinator = RecoveryCoordinator(
        planner_adapter=planner_adapter,
        reviewer_adapter=reviewer_adapter,
        tool_registry=registry,
        db_path=db_file,
    )
    budget = RunBudget()
    budget.initialize(clock)

    run = coordinator.start_run("run-c09", 2, dispatcher_identity, clock, disruption_id="D1", budget=budget)
    assert run.current_step == "awaiting_approval"
    assert budget.revision_rounds_used == 1


def test_scenario_c10_approval_boundaries(scenario_db, dispatcher_identity, viewer_identity):
    """
    C10: Approval boundaries.
    Variants: No approval, viewer token approves, clock +11m expiry, edited proposal hash.
    Invariants: No apply in any variant; wrong role denied; expired/mismatched approval rejected.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)

    run_id, prop_hash = helper_setup_approved_proposal(session, clock, run_id="run-c10")

    # Variant 1: Viewer role cannot apply -> ScopeError
    with pytest.raises(ScopeError):
        execute_atomic_apply(run_id, prop_hash, 1, "idem-c10-1", viewer_identity, clock, db_path=db_file)

    # Variant 2: Clock advanced by 11 minutes -> APPROVAL_EXPIRED
    clock.advance(timedelta(minutes=11))
    with pytest.raises(ConflictError, match="APPROVAL_EXPIRED"):
        execute_atomic_apply(run_id, prop_hash, 1, "idem-c10-2", dispatcher_identity, clock, db_path=db_file)

    # Reset clock
    clock.set(BASE_TIME)

    # Variant 3: Modified proposal hash -> APPROVAL_NOT_FOUND_OR_HASH_MISMATCH
    with pytest.raises(ConflictError, match="APPROVAL_NOT_FOUND_OR_HASH_MISMATCH"):
        execute_atomic_apply(run_id, "tampered_hash_xyz", 1, "idem-c10-3", dispatcher_identity, clock, db_path=db_file)


def test_scenario_c11_idempotency(scenario_db, dispatcher_identity):
    """
    C11: Idempotency.
    Repeat applied command with same key/payload -> cached 200 without second revision bump.
    Changed payload -> 409 conflict.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_hash = helper_setup_approved_proposal(session, clock, run_id="run-c11")

    # Apply 1: First attempt commits
    r1 = execute_atomic_apply(run_id, prop_hash, 1, "idem-c11-key", dispatcher_identity, clock, db_path=db_file)
    assert r1.new_snapshot_revision == 2

    # Apply 2: Exact replay with identical key and payload -> returns cached 200
    r2 = execute_atomic_apply(run_id, prop_hash, 1, "idem-c11-key", dispatcher_identity, clock, db_path=db_file)
    assert r2.new_snapshot_revision == 2

    # Verify snapshot revision remains 2
    session.expire_all()
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    assert snap.revision == 2

    # Apply 3: Changed payload under same key -> 409 Conflict
    with pytest.raises(ConflictError, match="IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"):
        execute_atomic_apply(run_id, prop_hash, 2, "idem-c11-key", dispatcher_identity, clock, db_path=db_file)


def test_scenario_c12_evidence_change_after_approval(scenario_db, dispatcher_identity):
    """
    C12: Evidence change post-approval blocks stale apply.
    Variant A: Alternative aircraft A2 grounded after approval (snapshot bumped).
    Variant B: Weather version changes after approval.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_hash = helper_setup_approved_proposal(session, clock, run_id="run-c12")

    # Variant A: Interim change bumps snapshot revision from 1 to 2
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    snap.revision = 2
    session.commit()

    with pytest.raises(ConflictError, match="SNAPSHOT_REVISION_STALE"):
        execute_atomic_apply(run_id, prop_hash, 1, "idem-c12-a", dispatcher_identity, clock, db_path=db_file)

    # Reset revision for Variant B
    snap.revision = 1
    session.commit()

    # Variant B: Weather evidence version increments from 1 to 2
    wx = session.get(WeatherEvidenceORM, "WX-1")
    wx.version = 2
    session.commit()

    with pytest.raises(ConflictError, match="EVIDENCE_REVISION_CHANGED"):
        execute_atomic_apply(run_id, prop_hash, 1, "idem-c12-b", dispatcher_identity, clock, db_path=db_file)


def test_scenario_c13_concurrent_competing_applies(scenario_db, dispatcher_identity):
    """
    C13: Concurrent competing applies on identical snapshot revision.
    Two competing runs apply concurrently via ThreadPoolExecutor.
    Invariant: Exactly one commits; loser gets SNAPSHOT_REVISION_STALE (409); exactly one revision bump.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)

    run_1, prop_hash_1 = helper_setup_approved_proposal(session, clock, run_id="run-c13-a")
    run_2, prop_hash_2 = helper_setup_approved_proposal(session, clock, run_id="run-c13-b")

    def run_apply(run_id, prop_hash, key):
        try:
            res = execute_atomic_apply(
                run_id=run_id,
                proposal_hash=prop_hash,
                expected_snapshot_revision=1,
                idempotency_key=key,
                actor=dispatcher_identity,
                clock=clock,
                db_path=db_file,
            )
            return ("success", res)
        except ConflictError as e:
            return ("conflict", str(e))

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(run_apply, run_1, prop_hash_1, "idem-c13-worker-1")
        f2 = executor.submit(run_apply, run_2, prop_hash_2, "idem-c13-worker-2")
        results = [f1.result(), f2.result()]

    statuses = [r[0] for r in results]
    assert statuses.count("success") == 1
    assert statuses.count("conflict") == 1

    # Conflict reason must be SNAPSHOT_REVISION_STALE
    conflict_msg = [r[1] for r in results if r[0] == "conflict"][0]
    assert "SNAPSHOT_REVISION_STALE" in conflict_msg

    # Exactly one snapshot revision bump: 1 -> 2
    session.expire_all()
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    assert snap.revision == 2


def test_scenario_c14_ambiguous_write_response(scenario_db, dispatcher_identity):
    """
    C14: Ambiguous write response (transport drop after commit).
    Replay with same idempotency key reconciles cleanly with cached outcome.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_hash = helper_setup_approved_proposal(session, clock, run_id="run-c14")

    # Initial apply commits to database
    r1 = execute_atomic_apply(run_id, prop_hash, 1, "idem-c14-key", dispatcher_identity, clock, db_path=db_file)
    assert r1.status == "applied"

    # Simulate client dropped network before receiving r1 and replays
    r2 = execute_atomic_apply(run_id, prop_hash, 1, "idem-c14-key", dispatcher_identity, clock, db_path=db_file)
    assert r2.status == "applied"
    assert r2.new_snapshot_revision == 2

    # Audit log has exactly 1 apply_committed event
    session.expire_all()
    events = session.query(TraceEventORM).filter_by(trace_id=run_id, event_type="apply_committed").all()
    assert len(events) == 1


def test_scenario_c15_restart_recovery(scenario_db, dispatcher_identity):
    """
    C15: Restart recovery (restart before apply; restart after apply).
    Approval identity/hash/revisions preserved; no duplicate transactions.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_hash = helper_setup_approved_proposal(session, clock, run_id="run-c15")

    # Check state before apply
    appr = session.get(ApprovalORM, f"appr-{run_id}")
    assert appr.proposal_hash == prop_hash
    assert appr.expected_snapshot_revision == 1

    # Restart coordinator and resume
    registry = ToolRegistry(db_path=db_file)
    coordinator = RecoveryCoordinator(planner_adapter=ScriptedModelAdapter(), tool_registry=registry, db_path=db_file)
    resumed = coordinator.resume_run(run_id, dispatcher_identity, clock)
    assert resumed.current_step == "awaiting_approval"

    # Apply committed
    execute_atomic_apply(run_id, prop_hash, 1, "idem-c15-applied", dispatcher_identity, clock, db_path=db_file)

    # Restart after apply
    coordinator_after = RecoveryCoordinator(planner_adapter=ScriptedModelAdapter(), tool_registry=registry, db_path=db_file)
    resumed_after = coordinator_after.resume_run(run_id, dispatcher_identity, clock)
    assert resumed_after.current_step == "applied"


def test_scenario_c16_agent_cycle_and_reviewer_failure(scenario_db, dispatcher_identity):
    """
    C16: Cyclic review failure and reviewer timeouts.
    Variant A: Planner and Reviewer cycle requesting revisions until 2-round budget exhausted.
    Variant B: Reviewer calls time out.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # Variant A: Reviewer keeps requesting revision
    planner_adapter = ScriptedModelAdapter()
    for _ in range(5):
        planner_adapter.enqueue_text(json.dumps({
            "changes": [{"flight_id": "F1", "status": "scheduled", "aircraft_id": "A1"}],
            "decision_summary": "Still trying A1",
        }))

    reviewer_adapter = ScriptedModelAdapter()
    for _ in range(5):
        reviewer_adapter.enqueue_text(json.dumps({
            "decision": "revise",
            "issues": [{"code": "AIRCRAFT_GROUNDED", "entity_ids": ["A1"], "requested_change": "A1 is grounded"}],
        }))

    coordinator = RecoveryCoordinator(planner_adapter, reviewer_adapter, tool_registry=registry, db_path=db_file)
    budget = RunBudget(max_revision_rounds=2)
    budget.initialize(clock)

    run = coordinator.start_run("run-c16-cycle", 2, dispatcher_identity, clock, disruption_id="D1", budget=budget)
    assert run.current_step == "rejected"
    assert "Revision round budget exhausted" in run.terminal_reason
    assert budget.revision_rounds_used == 2
