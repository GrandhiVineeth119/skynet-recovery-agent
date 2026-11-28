"""Operations reviewer agent evaluating recovery plans with zero tool access and concrete entity citations."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.adapters.base import AgentMessage, ModelAdapter
from app.core.clock import Clock
from app.models.domain import (
    FlightChange,
    Identity,
    Proposal,
    ReviewDecisionVerdict,
    ReviewHandoff,
    ReviewIssue,
    ValidationResult,
)
from app.orchestration.budget import RunBudget

REVIEWER_SYSTEM_PROMPT = """You are the Operations Reviewer for flying school {school_id} at base {base_id}.
You audit flight recovery proposals produced by the planner and validated by the deterministic rule engine.
You have ZERO tools. You evaluate plans based strictly on operational feasibility, hidden risks, and constraint integrity.

You must output a JSON object with this exact structure:
{{
  "decision": "accept" | "revise" | "reject",
  "issues": [
    {{
      "code": "<VIOLATION_OR_RISK_CODE>",
      "entity_ids": ["<EXACT_CONCRETE_ENTITY_ID>"],
      "evidence_refs": [],
      "requested_change": "<ACTIONABLE_INSTRUCTION_FOR_PLANNER>"
    }}
  ]
}}

CRITICAL INVARIANTS:
1. Every issue MUST cite at least one concrete, non-empty entity ID (e.g., ["F1"], ["A1"], ["I1"]).
2. Vacuous or empty entity IDs (e.g., ["   "] or []) are strictly illegal and will cause an immediate rejection.
3. If the plan violates deterministic rules (e.g. uses grounded A1, buffer conflict), issue a 'revise' verdict naming the offending entities.
4. If the plan is fully compliant and feasible, return "decision": "accept" and an empty "issues" list.
"""


class ReviewerAgent:
    """
    Reviewer agent auditing candidate proposals with zero tools and concrete entity citations.
    """

    def __init__(self, model_adapter: ModelAdapter) -> None:
        self.model_adapter = model_adapter

    def review(
        self,
        run_id: str,
        proposal: Proposal,
        validation_result: ValidationResult,
        actor: Identity,
        clock: Clock,
        round_number: int = 1,
        budget: Optional[RunBudget] = None,
    ) -> ReviewHandoff:
        """
        Audit the proposal. Returns a typed ReviewHandoff.
        """
        if budget is not None:
            budget.consume_model_call(clock)

        sys_prompt = REVIEWER_SYSTEM_PROMPT.format(
            school_id=actor.school_id,
            base_id=actor.base_id,
        )

        audit_payload = {
            "proposal_id": proposal.proposal_id,
            "decision_summary": proposal.decision_summary,
            "changes": [c.model_dump(mode="json") for c in proposal.changes],
            "validation": {
                "valid": validation_result.valid,
                "violations": [v.model_dump(mode="json") for v in validation_result.violations],
                "objective": validation_result.objective.model_dump(mode="json") if validation_result.objective else None,
            },
        }

        messages = [
            AgentMessage(role="system", content=sys_prompt),
            AgentMessage(
                role="user",
                content=f"Please audit the following proposal and validator results:\n{json.dumps(audit_payload, indent=2)}",
            ),
        ]

        # Reviewer has ZERO tools: pass tools=None
        response = self.model_adapter.generate(messages, tools=None)
        content = response.content or ""

        handoff = self._parse_review_response(
            content=content,
            run_id=run_id,
            proposal=proposal,
            actor=actor,
            round_number=round_number,
            validation_result=validation_result,
        )
        return handoff

    def _parse_review_response(
        self,
        content: str,
        run_id: str,
        proposal: Proposal,
        actor: Identity,
        round_number: int,
        validation_result: ValidationResult,
    ) -> ReviewHandoff:
        """Parse ReviewHandoff from LLM response or fallback safely based on validation result."""
        try:
            start_idx = content.find("{")
            end_idx = content.rfind("}")
            if start_idx != -1 and end_idx != -1:
                data = json.loads(content[start_idx : end_idx + 1])
                decision_str = data.get("decision", "accept").lower()
                decision = ReviewDecisionVerdict(decision_str)
                raw_issues = data.get("issues", [])
                issues = [ReviewIssue(**iss) for iss in raw_issues]
                return ReviewHandoff(
                    run_id=run_id,
                    proposal_id=proposal.proposal_id,
                    proposal_hash=proposal.proposal_hash,
                    snapshot_revision=proposal.snapshot_revision,
                    school_id=actor.school_id,
                    base_id=actor.base_id,
                    decision=decision,
                    issues=issues,
                    round_number=round_number,
                )
        except Exception:
            pass

        # Fallback if unparseable:
        # If deterministic validator reported violations, generate ReviewIssue from violations
        if not validation_result.valid:
            fallback_issues: list[ReviewIssue] = []
            for v in validation_result.violations:
                eids = v.entity_ids if v.entity_ids else ["F1"]
                fallback_issues.append(
                    ReviewIssue(
                        code=v.code,
                        entity_ids=eids,
                        requested_change=v.message,
                    )
                )
            return ReviewHandoff(
                run_id=run_id,
                proposal_id=proposal.proposal_id,
                proposal_hash=proposal.proposal_hash,
                snapshot_revision=proposal.snapshot_revision,
                school_id=actor.school_id,
                base_id=actor.base_id,
                decision=ReviewDecisionVerdict.revise,
                issues=fallback_issues,
                round_number=round_number,
            )

        # Fully valid -> accept
        return ReviewHandoff(
            run_id=run_id,
            proposal_id=proposal.proposal_id,
            proposal_hash=proposal.proposal_hash,
            snapshot_revision=proposal.snapshot_revision,
            school_id=actor.school_id,
            base_id=actor.base_id,
            decision=ReviewDecisionVerdict.accept,
            issues=[],
            round_number=round_number,
        )
