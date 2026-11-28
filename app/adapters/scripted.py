"""Scenario-blind scripted model adapter for deterministic testing and fault injection."""

from __future__ import annotations

from collections import deque
from typing import Any, Optional, Sequence
from pydantic import BaseModel, Field

from app.adapters.base import AgentMessage, ModelAdapter, ModelResponse, ToolCall
from app.core.exceptions import (
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)


class ScriptedTurn(BaseModel):
    """
    Pre-configured turn for deterministic model replay.
    Supports tool calls, text completions, HTTP fault injection, and exceptions.
    """
    kind: str = "text"  # "text", "tool_call", "error", "timeout"
    payload: Any = None
    http_status: Optional[int] = None
    retry_after_seconds: Optional[float] = None
    raises: Optional[Any] = None  # Exception class or instance


class ScriptedModelAdapter(ModelAdapter):
    """
    Deterministic FIFO queue adapter for automated testing.
    Completely blind to scenario identifiers (C01, C02, etc.).
    """

    def __init__(self, turns: Optional[Sequence[ScriptedTurn]] = None) -> None:
        self._queue: deque[ScriptedTurn] = deque(turns or [])
        self._calls_recorded: list[list[AgentMessage]] = []

    def enqueue(self, turn: ScriptedTurn) -> None:
        """Add a turn to the replay queue."""
        self._queue.append(turn)

    def enqueue_tool_call(self, name: str, arguments: dict[str, Any], call_id: str = "call_0") -> None:
        """Helper to enqueue a single tool call turn."""
        self._queue.append(
            ScriptedTurn(
                kind="tool_call",
                payload=[ToolCall(call_id=call_id, name=name, arguments=arguments)],
            )
        )

    def enqueue_text(self, text: str) -> None:
        """Helper to enqueue a text completion turn."""
        self._queue.append(ScriptedTurn(kind="text", payload=text))

    def enqueue_error(self, http_status: int, retry_after: Optional[float] = None) -> None:
        """Helper to enqueue an HTTP error turn."""
        self._queue.append(
            ScriptedTurn(
                kind="error",
                http_status=http_status,
                retry_after_seconds=retry_after,
            )
        )

    def enqueue_timeout(self) -> None:
        """Helper to enqueue a timeout turn."""
        self._queue.append(ScriptedTurn(kind="timeout"))

    @property
    def remaining_turns(self) -> int:
        return len(self._queue)

    @property
    def calls_count(self) -> int:
        return len(self._calls_recorded)

    def generate(
        self,
        messages: list[AgentMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ModelResponse:
        """
        Pop the next scripted turn from the queue and simulate provider behavior.
        """
        self._calls_recorded.append(messages)

        if not self._queue:
            raise RuntimeError("ScriptedModelAdapter queue exhausted: no more scripted turns configured.")

        turn = self._queue.popleft()

        # 1. Custom exception injection
        if turn.raises is not None:
            if isinstance(turn.raises, type) and issubclass(turn.raises, Exception):
                raise turn.raises()
            elif isinstance(turn.raises, Exception):
                raise turn.raises
            raise RuntimeError(str(turn.raises))

        # 2. Timeout injection
        if turn.kind == "timeout":
            raise TimeoutError("Model provider request timed out")

        # 3. HTTP fault injection
        if turn.http_status == 429:
            raise ProviderRateLimitError(
                message="Provider HTTP 429: Too Many Requests",
                retry_after=turn.retry_after_seconds if turn.retry_after_seconds is not None else 1.0,
            )
        elif turn.http_status in (401, 403):
            raise ProviderAuthError(
                message=f"Provider HTTP {turn.http_status}: Authentication/Authorization Denied",
                status_code=turn.http_status,
            )
        elif turn.http_status == 503:
            raise ProviderUnavailableError(
                message="Provider HTTP 503: Service Unavailable",
                status_code=503,
            )
        elif turn.http_status is not None and turn.http_status >= 400:
            raise ProviderUnavailableError(
                message=f"Provider HTTP {turn.http_status} Error",
                status_code=turn.http_status,
            )

        # 4. Tool call simulation
        if turn.kind == "tool_call":
            tool_calls: list[ToolCall] = []
            if isinstance(turn.payload, list):
                for item in turn.payload:
                    if isinstance(item, ToolCall):
                        tool_calls.append(item)
                    elif isinstance(item, dict):
                        tool_calls.append(ToolCall(**item))
            elif isinstance(turn.payload, ToolCall):
                tool_calls.append(turn.payload)
            elif isinstance(turn.payload, dict):
                tool_calls.append(ToolCall(**turn.payload))

            return ModelResponse(
                content=None,
                tool_calls=tool_calls,
                finish_reason="tool_calls",
                usage={"prompt_tokens": 100, "completion_tokens": 50},
            )

        # 5. Text completion simulation
        content_str = str(turn.payload) if turn.payload is not None else ""
        return ModelResponse(
            content=content_str,
            tool_calls=[],
            finish_reason="stop",
            usage={"prompt_tokens": 100, "completion_tokens": 50},
        )
