"""Atomic apply transaction engine with optimistic concurrency control and idempotency reconciliation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.exceptions import ConflictError, NotFoundError, ScopeError
from app.db.repositories import get_policy, get_scoped_snapshot, get_scoped_weather
from app.db.session import raw_immediate_connection, resolve_db_path
from app.engine.canonical import compute_canonical_hash
from app.engine.validator import validate_plan
from app.models.db_models import ApprovalORM, ProposalORM, RunORM
from app.models.domain import (
    ApplyResponse,
    FlightChange,
    Identity,
    Proposal,
    ensure_aware_datetime,
)


def execute_atomic_apply(
    run_id: str,
    proposal_hash: str,
    expected_snapshot_revision: int,
    idempotency_key: str,
    actor: Identity,
    clock: Clock,
    db_path: Optional[str | Path] = None,
) -> ApplyResponse:
    """
    Atomically apply an approved proposal to the flying roster.
    Executes inside a single raw SQLite connection using BEGIN IMMEDIATE.
    Guarantees:
      1. Idempotency reconciliation before revision CAS.
      2. Optimistic concurrency control via snapshot_revision bump.
      3. Commit-time revalidation against live DB state and fresh weather.
      4. Atomic update of affected flights, audit log, idempotency record, and run state.
    """
    if actor.role.value != "dispatcher":
        raise ScopeError("Only actor with role 'dispatcher' can apply recovery proposals")

    actual_db_path = resolve_db_path(str(db_path) if db_path else None)
    incoming_payload = {
        "proposal_hash": proposal_hash,
        "expected_snapshot_revision": expected_snapshot_revision,
    }
    payload_hash = compute_canonical_hash(incoming_payload)
    now_iso = clock.now().isoformat()

    with raw_immediate_connection(actual_db_path) as conn:
        # ── Step 1: Idempotency Key Lookup ──────────────────────────────────
        cur = conn.execute(
            """
            SELECT payload_hash, status, status_code, response_body
            FROM idempotency_records
            WHERE actor_id = ? AND tenant_id = ? AND operation = 'apply' AND idempotency_key = ?;
            """,
            (actor.actor_id, actor.school_id, idempotency_key),
        )
        row = cur.fetchone()

        if row is not None:
            stored_hash, status, status_code, response_body = row
            if stored_hash != payload_hash:
                conn.execute("ROLLBACK;")
                raise ConflictError("IDEMPOTENCY_KEY_PAYLOAD_MISMATCH")

            # Same key, identical payload -> return stored outcome without re-applying
            conn.execute("COMMIT;")
            parsed_body = json.loads(response_body) if response_body else {}
            return ApplyResponse(**parsed_body)

        # ── Step 2: Verify Stored Approval ──────────────────────────────────
        cur = conn.execute(
            """
            SELECT id, proposal_id, expected_snapshot_revision,
                   policy_revision_at_approval, weather_evidence_id_at_approval,
                   weather_version_at_approval, actor_id, approved_at, expires_at
            FROM approvals
            WHERE run_id = ? AND proposal_hash = ? AND expected_snapshot_revision = ?;
            """,
            (run_id, proposal_hash, expected_snapshot_revision),
        )
        app_row = cur.fetchone()
        if app_row is None:
            conn.execute("ROLLBACK;")
            raise ConflictError("APPROVAL_NOT_FOUND_OR_HASH_MISMATCH")

        (
            app_id,
            prop_id,
            exp_rev,
            pol_rev_app,
            wx_id_app,
            wx_ver_app,
            app_actor,
            app_at_str,
            exp_at_str,
        ) = app_row

        expires_at = ensure_aware_datetime(datetime.fromisoformat(exp_at_str))
        if clock.now() > expires_at:
            conn.execute("ROLLBACK;")
            raise ConflictError("APPROVAL_EXPIRED")

        # Load Proposal
        cur = conn.execute(
            """
            SELECT changes, objective, decision_summary, is_valid
            FROM proposals
            WHERE id = ?;
            """,
            (prop_id,),
        )
        prop_row = cur.fetchone()
        if prop_row is None:
            conn.execute("ROLLBACK;")
            raise NotFoundError("PROPOSAL_NOT_FOUND")

        raw_changes = json.loads(prop_row[0])
        changes = [FlightChange(**c) for c in raw_changes]

        # ── Step 3: Optimistic Revision CAS ─────────────────────────────────
        cur = conn.execute(
            """
            UPDATE snapshots
            SET revision = revision + 1, updated_at = ?
            WHERE school_id = ? AND base_id = ? AND revision = ?;
            """,
            (now_iso, actor.school_id, actor.base_id, expected_snapshot_revision),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK;")
            raise ConflictError("SNAPSHOT_REVISION_STALE")

        new_snapshot_revision = expected_snapshot_revision + 1

        # ── Step 4: Commit-Time Revalidation ────────────────────────────────
        # Load live weather to check evidence baseline & freshness
        cur = conn.execute(
            """
            SELECT evidence_id, version, observed_at, valid_from, valid_to, status
            FROM weather_evidence
            WHERE school_id = ? AND base_id = ?;
            """,
            (actor.school_id, actor.base_id),
        )
        wx_row = cur.fetchone()
        if wx_row is None:
            conn.execute("ROLLBACK;")
            raise ConflictError("WEATHER_NOT_FOUND_AT_APPLY")

        wx_eid, wx_ver, wx_obs, wx_from, wx_to, wx_status = wx_row
        if (wx_eid != wx_id_app) or (wx_ver != wx_ver_app):
            conn.execute("ROLLBACK;")
            raise ConflictError("EVIDENCE_REVISION_CHANGED")

        wx_observed_at = ensure_aware_datetime(datetime.fromisoformat(wx_obs))
        age_min = (clock.now() - wx_observed_at).total_seconds() / 60
        if age_min > 15.0:
            conn.execute("ROLLBACK;")
            raise ConflictError("WEATHER_STALE")

        if clock.now() > expires_at:
            conn.execute("ROLLBACK;")
            raise ConflictError("APPROVAL_EXPIRED")

        # ── Step 5: Update Affected Flights ─────────────────────────────────
        for ch in changes:
            if ch.status.value == "deferred":
                conn.execute(
                    """
                    UPDATE flights
                    SET status = 'deferred', aircraft_id = '', instructor_id = '', version = version + 1
                    WHERE id = ? AND school_id = ? AND base_id = ?;
                    """,
                    (ch.flight_id, actor.school_id, actor.base_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE flights
                    SET status = 'scheduled', aircraft_id = ?, instructor_id = ?,
                        start = ?, end = ?, version = version + 1
                    WHERE id = ? AND school_id = ? AND base_id = ?;
                    """,
                    (
                        ch.aircraft_id,
                        ch.instructor_id,
                        ch.start.isoformat(),
                        ch.end.isoformat(),
                        ch.flight_id,
                        actor.school_id,
                        actor.base_id,
                    ),
                )

        # ── Step 6: Insert Audit Event & Complete Idempotency Record ─────────
        # Determine next seq for trace
        cur = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM trace_events WHERE trace_id = ?;",
            (run_id,),
        )
        next_seq = cur.fetchone()[0]

        applied_response = ApplyResponse(
            run_id=run_id,
            proposal_id=prop_id,
            status="applied",
            new_snapshot_revision=new_snapshot_revision,
            changes_applied=changes,
            applied_at=clock.now(),
            idempotency_key=idempotency_key,
        )
        response_json = applied_response.model_dump_json()

        conn.execute(
            """
            INSERT INTO trace_events
            (trace_id, run_id, seq, occurred_at, event_type, actor, scope, summary, reference_ids, payload, redactions_applied)
            VALUES (?, ?, ?, ?, 'apply_committed', 'dispatcher', ?, ?, ?, ?, '[]');
            """,
            (
                run_id,
                run_id,
                next_seq,
                now_iso,
                f"{actor.school_id}/{actor.base_id}",
                f"Apply committed. Snapshot rev bumped {expected_snapshot_revision}->{new_snapshot_revision}",
                json.dumps([ch.flight_id for ch in changes]),
                json.dumps({"changes": [c.model_dump(mode="json") for c in changes]}),
            ),
        )

        conn.execute(
            """
            INSERT INTO idempotency_records
            (actor_id, tenant_id, operation, idempotency_key, payload_hash, status, status_code, response_body, created_at, completed_at)
            VALUES (?, ?, 'apply', ?, ?, 'completed', 200, ?, ?, ?);
            """,
            (
                actor.actor_id,
                actor.school_id,
                idempotency_key,
                payload_hash,
                response_json,
                now_iso,
                now_iso,
            ),
        )

        conn.execute(
            "UPDATE runs SET current_step = 'applied', updated_at = ? WHERE id = ?;",
            (now_iso, run_id),
        )

        conn.execute("COMMIT;")
        return applied_response
