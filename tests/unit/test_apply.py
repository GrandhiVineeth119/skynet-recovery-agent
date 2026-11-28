"""Unit tests for execute_atomic_apply covering concurrency, idempotency, and revalidation."""

import json
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy.orm import Session

from app.core.clock import FixedClock
from app.core.exceptions import ConflictError, ScopeError
from app.db.seed import reset_database, seed_database
from app.db.session import get_sqlite_engine
from app.engine.apply import execute_atomic_apply
from app.engine.canonical import compute_canonical_hash, compute_proposal_hash
from app.models.db_models import (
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
    ApplyResponse,
    FlightChange,
    FlightStatus,
    Identity,
    ObjectiveTuple,
    Proposal,
    Role,
)

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def test_db(tmp_path):
    """Create a temporary SQLite DB seeded with school_a baseline data."""
    db_file = tmp_path / "test_apply.db"
    db_url = f"sqlite:///{db_file}"
    engine = get_sqlite_engine(db_url)
    reset_database(engine)
    seed_database(engine)
    session = Session(engine)
    yield db_file, engine, session
    session.close()
    engine.dispose()


@pytest.fixture
def dispatcher_actor():
    return Identity(
        token="token_dispatcher_1",
        actor_id="dispatcher-alpha",
        school_id="school_a",
        base_id="base_1",
        role=Role.dispatcher,
    )


@pytest.fixture
def viewer_actor():
    return Identity(
        token="token_viewer_1",
        actor_id="viewer-1",
        school_id="school_a",
        base_id="base_1",
        role=Role.viewer,
    )


def setup_approved_run(session, clock: FixedClock):
    """Helper to create a valid Run, Proposal, and Approval in the database."""
    run_id = "run-apply-test-01"
    prop_id = "prop-apply-test-01"
    now_dt = clock.now()
    expires_dt = clock.now() + timedelta(minutes=10)

    run = RunORM(
        id=run_id,
        school_id="school_a",
        base_id="base_1",
        actor_id="dispatcher-alpha",
        level=2,
        disruption_id="disr-20261201-001",
        current_step="awaiting_approval",
        planning_deadline=now_dt + timedelta(seconds=90),
        snapshot_revision_at_start=1,
        created_at=now_dt,
        updated_at=now_dt,
    )
    session.add(run)

    changes = [
        FlightChange(
            flight_id="F1",
            status=FlightStatus.scheduled,
            aircraft_id="A2",
            instructor_id="I1",
            start=datetime(2026, 12, 1, 12, 15, tzinfo=IST),
            end=datetime(2026, 12, 1, 13, 15, tzinfo=IST),
        ),
        FlightChange(
            flight_id="F2",
            status=FlightStatus.scheduled,
            aircraft_id="A2",
            instructor_id="I1",
            start=datetime(2026, 12, 1, 13, 30, tzinfo=IST),
            end=datetime(2026, 12, 1, 14, 30, tzinfo=IST),
        ),
    ]

    proposal = Proposal(
        proposal_id=prop_id,
        version=1,
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=changes,
        objective=ObjectiveTuple(deferred_count=0, weighted_delay_minutes=375.0, substitution_count=2),
        decision_summary="Rescheduled F1 and F2 sequentially on A2 with I1",
        is_valid=True,
    )
    prop_hash = compute_proposal_hash(proposal)
    proposal.proposal_hash = prop_hash

    prop_orm = ProposalORM(
        id=prop_id,
        run_id=run_id,
        version=1,
        proposal_hash=prop_hash,
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=[c.model_dump(mode="json") for c in changes],
        objective=proposal.objective.model_dump(mode="json"),
        decision_summary=proposal.decision_summary,
        is_valid=True,
        created_at=now_dt,
    )
    session.add(prop_orm)
    session.flush()

    approval = ApprovalORM(
        id="appr-apply-test-01",
        run_id=run_id,
        proposal_id=prop_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        policy_revision_at_approval=1,
        weather_evidence_id_at_approval="WX-1",
        weather_version_at_approval=1,
        actor_id="dispatcher-alpha",
        approved_at=now_dt,
        expires_at=expires_dt,
    )
    session.add(approval)
    session.commit()

    return run_id, prop_id, prop_hash


