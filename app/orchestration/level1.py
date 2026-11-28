"""Level 1 single-agent autonomous recovery loop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field

from app.adapters.base import AgentMessage, ModelAdapter, ToolCall
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import Clock
from app.db.repositories import (
    get_disruption,
    get_policy,
    get_scoped_snapshot,
    get_scoped_weather,
)
from app.db.session import SessionLocal, get_sqlite_engine, resolve_db_path
from app.engine.canonical import compute_proposal_hash
from app.engine.comparator import rank_proposals
from app.engine.validator import validate_plan
from app.models.db_models import ProposalORM, RunORM
from app.models.domain import (
    FlightChange,
    Identity,
    ObjectiveTuple,
    Proposal,
    ValidationResult,
)
from app.orchestration.budget import RunBudget

LEVEL1_SYSTEM_PROMPT = """You are an autonomous flight operations recovery investigator for flying school {school_id} at base {base_id}.
A disruption occurred on disruption ID: {disruption_id}.
Your goal is to investigate available resources and formulate feasible recovery solutions for affected flights.

Available read-only tools:
- `read_snapshot`: retrieve live fleet, instructor, student, and flight status.
- `read_weather`: retrieve official weather observation.
- `validate_plan`: test candidate schedule changes against deterministic flying school rules.

Level 1 is strictly READ-ONLY. You cannot mutate schedules, grant approvals, or alter policies.
Formulate candidate options, validate them using `validate_plan`, and output the top feasible proposals in your final response:
{{
  "status": "completed" | "blocked",
  "reason": "summary of findings",
  "proposals": [
    {{
      "changes": [
        {{"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"}},
        {{"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"}}
      ],
      "decision_summary": "Sequential recovery on A2"
    }}
  ]
}}
"""


class Level1Result(BaseModel):
    """Result returned by Level 1 autonomous recovery run."""
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str  # "completed" | "blocked"
    proposals: list[Proposal] = Field(default_factory=list)
    terminal_reason: Optional[str] = None


class Level1Agent:
    """
    Single-agent autonomous recovery investigator.
    Performs multi-turn exploration and plan validation without modifying database state.
    """

    def __init__(
        self,
        model_adapter: ModelAdapter,
        tool_registry: ToolRegistry,
        db_path: Optional[str | Path] = None,
    ) -> None:
        self.model_adapter = model_adapter
        self.tool_registry = tool_registry
        self.db_path = resolve_db_path(str(db_path) if db_path else None)

    def run(
        self,
        run_id: str,
        actor: Identity,
        clock: Clock,
        disruption_id: str = "D1",
        budget: Optional[RunBudget] = None,
    ) -> Level1Result:
        """
        Execute Level 1 investigation loop.
        """
        sys_prompt = LEVEL1_SYSTEM_PROMPT.format(
            school_id=actor.school_id,
            base_id=actor.base_id,
            disruption_id=disruption_id,
        )

        messages = [
            AgentMessage(role="system", content=sys_prompt),
            AgentMessage(
                role="user",
                content=f"Investigate disruption {disruption_id} and formulate recovery proposals.",
            ),
        ]
        tools = self.tool_registry.get_tool_definitions()

        collected_proposals: list[Proposal] = []

        # Load live scope data for validation
        engine = get_sqlite_engine(f"sqlite:///{self.db_path}")
        with SessionLocal(bind=engine) as session:
            snapshot = get_scoped_snapshot(session, actor.school_id, actor.base_id)
            policy = get_policy()
            weather = get_scoped_weather(session, actor.school_id, actor.base_id)
            disruption = get_disruption(session, disruption_id, actor.school_id, actor.base_id)

        # Multi-turn autonomous investigation loop
        for _ in range(6):
            if budget is not None:
                budget.consume_model_call(clock)

            response = self.model_adapter.generate(messages, tools)

            if response.tool_calls:
                messages.append(
                    AgentMessage(
                        role="assistant",
                        content=response.content,
                        tool_calls=response.tool_calls,
                    )
                )

                for tc in response.tool_calls:
                    tool_res = self.tool_registry.execute(
                        name=tc.name,
                        arguments=tc.arguments,
                        actor=actor,
                        clock=clock,
                        disruption_id=disruption_id,
                        budget=budget,
                    )

                    # If tool call was validate_plan, record candidate proposal if valid
                    if tc.name == "validate_plan" and "changes" in tc.arguments:
                        val_result = ValidationResult(**tool_res)
                        parsed_changes = [FlightChange(**c) for c in tc.arguments["changes"]]
                        prop = Proposal(
                            proposal_id=f"prop-l1-{len(collected_proposals)+1}",
                            version=1,
                            snapshot_revision=snapshot.snapshot_revision,
                            policy_revision=policy.version,
                            weather_evidence_id=weather.evidence_id,
                            weather_version=weather.version,
                            changes=parsed_changes,
                            objective=val_result.objective,
                            decision_summary=f"Investigator proposal {len(collected_proposals)+1}",
                            is_valid=val_result.valid,
                        )
                        prop.proposal_hash = compute_proposal_hash(prop)
                        collected_proposals.append(prop)

                    messages.append(
                        AgentMessage(
                            role="tool",
                            name=tc.name,
                            tool_call_id=tc.call_id,
                            content=json.dumps(tool_res),
                        )
                    )
                continue

            # Model produced text output
            content = response.content or ""
            parsed_props, status_out, reason_out = self._parse_output(
                content, snapshot, policy, weather, disruption, clock
            )
            if parsed_props:
                collected_proposals.extend(parsed_props)

            if status_out == "blocked":
                return Level1Result(
                    run_id=run_id,
                    status="blocked",
                    proposals=[],
                    terminal_reason=reason_out or "No feasible recovery options available.",
                )

            break

        # Filter valid and rank proposals
        valid_proposals = [p for p in collected_proposals if p.is_valid]
        if not valid_proposals:
            # Check if all options are blocked
            return Level1Result(
                run_id=run_id,
                status="blocked",
                proposals=[],
                terminal_reason="No feasible non-violating recovery proposals found.",
            )

        ranked = rank_proposals(valid_proposals)
        top_2 = ranked[:2]

        return Level1Result(
            run_id=run_id,
            status="completed",
            proposals=top_2,
            terminal_reason=None,
        )

    def _parse_output(
        self,
        text: str,
        snapshot: Any,
        policy: Any,
        weather: Any,
        disruption: Any,
        clock: Clock,
    ) -> tuple[list[Proposal], str, str]:
        """Parse structured proposals from model text."""
        proposals: list[Proposal] = []
        try:
            start_idx = text.find("{")
            end_idx = text.rfind("}")
            if start_idx != -1 and end_idx != -1:
                data = json.loads(text[start_idx : end_idx + 1])
                status = data.get("status", "completed")
                reason = data.get("reason", "")
                raw_props = data.get("proposals", [])
                for idx, rp in enumerate(raw_props):
                    changes = [FlightChange(**c) for c in rp.get("changes", [])]
                    val_res = validate_plan(
                        snapshot=snapshot,
                        policy=policy,
                        weather=weather,
                        changes=changes,
                        affected_flight_ids=disruption.affected_flight_ids,
                        clock=clock,
                    )
                    prop = Proposal(
                        proposal_id=f"prop-l1-parsed-{idx+1}",
                        version=1,
                        snapshot_revision=snapshot.snapshot_revision,
                        policy_revision=policy.version,
                        weather_evidence_id=weather.evidence_id,
                        weather_version=weather.version,
                        changes=changes,
                        objective=val_res.objective,
                        decision_summary=rp.get("decision_summary", f"Option {idx+1}"),
                        is_valid=val_res.valid,
                    )
                    prop.proposal_hash = compute_proposal_hash(prop)
                    proposals.append(prop)
                return proposals, status, reason
        except Exception:
            pass
        return [], "completed", ""
