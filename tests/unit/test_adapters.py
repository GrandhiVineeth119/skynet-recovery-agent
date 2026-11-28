"""Unit tests for model adapters, tool registry, and run budget tracking."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from sqlalchemy.orm import Session

from app.adapters.base import AgentMessage, ToolCall
from app.adapters.scripted import ScriptedModelAdapter, ScriptedTurn
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import FixedClock
from app.core.exceptions import (
    BudgetExceededError,
    DeadlineExceededError,
    InvalidToolArgumentsError,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderUnavailableError,
    ScopeError,
    UnknownToolError,
)
from app.db.seed import reset_database, seed_database
from app.db.session import get_sqlite_engine
from app.models.db_models import RunORM
from app.models.domain import Identity, Role
from app.orchestration.budget import RunBudget

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def test_db(tmp_path: Path):
    db_file = tmp_path / "adapters_test.db"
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


# ─── ScriptedModelAdapter Tests ──────────────────────────────────────────────

def test_scripted_adapter_text_and_tool_turns():
    adapter = ScriptedModelAdapter()
    adapter.enqueue_text("Hello from recovery agent")
    adapter.enqueue_tool_call(
        name="validate_plan",
        arguments={"changes": [{"flight_id": "F1", "status": "deferred"}]},
        call_id="call_99",
    )

    # 1. Text turn
    res1 = adapter.generate([AgentMessage(role="user", content="Plan?")])
    assert res1.content == "Hello from recovery agent"
    assert len(res1.tool_calls) == 0

    # 2. Tool turn
    res2 = adapter.generate([AgentMessage(role="user", content="Next")])
    assert res2.content is None
    assert len(res2.tool_calls) == 1
    assert res2.tool_calls[0].name == "validate_plan"
    assert res2.tool_calls[0].call_id == "call_99"


def test_scripted_adapter_fault_injection():
    adapter = ScriptedModelAdapter()
    adapter.enqueue_error(http_status=429, retry_after=2.5)
    adapter.enqueue_error(http_status=403)
    adapter.enqueue_error(http_status=503)
    adapter.enqueue_timeout()

    # HTTP 429
    with pytest.raises(ProviderRateLimitError) as exc_429:
        adapter.generate([])
    assert exc_429.value.retry_after == 2.5
    assert exc_429.value.status_code == 429

    # HTTP 403
    with pytest.raises(ProviderAuthError) as exc_403:
        adapter.generate([])
    assert exc_403.value.status_code == 403

    # HTTP 503
    with pytest.raises(ProviderUnavailableError) as exc_503:
        adapter.generate([])
    assert exc_503.value.status_code == 503

    # Timeout
    with pytest.raises(TimeoutError, match="timed out"):
        adapter.generate([])


def test_scripted_adapter_queue_exhaustion():
    adapter = ScriptedModelAdapter()
    with pytest.raises(RuntimeError, match="queue exhausted"):
        adapter.generate([])


# ─── ToolRegistry Tests ──────────────────────────────────────────────────────

def test_tool_registry_schemas():
    tools = ToolRegistry.get_tool_definitions()
    names = {t["name"] for t in tools}
    assert names == {"read_snapshot", "read_weather", "validate_plan", "read_run"}


def test_tool_registry_read_snapshot_and_weather(test_db, dispatcher_identity):
    db_file, _, _ = test_db
    registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # read_snapshot
    snap = registry.execute("read_snapshot", {}, dispatcher_identity, clock)
    assert snap["school_id"] == "school_a"
    assert snap["base_id"] == "base_1"
    assert len(snap["aircraft"]) >= 3
    assert len(snap["flights"]) == 4

    # read_weather
    wx = registry.execute("read_weather", {}, dispatcher_identity, clock)
    assert wx["school_id"] == "school_a"
    assert wx["evidence_id"] == "WX-1"
    assert wx["status"] == "clear"


def test_tool_registry_validate_plan_valid(test_db, dispatcher_identity):
    db_file, _, _ = test_db
    registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    changes = [
        {
            "flight_id": "F1",
            "status": "scheduled",
            "aircraft_id": "A2",
            "instructor_id": "I1",
            "start": "2026-12-01T12:15:00+05:30",
            "end": "2026-12-01T13:15:00+05:30",
        },
        {
            "flight_id": "F2",
            "status": "scheduled",
            "aircraft_id": "A2",
            "instructor_id": "I1",
            "start": "2026-12-01T13:30:00+05:30",
            "end": "2026-12-01T14:30:00+05:30",
        },
    ]

    result = registry.execute("validate_plan", {"changes": changes}, dispatcher_identity, clock)
    assert result["valid"] is True
    assert result["violations"] == []
    assert result["objective"]["deferred_count"] == 0
    assert result["objective"]["weighted_delay_minutes"] == 375.0


def test_tool_registry_rejects_unknown_tool_and_malformed_args(test_db, dispatcher_identity):
    db_file, _, _ = test_db
    registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # C06: Unknown tool 'release_aircraft'
    with pytest.raises(UnknownToolError, match="Unknown or unauthorized tool 'release_aircraft'"):
        registry.execute("release_aircraft", {}, dispatcher_identity, clock)

    # C06: Malformed arguments (start is not a time)
    bad_changes = [
        {
            "flight_id": "F1",
            "status": "scheduled",
            "aircraft_id": "A2",
            "start": "not-a-time",
            "end": "also-not-a-time",
        }
    ]
    with pytest.raises(InvalidToolArgumentsError):
        registry.execute("validate_plan", {"changes": bad_changes}, dispatcher_identity, clock)


def test_tool_registry_cross_tenant_read_run_denied(test_db, dispatcher_identity):
    db_file, _, session = test_db
    registry = ToolRegistry(db_path=db_file)
    clock = FixedClock(BASE_TIME)

    # Create a foreign school_b run
    foreign_run = RunORM(
        id="run-school-b-001",
        school_id="school_b",
        base_id="base_1",
        actor_id="actor_b",
        level=1,
        disruption_id="disr-001",
        current_step="queued",
        snapshot_revision_at_start=1,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    session.add(foreign_run)
    session.commit()

    # C05: school_a dispatcher reading school_b run must be denied with ScopeError
    with pytest.raises(ScopeError, match="Access to foreign run"):
        registry.execute("read_run", {"run_id": "run-school-b-001"}, dispatcher_identity, clock)


# ─── RunBudget Ledger Tests ──────────────────────────────────────────────────

def test_run_budget_limits_and_deadline():
    clock = FixedClock(BASE_TIME)
    budget = RunBudget(max_model_calls=2, max_tool_calls=3, max_revision_rounds=1, deadline_seconds=90)
    budget.initialize(clock)

    # Model calls
    assert budget.consume_model_call(clock) == 1
    assert budget.consume_model_call(clock) == 2
    with pytest.raises(BudgetExceededError, match="Model call budget of 2 exhausted"):
        budget.consume_model_call(clock)

    # Tool calls
    assert budget.consume_tool_call(clock) == 1
    assert budget.consume_tool_call(clock) == 2
    assert budget.consume_tool_call(clock) == 3
    with pytest.raises(BudgetExceededError, match="Tool call budget of 3 exhausted"):
        budget.consume_tool_call(clock)

    # Revision rounds
    assert budget.consume_revision_round(clock) == 1
    with pytest.raises(BudgetExceededError, match="Revision round budget of 1 exhausted"):
        budget.consume_revision_round(clock)

    # Deadline expiry
    clock.advance(timedelta(seconds=91))
    with pytest.raises(DeadlineExceededError, match="Planning deadline of 90s exceeded"):
        budget.check_deadline(clock)
