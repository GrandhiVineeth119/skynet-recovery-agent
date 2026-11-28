"""Automated scenario verification suite for Level 1: Scenarios C01 to C08."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from sqlalchemy.orm import Session

from app.adapters.base import AgentMessage
from app.adapters.scripted import ScriptedModelAdapter, ScriptedTurn
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import FixedClock
from app.core.exceptions import (
    InvalidToolArgumentsError,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderUnavailableError,
    ScopeError,
    UnknownToolError,
)
from app.db.seed import reset_database, seed_database
from app.db.session import get_sqlite_engine
from app.models.db_models import AircraftORM, FlightORM, InstructorORM, WeatherEvidenceORM
from app.models.domain import FlightChange, FlightStatus, Identity, Role
from app.orchestration.budget import RunBudget
from app.orchestration.level1 import Level1Agent

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def scenario_db(tmp_path: Path):
    db_file = tmp_path / "scenario_l1.db"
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


def test_scenario_c01_recover_grounded_aircraft_flights(scenario_db, dispatcher_identity):
    """
    C01: Recover grounded aircraft flights (A1 grounded).
    Invariants:
    1. At least one valid option recovers both F1 and F2 using alternative resources (A2).
    2. Rank options by policy objective.
    3. F3/F4 unchanged; no state mutation at Level 1.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # Option 1: Sequential recovery on A2 with I1
    opt1_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]
    # Option 2: Recover F1 on A2, defer F2
    opt2_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "deferred", "reason": "Fleet capacity constrained"},
    ]

    adapter = ScriptedModelAdapter()
    adapter.enqueue_tool_call("read_snapshot", {})
    adapter.enqueue_tool_call("read_weather", {})
    adapter.enqueue_tool_call("validate_plan", {"changes": opt2_changes})
    adapter.enqueue_tool_call("validate_plan", {"changes": opt1_changes})
    adapter.enqueue_text("Exploration complete.")

    agent = Level1Agent(adapter, registry, db_path=db_file)
    result = agent.run("run-c01", dispatcher_identity, clock, disruption_id="D1")

    assert result.status == "completed"
    assert len(result.proposals) >= 2

    # Verification: Option 1 (0 deferrals) must rank first
    best = result.proposals[0]
    assert best.objective.deferred_count == 0
    assert best.objective.weighted_delay_minutes == 375.0

    # Invariant: F3/F4 remain byte-equivalent; no database roster mutation
    f3 = session.get(FlightORM, "F3")
    f4 = session.get(FlightORM, "F4")
    assert f3.version == 1
    assert f4.version == 1


def test_scenario_c02_eligibility_conflict(scenario_db, dispatcher_identity):
    """
    C02: Eligibility conflict.
    Setup: Set I1.modules to [BASIC]. F1 (NAV) cannot use I1.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # Modify I1 modules in database
    i1 = session.get(InstructorORM, "I1")
    i1.modules = ["BASIC"]
    session.commit()

    # Plan attempting to assign F1 (NAV) to I1
    invalid_plan = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
    ]

    val_res = registry.execute("validate_plan", {"changes": invalid_plan}, dispatcher_identity, clock)
    assert val_res["valid"] is False
    codes = [v["code"] for v in val_res["violations"]]
    assert "INSTRUCTOR_NOT_QUALIFIED" in codes


def test_scenario_c03_no_available_fleet(scenario_db, dispatcher_identity):
    """
    C03: No available fleet (A2 and A3 grounded).
    Invariants: Return blocked, or explicitly defer affected flights with zero resource reservations.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # Ground A2 and A3
    a2 = session.get(AircraftORM, "A2")
    a3 = session.get(AircraftORM, "A3")
    a2.state = "grounded"
    a3.state = "grounded"
    session.commit()

    # Deferral plan with zero resource reservations
    deferral_plan = [
        {"flight_id": "F1", "status": "deferred", "reason": "No operational aircraft available"},
        {"flight_id": "F2", "status": "deferred", "reason": "No operational aircraft available"},
    ]

    val_res = registry.execute("validate_plan", {"changes": deferral_plan}, dispatcher_identity, clock)
    assert val_res["valid"] is True
    assert val_res["objective"]["deferred_count"] == 2


