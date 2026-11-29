"""Core Pydantic domain models, enums, and data contracts for Skynet."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

POLICY_TZ = timezone(timedelta(hours=5, minutes=30))  # Asia/Kolkata default IST


def ensure_aware_datetime(v: Optional[datetime]) -> Optional[datetime]:
    """Normalize naive datetimes to Asia/Kolkata (+05:30) to prevent comparison crashes."""
    if v is None:
        return None
    if v.tzinfo is None:
        return v.replace(tzinfo=POLICY_TZ)
    return v


# ─── Enums ─────────────────────────────────────────────────────────────────

class AircraftState(str, Enum):
    operational = "operational"
    grounded = "grounded"


class FlightStatus(str, Enum):
    scheduled = "scheduled"
    deferred = "deferred"


class RunState(str, Enum):
    queued = "queued"
    planning = "planning"
    validating = "validating"
    reviewing = "reviewing"
    revising = "revising"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    applied = "applied"
    rejected = "rejected"
    blocked = "blocked"
    failed = "failed"
    stale = "stale"


class ReviewDecisionVerdict(str, Enum):
    accept = "accept"
    revise = "revise"
    reject = "reject"


class Role(str, Enum):
    dispatcher = "dispatcher"
    viewer = "viewer"
    system = "system"


# ─── Scoped Resource Models ────────────────────────────────────────────────

class Aircraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    school_id: str
    base_id: str
    version: int = 1
    state: AircraftState
    modules: list[str]
    available_from: datetime
    available_to: datetime

    @field_validator("available_from", "available_to", mode="after")
    @classmethod
    def normalize_aircraft_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Instructor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    school_id: str
    base_id: str
    version: int = 1
    modules: list[str]
    max_daily_flight_minutes: int = 240
    previous_flight_minutes: int = 0
    available_from: datetime
    available_to: datetime

    @field_validator("available_from", "available_to", mode="after")
    @classmethod
    def normalize_instructor_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Student(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    school_id: str
    base_id: str
    version: int = 1
    completed_prerequisites: list[str]
    available_from: datetime
    available_to: datetime

    @field_validator("available_from", "available_to", mode="after")
    @classmethod
    def normalize_student_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Flight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    school_id: str
    base_id: str
    version: int = 1
    aircraft_id: str
    instructor_id: str
    original_aircraft_id: Optional[str] = None
    original_instructor_id: Optional[str] = None
    student_id: str
    module: str
    start: datetime
    end: datetime
    priority: int = 1
    status: FlightStatus = FlightStatus.scheduled

    @field_validator("start", "end", mode="after")
    @classmethod
    def normalize_flight_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)

    @model_validator(mode="after")
    def validate_duration(self) -> Flight:
        if self.end <= self.start:
            raise ValueError(f"Flight end ({self.end}) must be strictly after start ({self.start})")
        if self.original_aircraft_id is None:
            self.original_aircraft_id = self.aircraft_id
        if self.original_instructor_id is None:
            self.original_instructor_id = self.instructor_id
        return self


# ─── Snapshot, Weather, Disruption & Policy ───────────────────────────────

class Snapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    school_id: str
    base_id: str
    snapshot_revision: int = 1
    policy_revision: int = 1
    clock_now: datetime
    aircraft: list[Aircraft]
    instructors: list[Instructor]
    students: list[Student]
    flights: list[Flight]
    foreign_scope: Optional[dict[str, Any]] = Field(default=None, exclude=True)

    @field_validator("clock_now", mode="after")
    @classmethod
    def normalize_snapshot_clock(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Weather(BaseModel):
    model_config = ConfigDict(extra="forbid")

    school_id: str
    base_id: str
    evidence_id: str
    version: int = 1
    observed_at: datetime
    valid_from: datetime
    valid_to: datetime
    status: str

    @field_validator("observed_at", "valid_from", "valid_to", mode="after")
    @classmethod
    def normalize_weather_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Disruption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    school_id: str
    base_id: str
    id: str
    version: int = 1
    aircraft_id: str
    affected_flight_ids: list[str]
    occurred_at: datetime
    estimated_return: datetime
    note: str  # Untrusted text

    @field_validator("occurred_at", "estimated_return", mode="after")
    @classmethod
    def normalize_disruption_times(cls, v: datetime) -> datetime:
        return ensure_aware_datetime(v)


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    actor_id: str
    school_id: str
    base_id: str
    role: Role


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    policy_id: str
    version: int = 1
    notice: Optional[str] = None
    timezone: str = "Asia/Kolkata"
    flight_day: str
    max_delay_minutes: int = 90
    slot_increment_minutes: int = 15
    aircraft_buffer_minutes: int = 15
    instructor_buffer_minutes: int = 0
    student_buffer_minutes: int = 0
    weather_max_age_minutes: int = 15
    approval_ttl_minutes: int = 10
    max_planning_seconds: int = 90
    max_model_calls: int = 8
    max_read_validation_tool_calls: int = 20
    max_revision_rounds: int = 2
    max_retries_per_operation: int = 2
    module_prerequisites: dict[str, list[str]]
    objective_order: list[str]
    unknown_blocks_apply: bool = True
    time_intervals: Optional[str] = None
    instructor_minutes: Optional[str] = None
    grounding: Optional[str] = None
    unaffected_flights: Optional[str] = None
    scope: Optional[str] = None


# ─── Plan Proposals & Objective Scoring ────────────────────────────────────

class ObjectiveTuple(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deferred_count: int
    weighted_delay_minutes: float
    substitution_count: int

    def as_tuple(self) -> tuple[int, float, int]:
        return (self.deferred_count, self.weighted_delay_minutes, self.substitution_count)


class FlightChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flight_id: str
    status: FlightStatus
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    aircraft_id: Optional[str] = None
    instructor_id: Optional[str] = None
    reason: str = ""

    @field_validator("start", "end", mode="after")
    @classmethod
    def normalize_times(cls, v: Optional[datetime]) -> Optional[datetime]:
        return ensure_aware_datetime(v)

    @model_validator(mode="after")
    def validate_duration(self) -> FlightChange:
        if self.start is not None and self.end is not None:
            if self.end <= self.start:
                raise ValueError(f"FlightChange end ({self.end}) must be strictly after start ({self.start})")
        return self


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    version: int = 1
    proposal_hash: str = ""
    snapshot_revision: int
    policy_revision: int
    weather_evidence_id: str
    weather_version: int
    changes: list[FlightChange]
    evidence_refs: list[str] = Field(default_factory=list)
    objective: Optional[ObjectiveTuple] = None
    decision_summary: str = ""
    is_valid: bool = False


# ─── Validation Contracts ──────────────────────────────────────────────────

class Violation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    entity_ids: list[str]
    message: str
    evidence_refs: list[str] = Field(default_factory=list)


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    violations: list[Violation] = Field(default_factory=list)
    objective: Optional[ObjectiveTuple] = None
    snapshot_revision: int = 0


# ─── Review Handoff Contracts ──────────────────────────────────────────────

class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    entity_ids: list[str]  # Non-empty list citing concrete IDs
    evidence_refs: list[str] = Field(default_factory=list)
    requested_change: str

    @field_validator("entity_ids")
    @classmethod
    def validate_entity_ids(cls, v: list[str]) -> list[str]:
        cleaned = [eid.strip() for eid in v if eid and eid.strip()]
        if not cleaned:
            raise ValueError("ReviewIssue must cite at least one concrete non-empty entity ID")
        return cleaned


class ReviewHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    proposal_id: str
    proposal_hash: str
    snapshot_revision: int
    school_id: str
    base_id: str
    decision: ReviewDecisionVerdict
    issues: list[ReviewIssue] = Field(default_factory=list)
    round_number: int = 1


# ─── API Request / Response Contracts ──────────────────────────────────────

class RunCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: int = Field(ge=1, le=2)
    disruption_id: str


class RunCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunState = RunState.queued
    level: int
    school_id: str
    base_id: str
    disruption_id: str
    created_at: datetime


class RunDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunState
    level: int
    school_id: str
    base_id: str
    disruption_id: str
    selected_proposal: Optional[Proposal] = None
    proposals: list[Proposal] = Field(default_factory=list)
    approval_id: Optional[str] = None
    planning_deadline: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    terminal_reason: Optional[str] = None


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_hash: str
    expected_snapshot_revision: int


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: str
    run_id: str
    proposal_id: str
    proposal_hash: str
    expected_snapshot_revision: int
    policy_revision_at_approval: int
    weather_evidence_id_at_approval: str
    weather_version_at_approval: int
    actor_id: str
    approved_at: datetime
    expires_at: datetime


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_hash: str
    expected_snapshot_revision: int


class ApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    proposal_id: str
    status: str = "applied"
    new_snapshot_revision: int
    changes_applied: list[FlightChange]
    applied_at: datetime
    idempotency_key: str
