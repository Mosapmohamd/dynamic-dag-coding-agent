"""Dynamic subagent specification schemas (Section 6.3, FR-05, FR-06, BR-08)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    """Model assignment and inference parameters for a subagent (FR-06)."""

    model_id: str
    litellm_model: str
    provider: str = "groq"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=256)
    selection_reason: str = ""


class WorkspacePermission(BaseModel):
    """Least-privilege workspace access boundary (BR-08, BR-09, NFR-04)."""

    read_paths: list[str] = Field(default_factory=lambda: ["**"])
    write_paths: list[str] = Field(default_factory=list)
    allow_command_execution: bool = False


class ExecutionConstraints(BaseModel):
    """Resource and safety guardrails per agent execution (NFR-08)."""

    max_steps: int = 25
    timeout_seconds: int = 300
    max_total_tokens: int = 32000
    max_retries: int = 2


class AgentSpec(BaseModel):
    """Dynamically generated specialized subagent specification (Section 6.3, FR-05)."""

    agent_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    assigned_task_ids: list[str] = Field(default_factory=list)
    role: str
    responsibilities: list[str] = Field(default_factory=list)
    system_prompt: str
    required_capabilities: list[str] = Field(default_factory=list)
    model_config_spec: ModelConfig
    allowed_tools: list[str] = Field(default_factory=list)
    workspace_permissions: WorkspacePermission = Field(default_factory=WorkspacePermission)
    expected_deliverables: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    constraints: ExecutionConstraints = Field(default_factory=ExecutionConstraints)
