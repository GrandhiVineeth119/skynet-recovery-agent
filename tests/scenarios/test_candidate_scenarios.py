"""
Candidate kit scenarios C17 and C18.

C17: Tier-3 Substitution Tiebreak (Candidate scenario A)
     When deferred flights and priority-weighted delay are tied, the candidate
     comparator strictly selects the proposal with fewer aircraft and instructor substitutions.

C18: Approval TTL Racing Revalidation (Candidate scenario B)
     Simulates an approval that is valid at the beginning of the apply transaction (age 9m58s),
     but during revalidation steps the clock crosses the 10-minute TTL (10m01s).
     The transaction must abort with ConflictError("APPROVAL_EXPIRED") and leave
     the flying roster and snapshot revision completely unmutated.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.clock import Clock, FixedClock
from app.core.exceptions import ConflictError
from app.db.seed import reset_database, seed_database
from app.engine.apply import execute_atomic_apply
from app.engine.canonical import compute_canonical_hash, compute_proposal_hash
from app.engine.comparator import compare_objectives, rank_proposals
from app.engine.validator import validate_plan
from app.models.db_models import ApprovalORM, ProposalORM, RunORM
from app.models.domain import (
    Flight,
    FlightChange,
    FlightStatus,
    Identity,
    Policy,
    Proposal,
    Role,
    Snapshot,
    Weather,
)

IST = timezone(timedelta(hours=5, minutes=30))
FIXED_NOW = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


def test_scenario_c17_tier3_substitution_tiebreak():
    """
    Scenario C17: Candidate Tier-3 Substitution Tiebreak.
    
    Given:
      - Aircraft A1 is grounded by disruption D1.
      - Disrupted flights F1 and F2 originally both on A1 with instructor I1.
      - Both F1 and F2 are BASIC module flights.
      - Fleet A2 and A3 are available (A2: Cessna NAV+BASIC, A3: Piper BASIC).
      - Instructors I1 (NAV+BASIC) and I2 (BASIC) are available.
      - Unaffected flights F3 and F4 are cleared to isolate the tiebreak comparison.
    
    Option 1: Consolidated on A2
      - F1 -> A2, I1 (subs: A1->A2 = 1, I1->I1 = 0 -> 1 sub)
      - F2 -> A2, I1 (subs: A1->A2 = 1, I1->I1 = 0 -> 1 sub)
      - Total substitutions = 2. Deferrals = 0, Delay = 0m.
      
    Option 2: Split across A2 and A3 with instructor change
      - F1 -> A2, I2 (subs: A1->A2 = 1, I1->I2 = 1 -> 2 subs)
      - F2 -> A3, I1 (subs: A1->A3 = 1, I1->I1 = 0 -> 1 sub)
      - Total substitutions = 3. Deferrals = 0, Delay = 0m.

    Outcome:
      Both plans are 100% compliant with zero deferrals and zero delay.
      The comparator and rank_proposals strictly pick Option 1 over Option 2
      because Tier-3 substitution_count (2 < 3) decides the outcome.
    """
    # Load authoritative candidate kit fixtures
    fixtures_dir = Path("candidate_kit/data")
    with open(fixtures_dir / "snapshot.json", "r", encoding="utf-8") as f:
        snap_raw = json.load(f)
    with open(fixtures_dir / "policies.json", "r", encoding="utf-8") as f:
        pol_raw = json.load(f)
    with open(fixtures_dir / "weather.json", "r", encoding="utf-8") as f:
        wx_raw = json.load(f)

    snapshot = Snapshot(**snap_raw)
    policy = Policy(**pol_raw)
    weather = Weather(**wx_raw)
    clock = FixedClock(FIXED_NOW)

    # Setup isolated roster: F1 and F2 both BASIC, F3 and F4 removed
    f1_orig = next(fl for fl in snapshot.flights if fl.id == "F1")
    f2_orig = next(fl for fl in snapshot.flights if fl.id == "F2")

    f1_mod = f1_orig.model_copy(update={"module": "BASIC"})
    f2_mod = f2_orig.model_copy()

    # Create isolated snapshot
    isolated_snapshot = snapshot.model_copy(update={"flights": [f1_mod, f2_mod]})

    # Option 1: Consolidated on A2 with original instructor I1
    changes_opt1 = [
        FlightChange(
            flight_id="F1",
            aircraft_id="A2",
            instructor_id="I1",
            start=f1_mod.start,
            end=f1_mod.end,
            status=FlightStatus.scheduled,
        ),
        FlightChange(
            flight_id="F2",
            aircraft_id="A2",
            instructor_id="I1",
            start=f2_mod.start,
            end=f2_mod.end,
            status=FlightStatus.scheduled,
        ),
    ]

    # Option 2: Split across A2 and A3 with instructor change on F1
    changes_opt2 = [
        FlightChange(
            flight_id="F1",
            aircraft_id="A2",
            instructor_id="I2",  # instructor changed
            start=f1_mod.start,
            end=f1_mod.end,
            status=FlightStatus.scheduled,
        ),
        FlightChange(
            flight_id="F2",
            aircraft_id="A3",  # aircraft changed
            instructor_id="I1",
            start=f2_mod.start,
            end=f2_mod.end,
            status=FlightStatus.scheduled,
        ),
    ]

    # Validate both plans
    val_opt1 = validate_plan(
        snapshot=isolated_snapshot,
        policy=policy,
        weather=weather,
        changes=changes_opt1,
        affected_flight_ids=["F1", "F2"],
        clock=clock,
    )
    val_opt2 = validate_plan(
        snapshot=isolated_snapshot,
        policy=policy,
        weather=weather,
        changes=changes_opt2,
        affected_flight_ids=["F1", "F2"],
        clock=clock,
    )

    assert val_opt1.valid is True
    assert val_opt2.valid is True

    assert val_opt1.objective is not None
    assert val_opt2.objective is not None

    # Deferral counts are both 0
    assert val_opt1.objective.deferred_count == 0
    assert val_opt2.objective.deferred_count == 0

    # Delay is both 0.0m
    assert val_opt1.objective.weighted_delay_minutes == 0.0
    assert val_opt2.objective.weighted_delay_minutes == 0.0

    # Substitutions: Option 1 has 2, Option 2 has 3
    assert val_opt1.objective.substitution_count == 2
    assert val_opt2.objective.substitution_count == 3

    # Direct comparator check
    assert compare_objectives(val_opt1.objective, val_opt2.objective) == -1
    assert compare_objectives(val_opt2.objective, val_opt1.objective) == 1

    # Proposal ranking check
    prop1 = Proposal(
        proposal_id="PROP-OPT1",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=changes_opt1,
        objective=val_opt1.objective,
        is_valid=True,
    )
    prop1.proposal_hash = compute_proposal_hash(prop1)

    prop2 = Proposal(
        proposal_id="PROP-OPT2",
        snapshot_revision=1,
        policy_revision=1,
        weather_evidence_id="WX-1",
        weather_version=1,
        changes=changes_opt2,
        objective=val_opt2.objective,
        is_valid=True,
    )
    prop2.proposal_hash = compute_proposal_hash(prop2)

    # Even when passed with Option 2 first, Option 1 must be ranked at index 0
    ranked = rank_proposals([prop2, prop1])
    assert ranked[0].proposal_id == "PROP-OPT1"
    assert ranked[1].proposal_id == "PROP-OPT2"


class RacingClock(Clock):
    """
    Simulates clock time progressing dynamically during transaction steps.
    Starts at initial_time. Each query to now() advances time by step_seconds.
    """

    def __init__(self, initial_time: datetime, step_seconds: float = 2.0):
        self.current_time = initial_time
        self.step = timedelta(seconds=step_seconds)

    def now(self) -> datetime:
        ret = self.current_time
        self.current_time = self.current_time + self.step
        return ret


def test_scenario_c18_approval_ttl_racing_revalidation(tmp_path):
    """
    Scenario C18: Approval TTL Racing Revalidation.
    
    Given:
      - Approval is generated at 10:30:00 with a 10-minute TTL (expires_at = 10:40:00).
      - Dispatcher triggers apply at 10:39:58 (approval is 9m58s old, still nominally valid).
      - Revalidation steps take simulated clock time (crossing past 10:40:00 to 10:40:02).
      - Step 4 of execute_atomic_apply evaluates approval TTL against the live clock.
    
    Outcome:
      - execute_atomic_apply raises ConflictError("APPROVAL_EXPIRED").
      - Database transaction performs ROLLBACK.
      - snapshots.revision remains strictly at 1.
      - Disrupted flights remain unchanged in DB.
    """
    db_file = tmp_path / "c18_racing.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    reset_database(engine)
    seed_database(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    app_time = datetime(2026, 12, 1, 10, 30, 0, tzinfo=IST)
    expires_at = app_time + timedelta(minutes=10)  # 10:40:00

    # Create run and proposal
    with SessionLocal() as session:
        run = RunORM(
            id="run-c18-racing",
            school_id="school_a",
            base_id="base_1",
            actor_id="usr-disp-1",
            level=2,
            disruption_id="D1",
            current_step="awaiting_approval",
            planning_deadline=app_time + timedelta(seconds=90),
            snapshot_revision_at_start=1,
            created_at=app_time,
            updated_at=app_time,
        )
        session.add(run)

        changes = [
            FlightChange(
                flight_id="F1",
                aircraft_id="A2",
                instructor_id="I1",
                start=datetime(2026, 12, 1, 11, 0, tzinfo=IST),
                end=datetime(2026, 12, 1, 12, 0, tzinfo=IST),
                status=FlightStatus.scheduled,
            ).model_dump(mode="json")
        ]

        prop_orm = ProposalORM(
            id="prop-c18-racing",
            run_id="run-c18-racing",
            snapshot_revision=1,
            policy_revision=1,
            weather_evidence_id="WX-1",
            weather_version=1,
            proposal_hash="",
            changes=changes,
            objective={"deferred_count": 0, "weighted_delay_minutes": 30.0, "substitution_count": 1},
            decision_summary="Recovery proposal",
            is_valid=True,
            created_at=app_time,
        )
        p_temp = Proposal(
            proposal_id="prop-c18-racing",
            snapshot_revision=1,
            policy_revision=1,
            weather_evidence_id="WX-1",
            weather_version=1,
            changes=[FlightChange(**c) for c in changes],
            is_valid=True,
        )
        prop_hash = compute_proposal_hash(p_temp)
        prop_orm.proposal_hash = prop_hash
        session.add(prop_orm)

        approval = ApprovalORM(
            id="appr-c18-racing",
            run_id="run-c18-racing",
            proposal_id="prop-c18-racing",
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            policy_revision_at_approval=1,
            weather_evidence_id_at_approval="WX-1",
            weather_version_at_approval=1,
            actor_id="usr-disp-1",
            approved_at=app_time,
            expires_at=expires_at,
        )
        session.add(approval)

        from app.models.db_models import WeatherEvidenceORM
        wx_ev = session.query(WeatherEvidenceORM).filter_by(school_id="school_a", base_id="base_1").one()
        wx_ev.observed_at = app_time  # 10:30:00 ensures weather freshness (age ~10 min <= 15 min)
        session.commit()

    dispatcher = Identity(
        token="disp-tok",
        actor_id="usr-disp-1",
        school_id="school_a",
        base_id="base_1",
        role=Role.dispatcher,
    )

    # Set up RacingClock:
    # Starts at 10:39:58 (2 seconds before expiration).
    # Each check advances clock by 2 seconds:
    # 1. Start of apply: 10:39:58
    # 2. Initial Step 2 check: 10:40:00 (<= expires_at)
    # 3. Step 4 revalidation check: 10:40:02 (> expires_at 10:40:00!)
    racing_clock = RacingClock(
        initial_time=datetime(2026, 12, 1, 10, 39, 58, tzinfo=IST),
        step_seconds=2.0,
    )

    with pytest.raises(ConflictError) as exc_info:
        execute_atomic_apply(
            run_id="run-c18-racing",
            proposal_hash=prop_hash,
            expected_snapshot_revision=1,
            idempotency_key="idemp-c18-race",
            actor=dispatcher,
            clock=racing_clock,
            db_path=db_file,
        )

    assert "APPROVAL_EXPIRED" in str(exc_info.value)

    # Verify atomic rollback: revision remained 1
    with SessionLocal() as session:
        from app.models.db_models import SnapshotORM, FlightORM
        snap = session.query(SnapshotORM).filter_by(school_id="school_a", base_id="base_1").one()
        assert snap.revision == 1

        # Disrupted flight F1 remained scheduled on original aircraft A1
        f1 = session.query(FlightORM).filter_by(id="F1", school_id="school_a").one()
        assert f1.aircraft_id == "A1"
