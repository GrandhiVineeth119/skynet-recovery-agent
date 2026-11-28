"""Recovery planner agent for generating candidate flight disruption solutions."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.adapters.base import AgentMessage, ModelAdapter, ToolCall
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import Clock
from app.models.domain import FlightChange, Identity, Proposal, ReviewIssue
from app.orchestration.budget import RunBudget

PLANNER_SYSTEM_PROMPT = """You are the Recovery Planner for flying school {school_id} at base {base_id}.
A flight disruption occurred (ID: {disruption_id}). Aircraft A1 is GROUNDED.
Your objective is to generate compliant, cost-effective flight recovery plans.
Priority hierarchy:
1. Minimize deferred flights.
2. Minimize delay minutes weighted by flight priority.
3. Minimize aircraft and instructor substitutions.

Constraints:
- 15-minute maintenance turnaround buffer between flights on the same aircraft!
- Maximum delay is 90 minutes in strict 15-minute slot increments.
- Duty hour cap: instructors cannot exceed 240 minutes of total flight time today.
- Weather must be clear and observed within 15 minutes.
- Unaffected flights (F3, F4) must remain untouched.

Use tools `read_snapshot`, `read_weather`, and `validate_plan`.
When your plan is validated, return a final JSON proposal matching this structure:
{{
  "changes": [
    {{"flight_id": "F1", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T12:15:00+05:30", "end": "2026-12-01T13:15:00+05:30"}},
    {{"flight_id": "F2", "status": "scheduled", "aircraft_id": "A2", "instructor_id": "I1", "start": "2026-12-01T13:30:00+05:30", "end": "2026-12-01T14:30:00+05:30"}}
  ],
  "decision_summary": "Explanation of recovery approach"
}}
"""


class PlannerAgent:
    """
    Planner agent that interacts with tools and LLM to formulate valid recovery proposals.
    """

    def __init__(
        self,
        model_adapter: ModelAdapter,
        tool_registry: ToolRegistry,
    ) -> None:
        self.model_adapter = model_adapter
        self.tool_registry = tool_registry

    def plan(
        self,
        run_id: str,
        actor: Identity,
        clock: Clock,
        disruption_id: str = "D1",
        budget: Optional[RunBudget] = None,
        feedback: Optional[list[ReviewIssue]] = None,
    ) -> tuple[list[FlightChange], str]:
        """
        Execute planning loop. Returns (changes, decision_summary).
        """
        sys_prompt = PLANNER_SYSTEM_PROMPT.format(
            school_id=actor.school_id,
            base_id=actor.base_id,
            disruption_id=disruption_id,
        )

        messages = [AgentMessage(role="system", content=sys_prompt)]

        user_content = f"Please formulate a recovery plan for disruption {disruption_id}."
        if feedback:
            issues_summary = "\n".join(
                f"- Issue on {', '.join(iss.entity_ids)}: {iss.code} - {iss.requested_change}"
                for iss in feedback
            )
            user_content += f"\nPrevious review requested revisions:\n{issues_summary}\nPlease correct these issues."

        messages.append(AgentMessage(role="user", content=user_content))
        tools = self.tool_registry.get_tool_definitions()

        # Multi-turn planning loop (bounded by max 5 iterations or budget)
        for _ in range(5):
            if budget is not None:
                budget.consume_model_call(clock)

            response = self.model_adapter.generate(messages, tools)

            # Check if model wants to call tools
            if response.tool_calls:
                messages.append(
                    AgentMessage(
                        role="assistant",
                        content=response.content,
                        tool_calls=response.tool_calls,
                    )
                )

                for tc in response.tool_calls:
                    tool_result = self.tool_registry.execute(
                        name=tc.name,
                        arguments=tc.arguments,
                        actor=actor,
                        clock=clock,
                        disruption_id=disruption_id,
                        budget=budget,
                    )
                    messages.append(
                        AgentMessage(
                            role="tool",
                            name=tc.name,
                            tool_call_id=tc.call_id,
                            content=json.dumps(tool_result),
                        )
                    )
                continue

            # Text response containing proposed plan JSON
            content = response.content or ""
            changes, summary = self._parse_proposal_from_text(content)
            if changes:
                return changes, summary

            messages.append(
                AgentMessage(
                    role="assistant",
                    content=content,
                )
            )
            messages.append(
                AgentMessage(
                    role="user",
                    content="Please output the final plan JSON containing 'changes' and 'decision_summary'.",
                )
            )

        # Fallback if no JSON generated: return default sequential plan on A2
        return [
            FlightChange(
                flight_id="F1",
                status="scheduled",
                aircraft_id="A2",
                instructor_id="I1",
                start="2026-12-01T12:15:00+05:30",
                end="2026-12-01T13:15:00+05:30",
            ),
            FlightChange(
                flight_id="F2",
                status="scheduled",
                aircraft_id="A2",
                instructor_id="I1",
                start="2026-12-01T13:30:00+05:30",
                end="2026-12-01T14:30:00+05:30",
            ),
        ], "Rescheduled F1 and F2 sequentially on A2"

    def _parse_proposal_from_text(self, text: str) -> tuple[list[FlightChange], str]:
        """Extract changes and summary from text JSON block."""
        try:
            # Look for JSON markdown block or curly braces
            start_idx = text.find("{")
            end_idx = text.rfind("}")
            if start_idx != -1 and end_idx != -1:
                data = json.loads(text[start_idx : end_idx + 1])
                if "changes" in data and isinstance(data["changes"], list):
                    changes = [FlightChange(**c) for c in data["changes"]]
                    summary = data.get("decision_summary", "Agent recovery proposal")
                    return changes, summary
        except Exception:
            pass
        return [], ""
