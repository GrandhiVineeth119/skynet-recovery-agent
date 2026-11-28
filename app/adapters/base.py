"""Base contracts and abstract class for swappable LLM adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field


class ToolCall(BaseModel):
    """Normalized tool call issued by an agent model."""
    model_config = ConfigDict(extra="forbid")

    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class AgentMessage(BaseModel):
    """Normalized message exchanged in multi-turn conversation loops."""
    model_config = ConfigDict(extra="forbid")

    role: str  # "system", "user", "assistant", "tool"
    content: Optional[str] = None
    tool_calls: Optional[list[ToolCall]] = None
    tool_call_id: Optional[str] = None
    name: Optional[str] = None


class ModelResponse(BaseModel):
    """Normalized response returned by a ModelAdapter."""
    model_config = ConfigDict(extra="forbid")

    content: Optional[str] = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, int] = Field(default_factory=dict)


class ModelAdapter(ABC):
    """Abstract interface for model execution."""

    @abstractmethod
    def generate(
        self,
        messages: list[AgentMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ModelResponse:
        """
        Execute model inference with the provided conversation history and optional tool definitions.
        Returns a normalized ModelResponse containing either text content or structured tool calls.
        """
        pass
