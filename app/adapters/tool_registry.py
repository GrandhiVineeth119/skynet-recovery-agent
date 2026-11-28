"""Typed tool execution layer with schema validation, caller scope injection, and budget tracking."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.exceptions import (
    InvalidToolArgumentsError,
    NotFoundError,
    ScopeError,
    UnknownToolError,
)
from app.db.repositories import (
    get_disruption,
    get_policy,
    get_scoped_snapshot,
    get_scoped_weather,
)
from app.db.session import SessionLocal, get_sqlite_engine, resolve_db_path
from app.engine.validator import validate_plan
from app.models.db_models import RunORM
from app.models.domain import FlightChange, Identity
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from app.orchestration.budget import RunBudget

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "read_snapshot",
        "description": "Read the flying school operational roster snapshot (aircraft, instructors, students, flights) for the authorized school and base.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "read_weather",
        "description": "Read the latest certified weather observation for the authorized school and base.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "validate_plan",
        "description": "Deterministically validate candidate flight recovery changes against policy rules, instructor duty caps, turnaround buffers, aircraft capabilities, and weather coverage.",
        "parameters": {
            "type": "object",
            "properties": {
                "changes": {
                    "type": "array",
                    "description": "List of flight modifications proposed to resolve the disruption.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "flight_id": {"type": "string", "description": "Flight ID (e.g. 'F1')"},
                            "status": {"type": "string", "enum": ["scheduled", "deferred"]},
                            "aircraft_id": {"type": "string", "description": "Assigned aircraft ID (empty if deferred)"},
                            "instructor_id": {"type": "string", "description": "Assigned instructor ID (empty if deferred)"},
                            "start": {"type": "string", "description": "Scheduled start ISO datetime"},
                            "end": {"type": "string", "description": "Scheduled end ISO datetime"},
                        },
                        "required": ["flight_id", "status"],
                    },
                }
            },
            "required": ["changes"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_run",
        "description": "Read the progress, proposals, and status of a recovery run by run_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": "ID of the recovery run",
                }
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
]


class ToolRegistry:
    """
    Registry and execution dispatcher for agent tools.
    Enforces:
      1. Scope injection: tools automatically operate within caller's school and base.
      2. Schema validation: malformed arguments raise InvalidToolArgumentsError.
      3. Budget ledger tracking: tool calls increment run budget.
    """

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self.db_path = resolve_db_path(str(db_path) if db_path else None)

    @classmethod
    def get_tool_definitions(cls) -> list[dict[str, Any]]:
        """Return OpenAPI/JSON function declarations for all registered tools."""
        return TOOL_SCHEMAS

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        actor: Identity,
        clock: Clock,
        disruption_id: str = "D1",
        budget: Optional[RunBudget] = None,
    ) -> dict[str, Any]:
        """
        Execute a tool by name with arguments and security context.
        """
        if budget is not None:
            budget.consume_tool_call(clock)

        if name == "read_snapshot":
            return self._handle_read_snapshot(arguments, actor)
        elif name == "read_weather":
            return self._handle_read_weather(arguments, actor)
        elif name == "validate_plan":
            return self._handle_validate_plan(arguments, actor, clock, disruption_id)
        elif name == "read_run":
            return self._handle_read_run(arguments, actor)
        else:
            raise UnknownToolError(f"Unknown or unauthorized tool '{name}'")

    def _get_session(self) -> Session:
        engine = get_sqlite_engine(f"sqlite:///{self.db_path}")
        return Session(engine)

    def _handle_read_snapshot(self, arguments: dict[str, Any], actor: Identity) -> dict[str, Any]:
        with self._get_session() as session:
            snapshot = get_scoped_snapshot(session, actor.school_id, actor.base_id)
            return snapshot.model_dump(mode="json")

    def _handle_read_weather(self, arguments: dict[str, Any], actor: Identity) -> dict[str, Any]:
        with self._get_session() as session:
            weather = get_scoped_weather(session, actor.school_id, actor.base_id)
            return weather.model_dump(mode="json")

    def _handle_validate_plan(
        self,
        arguments: dict[str, Any],
        actor: Identity,
        clock: Clock,
        disruption_id: str,
    ) -> dict[str, Any]:
        if "changes" not in arguments or not isinstance(arguments["changes"], list):
            raise InvalidToolArgumentsError("Argument 'changes' must be a list of flight change objects")

        try:
            parsed_changes = [FlightChange(**c) for c in arguments["changes"]]
        except (ValidationError, TypeError, ValueError) as e:
            raise InvalidToolArgumentsError(f"Invalid flight change schema: {e}")

        with self._get_session() as session:
            snapshot = get_scoped_snapshot(session, actor.school_id, actor.base_id)
            policy = get_policy()
            weather = get_scoped_weather(session, actor.school_id, actor.base_id)
            disruption = get_disruption(session, disruption_id, actor.school_id, actor.base_id)

            val_res = validate_plan(
                snapshot=snapshot,
                policy=policy,
                weather=weather,
                changes=parsed_changes,
                affected_flight_ids=disruption.affected_flight_ids,
                clock=clock,
            )
            return val_res.model_dump(mode="json")

    def _handle_read_run(self, arguments: dict[str, Any], actor: Identity) -> dict[str, Any]:
        run_id = arguments.get("run_id")
        if not run_id or not isinstance(run_id, str):
            raise InvalidToolArgumentsError("Argument 'run_id' is required and must be a string")

        with self._get_session() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                raise NotFoundError(f"Recovery run '{run_id}' not found")

            if run.school_id != actor.school_id:
                raise ScopeError(
                    f"Access to foreign run '{run_id}' denied: run school '{run.school_id}' != caller school '{actor.school_id}'"
                )

            return {
                "run_id": run.id,
                "school_id": run.school_id,
                "base_id": run.base_id,
                "current_step": run.current_step,
                "model_calls_used": run.model_calls_used,
                "tool_calls_used": run.tool_calls_used,
                "revision_rounds_used": run.revision_rounds_used,
                "snapshot_revision_at_start": run.snapshot_revision_at_start,
                "created_at": run.created_at.isoformat() if run.created_at else None,
                "updated_at": run.updated_at.isoformat() if run.updated_at else None,
            }
