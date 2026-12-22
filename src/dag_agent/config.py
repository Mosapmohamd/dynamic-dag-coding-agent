"""Configuration loading for the Dynamic DAG Coding Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelEntry(BaseModel):
    id: str
    litellm_model: str
    provider: str
    api_key_env: str | None = None
    tier: str = "medium"
    capabilities: list[str] = Field(default_factory=list)
    context_window: int = 32768
    max_output_tokens: int = 4096
    cost_per_1k_input_usd: float = 0.0
    cost_per_1k_output_usd: float = 0.0
    supports_tool_calling: bool = True
    local: bool = False
    enabled: bool = True


class ModelsRegistryConfig(BaseModel):
    default_provider: str = "groq"
    default_model: str = "groq/llama-3.3-70b-versatile"
    models: list[ModelEntry] = Field(default_factory=list)


class ExecutionPolicy(BaseModel):
    max_concurrent_workers: int = 4
    default_task_timeout_seconds: int = 300
    default_max_retries: int = 2
    default_max_agent_steps: int = 25
    default_max_tokens_per_task: int = 32000
    max_replan_attempts: int = 3
    retry_backoff_seconds: float = 2.0


class SecurityPolicy(BaseModel):
    require_approval_for_sensitive_commands: bool = True
    blocked_command_patterns: list[str] = Field(default_factory=list)
    approval_required_patterns: list[str] = Field(default_factory=list)
    max_file_size_bytes: int = 2_097_152


class PoliciesConfig(BaseModel):
    execution: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    security: SecurityPolicy = Field(default_factory=SecurityPolicy)


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DAG_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    default_model: str = "groq/llama-3.3-70b-versatile"
    fast_model: str = "groq/llama-3.1-8b-instant"
    max_concurrency: int = 4
    runs_dir: Path = Path(".runs")
    configs_dir: Path = Path("configs")
    api_host: str = "127.0.0.1"
    api_port: int = 8000


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_models_config(configs_dir: Path | None = None) -> ModelsRegistryConfig:
    base = configs_dir or AppSettings().configs_dir
    raw = _load_yaml(base / "models.yaml")
    return ModelsRegistryConfig.model_validate(raw)


def load_policies_config(configs_dir: Path | None = None) -> PoliciesConfig:
    base = configs_dir or AppSettings().configs_dir
    raw = _load_yaml(base / "policies.yaml")
    return PoliciesConfig.model_validate(raw)
