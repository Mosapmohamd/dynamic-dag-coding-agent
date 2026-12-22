"""Phase 5 integration tests: parallel DAG scheduling, verification, Git integration, and failure recovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dag_agent.config import AppSettings, ExecutionPolicy, PoliciesConfig, load_models_config, load_policies_config
from dag_agent.core import Orchestrator
from dag_agent.llm import LLMResponse, LLMToolCall
from dag_agent.schemas import ProjectRequest
from dag_agent.storage import TraceStore


class RoutingMockLLM:
    """Mock LLM that routes responses by prompt content so parallel tasks work deterministically."""

    def __init__(self, *, fail_api_first: bool = False) -> None:
        self.fail_api_first = fail_api_first
        self.api_attempts = 0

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
        sys_prompt = messages[0]["content"]
        last_msg = messages[-1]

        # 1. Requirement analysis
        if "missing_information" in sys_prompt:
            return LLMResponse(
                content=json.dumps(
                    {
                        "project_summary": "Mini full-stack app",
                        "objectives": ["Backend + Frontend + Tests"],
                        "functional_requirements": ["Math module", "UI module"],
                        "technical_requirements": ["Python"],
                        "tech_stack": ["Python"],
                        "constraints": [],
                        "expected_deliverables": ["app/config.py", "app/backend.py", "app/frontend.py", "app/summary.txt"],
                        "risks": [],
                        "missing_information": [],
                    }
                ),
                prompt_tokens=80,
                completion_tokens=60,
            )

        # 2. Planner replanning (check before agent_blueprints since REPLAN prompt has new_agent_blueprints)
        if "DAGMutation" in sys_prompt:
            return LLMResponse(
                content=json.dumps(
                    {
                        "op": "split_task",
                        "reason": "Replace failing backend task with a focused replacement task",
                        "target_task_id": "t_backend",
                        "new_tasks": [
                            {
                                "task_id": "t_backend_fixed",
                                "name": "Build backend (recovered)",
                                "description": "Create app/backend.py cleanly",
                                "expected_outputs": ["app/backend.py"],
                                "acceptance_criteria": ["app/backend.py exists"],
                                "dependencies": ["t_init"],
                                "required_capabilities": ["coding"],
                                "priority": 9,
                                "estimated_complexity": "medium",
                                "assigned_agent_id": "agent_be",
                                "owned_paths": ["app/backend.py"],
                                "verification_commands": [],
                            }
                        ],
                        "new_agent_blueprints": [],
                    }
                ),
                prompt_tokens=100,
                completion_tokens=90,
            )

        # 3. Initial DAG plan (diamond DAG: init -> [backend, frontend] -> integrate_summary)
        if "agent_blueprints" in sys_prompt:
            return LLMResponse(
                content=json.dumps(
                    {
                        "notes": "Diamond DAG with parallel backend and frontend",
                        "tasks": [
                            {
                                "task_id": "t_init",
                                "name": "Init config",
                                "description": "Create app/config.py",
                                "expected_outputs": ["app/config.py"],
                                "acceptance_criteria": ["app/config.py exists"],
                                "dependencies": [],
                                "required_capabilities": ["coding"],
                                "priority": 10,
                                "estimated_complexity": "low",
                                "assigned_agent_id": "agent_core",
                                "owned_paths": ["app/config.py"],
                                "verification_commands": [],
                            },
                            {
                                "task_id": "t_backend",
                                "name": "Build backend",
                                "description": "Create app/backend.py",
                                "expected_outputs": ["app/backend.py"],
                                "acceptance_criteria": ["app/backend.py exists"],
                                "dependencies": ["t_init"],
                                "required_capabilities": ["coding"],
                                "priority": 8,
                                "estimated_complexity": "medium",
                                "assigned_agent_id": "agent_be",
                                "owned_paths": ["app/backend.py"],
                                "verification_commands": [],
                            },
                            {
                                "task_id": "t_frontend",
                                "name": "Build frontend",
                                "description": "Create app/frontend.py",
                                "expected_outputs": ["app/frontend.py"],
                                "acceptance_criteria": ["app/frontend.py exists"],
                                "dependencies": ["t_init"],
                                "required_capabilities": ["coding"],
                                "priority": 8,
                                "estimated_complexity": "medium",
                                "assigned_agent_id": "agent_fe",
                                "owned_paths": ["app/frontend.py"],
                                "verification_commands": [],
                            },
                            {
                                "task_id": "t_final",
                                "name": "Final check",
                                "description": "Verify both backend and frontend exist and write app/summary.txt",
                                "expected_outputs": ["app/summary.txt"],
                                "acceptance_criteria": ["app/summary.txt exists"],
                                "dependencies": ["t_backend", "t_frontend"],
                                "required_capabilities": ["testing"],
                                "priority": 5,
                                "estimated_complexity": "low",
                                "assigned_agent_id": "agent_qa",
                                "owned_paths": ["app/summary.txt"],
                                "verification_commands": [],
                            },
                        ],
                        "agent_blueprints": [
                            {"agent_id": "agent_core", "name": "Core Agent", "role": "Init", "allowed_tools": ["write_file", "read_file"]},
                            {"agent_id": "agent_be", "name": "Backend Agent", "role": "Backend", "allowed_tools": ["write_file", "read_file"]},
                            {"agent_id": "agent_fe", "name": "Frontend Agent", "role": "Frontend", "allowed_tools": ["write_file", "read_file"]},
                            {"agent_id": "agent_qa", "name": "QA Agent", "role": "QA", "allowed_tools": ["write_file", "read_file", "list_files"]},
                        ],
                    }
                ),
                prompt_tokens=120,
                completion_tokens=150,
            )

        # 4. AgentRuntime tool-calling steps
        if last_msg.get("role") == "tool":
            return LLMResponse(content="Done.", prompt_tokens=30, completion_tokens=10)

        user_text = messages[1]["content"]
        if "`t_init`" in user_text:
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="tc-init",
                        name="write_file",
                        arguments={"path": "app/config.py", "content": "APP_NAME = 'demo'\n"},
                    )
                ],
                prompt_tokens=40,
                completion_tokens=20,
            )
        if "`t_backend`" in user_text:
            self.api_attempts += 1
            if self.fail_api_first:
                # Deliberately do NOT write app/backend.py so verification fails
                return LLMResponse(content="Forgot to write file.", prompt_tokens=40, completion_tokens=10)
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="tc-be",
                        name="write_file",
                        arguments={"path": "app/backend.py", "content": "def get_value():\n    return 42\n"},
                    )
                ],
                prompt_tokens=40,
                completion_tokens=20,
            )
        if "`t_backend_fixed`" in user_text:
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="tc-be-fix",
                        name="write_file",
                        arguments={"path": "app/backend.py", "content": "def get_value():\n    return 42\n"},
                    )
                ],
                prompt_tokens=40,
                completion_tokens=20,
            )
        if "`t_frontend`" in user_text:
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="tc-fe",
                        name="write_file",
                        arguments={"path": "app/frontend.py", "content": "UI_TITLE = 'Demo'\n"},
                    )
                ],
                prompt_tokens=40,
                completion_tokens=20,
            )
        if "`t_final`" in user_text:
            return LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="tc-final",
                        name="write_file",
                        arguments={"path": "app/summary.txt", "content": "All integrated.\n"},
                    )
                ],
                prompt_tokens=40,
                completion_tokens=20,
            )

        return LLMResponse(content="Completed.", prompt_tokens=20, completion_tokens=10)


@pytest.mark.asyncio
async def test_parallel_diamond_dag_orchestration(tmp_path: Path) -> None:
    models_cfg = load_models_config(Path("configs"))
    policies = load_policies_config(Path("configs"))
    policies.execution.retry_backoff_seconds = 0.0

    store = TraceStore(tmp_path / "runs")
    orch = Orchestrator(
        settings=AppSettings(runs_dir=tmp_path / "runs", configs_dir=Path("configs")),
        models_config=models_cfg,
        policies_config=policies,
        llm_client=RoutingMockLLM(fail_api_first=False),
        trace_store=store,
        auto_approve=True,
    )

    request = ProjectRequest(prompt="Build a mini full-stack demo", project_name="mini-demo")
    report = await orch.run_project(request)

    assert report.status == "completed"
    assert sorted(report.completed_tasks) == ["t_backend", "t_final", "t_frontend", "t_init"]
    assert report.failed_tasks == []
    assert report.blocked_tasks == []
    assert report.kpis.task_completion_rate == 1.0
    assert report.kpis.integration_success_rate == 1.0

    ws = Path(report.workspace_path)
    assert (ws / "app" / "config.py").exists()
    assert (ws / "app" / "backend.py").exists()
    assert (ws / "app" / "frontend.py").exists()
    assert (ws / "app" / "summary.txt").exists()


@pytest.mark.asyncio
async def test_failure_recovery_and_planner_dag_mutation(tmp_path: Path) -> None:
    models_cfg = load_models_config(Path("configs"))
    policies = PoliciesConfig(
        execution=ExecutionPolicy(
            max_concurrent_workers=2,
            default_max_retries=1,
            retry_backoff_seconds=0.0,
            max_replan_attempts=2,
        )
    )

    store = TraceStore(tmp_path / "runs")
    orch = Orchestrator(
        settings=AppSettings(runs_dir=tmp_path / "runs", configs_dir=Path("configs")),
        models_config=models_cfg,
        policies_config=policies,
        llm_client=RoutingMockLLM(fail_api_first=True),
        trace_store=store,
        auto_approve=True,
    )

    request = ProjectRequest(prompt="Build a mini full-stack demo with recovery", project_name="recovery-demo")
    report = await orch.run_project(request)

    assert report.status == "completed"
    assert "t_backend_fixed" in report.completed_tasks
    assert "t_final" in report.completed_tasks
    assert report.failed_tasks == []

    # Verify DAG was mutated to version 2 and saved in TraceStore
    latest_dag = await store.get_latest_dag(request.run_id)
    assert latest_dag is not None
    assert latest_dag.version == 2
    assert (Path(report.workspace_path) / "app" / "backend.py").exists()
