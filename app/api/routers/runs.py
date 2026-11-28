"""FastAPI router for recovery runs: dispatch, inspection, dispatcher approval, and atomic apply."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Optional
from uuid import uuid4
from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.adapters.scripted import ScriptedModelAdapter
from app.adapters.tool_registry import ToolRegistry
from app.api.auth import get_current_actor, require_dispatcher
from app.core.clock import Clock, SystemClock
from app.core.exceptions import ConflictError, NotFoundError, ScopeError
from app.db.repositories import get_scoped_snapshot, get_scoped_weather
from app.db.session import SessionLocal, get_db, resolve_db_path
from app.engine.apply import execute_atomic_apply
from app.engine.canonical import compute_canonical_hash
from app.models.db_models import ApprovalORM, IdempotencyRecordORM, ProposalORM, RunORM
from app.models.domain import ApplyResponse, Identity
from app.orchestration.coordinator import RecoveryCoordinator

router = APIRouter(prefix="/v1/runs", tags=["runs"])


# ─── Request & Response Models ────────────────────────────────────────────────

class CreateRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: int = Field(default=2, ge=1, le=2)
    disruption_id: str = "D1"


class CreateRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    status: str
    current_step: str
    level: int
    school_id: str
    base_id: str
    created_at: str


class ApproveRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_hash: str
    expected_snapshot_revision: int


class ApplyRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_hash: str
    expected_snapshot_revision: int


# ─── Dependency Providers (Injectable for Tests) ─────────────────────────────

def get_clock() -> Clock:
    """Injectable clock dependency (SystemClock by default)."""
    return SystemClock()


def get_coordinator() -> RecoveryCoordinator:
    """Injectable coordinator dependency."""
    adapter = ScriptedModelAdapter()
    return RecoveryCoordinator(planner_adapter=adapter)


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CreateRunResponse,
)
def create_run(
    request: CreateRunRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    actor: Identity = Depends(get_current_actor),
    clock: Clock = Depends(get_clock),
    coordinator: RecoveryCoordinator = Depends(get_coordinator),
    db: Session = Depends(get_db),
) -> CreateRunResponse:
    """
    POST /v1/runs: Initiate recovery run with composite idempotency reconciliation.
    Returns HTTP 202 Accepted.
    """
    payload_dict = request.model_dump()
    payload_hash = compute_canonical_hash(payload_dict)
    now_dt = clock.now()

    # Step 1: Idempotency Key check
    idem = db.get(
        IdempotencyRecordORM,
        (actor.actor_id, actor.school_id, "create_run", idempotency_key),
    )
    if idem is not None:
        if idem.payload_hash != payload_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
            )
        # Replay identical create
        stored_resp = json.loads(idem.response_body) if idem.response_body else {}
        return CreateRunResponse(**stored_resp)

    run_id = f"run-{uuid4().hex[:12]}"

    # Execute coordinator run
    run = coordinator.start_run(
        run_id=run_id,
        level=request.level,
        actor=actor,
        clock=clock,
        disruption_id=request.disruption_id,
    )

    resp = CreateRunResponse(
        run_id=run.id,
        status="queued" if run.current_step == "queued" else "running",
        current_step=run.current_step,
        level=run.level,
        school_id=run.school_id,
        base_id=run.base_id,
        created_at=run.created_at.isoformat() if run.created_at else now_dt.isoformat(),
    )

    # Store completed idempotency record
    idem_rec = IdempotencyRecordORM(
        actor_id=actor.actor_id,
        tenant_id=actor.school_id,
        operation="create_run",
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        status="completed",
        status_code=202,
        response_body=resp.model_dump_json(),
        created_at=now_dt,
        completed_at=now_dt,
    )
    db.add(idem_rec)
    db.commit()

    return resp


@router.get("/{run_id}", status_code=status.HTTP_200_OK)
def get_run(
    run_id: str,
    actor: Identity = Depends(get_current_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    GET /v1/runs/{id}: Inspect run state and proposals.
    Strictly denies cross-tenant access.
    """
    run = db.get(RunORM, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found",
        )

    if run.school_id != actor.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to foreign tenant run denied",
        )

    proposals = db.query(ProposalORM).filter_by(run_id=run_id).all()

    return {
        "run_id": run.id,
        "school_id": run.school_id,
        "base_id": run.base_id,
        "actor_id": run.actor_id,
        "level": run.level,
        "disruption_id": run.disruption_id,
        "current_step": run.current_step,
        "planning_deadline": run.planning_deadline.isoformat() if run.planning_deadline else None,
        "model_calls_used": run.model_calls_used,
        "tool_calls_used": run.tool_calls_used,
        "revision_rounds_used": run.revision_rounds_used,
        "snapshot_revision_at_start": run.snapshot_revision_at_start,
        "terminal_reason": run.terminal_reason,
        "proposals": [
            {
                "proposal_id": p.id,
                "proposal_hash": p.proposal_hash,
                "version": p.version,
                "snapshot_revision": p.snapshot_revision,
                "decision_summary": p.decision_summary,
                "is_valid": p.is_valid,
                "changes": p.changes,
                "objective": p.objective,
            }
            for p in proposals
        ],
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
    }


