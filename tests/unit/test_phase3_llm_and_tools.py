"""Phase 3 unit tests: ModelRouter, JSON extraction, sandboxed tools, permissions, and approvals."""

from __future__ import annotations

from pathlib import Path

import pytest

from dag_agent.config import load_models_config, load_policies_config
from dag_agent.llm import LiteLLMClient, ModelRouter, extract_json_object
from dag_agent.schemas import (
    AgentSpec,
    ModelConfig,
    TaskComplexity,
    WorkspacePermission,
)
from dag_agent.tools import ApprovalManager, ApprovalRequest, ToolContext, ToolRegistry


def test_model_router_selects_by_complexity() -> None:
    cfg = load_models_config(Path("configs"))
    router = ModelRouter(cfg)

    high = router.select_model(TaskComplexity.HIGH, ["planning", "architecture"])
    assert high.litellm_model == "groq/openai/gpt-oss-120b"

    medium = router.select_model(TaskComplexity.MEDIUM, ["coding", "testing"])
    assert medium.litellm_model == "groq/llama-3.3-70b-versatile"

    low = router.select_model(TaskComplexity.LOW, ["documentation"])
    assert low.litellm_model == "groq/llama-3.1-8b-instant"


def test_extract_json_object_handles_fences_and_think_blocks() -> None:
    raw = '<think>reasoning here</think>\n```json\n{"status": "ok", "count": 3}\n```'
    parsed = extract_json_object(raw)
    assert parsed == {"status": "ok", "count": 3}


def test_parse_rate_limit_retry_after() -> None:
    msg = "Rate limit reached ... Please try again in 1.9125s."
    wait_s = LiteLLMClient._parse_retry_after_seconds(msg, attempt=0)
    assert 2.9 <= wait_s <= 3.0

    msg_ms = "Rate limit reached ... Please try again in 500ms."
    wait_ms = LiteLLMClient._parse_retry_after_seconds(msg_ms, attempt=0)
    assert 1.4 <= wait_ms <= 1.6


@pytest.mark.asyncio
async def test_tool_registry_enforces_least_privilege_and_path_sandbox(tmp_path: Path) -> None:
    policies = load_policies_config(Path("configs"))
    registry = ToolRegistry.create_default()

    # Agent with write permission ONLY to docs/** and NO command execution
    agent = AgentSpec(
        agent_id="docs-agent",
        name="Docs Writer",
        role="Documentation",
        system_prompt="Write docs.",
        model_config_spec=ModelConfig(
            model_id="groq-llama-8b", litellm_model="groq/llama-3.1-8b-instant"
        ),
        allowed_tools=["read_file", "write_file", "list_files"],
        workspace_permissions=WorkspacePermission(
            write_paths=["docs/**"], allow_command_execution=False
        ),
    )

    approvals = ApprovalManager(policies.security, auto_approve=False)
    ctx = ToolContext(
        run_id="r1",
        task_id="t1",
        agent_spec=agent,
        worktree_path=tmp_path,
        security_policy=policies.security,
        approval_manager=approvals,
    )

    # 1. Authorized write succeeds
    res, rec = await registry.invoke(ctx, "write_file", {"path": "docs/readme.md", "content": "# Hi"})
    assert res.success is True
    assert rec.success is True

    # 2. Write outside write_paths is denied
    res, _ = await registry.invoke(ctx, "write_file", {"path": "src/app.py", "content": "x = 1"})
    assert res.success is False
    assert "Write denied" in (res.error or "")

    # 3. Path traversal is denied
    res, _ = await registry.invoke(ctx, "read_file", {"path": "../secret.txt"})
    assert res.success is False
    assert "escapes authorized workspace" in (res.error or "")

    # 4. Tool not in allowed_tools is denied (BR-08)
    res, _ = await registry.invoke(ctx, "run_command", {"command": "echo hi"})
    assert res.success is False
    assert "not authorized" in (res.error or "")


@pytest.mark.asyncio
async def test_terminal_approval_gate_and_blocked_commands(tmp_path: Path) -> None:
    policies = load_policies_config(Path("configs"))
    registry = ToolRegistry.create_default()

    agent = AgentSpec(
        agent_id="dev-agent",
        name="Dev",
        role="Coding",
        system_prompt="Code.",
        model_config_spec=ModelConfig(
            model_id="groq-llama-70b", litellm_model="groq/llama-3.3-70b-versatile"
        ),
        allowed_tools=["run_command"],
        workspace_permissions=WorkspacePermission(write_paths=["**"], allow_command_execution=True),
    )

    seen_requests: list[ApprovalRequest] = []

    async def deny_callback(req: ApprovalRequest) -> bool:
        seen_requests.append(req)
        return False

    approvals = ApprovalManager(policies.security, auto_approve=False, on_request=deny_callback)
    ctx = ToolContext(
        run_id="r1",
        task_id="t1",
        agent_spec=agent,
        worktree_path=tmp_path,
        security_policy=policies.security,
        approval_manager=approvals,
    )

    # Safe command executes directly
    res, _ = await registry.invoke(ctx, "run_command", {"command": "echo hello-dag"})
    assert res.success is True
    assert "hello-dag" in res.output

    # Blocked command is immediately rejected without calling approval callback
    res, _ = await registry.invoke(ctx, "run_command", {"command": "DROP DATABASE prod"})
    assert res.success is False
    assert "blocked by security policy" in (res.error or "")
    assert len(seen_requests) == 0

    # Sensitive command triggers approval gate and respects denial (BR-14)
    res, _ = await registry.invoke(ctx, "run_command", {"command": "git push origin main"})
    assert res.success is False
    assert "rejected by approval gate" in (res.error or "")
    assert len(seen_requests) == 1