def test_atomic_apply_success(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    idempotency_key = "idem-test-key-001"
    response = execute_atomic_apply(
        run_id=run_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        idempotency_key=idempotency_key,
        actor=dispatcher_actor,
        clock=clock,
        db_path=db_file,
    )

    assert isinstance(response, ApplyResponse)
    assert response.status == "applied"
    assert response.new_snapshot_revision == 2
    assert response.idempotency_key == idempotency_key
    assert len(response.changes_applied) == 2

    # Check database mutations
    session.expire_all()
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    assert snap.revision == 2

    f1 = session.get(FlightORM, "F1")
    assert f1.status == "scheduled"
    assert f1.aircraft_id == "A2"
    assert f1.instructor_id == "I1"
    assert f1.start == datetime(2026, 12, 1, 12, 15, tzinfo=IST)
    assert f1.end == datetime(2026, 12, 1, 13, 15, tzinfo=IST)
    assert f1.version == 2

    f2 = session.get(FlightORM, "F2")
    assert f2.status == "scheduled"
    assert f2.aircraft_id == "A2"
    assert f2.instructor_id == "I1"
    assert f2.start == datetime(2026, 12, 1, 13, 30, tzinfo=IST)
    assert f2.end == datetime(2026, 12, 1, 14, 30, tzinfo=IST)
    assert f2.version == 2

    # Unaffected flights untouched
    f3 = session.get(FlightORM, "F3")
    assert f3.aircraft_id == "A2"
    assert f3.version == 1

    # Idempotency record stored
    idem = session.get(IdempotencyRecordORM, ("dispatcher-alpha", "school_a", "apply", idempotency_key))
    assert idem is not None
    assert idem.status == "completed"
    assert idem.status_code == 200

    # Trace event recorded
    events = session.query(TraceEventORM).filter_by(trace_id=run_id, event_type="apply_committed").all()
    assert len(events) == 1
    assert "Snapshot rev bumped 1->2" in events[0].summary

    # Run status updated
    run = session.get(RunORM, run_id)
    assert run.current_step == "applied"


def test_atomic_apply_idempotent_replay(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    idempotency_key = "idem-test-replay-001"
    first_resp = execute_atomic_apply(
        run_id=run_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        idempotency_key=idempotency_key,
        actor=dispatcher_actor,
        clock=clock,
        db_path=db_file,
    )
    assert first_resp.new_snapshot_revision == 2

    # Replay with same key and payload
    second_resp = execute_atomic_apply(
        run_id=run_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        idempotency_key=idempotency_key,
        actor=dispatcher_actor,
        clock=clock,
        db_path=db_file,
    )
    assert second_resp.new_snapshot_revision == 2
    assert second_resp.idempotency_key == idempotency_key

    # Snapshot revision remains 2 (not bumped to 3)
    session.expire_all()
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    assert snap.revision == 2


def test_atomic_apply_idempotency_payload_mismatch(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    idempotency_key = "idem-test-mismatch-001"
    execute_atomic_apply(
        run_id=run_id,
        proposal_hash=prop_hash,
        expected_snapshot_revision=1,
        idempotency_key=idempotency_key,
        actor=dispatcher_actor,
        clock=clock,
        db_path=db_file,
    )

    # Replay with same key but different expected_snapshot_revision
    with pytest.raises(ConflictError, match="IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=2,  # altered payload
            idempotency_key=idempotency_key,
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_snapshot_revision_stale(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    # Simulate another transaction already bumped revision to 2
    snap = session.get(SnapshotORM, ("school_a", "base_1"))
    snap.revision = 2
    session.commit()

    with pytest.raises(ConflictError, match="SNAPSHOT_REVISION_STALE"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idem-stale-001",
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_approval_expired(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    # Advance clock past the 10-minute approval TTL
    clock.advance(timedelta(minutes=11))

    with pytest.raises(ConflictError, match="APPROVAL_EXPIRED"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idem-expired-001",
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_evidence_revision_changed(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    # Simulate new weather version arrived after approval
    wx = session.get(WeatherEvidenceORM, "WX-1")
    wx.version = 2
    session.commit()

    with pytest.raises(ConflictError, match="EVIDENCE_REVISION_CHANGED"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idem-evidence-changed-001",
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_weather_stale(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    # Weather observation was at 10:25; set weather to 10:10 (age > 15m)
    wx = session.get(WeatherEvidenceORM, "WX-1")
    wx.observed_at = datetime(2026, 12, 1, 10, 10, tzinfo=IST)
    session.commit()

    with pytest.raises(ConflictError, match="WEATHER_STALE"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idem-weather-stale-001",
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_unauthorized_role(test_db, viewer_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    with pytest.raises(ScopeError, match="Only actor with role 'dispatcher' can apply"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idem-unauth-001",
            actor=viewer_actor,
            clock=clock,
            db_path=db_file,
        )


def test_atomic_apply_missing_approval_or_hash_mismatch(test_db, dispatcher_actor):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)
    run_id, prop_id, prop_hash = setup_approved_run(session, clock)

    with pytest.raises(ConflictError, match="APPROVAL_NOT_FOUND_OR_HASH_MISMATCH"):
        execute_atomic_apply(
            run_id=run_id,
            proposal_hash="tampered_hash_12345678",
            expected_snapshot_revision=1,
            idempotency_key="idem-tampered-001",
            actor=dispatcher_actor,
            clock=clock,
            db_path=db_file,
        )