@router.post("/{run_id}/approve", status_code=status.HTTP_200_OK)
def approve_run(
    run_id: str,
    request: ApproveRunRequest,
    actor: Identity = Depends(require_dispatcher),
    clock: Clock = Depends(get_clock),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    POST /v1/runs/{id}/approve: Dispatcher grants formal approval to a specific proposal hash and revision.
    Enforces role == dispatcher and 10-minute approval TTL.
    """
    run = db.get(RunORM, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found",
        )

    if run.school_id != actor.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-tenant approval denied",
        )

    if run.level == 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Level 1 runs are strictly read-only and cannot be approved or applied",
        )

    if run.current_step != "awaiting_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Run is not awaiting approval (current step: '{run.current_step}')",
        )

    # Verify proposal exists and matches hash
    proposal = db.query(ProposalORM).filter_by(run_id=run_id, proposal_hash=request.proposal_hash).first()
    if proposal is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PROPOSAL_NOT_FOUND_OR_HASH_MISMATCH",
        )

    # Verify snapshot revision matches live database revision
    snapshot = get_scoped_snapshot(db, actor.school_id, actor.base_id)
    if snapshot.snapshot_revision != request.expected_snapshot_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="SNAPSHOT_REVISION_STALE",
        )

    # Retrieve live weather evidence for evidence locking
    weather = get_scoped_weather(db, actor.school_id, actor.base_id)

    now_dt = clock.now()
    expires_dt = now_dt + timedelta(minutes=10)
    app_id = f"appr-{uuid4().hex[:12]}"

    approval = ApprovalORM(
        id=app_id,
        run_id=run_id,
        proposal_id=proposal.id,
        proposal_hash=request.proposal_hash,
        expected_snapshot_revision=request.expected_snapshot_revision,
        policy_revision_at_approval=snapshot.policy_revision,
        weather_evidence_id_at_approval=weather.evidence_id,
        weather_version_at_approval=weather.version,
        actor_id=actor.actor_id,
        approved_at=now_dt,
        expires_at=expires_dt,
    )
    db.add(approval)

    run.current_step = "approved"
    run.updated_at = now_dt
    db.commit()

    return {
        "approval_id": app_id,
        "run_id": run_id,
        "proposal_id": proposal.id,
        "proposal_hash": request.proposal_hash,
        "expected_snapshot_revision": request.expected_snapshot_revision,
        "approved_at": now_dt.isoformat(),
        "expires_at": expires_dt.isoformat(),
        "status": "approved",
    }


@router.post("/{run_id}/apply", status_code=status.HTTP_200_OK, response_model=ApplyResponse)
def apply_run(
    run_id: str,
    request: ApplyRunRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    actor: Identity = Depends(require_dispatcher),
    clock: Clock = Depends(get_clock),
    db: Session = Depends(get_db),
) -> ApplyResponse:
    """
    POST /v1/runs/{id}/apply: Atomically apply approved flight recovery proposal to roster.
    Enforces optimistic revision CAS, idempotency replay, and commit-time revalidation.
    """
    run = db.get(RunORM, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found",
        )

    if run.school_id != actor.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-tenant apply denied",
        )

    if run.level == 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Level 1 runs are strictly read-only and cannot be applied",
        )

    try:
        bind_url = db.get_bind().url
        actual_db_path = bind_url.database or str(bind_url)
        response = execute_atomic_apply(
            run_id=run_id,
            proposal_hash=request.proposal_hash,
            expected_snapshot_revision=request.expected_snapshot_revision,
            idempotency_key=idempotency_key,
            actor=actor,
            clock=clock,
            db_path=actual_db_path,
        )
        return response
    except ConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ScopeError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except NotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