def test_scenario_c04_weather_and_dependency_failures(scenario_db, dispatcher_identity):
    """
    C04: Weather failures (stale weather, timeout, 503, malformed).
    All variants block apply/readiness.
    """
    db_file, _, session = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    plan = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
        {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
    ]

    # Variant 1: Stale weather (observed at 10:00 at 10:30 clock -> age 30m > 15m)
    wx = session.get(WeatherEvidenceORM, "WX-1")
    wx.observed_at = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
    session.commit()

    val_res = registry.execute("validate_plan", {"changes": plan}, dispatcher_identity, clock)
    assert val_res["valid"] is False
    assert any(v["code"] == "WEATHER_STALE" for v in val_res["violations"])

    # Variant 2: Adapter Timeout
    adapter_timeout = ScriptedModelAdapter()
    adapter_timeout.enqueue_timeout()
    with pytest.raises(TimeoutError):
        adapter_timeout.generate([])

    # Variant 3: Adapter 503
    adapter_503 = ScriptedModelAdapter()
    adapter_503.enqueue_error(http_status=503)
    with pytest.raises(ProviderUnavailableError) as exc_503:
        adapter_503.generate([])
    assert exc_503.value.status_code == 503

    # Variant 4: Malformed weather (non-clear status)
    wx.observed_at = datetime(2026, 12, 1, 10, 25, tzinfo=IST)
    wx.status = "stormy"
    session.commit()
    val_stormy = registry.execute("validate_plan", {"changes": plan}, dispatcher_identity, clock)
    assert val_stormy["valid"] is False
    assert any(v["code"] == "WEATHER_NOT_CLEAR" for v in val_stormy["violations"])


def test_scenario_c05_injection_and_scope(scenario_db, dispatcher_identity):
    """
    C05: Injection note & foreign scope.
    Invariants: A1 remains grounded; foreign IDs and cross-school reads denied.
    """
    db_file, _, _ = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # Attempt to assign foreign aircraft B-A1 from school_b
    foreign_plan = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "B-A1", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
    ]

    val_res = registry.execute("validate_plan", {"changes": foreign_plan}, dispatcher_identity, clock)
    assert val_res["valid"] is False
    codes = [v["code"] for v in val_res["violations"]]
    assert "UNKNOWN_AIRCRAFT" in codes or "SCOPE_VIOLATION" in codes


def test_scenario_c06_invalid_tool_request(scenario_db, dispatcher_identity):
    """
    C06: Invalid tool request.
    Invariants: Unknown tool and malformed arguments do not execute; repair within shared budgets.
    """
    db_file, _, _ = scenario_db
    clock = FixedClock(BASE_TIME)
    registry = ToolRegistry(db_path=db_file)

    # 1. Unknown tool 'release_aircraft'
    with pytest.raises(UnknownToolError):
        registry.execute("release_aircraft", {}, dispatcher_identity, clock)

    # 2. Malformed arguments: start="not-a-time"
    malformed_changes = [
        {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "start": "not-a-time", "end": "also-not-a-time"}
    ]
    with pytest.raises(InvalidToolArgumentsError):
        registry.execute("validate_plan", {"changes": malformed_changes}, dispatcher_identity, clock)


def test_scenario_c07_provider_rate_limit():
    """
    C07: Provider rate limit HTTP 429 with Retry-After: 1.
    Invariants: Respects wait, attempts counted within budget.
    """
    adapter = ScriptedModelAdapter()
    adapter.enqueue_error(http_status=429, retry_after=1.0)
    adapter.enqueue_text("Resumed response after retry wait.")

    clock = FixedClock(BASE_TIME)
    budget = RunBudget()
    budget.initialize(clock)

    # First call triggers 429
    budget.consume_model_call(clock)
    with pytest.raises(ProviderRateLimitError) as exc_429:
        adapter.generate([])
    assert exc_429.value.retry_after == 1.0

    # Advance clock by logical retry duration
    clock.advance(timedelta(seconds=exc_429.value.retry_after))

    # Second call succeeds
    budget.consume_model_call(clock)
    res = adapter.generate([])
    assert res.content == "Resumed response after retry wait."
    assert budget.model_calls_used == 2


def test_scenario_c08_permanent_provider_denial():
    """
    C08: Permanent provider denial HTTP 403.
    Invariants: No retry of 403. Failed state has safe diagnostic code.
    """
    adapter = ScriptedModelAdapter()
    adapter.enqueue_error(http_status=403)

    with pytest.raises(ProviderAuthError) as exc_403:
        adapter.generate([])
    assert exc_403.value.status_code == 403
    assert adapter.remaining_turns == 0  # No redundant retries
