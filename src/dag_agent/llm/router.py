"""Capability- and complexity-aware model router (FR-06)."""

from __future__ import annotations

from dag_agent.config import ModelEntry, ModelsRegistryConfig
from dag_agent.schemas import ModelConfig, TaskComplexity


TIER_PREFERENCE: dict[TaskComplexity, list[str]] = {
    TaskComplexity.HIGH: ["high", "medium", "fast"],
    TaskComplexity.MEDIUM: ["medium", "high", "fast"],
    TaskComplexity.LOW: ["fast", "medium", "high"],
}


class ModelRouter:
    """Selects the best configured model for a task based on complexity, capabilities, and cost."""

    def __init__(self, registry: ModelsRegistryConfig) -> None:
        self.registry = registry

    def _enabled_models(self, prefer_local: bool = False) -> list[ModelEntry]:
        enabled = [m for m in self.registry.models if m.enabled]
        if prefer_local:
            local = [m for m in enabled if m.local]
            if local:
                return local
        return enabled

    def select_model(
        self,
        complexity: TaskComplexity = TaskComplexity.MEDIUM,
        required_capabilities: list[str] | None = None,
        *,
        require_tool_calling: bool = True,
        prefer_local: bool = False,
        temperature: float = 0.2,
    ) -> ModelConfig:
        candidates = self._enabled_models(prefer_local=prefer_local)
        if require_tool_calling:
            tool_capable = [m for m in candidates if m.supports_tool_calling]
            if tool_capable:
                candidates = tool_capable

        if not candidates:
            return ModelConfig(
                model_id="default",
                litellm_model=self.registry.default_model,
                provider=self.registry.default_provider,
                temperature=temperature,
                selection_reason="Fallback to default_model (no enabled registry entries matched).",
            )

        req_caps = {c.lower() for c in (required_capabilities or [])}
        tier_order = TIER_PREFERENCE.get(complexity, ["medium", "high", "fast"])

        def _score(entry: ModelEntry) -> tuple[int, int, float]:
            entry_caps = {c.lower() for c in entry.capabilities}
            cap_overlap = len(req_caps & entry_caps)
            try:
                tier_rank = -tier_order.index(entry.tier)
            except ValueError:
                tier_rank = -99
            # Lower cost breaks ties
            cost = -(entry.cost_per_1k_input_usd + entry.cost_per_1k_output_usd)
            return (tier_rank, cap_overlap, cost)

        best = max(candidates, key=_score)
        matched_caps = sorted(req_caps & {c.lower() for c in best.capabilities})
        reason = (
            f"Selected '{best.id}' ({best.litellm_model}, tier={best.tier}) for "
            f"complexity={complexity.value}"
            + (f", matched_capabilities={matched_caps}" if matched_caps else "")
        )

        return ModelConfig(
            model_id=best.id,
            litellm_model=best.litellm_model,
            provider=best.provider,
            temperature=temperature,
            max_tokens=best.max_output_tokens,
            selection_reason=reason,
        )
