"""Controlled terminal command execution tool (Section 6.6, NFR-04, BR-14)."""

from __future__ import annotations

import asyncio
from typing import Any

from dag_agent.tools.approval import ApprovalRequest
from dag_agent.tools.base import BaseTool, ToolContext, ToolResult


class RunCommandTool(BaseTool):
    name = "run_command"
    description = "Execute a shell command inside the task workspace (subject to security policy and approval gates)."
    parameters_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Command string to execute"},
            "timeout_seconds": {
                "type": "integer",
                "description": "Optional timeout in seconds (default 60, max 300)",
            },
        },
        "required": ["command"],
    }

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        if not ctx.agent_spec.workspace_permissions.allow_command_execution:
            return ToolResult(
                success=False,
                error="Command execution denied: agent does not have allow_command_execution permission.",
            )

        command = str(kwargs.get("command", "")).strip()
        if not command:
            return ToolResult(success=False, error="Missing required argument 'command'.")

        blocked = ctx.approval_manager.is_blocked(command)
        if blocked:
            return ToolResult(
                success=False,
                error=f"Command blocked by security policy (matched pattern '{blocked}').",
            )

        sensitive = ctx.approval_manager.requires_approval(command)
        if sensitive:
            req = ApprovalRequest(
                run_id=ctx.run_id,
                task_id=ctx.task_id,
                agent_id=ctx.agent_spec.agent_id,
                action="run_command",
                details=f"Command '{command}' matched sensitive pattern '{sensitive}'",
            )
            approved = await ctx.approval_manager.request_approval(req)
            if not approved:
                return ToolResult(
                    success=False,
                    error=f"Command rejected by approval gate: {req.reason or 'denied'}",
                )

        timeout = min(max(int(kwargs.get("timeout_seconds", 60) or 60), 5), 300)
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=str(ctx.worktree_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return ToolResult(success=False, error=f"Command timed out after {timeout}s.")
        except OSError as exc:
            return ToolResult(success=False, error=f"Failed to start command: {exc}")

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace")
        combined = (stdout + ("\n--- STDERR ---\n" + stderr if stderr else "")).strip()
        if len(combined) > 8000:
            combined = combined[:8000] + "\n... (output truncated)"

        if proc.returncode != 0:
            return ToolResult(
                success=False,
                output=combined,
                error=f"Command exited with status {proc.returncode}",
            )
        return ToolResult(success=True, output=combined or "(command succeeded with no output)")
