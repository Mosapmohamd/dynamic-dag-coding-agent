"""Async LLM client abstraction backed by LiteLLM (Groq default + cloud/local providers)."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from pydantic import BaseModel, Field

from dag_agent.config import ModelEntry, ModelsRegistryConfig


class LLMToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    content: str = ""
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    model: str = ""


class LLMClient(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> LLMResponse: ...


def extract_json_object(text: str) -> dict[str, Any]:
    """Robustly extract a JSON object from an LLM response (handles markdown code fences)."""
    cleaned = text.strip()
    # Strip <think>...</think> blocks if emitted by reasoning models like Qwen3
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()

    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: locate first '{' and last '}'
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        parsed = json.loads(cleaned[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"Could not extract a valid JSON object from LLM response: {text[:250]!r}")


class LiteLLMClient:
    """Production async client using LiteLLM (supports Groq, OpenAI, Anthropic, Gemini, Ollama)."""

    def __init__(self, models_config: ModelsRegistryConfig | None = None) -> None:
        self._pricing: dict[str, ModelEntry] = {}
        if models_config:
            for entry in models_config.models:
                self._pricing[entry.litellm_model] = entry

    def _estimate_cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        entry = self._pricing.get(model)
        if not entry:
            return 0.0
        return round(
            (prompt_tokens / 1000.0) * entry.cost_per_1k_input_usd
            + (completion_tokens / 1000.0) * entry.cost_per_1k_output_usd,
            6,
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> LLMResponse:
        import litellm

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode and not tools:
            kwargs["response_format"] = {"type": "json_object"}

        raw = await litellm.acompletion(**kwargs)
        choice = raw.choices[0]
        msg = choice.message

        content = getattr(msg, "content", None) or ""
        parsed_tool_calls: list[LLMToolCall] = []
        raw_tcs = getattr(msg, "tool_calls", None) or []
        for tc in raw_tcs:
            fn = tc.function
            raw_args = fn.arguments or "{}"
            try:
                args_dict = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args_dict = {"_raw": raw_args}
            parsed_tool_calls.append(
                LLMToolCall(id=tc.id, name=fn.name, arguments=args_dict)
            )

        usage = getattr(raw, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        cost = self._estimate_cost(model, prompt_tokens, completion_tokens)

        return LLMResponse(
            content=content,
            tool_calls=parsed_tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_usd=cost,
            model=model,
        )
