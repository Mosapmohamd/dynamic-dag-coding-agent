"""Base tool protocol and execution context (Section 6.6)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from dag_agent.config import SecurityPolicy
from dag_agent.schemas import AgentSpec
from dag_agent.tools.approval import ApprovalManager


@dataclass
class ToolContext:
    run_id: str
    task_id: str
    agent_spec: AgentSpec
    worktree_path: Path
    security_policy: SecurityPolicy
    approval_manager: ApprovalManager


class ToolResult(BaseModel):
    success: bool
    output: str = ""
    error: str | None = None


class BaseTool(ABC):
    name: str
    description: str
    parameters_schema: dict[str, Any]

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters_schema,
            },
        }

    @abstractmethod
    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult: ...
