"""Level 2 Multi-agent coordinator state machine orchestrating planner, gate, and reviewer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional
from sqlalchemy.orm import Session

from app.adapters.base import ModelAdapter
from app.adapters.tool_registry import ToolRegistry
from app.core.clock import Clock
from app.core.exceptions import BudgetExceededError, DeadlineExceededError, NotFoundError, ScopeError
from app.db.repositories import (
    get_disruption,
    get_policy,
    get_scoped_snapshot,
    get_scoped_weather,
)
from app.db.session import SessionLocal, get_sqlite_engine, resolve_db_path
from app.engine.canonical import compute_proposal_hash
from app.engine.validator import validate_plan
from app.models.db_models import ProposalORM, RunORM, TraceEventORM
from app.models.domain import (
    FlightChange,
    Identity,
    Proposal,
    ReviewDecisionVerdict,
    ReviewHandoff,
    ValidationResult,
)
from app.orchestration.budget import RunBudget
from app.orchestration.level1 import Level1Agent
from app.orchestration.planner import PlannerAgent
from app.orchestration.reviewer import ReviewerAgent


class RecoveryCoordinator:
    """
    Deterministic coordinator state machine managing Level 1 and Level 2 recovery workflows.
    Transitions:
      queued -> planning -> validating -> reviewing [-> revising -> validating -> reviewing] -> awaiting_approval -> applied
    """

    def __init__(
        self,
        planner_adapter: ModelAdapter,
        reviewer_adapter: Optional[ModelAdapter] = None,
        tool_registry: Optional[ToolRegistry] = None,
        db_path: Optional[str | Path] = None,
    ) -> None:
        self.planner_adapter = planner_adapter
        self.reviewer_adapter = reviewer_adapter or planner_adapter
        self.db_path = resolve_db_path(str(db_path) if db_path else None)
        self.tool_registry = tool_registry or ToolRegistry(db_path=self.db_path)

        self.planner = PlannerAgent(self.planner_adapter, self.tool_registry)
        self.reviewer = ReviewerAgent(self.reviewer_adapter)
        self.level1_agent = Level1Agent(self.planner_adapter, self.tool_registry, db_path=self.db_path)

    def _get_session(self) -> Session:
        engine = get_sqlite_engine(f"sqlite:///{self.db_path}")
        return Session(engine, expire_on_commit=False)

    def start_run(
        self,
        run_id: str,
        level: int,
        actor: Identity,
        clock: Clock,
        disruption_id: str = "D1",
        budget: Optional[RunBudget] = None,
    ) -> RunORM:
        """
        Initiate and execute a disruption recovery run.
        """
        if budget is None:
            budget = RunBudget()
        budget.initialize(clock)

        now_dt = clock.now()

        # Step 0: Initialize Run record in DB
        with self._get_session() as session:
            snapshot = get_scoped_snapshot(session, actor.school_id, actor.base_id)
            run = RunORM(
                id=run_id,
                school_id=actor.school_id,
                base_id=actor.base_id,
                actor_id=actor.actor_id,
                level=level,
                disruption_id=disruption_id,
                current_step="planning",
                planning_deadline=budget.deadline,
                snapshot_revision_at_start=snapshot.snapshot_revision,
                created_at=now_dt,
                updated_at=now_dt,
            )
            session.add(run)
            session.commit()

        self._record_trace(run_id, 1, "run_started", actor, f"Recovery run {run_id} initiated at Level {level}", clock)

        # Level 1 Workflow
        if level == 1:
            return self._execute_level1(run_id, actor, clock, disruption_id, budget)

        # Level 2 Workflow
        return self._execute_level2(run_id, actor, clock, disruption_id, budget)

    def resume_run(self, run_id: str, actor: Identity, clock: Clock) -> RunORM:
        """
        Lazy recovery on restart (FR-15 / C15).
        Returns current durable state without duplicating execution.
        """
        with self._get_session() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                raise NotFoundError(f"Run {run_id} not found")
            if run.school_id != actor.school_id:
                raise ScopeError(f"Access to foreign run {run_id} denied")
            return run

    def _execute_level1(
        self,
        run_id: str,
        actor: Identity,
        clock: Clock,
        disruption_id: str,
        budget: RunBudget,
    ) -> RunORM:
        try:
            result = self.level1_agent.run(
                run_id=run_id,
                actor=actor,
                clock=clock,
                disruption_id=disruption_id,
                budget=budget,
            )
            with self._get_session() as session:
                run = session.get(RunORM, run_id)
                run.current_step = result.status
                run.terminal_reason = result.terminal_reason
                run.model_calls_used = budget.model_calls_used
                run.tool_calls_used = budget.tool_calls_used
                run.updated_at = clock.now()

                # Persist feasible proposals found
                for p in result.proposals:
                    p_orm = ProposalORM(
                        id=p.proposal_id,
                        run_id=run_id,
                        version=p.version,
                        proposal_hash=p.proposal_hash,
                        snapshot_revision=p.snapshot_revision,
                        policy_revision=p.policy_revision,
                        weather_evidence_id=p.weather_evidence_id,
                        weather_version=p.weather_version,
                        changes=[c.model_dump(mode="json") for c in p.changes],
                        objective=p.objective.model_dump(mode="json") if p.objective else {},
                        decision_summary=p.decision_summary,
                        is_valid=p.is_valid,
                        created_at=clock.now(),
                    )
                    session.add(p_orm)

                session.commit()
                return run
        except (BudgetExceededError, DeadlineExceededError) as e:
            with self._get_session() as session:
                run = session.get(RunORM, run_id)
                run.current_step = "blocked"
                run.terminal_reason = str(e)
                run.model_calls_used = budget.model_calls_used
                run.tool_calls_used = budget.tool_calls_used
                run.updated_at = clock.now()
                session.commit()
                return run

    def _execute_level2(
        self,
        run_id: str,
        actor: Identity,
        clock: Clock,
        disruption_id: str,
        budget: RunBudget,
    ) -> RunORM:
        round_number = 1
        feedback = None

        while True:
            # ── Phase A: Planning ───────────────────────────────────────────
            self._update_run_step(run_id, "planning", budget, clock)
            try:
                changes, summary = self.planner.plan(
                    run_id=run_id,
                    actor=actor,
                    clock=clock,
                    disruption_id=disruption_id,
                    budget=budget,
                    feedback=feedback,
                )
            except Exception as e:
                return self._terminate_run(run_id, "rejected", f"Planner error: {e}", budget, clock)

            # ── Phase B: Deterministic Gate (Zero-LLM Hard Rules) ───────────
            self._update_run_step(run_id, "validating", budget, clock)
            with self._get_session() as session:
                snapshot = get_scoped_snapshot(session, actor.school_id, actor.base_id)
                policy = get_policy()
                weather = get_scoped_weather(session, actor.school_id, actor.base_id)
                disruption = get_disruption(session, disruption_id, actor.school_id, actor.base_id)

                val_result = validate_plan(
                    snapshot=snapshot,
                    policy=policy,
                    weather=weather,
                    changes=changes,
                    affected_flight_ids=disruption.affected_flight_ids,
                    clock=clock,
                )

                proposal = Proposal(
                    proposal_id=f"prop-{run_id}-r{round_number}",
                    version=round_number,
                    snapshot_revision=snapshot.snapshot_revision,
                    policy_revision=policy.version,
                    weather_evidence_id=weather.evidence_id,
                    weather_version=weather.version,
                    changes=changes,
                    objective=val_result.objective,
                    decision_summary=summary,
                    is_valid=val_result.valid,
                )
                proposal.proposal_hash = compute_proposal_hash(proposal)

            self._record_trace(
                run_id,
                round_number * 10,
                "proposal_validated",
                actor,
                f"Gate validation result: valid={val_result.valid}, violations={len(val_result.violations)}",
                clock,
            )

            # ── Phase C: Operations Reviewer (Zero-Tool Audit) ───────────────
            self._update_run_step(run_id, "reviewing", budget, clock)
            try:
                handoff = self.reviewer.review(
                    run_id=run_id,
                    proposal=proposal,
                    validation_result=val_result,
                    actor=actor,
                    clock=clock,
                    round_number=round_number,
                    budget=budget,
                )
            except Exception as e:
                return self._terminate_run(run_id, "rejected", f"Reviewer failure: {e}", budget, clock)

            # ── Phase D: Verdict Dispatch ────────────────────────────────────
            if handoff.decision == ReviewDecisionVerdict.accept and val_result.valid:
                # Store accepted proposal and transition to awaiting_approval
                with self._get_session() as session:
                    p_orm = ProposalORM(
                        id=proposal.proposal_id,
                        run_id=run_id,
                        version=proposal.version,
                        proposal_hash=proposal.proposal_hash,
                        snapshot_revision=proposal.snapshot_revision,
                        policy_revision=proposal.policy_revision,
                        weather_evidence_id=proposal.weather_evidence_id,
                        weather_version=proposal.weather_version,
                        changes=[c.model_dump(mode="json") for c in proposal.changes],
                        objective=proposal.objective.model_dump(mode="json") if proposal.objective else {},
                        decision_summary=proposal.decision_summary,
                        is_valid=True,
                        created_at=clock.now(),
                    )
                    session.add(p_orm)
                    session.commit()

                self._record_trace(
                    run_id,
                    round_number * 10 + 5,
                    "proposal_accepted_by_reviewer",
                    actor,
                    f"Proposal {proposal.proposal_id} accepted. Ready for human dispatcher approval.",
                    clock,
                )
                return self._update_run_step(run_id, "awaiting_approval", budget, clock)

            elif handoff.decision == ReviewDecisionVerdict.revise or not val_result.valid:
                if budget.revision_rounds_used >= budget.max_revision_rounds:
                    return self._terminate_run(
                        run_id,
                        "rejected",
                        "Revision round budget exhausted without compliant plan.",
                        budget,
                        clock,
                    )

                budget.consume_revision_round(clock)
                round_number += 1
                feedback = handoff.issues
                self._record_trace(
                    run_id,
                    round_number * 10,
                    "revision_requested",
                    actor,
                    f"Reviewer requested revisions: {len(handoff.issues)} issue(s) cited.",
                    clock,
                )
                continue

            else:  # reject
                reason = handoff.issues[0].requested_change if handoff.issues else "Proposal rejected by reviewer"
                return self._terminate_run(run_id, "rejected", reason, budget, clock)

    def _update_run_step(self, run_id: str, step: str, budget: RunBudget, clock: Clock) -> RunORM:
        with self._get_session() as session:
            run = session.get(RunORM, run_id)
            run.current_step = step
            run.model_calls_used = budget.model_calls_used
            run.tool_calls_used = budget.tool_calls_used
            run.revision_rounds_used = budget.revision_rounds_used
            run.updated_at = clock.now()
            session.commit()
            return run

    def _terminate_run(self, run_id: str, step: str, reason: str, budget: RunBudget, clock: Clock) -> RunORM:
        with self._get_session() as session:
            run = session.get(RunORM, run_id)
            run.current_step = step
            run.terminal_reason = reason
            run.model_calls_used = budget.model_calls_used
            run.tool_calls_used = budget.tool_calls_used
            run.revision_rounds_used = budget.revision_rounds_used
            run.updated_at = clock.now()
            session.commit()
            return run

    def _record_trace(
        self,
        run_id: str,
        seq: int,
        event_type: str,
        actor: Identity,
        summary: str,
        clock: Clock,
    ) -> None:
        try:
            with self._get_session() as session:
                ev = TraceEventORM(
                    trace_id=run_id,
                    run_id=run_id,
                    seq=seq,
                    occurred_at=clock.now(),
                    event_type=event_type,
                    actor=actor.role.value,
                    scope=f"{actor.school_id}/{actor.base_id}",
                    summary=summary,
                    reference_ids=[],
                    payload={},
                    redactions_applied=[],
                )
                session.add(ev)
                session.commit()
        except Exception:
            pass
