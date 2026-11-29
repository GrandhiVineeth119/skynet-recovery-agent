"""Shared budget and deadline ledger tracking limits for agent runs."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field

from app.core.clock import Clock
from app.core.exceptions import BudgetExceededError, DeadlineExceededError

MAX_MODEL_CALLS = 8
MAX_TOOL_CALLS = 20
MAX_REVISION_ROUNDS = 2
MAX_PLANNING_SECONDS = 90


class RunBudget(BaseModel):
    """
    Budget tracker for a single recovery run.
    Enforces NFR limits: max 8 model calls, max 20 tool calls, max 2 revision rounds, 90s deadline.
    """
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    max_model_calls: int = MAX_MODEL_CALLS
    max_tool_calls: int = MAX_TOOL_CALLS
    max_revision_rounds: int = MAX_REVISION_ROUNDS
    deadline_seconds: int = MAX_PLANNING_SECONDS

    model_calls_used: int = 0
    tool_calls_used: int = 0
    revision_rounds_used: int = 0
    start_time: Optional[datetime] = None
    deadline: Optional[datetime] = None

    def initialize(self, clock: Clock) -> None:
        """Initialize start time and deadline from the injectable clock."""
        self.start_time = clock.now()
        self.deadline = self.start_time + timedelta(seconds=self.deadline_seconds)

    def check_deadline(self, clock: Clock) -> None:
        """Verify that the planning deadline has not elapsed."""
        if self.deadline is not None and clock.now() > self.deadline:
            raise DeadlineExceededError(
                f"Planning deadline of {self.deadline_seconds}s exceeded (deadline was {self.deadline.isoformat()})"
            )

    def consume_model_call(self, clock: Clock) -> int:
        """
        Eagerly consume a model call before issuing request.
        Checks deadline and model call thresholds.
        """
        self.check_deadline(clock)
        if self.model_calls_used >= self.max_model_calls:
            raise BudgetExceededError(
                f"Model call budget of {self.max_model_calls} exhausted (used {self.model_calls_used})"
            )
        self.model_calls_used += 1
        return self.model_calls_used

    def consume_tool_call(self, clock: Clock) -> int:
        """
        Consume a tool call.
        Checks deadline and tool call thresholds.
        """
        self.check_deadline(clock)
        if self.tool_calls_used >= self.max_tool_calls:
            raise BudgetExceededError(
                f"Tool call budget of {self.max_tool_calls} exhausted (used {self.tool_calls_used})"
            )
        self.tool_calls_used += 1
        return self.tool_calls_used

    def consume_revision_round(self, clock: Clock) -> int:
        """
        Consume a revision round between planner and reviewer.
        Checks deadline and revision round thresholds.
        """
        self.check_deadline(clock)
        if self.revision_rounds_used >= self.max_revision_rounds:
            raise BudgetExceededError(
                f"Revision round budget of {self.max_revision_rounds} exhausted (used {self.revision_rounds_used})"
            )
        self.revision_rounds_used += 1
        return self.revision_rounds_used
