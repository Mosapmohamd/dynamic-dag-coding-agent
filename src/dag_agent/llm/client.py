"""Async LLM client abstraction backed by LiteLLM (Groq default + cloud/local providers)."""

from __future__ import annotations

import asyncio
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

    def __init__(
        self,
        models_config: ModelsRegistryConfig | None = None,
        *,
        max_rate_limit_retries: int = 6,
    ) -> None:
        self.max_rate_limit_retries = max_rate_limit_retries
        self._pricing: dict[str, ModelEntry] = {}
        self._fallback_order: list[str] = []
        if models_config:
            for entry in models_config.models:
                self._pricing[entry.litellm_model] = entry
                if entry.enabled:
                    self._fallback_order.append(entry.litellm_model)

    def _next_fallback_model(self, current_model: str, tried: set[str]) -> str | None:
        for candidate in self._fallback_order:
            if candidate != current_model and candidate not in tried:
                return candidate
        return None

    @staticmethod
    def _parse_retry_after_seconds(error_text: str, attempt: int) -> float:
        """Extract wait duration from provider 429 messages (e.g. 'try again in 1.9125s' or '500ms')."""
        sec_match = re.search(r"try again in\s+([0-9]+(?:\.[0-9]+)?)\s*s\b", error_text, re.IGNORECASE)
        if sec_match:
            return min(float(sec_match.group(1)) + 1.0, 65.0)
        ms_match = re.search(r"try again in\s+([0-9]+(?:\.[0-9]+)?)\s*ms\b", error_text, re.IGNORECASE)
        if ms_match:
            return min(float(ms_match.group(1)) / 1000.0 + 1.0, 65.0)
        # Exponential backoff fallback
        return min(3.0 * (2**attempt), 45.0)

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

        raw = None
        active_model = model
        tried_models: set[str] = {active_model}
        attempt = 0

        while True:
            kwargs["model"] = active_model
            try:
                raw = await litellm.acompletion(**kwargs)
                break
            except Exception as exc:
                err_str = str(exc)
                is_rate_limit = (
                    isinstance(exc, getattr(litellm, "RateLimitError", ()))
                    or "429" in err_str
                    or "rate_limit_exceeded" in err_str
                )
                is_daily_limit = (
                    "requests per day" in err_str.lower()
                    or "(rpd)" in err_str.lower()
                    or "tokens per day" in err_str.lower()
                )
                is_blocked = "model_permission_blocked" in err_str.lower()
                is_json_truncated = (
                    "json_validate_failed" in err_str.lower()
                    or "failed to validate json" in err_str.lower()
                    or "failed to generate json" in err_str.lower()
                )

                if is_json_truncated and "response_format" in kwargs:
                    # Retry without strict server-side JSON mode so reasoning models don't 400;
                    # extract_json_object() will parse the returned JSON safely.
                    kwargs.pop("response_format", None)
                    kwargs["max_tokens"] = max(int(kwargs.get("max_tokens", 4096)), 5500)
                    continue

                if is_daily_limit or is_blocked:
                    fallback = self._next_fallback_model(active_model, tried_models)
                    if fallback:
                        active_model = fallback
                        tried_models.add(fallback)
                        attempt = 0
                        continue
                    raise

                if is_rate_limit and attempt < self.max_rate_limit_retries:
                    wait_s = self._parse_retry_after_seconds(err_str, attempt)
                    attempt += 1
                    await asyncio.sleep(wait_s)
                    continue
                raise

        assert raw is not None
        model = active_model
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
