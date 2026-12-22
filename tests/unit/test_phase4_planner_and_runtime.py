"""Phase 4 unit tests: PlannerAgent, SubagentGenerator, and AgentRuntime."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dag_agent.agents import AgentRuntime, PlannerAgent, SubagentGenerator
from dag_agent.config import load_models_config, load_policies_config
from dag_agent.llm import LLMResponse, LLMToolCall, ModelRouter
from dag_agent.schemas import ProjectRequest, TaskStatus
from dag_agent.tools import ApprovalManager, ToolRegistry
from dag_agent.workspace import WorkspaceManager


class ScriptedLLMClient:
    """Deterministic mock LLMClient for unit and integration testing."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        if not self._responses:
            raise AssertionError("ScriptedLLMClient ran out of scripted responses")
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_planner_generator_and_runtime_end_to_end(tmp_path: Path) -> None:
    models_cfg = load_models_config(Path("configs"))
    policies = load_policies_config(Path("configs"))
    router = ModelRouter(models_cfg)
    registry = ToolRegistry.create_default()

    req_json = {
        "project_summary": "A small Python greeting library",
        "objectives": ["Provide greet(name) function"],
        "functional_requirements": ["greet returns Hello, <name>!"],
        "technical_requirements": ["Python 3.11+"],
        "tech_stack": ["Python", "pytest"],
        "constraints": [],
        "expected_deliverables": ["greeter.py"],
        "risks": [],
        "missing_information": [],
    }
    dag_json = {
        "notes": "Single implementation task",
        "tasks": [
            {
                "task_id": "t1_greet",
                "name": "Implement greeter module",
                "description": "Create greeter.py with greet(name)",
                "expected_outputs": ["greeter.py"],
                "acceptance_criteria": ["greeter.py defines greet(name)"],
                "dependencies": [],
                "required_capabilities": ["coding"],
                "priority": 10,
                "estimated_complexity": "low",
                "assigned_agent_id": "agent_python_lib",
                "owned_paths": ["greeter.py"],
                "verification_commands": [],
            }
        ],
        "agent_blueprints": [
            {
                "agent_id": "agent_python_lib",
                "name": "Python Library Specialist",
                "role": "Implement greeter module",
                "responsibilities": ["Write greeter.py"],
                "required_capabilities": ["coding"],
                "allowed_tools": ["read_file", "write_file", "list_files"],
                "allow_command_execution": False,
            }
        ],
    }

    mock_llm = ScriptedLLMClient(
        [
            LLMResponse(content=json.dumps(req_json), prompt_tokens=100, completion_tokens=80),
            LLMResponse(content=json.dumps(dag_json), prompt_tokens=150, completion_tokens=120),
            # AgentRuntime step 1: write greeter.py
            LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="tc-1",
                        name="write_file",
                        arguments={
                            "path": "greeter.py",
                            "content": "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n",
                        },
                    )
                ],
                prompt_tokens=90,
                completion_tokens=40,
            ),
            # AgentRuntime step 2: finish
            LLMResponse(
                content="Implemented greeter.py with greet(name).",
                prompt_tokens=110,
                completion_tokens=20,
            ),
        ]
    )

    planner = PlannerAgent(mock_llm, router)
    request = ProjectRequest(prompt="Create a Python greeting library", project_name="greeter")
    requirements = await planner.analyze_requirements(request)
    assert requirements.project_summary == "A small Python greeting library"
    assert not requirements.has_blocking_questions

    dag, blueprints, attempts, passes = await planner.generate_dag_and_blueprints(request, requirements)
    assert attempts == 1 and passes == 1
    assert len(dag.tasks) == 1

    generator = SubagentGenerator(router, registry, policies.execution)
    agents = generator.generate_agents(dag, requirements, blueprints)
    assert len(agents) == 1
    agent = agents[0]
    assert agent.agent_id == "agent_python_lib"
    assert agent.model_config_spec.provider == "groq"
    assert agent.workspace_permissions.allow_command_execution is False

    ws = WorkspaceManager(tmp_path / "ws")
    ws.initialize()
    wt_path, branch = ws.create_task_worktree("t1_greet", attempt=1)

    approvals = ApprovalManager(policies.security, auto_approve=True)
    runtime = AgentRuntime(
        llm_client=mock_llm,
        tool_registry=registry,
        security_policy=policies.security,
        approval_manager=approvals,
        workspace_manager=ws,
    )
    rec = await runtime.execute_task(
        run_id=request.run_id,
        task=dag.tasks[0],
        agent=agent,
        worktree_path=wt_path,
        branch_name=branch,
    )
    assert rec.status == TaskStatus.VERIFYING
    assert "greeter.py" in rec.generated_files
    assert (wt_path / "greeter.py").exists()
    assert rec.prompt_tokens == 200
    assert len(rec.tool_calls) == 1
