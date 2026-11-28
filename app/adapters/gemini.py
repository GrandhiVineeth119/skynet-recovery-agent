"""Google GenAI (Gemini) live model adapter using the official google-genai SDK."""

from __future__ import annotations

import os
from typing import Any, Optional

try:
    from google import genai
    from google.genai import types
    from google.genai.errors import APIError
    GENAI_AVAILABLE = True
except ImportError:
    GENAI_AVAILABLE = False
    genai = None  # type: ignore
    types = None  # type: ignore
    APIError = Exception  # type: ignore

from app.adapters.base import AgentMessage, ModelAdapter, ModelResponse, ToolCall
from app.core.exceptions import (
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)


class GeminiModelAdapter(ModelAdapter):
    """
    Live model adapter executing against Gemini 2.0 Flash via Google GenAI SDK.
    Translates standardized AgentMessage sequences and tool definitions into native Gemini types.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = "gemini-2.0-flash",
    ) -> None:
        self.model_name = model_name
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "")

        if not GENAI_AVAILABLE:
            self.client = None
        elif self.api_key:
            self.client = genai.Client(api_key=self.api_key)
        else:
            self.client = None

    def generate(
        self,
        messages: list[AgentMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ModelResponse:
        """
        Execute generation with Gemini 2.0 Flash.
        """
        if self.client is None:
            if not GENAI_AVAILABLE:
                raise ProviderError("google-genai package is not installed.")
            raise ProviderAuthError("GEMINI_API_KEY is not configured.", status_code=401)

        system_instruction: Optional[str] = None
        contents: list[Any] = []

        for msg in messages:
            if msg.role == "system":
                system_instruction = msg.content
            elif msg.role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=msg.content or "")],
                    )
                )
            elif msg.role == "assistant":
                parts: list[Any] = []
                if msg.content:
                    parts.append(types.Part.from_text(text=msg.content))
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        parts.append(
                            types.Part.from_function_call(
                                name=tc.name,
                                args=tc.arguments,
                            )
                        )
                contents.append(types.Content(role="model", parts=parts))
            elif msg.role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg.name or "tool_result",
                                response={"output": msg.content},
                            )
                        ],
                    )
                )

        # Build tools config
        gen_tools = None
        if tools:
            func_decls = []
            for t in tools:
                func_decls.append(
                    types.FunctionDeclaration(
                        name=t["name"],
                        description=t.get("description", ""),
                        parameters=t.get("parameters"),
                    )
                )
            gen_tools = [types.Tool(function_declarations=func_decls)]

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=gen_tools,
            temperature=0.0,
        )

        try:
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )
        except APIError as e:
            code = getattr(e, "code", 500)
            if code == 429:
                raise ProviderRateLimitError(str(e), retry_after=1.0)
            elif code in (401, 403):
                raise ProviderAuthError(str(e), status_code=code)
            elif code == 503:
                raise ProviderUnavailableError(str(e), status_code=503)
            raise ProviderError(f"Gemini API error ({code}): {e}", status_code=code)
        except Exception as e:
            raise ProviderError(f"Unexpected error communicating with Gemini: {e}")

        # Parse response
        tool_calls: list[ToolCall] = []
        text_content: Optional[str] = None

        if response.candidates:
            candidate = response.candidates[0]
            if candidate.content and candidate.content.parts:
                for idx, part in enumerate(candidate.content.parts):
                    if part.function_call:
                        fc = part.function_call
                        args = dict(fc.args) if fc.args else {}
                        tool_calls.append(
                            ToolCall(
                                call_id=f"gemini_call_{idx}",
                                name=fc.name,
                                arguments=args,
                            )
                        )
                    elif part.text:
                        text_content = (text_content or "") + part.text

        usage: dict[str, int] = {}
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            um = response.usage_metadata
            usage = {
                "prompt_tokens": getattr(um, "prompt_token_count", 0) or 0,
                "completion_tokens": getattr(um, "candidates_token_count", 0) or 0,
            }

        return ModelResponse(
            content=text_content,
            tool_calls=tool_calls,
            finish_reason="tool_calls" if tool_calls else "stop",
            usage=usage,
        )
