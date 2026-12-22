"""Read-only Git inspection tools scoped to the task worktree (Section 6.6)."""

from __future__ import annotations

import asyncio
from typing import Any

from dag_agent.tools.base import BaseTool, ToolContext, ToolResult


class GitStatusTool(BaseTool):
    name = "git_status"
    description = "Show modified and untracked files in the current task worktree."
    parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "status",
            "--short",
            cwd=str(ctx.worktree_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if proc.returncode != 0:
            return ToolResult(success=False, error=err.decode("utf-8", errors="replace").strip())
        text = out.decode("utf-8", errors="replace").strip()
        return ToolResult(success=True, output=text or "(clean working tree)")


class GitDiffTool(BaseTool):
    name = "git_diff"
    description = "Show unstaged git diff in the current task worktree."
    parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "diff",
            cwd=str(ctx.worktree_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if proc.returncode != 0:
            return ToolResult(success=False, error=err.decode("utf-8", errors="replace").strip())
        text = out.decode("utf-8", errors="replace")
        if len(text) > 8000:
            text = text[:8000] + "\n... (diff truncated)"
        return ToolResult(success=True, output=text or "(no diff)")
