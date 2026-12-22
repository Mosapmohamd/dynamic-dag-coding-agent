"""Async tool-calling Agent Runtime for executing tasks inside isolated worktrees (FR-09, NFR-08)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dag_agent.config import SecurityPolicy
from dag_agent.llm import LLMClient
from dag_agent.schemas import (
    AgentSpec,
    EventType,
    ExecutionEvent,
    TaskNode,
    TaskRunRecord,
    TaskStatus,
)
from dag_agent.tools import ApprovalManager, ToolContext, ToolRegistry
from dag_agent.workspace import WorkspaceManager

EventEmitter = Callable[[ExecutionEvent], Awaitable[None]]


class AgentRuntime:
    """Runs an AgentSpec on a TaskNode inside an isolated Git worktree with strict guardrails."""

    def __init__(
        self,
        llm_client: LLMClient,
        tool_registry: ToolRegistry,
        security_policy: SecurityPolicy,
        approval_manager: ApprovalManager,
        workspace_manager: WorkspaceManager,
        event_emitter: EventEmitter | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.tool_registry = tool_registry
        self.security_policy = security_policy
        self.approval_manager = approval_manager
        self.workspace_manager = workspace_manager
        self.event_emitter = event_emitter

    async def _emit(self, event: ExecutionEvent) -> None:
        if self.event_emitter:
            await self.event_emitter(event)

    async def execute_task(
        self,
        *,
        run_id: str,
        task: TaskNode,
        agent: AgentSpec,
        worktree_path: Path,
        branch_name: str,
        attempt: int = 1,
        prior_error: str | None = None,
    ) -> TaskRunRecord:
        record = TaskRunRecord(
            run_id=run_id,
            task_id=task.task_id,
            agent_id=agent.agent_id,
            attempt=attempt,
            status=TaskStatus.RUNNING,
            worktree_path=str(worktree_path),
            branch_name=branch_name,
        )
        timeout = task.timeout_seconds or agent.constraints.timeout_seconds

        try:
            await asyncio.wait_for(
                self._run_loop(record, task, agent, worktree_path, prior_error),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            record.status = TaskStatus.FAILED
            record.error = f"Task execution timed out after {timeout}s."
        except Exception as exc:
            record.status = TaskStatus.FAILED
            record.error = f"Unhandled runtime error: {exc}"
        finally:
            record.ended_at = datetime.now(timezone.utc)
            try:
                record.generated_files = self.workspace_manager.get_modified_files(worktree_path)
            except Exception:
                pass

        return record

    async def _run_loop(
        self,
        record: TaskRunRecord,
        task: TaskNode,
        agent: AgentSpec,
        worktree_path: Path,
        prior_error: str | None,
    ) -> None:
        tool_schemas = self.tool_registry.get_openai_schemas_for_agent(agent)
        ctx = ToolContext(
            run_id=record.run_id,
            task_id=task.task_id,
            agent_spec=agent,
            worktree_path=worktree_path,
            security_policy=self.security_policy,
            approval_manager=self.approval_manager,
        )

        user_prompt = self._build_task_prompt(task, prior_error)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent.system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        max_steps = agent.constraints.max_steps
        max_tokens = agent.constraints.max_total_tokens

        for step in range(1, max_steps + 1):
            if (record.prompt_tokens + record.completion_tokens) >= max_tokens:
                record.status = TaskStatus.FAILED
                record.error = f"Token budget exceeded ({max_tokens} tokens)."
                return

            resp = await self.llm_client.complete(
                messages=messages,
                model=agent.model_config_spec.litellm_model,
                tools=tool_schemas or None,
                temperature=agent.model_config_spec.temperature,
                max_tokens=agent.model_config_spec.max_tokens,
            )
            record.prompt_tokens += resp.prompt_tokens
            record.completion_tokens += resp.completion_tokens
            record.estimated_cost_usd = round(
                record.estimated_cost_usd + resp.estimated_cost_usd, 6
            )

            if not resp.tool_calls:
                record.summary = resp.content.strip() or "Task execution finished."
                record.status = TaskStatus.VERIFYING
                return

            # Append assistant message with tool calls
            messages.append(
                {
                    "role": "assistant",
                    "content": resp.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in resp.tool_calls
                    ],
                }
            )

            # Execute each requested tool call
            for tc in resp.tool_calls:
                result, tc_record = await self.tool_registry.invoke(ctx, tc.name, tc.arguments)
                record.tool_calls.append(tc_record)
                await self._emit(
                    ExecutionEvent(
                        run_id=record.run_id,
                        event_type=EventType.TOOL_CALLED,
                        task_id=task.task_id,
                        agent_id=agent.agent_id,
                        message=f"Step {step}: {tc.name} ({'ok' if result.success else 'error'})",
                        payload={
                            "tool": tc.name,
                            "success": result.success,
                            "duration_ms": tc_record.duration_ms,
                            "error": result.error,
                        },
                    )
                )
                tool_output = (
                    result.output
                    if result.success
                    else f"ERROR: {result.error}\n{result.output}".strip()
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": tool_output,
                    }
                )

        record.status = TaskStatus.FAILED
        record.error = f"Agent exceeded maximum step limit ({max_steps} steps) without completing."

    @staticmethod
    def _build_task_prompt(task: TaskNode, prior_error: str | None) -> str:
        lines = [
            f"## Assigned Task: {task.name} (`{task.task_id}`)",
            "",
            f"**Description:**\n{task.description}",
            "",
            "**Expected Outputs:**",
            *(f"- `{p}`" for p in (task.expected_outputs or ["As described"])),
            "",
            "**Acceptance Criteria:**",
            *(f"- {c}" for c in task.acceptance_criteria),
        ]
        if task.verification_commands:
            lines.extend(
                [
                    "",
                    "**Verification Commands (will be checked after you finish):**",
                    *(f"- `{cmd}`" for cmd in task.verification_commands),
                ]
            )
        if prior_error:
            lines.extend(
                [
                    "",
                    "**Previous Attempt Failed With Error (fix this in your retry):**",
                    prior_error,
                ]
            )
        return "\n".join(lines)
