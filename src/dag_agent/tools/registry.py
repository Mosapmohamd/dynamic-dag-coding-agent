"""Controlled Tool Registry enforcing least-privilege agent tool permissions (Section 6.6, BR-08)."""

from __future__ import annotations

import time
from typing import Any

from dag_agent.schemas import AgentSpec, ToolCallRecord
from dag_agent.tools.base import BaseTool, ToolContext, ToolResult
from dag_agent.tools.filesystem import ListFilesTool, ReadFileTool, SearchFilesTool, WriteFileTool
from dag_agent.tools.git_tools import GitDiffTool, GitStatusTool
from dag_agent.tools.terminal import RunCommandTool


class ToolRegistry:
    """Manages available tools and enforces per-agent least-privilege access (BR-08)."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        self._tools[tool.name] = tool

    @classmethod
    def create_default(cls) -> ToolRegistry:
        reg = cls()
        for tool in (
            ReadFileTool(),
            WriteFileTool(),
            ListFilesTool(),
            SearchFilesTool(),
            RunCommandTool(),
            GitStatusTool(),
            GitDiffTool(),
        ):
            reg.register(tool)
        return reg

    def available_tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def get_openai_schemas_for_agent(self, agent: AgentSpec) -> list[dict[str, Any]]:
        """Export tool schemas strictly filtered to agent.allowed_tools."""
        schemas: list[dict[str, Any]] = []
        for name in agent.allowed_tools:
            tool = self._tools.get(name)
            if tool:
                schemas.append(tool.to_openai_schema())
        return schemas

    async def invoke(
        self, ctx: ToolContext, tool_name: str, arguments: dict[str, Any]
    ) -> tuple[ToolResult, ToolCallRecord]:
        start = time.perf_counter()

        if tool_name not in ctx.agent_spec.allowed_tools:
            res = ToolResult(
                success=False,
                error=f"Tool '{tool_name}' is not authorized for agent '{ctx.agent_spec.agent_id}' (BR-08).",
            )
        elif tool_name not in self._tools:
            res = ToolResult(success=False, error=f"Unknown tool '{tool_name}'.")
        else:
            try:
                res = await self._tools[tool_name].execute(ctx, **arguments)
            except Exception as exc:
                res = ToolResult(success=False, error=f"Tool execution error: {exc}")

        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        record = ToolCallRecord(
            tool_name=tool_name,
            arguments=arguments,
            success=res.success,
            output_preview=(res.output[:300] if res.output else ""),
            error=res.error,
            duration_ms=duration_ms,
        )
        return res, record
