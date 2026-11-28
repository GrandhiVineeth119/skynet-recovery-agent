"""SQLAlchemy 2.0 ORM mappings for Skynet disruption recovery persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


class SnapshotORM(Base):
    """Global scoped snapshot revision counter. One row per (school_id, base_id)."""
    __tablename__ = "snapshots"

    school_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    base_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AircraftORM(Base):
    """Aircraft fleet resource."""
    __tablename__ = "aircraft"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    state: Mapped[str] = mapped_column(String(20), nullable=False)  # 'operational' | 'grounded'
    modules: Mapped[list[str]] = mapped_column(JSON, nullable=False)  # e.g. ["NAV", "BASIC"]
    available_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InstructorORM(Base):
    """Flight instructor resource."""
    __tablename__ = "instructors"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    modules: Mapped[list[str]] = mapped_column(JSON, nullable=False)  # e.g. ["NAV", "BASIC"]
    max_daily_flight_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=240)
    previous_flight_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StudentORM(Base):
    """Student pilot resource."""
    __tablename__ = "students"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    completed_prerequisites: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    available_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FlightORM(Base):
    """Scheduled training flight."""
    __tablename__ = "flights"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    aircraft_id: Mapped[str] = mapped_column(String(20), nullable=False)
    instructor_id: Mapped[str] = mapped_column(String(20), nullable=False)
    original_aircraft_id: Mapped[str] = mapped_column(String(20), nullable=False)
    original_instructor_id: Mapped[str] = mapped_column(String(20), nullable=False)
    student_id: Mapped[str] = mapped_column(String(20), nullable=False)
    module: Mapped[str] = mapped_column(String(20), nullable=False)
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="scheduled")


class DisruptionORM(Base):
    """Maintenance disruption event."""
    __tablename__ = "disruptions"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    aircraft_id: Mapped[str] = mapped_column(String(20), nullable=False)
    affected_flight_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    estimated_return: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)


class WeatherEvidenceORM(Base):
    """Weather evidence record."""
    __tablename__ = "weather_evidence"

    evidence_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # 'clear' | 'adverse'


class RunORM(Base):
    """Recovery orchestration session."""
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    school_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    base_id: Mapped[str] = mapped_column(String(50), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(50), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    disruption_id: Mapped[str] = mapped_column(String(20), nullable=False)
    current_step: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    planning_deadline: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    model_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    revision_rounds_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot_revision_at_start: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    terminal_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    proposals: Mapped[list[ProposalORM]] = relationship("ProposalORM", back_populates="run", cascade="all, delete-orphan")
    approvals: Mapped[list[ApprovalORM]] = relationship("ApprovalORM", back_populates="run", cascade="all, delete-orphan")


class ProposalORM(Base):
    """Candidate recovery proposal."""
    __tablename__ = "proposals"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(50), ForeignKey("runs.id"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    snapshot_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    weather_evidence_id: Mapped[str] = mapped_column(String(20), nullable=False)
    weather_version: Mapped[int] = mapped_column(Integer, nullable=False)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    objective: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    decision_summary: Mapped[str] = mapped_column(Text, nullable=False)
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    run: Mapped[RunORM] = relationship("RunORM", back_populates="proposals")


class ApprovalORM(Base):
    """Human dispatcher approval record."""
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(50), ForeignKey("runs.id"), nullable=False, index=True)
    proposal_id: Mapped[str] = mapped_column(String(50), ForeignKey("proposals.id"), nullable=False, index=True)
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_snapshot_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_revision_at_approval: Mapped[int] = mapped_column(Integer, nullable=False)
    weather_evidence_id_at_approval: Mapped[str] = mapped_column(String(20), nullable=False)
    weather_version_at_approval: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(50), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    run: Mapped[RunORM] = relationship("RunORM", back_populates="approvals")
    proposal: Mapped[ProposalORM] = relationship("ProposalORM")


class IdempotencyRecordORM(Base):
    """
    Idempotency registry composite-keyed by (actor_id, tenant_id, operation, idempotency_key).
    Prevents cross-actor collisions and guarantees safe replay.
    """
    __tablename__ = "idempotency_records"

    actor_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    operation: Mapped[str] = mapped_column(String(30), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="processing")
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response_body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TraceEventORM(Base):
    """
    Append-only telemetry audit trail.
    Keyed by (trace_id, seq) for unambiguous total ordering.
    """
    __tablename__ = "trace_events"

    trace_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(30), nullable=False)
    scope: Mapped[str] = mapped_column(String(50), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    reference_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    redactions_applied: Mapped[list[str]] = mapped_column(JSON, nullable=False)
