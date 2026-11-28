"""API client unit tests covering authentication, REST endpoints, idempotency, and scope security."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.adapters.scripted import ScriptedModelAdapter
from app.adapters.tool_registry import ToolRegistry
from app.api.main import app
from app.api.routers.runs import get_clock, get_coordinator
from app.core.clock import FixedClock
from app.db.seed import reset_database, seed_database
from app.db.session import get_db, get_sqlite_engine
from app.engine.canonical import compute_proposal_hash
from app.models.db_models import ProposalORM, RunORM, SnapshotORM
from app.models.domain import FlightChange, FlightStatus, ObjectiveTuple, Proposal
from app.orchestration.coordinator import RecoveryCoordinator

IST = timezone(timedelta(hours=5, minutes=30))
BASE_TIME = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


@pytest.fixture
def test_db(tmp_path: Path):
    db_file = tmp_path / "api_test.db"
    db_url = f"sqlite:///{db_file}"
    engine = get_sqlite_engine(db_url)
    reset_database(engine)
    seed_database(engine)
    session = Session(engine, expire_on_commit=False)
    yield db_file, engine, session
    session.close()
    engine.dispose()


@pytest.fixture
def client(test_db):
    db_file, engine, session = test_db
    clock = FixedClock(BASE_TIME)

    def override_get_db():
        with Session(engine, expire_on_commit=False) as s:
            yield s

    def override_get_clock():
        return clock

    def override_get_coordinator():
        tool_reg = ToolRegistry(db_path=db_file)
        adapter = ScriptedModelAdapter()

        # Pre-seed a valid recovery proposal into scripted adapter
        valid_changes = [
            {"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"},
            {"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"},
        ]
        adapter.enqueue_text(json.dumps({
            "changes": valid_changes,
            "decision_summary": "Sequential plan on A2",
        }))
        # Reviewer accepts
        adapter.enqueue_text(json.dumps({
            "decision": "accept",
            "issues": [],
        }))
        return RecoveryCoordinator(
            planner_adapter=adapter,
            reviewer_adapter=adapter,
            tool_registry=tool_reg,
            db_path=db_file,
        )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_clock] = override_get_clock
    app.dependency_overrides[get_coordinator] = override_get_coordinator

    with TestClient(app) as tc:
        yield tc, clock, db_file, session

    app.dependency_overrides.clear()


# ─── Auth Tests ──────────────────────────────────────────────────────────────

def test_api_auth_missing_and_invalid_tokens(client):
    tc, _, _, _ = client

    # Missing header -> 401
    res = tc.post("/v1/runs", json={"level": 2, "disruption_id": "D1"}, headers={"Idempotency-Key": "key-1"})
    assert res.status_code == 401

    # Malformed format -> 401
    res = tc.post(
        "/v1/runs",
        json={"level": 2, "disruption_id": "D1"},
        headers={"Authorization": "Token dispatcher-a-token", "Idempotency-Key": "key-1"},
    )
    assert res.status_code == 401

    # Unknown token -> 401
    res = tc.post(
        "/v1/runs",
        json={"level": 2, "disruption_id": "D1"},
        headers={"Authorization": "Bearer non-existent-token", "Idempotency-Key": "key-1"},
    )
    assert res.status_code == 401


# ─── Create Run & Idempotency Tests ──────────────────────────────────────────

def test_api_create_run_and_idempotency_replay(client):
    tc, _, _, session = client
    headers = {
        "Authorization": "Bearer dispatcher-a-token",
        "Idempotency-Key": "idem-create-001",
    }
    payload = {"level": 2, "disruption_id": "D1"}

    # 1. Initial create -> 202 Accepted
    res1 = tc.post("/v1/runs", json=payload, headers=headers)
    assert res1.status_code == 202
    data1 = res1.json()
    assert "run_id" in data1
    assert data1["school_id"] == "school_a"
    run_id = data1["run_id"]

    # 2. Replay with identical key & payload -> 202 with same run_id
    res2 = tc.post("/v1/runs", json=payload, headers=headers)
    assert res2.status_code == 202
    data2 = res2.json()
    assert data2["run_id"] == run_id

    # 3. Replay with same key but changed payload -> 409 Conflict
    mismatch_payload = {"level": 1, "disruption_id": "D1"}
    res3 = tc.post("/v1/runs", json=mismatch_payload, headers=headers)
    assert res3.status_code == 409
    assert "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH" in res3.json()["detail"]


# ─── Get Run & Scope Security Tests ──────────────────────────────────────────

def test_api_get_run_scope_isolation(client):
    tc, _, _, _ = client

    # Create run as school_a
    res = tc.post(
        "/v1/runs",
        json={"level": 2, "disruption_id": "D1"},
        headers={"Authorization": "Bearer dispatcher-a-token", "Idempotency-Key": "idem-scope-001"},
    )
    run_id = res.json()["run_id"]

    # school_a viewer can read run
    res_viewer = tc.get(f"/v1/runs/{run_id}", headers={"Authorization": "Bearer viewer-a-token"})
    assert res_viewer.status_code == 200
    assert res_viewer.json()["run_id"] == run_id

    # school_b dispatcher reading school_a run is denied with 403 Forbidden
    res_foreign = tc.get(f"/v1/runs/{run_id}", headers={"Authorization": "Bearer dispatcher-b-token"})
    assert res_foreign.status_code == 403


# ─── Approve Endpoint Tests ──────────────────────────────────────────────────

def test_api_approve_endpoint(client):
    tc, clock, _, session = client

    # Create and run Level 2 workflow
    create_res = tc.post(
        "/v1/runs",
        json={"level": 2, "disruption_id": "D1"},
        headers={"Authorization": "Bearer dispatcher-a-token", "Idempotency-Key": "idem-appr-001"},
    )
    run_id = create_res.json()["run_id"]

    # Inspect run to get the proposal hash
    get_res = tc.get(f"/v1/runs/{run_id}", headers={"Authorization": "Bearer dispatcher-a-token"})
    run_data = get_res.json()
    assert run_data["current_step"] == "awaiting_approval"
    assert len(run_data["proposals"]) == 1
    prop_hash = run_data["proposals"][0]["proposal_hash"]

    # Viewer cannot approve -> 403 Forbidden
    res_viewer = tc.post(
        f"/v1/runs/{run_id}/approve",
        json={"proposal_hash": prop_hash, "expected_snapshot_revision": 1},
        headers={"Authorization": "Bearer viewer-a-token"},
    )
    assert res_viewer.status_code == 403

    # Tampered proposal hash -> 409 Conflict
    res_tampered = tc.post(
        f"/v1/runs/{run_id}/approve",
        json={"proposal_hash": "tampered_hash_abc", "expected_snapshot_revision": 1},
        headers={"Authorization": "Bearer dispatcher-a-token"},
    )
    assert res_tampered.status_code == 409

    # Valid approval by dispatcher -> 200 OK
    res_appr = tc.post(
        f"/v1/runs/{run_id}/approve",
        json={"proposal_hash": prop_hash, "expected_snapshot_revision": 1},
        headers={"Authorization": "Bearer dispatcher-a-token"},
    )
    assert res_appr.status_code == 200
    appr_data = res_appr.json()
    assert appr_data["status"] == "approved"
    assert "expires_at" in appr_data


# ─── Apply Endpoint Tests ────────────────────────────────────────────────────

def test_api_apply_endpoint(client):
    tc, clock, db_file, session = client

    # 1. Create run
    create_res = tc.post(
        "/v1/runs",
        json={"level": 2, "disruption_id": "D1"},
        headers={"Authorization": "Bearer dispatcher-a-token", "Idempotency-Key": "idem-apply-flow-001"},
    )
    run_id = create_res.json()["run_id"]

    # 2. Get proposal hash
    get_res = tc.get(f"/v1/runs/{run_id}", headers={"Authorization": "Bearer dispatcher-a-token"})
    prop_hash = get_res.json()["proposals"][0]["proposal_hash"]

    # 3. Approve run
    tc.post(
        f"/v1/runs/{run_id}/approve",
        json={"proposal_hash": prop_hash, "expected_snapshot_revision": 1},
        headers={"Authorization": "Bearer dispatcher-a-token"},
    )

    # 4. Apply run
    apply_headers = {
        "Authorization": "Bearer dispatcher-a-token",
        "Idempotency-Key": "idem-apply-key-999",
    }
    apply_payload = {
        "proposal_hash": prop_hash,
        "expected_snapshot_revision": 1,
    }

    apply_res = tc.post(f"/v1/runs/{run_id}/apply", json=apply_payload, headers=apply_headers)
    assert apply_res.status_code == 200
    applied_data = apply_res.json()
    assert applied_data["status"] == "applied"
    assert applied_data["new_snapshot_revision"] == 2

    # 5. Idempotent replay of apply
    replay_res = tc.post(f"/v1/runs/{run_id}/apply", json=apply_payload, headers=apply_headers)
    assert replay_res.status_code == 200
    assert replay_res.json()["new_snapshot_revision"] == 2
