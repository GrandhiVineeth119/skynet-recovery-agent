"""Append-only trace event telemetry logger."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.models.db_models import TraceEventORM
from app.models.domain import Identity


def log_trace_event(
    session: Session,
    trace_id: str,
    run_id: str,
    event_type: str,
    actor: str,
    scope: str,
    summary: str,
    payload: Optional[dict[str, Any]] = None,
    reference_ids: Optional[list[str]] = None,
    clock: Optional[Clock] = None,
) -> TraceEventORM:
    """
    Append an immutable event to the trace audit ledger.
    Assigns a strictly monotonic sequence number per trace_id.
    """
    now = clock.now() if clock else SystemClock().now()

    # Determine next monotonic sequence number
    cur_max = session.scalar(
        select(func.coalesce(func.max(TraceEventORM.seq), 0)).where(
            TraceEventORM.trace_id == trace_id
        )
    )
    next_seq = (cur_max or 0) + 1

    event = TraceEventORM(
        trace_id=trace_id,
        seq=next_seq,
        run_id=run_id,
        occurred_at=now,
        event_type=event_type,
        actor=actor,
        scope=scope,
        summary=summary,
        reference_ids=reference_ids or [],
        payload=payload or {},
        redactions_applied=[],
    )
    session.add(event)
    session.commit()
    return event
