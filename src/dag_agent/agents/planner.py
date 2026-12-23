"""Planner Agent: requirement analysis, dynamic DAG decomposition, and failure-driven replanning."""

from __future__ import annotations

import json
import platform
from typing import Any
from uuid import uuid4

from dag_agent.core.dag_engine import DAGEngine, DAGValidationError
from dag_agent.llm import LLMClient, ModelRouter, extract_json_object
from dag_agent.schemas import (
    AgentSpec,
    DAGMutation,
    DAGMutationOp,
    DAGPlan,
    ProjectRequest,
    RequirementsSpec,
    TaskComplexity,
    TaskNode,
)

REQUIREMENTS_SYSTEM_PROMPT = """You are the Planner Agent of a Dynamic DAG Coding Agent system.
Analyze the user's software development request and return ONLY a valid JSON object matching this schema:
{
  "project_summary": "concise summary",
  "objectives": ["..."],
  "functional_requirements": ["..."],
  "technical_requirements": ["..."],
  "tech_stack": ["..."],
  "constraints": ["..."],
  "expected_deliverables": ["..."],
  "risks": ["..."],
  "missing_information": [
    {
      "question": "...",
      "reason": "...",
      "blocking": false,
      "suggested_options": ["..."]
    }
  ]
}
Only set "blocking": true when essential requirements are genuinely ambiguous and cannot be reasonably defaulted.
Return pure JSON without prose."""

DAG_PLAN_SYSTEM_PROMPT = """You are the Planner Agent of a Dynamic DAG Coding Agent system.
Design a dynamic, project-specific Directed Acyclic Graph (DAG) of tasks AND a custom team of specialized subagents.
CRITICAL RULES:
- Do NOT use a fixed/generic team; generate only the specialized agents actually needed for this project (BR-01).
- Every task MUST have a unique task_id, non-empty acceptance_criteria (BR-03), and an assigned_agent_id matching an agent in "agent_blueprints" (BR-02).
- Maximize safe parallelism: independent tasks should have no unnecessary dependency edges AND non-overlapping "owned_paths".
- Keep task granularity practical (typically 4 to 10 focused tasks) with concise 1-2 sentence descriptions so each task can be completed cleanly in an isolated Git worktree without bloating the JSON output.
- Available tool names: ["read_file", "write_file", "list_files", "search_files", "run_command", "git_status", "git_diff"].
- IMPORTANT for "verification_commands":
  * Expected output file existence and Python syntax are ALREADY verified automatically. Leave "verification_commands": [] for scaffolding, config, and documentation tasks.
  * When you DO include a verification command, write ONLY a raw executable command (NEVER prefix with "run_command:" or tool names) that works on the host OS (prefer cross-platform commands like "python -m pytest" or "python -c ..." rather than Unix-only commands like "ls -R").

Return ONLY a valid JSON object matching this exact schema:
{
  "notes": "brief planning rationale",
  "tasks": [
    {
      "task_id": "t1_scaffold",
      "name": "Project Scaffolding",
      "description": "Detailed technical instructions for this task",
      "input_requirements": ["..."],
      "expected_outputs": ["path/to/file1", "path/to/file2"],
      "acceptance_criteria": ["Concrete verifiable criterion 1"],
      "dependencies": [],
      "required_capabilities": ["coding", "architecture"],
      "priority": 10,
      "estimated_complexity": "low|medium|high",
      "assigned_agent_id": "agent_scaffolder",
      "owned_paths": ["pyproject.toml", "src/**"],
      "verification_commands": []
    }
  ],
  "agent_blueprints": [
    {
      "agent_id": "agent_scaffolder",
      "name": "Project Scaffolder",
      "role": "Specific role tailored to assigned tasks",
      "responsibilities": ["..."],
      "required_capabilities": ["coding", "architecture"],
      "allowed_tools": ["read_file", "write_file", "list_files", "run_command"],
      "allow_command_execution": true
    }
  ]
}
Return pure JSON without prose."""

REPLAN_SYSTEM_PROMPT = """You are the Planner Agent performing failure recovery and dynamic DAG replanning (FR-11).
Given the current DAG, the failed task, and the failure diagnostics, propose a single valid DAGMutation as JSON:
{
  "op": "split_task | add_task | remove_task | update_dependencies | reassign_task | replace_agent",
  "reason": "why this mutation resolves the failure",
  "target_task_id": "failed_task_id",
  "new_tasks": [ ...TaskNode objects if op is split_task or add_task... ],
  "remove_task_ids": [],
  "updated_dependencies": {},
  "new_agent_id": "optional agent_id for reassign_task/replace_agent",
  "new_agent_blueprints": [ ...optional new agent blueprint dicts... ]
}
Never remove or invalidate already completed tasks. Ensure the resulting DAG remains acyclic.
Return pure JSON without prose."""


class PlannerAgent:
    """Central planning component responsible for analysis, DAG generation, and replanning."""

    def __init__(self, llm_client: LLMClient, model_router: ModelRouter) -> None:
        self.llm_client = llm_client
        self.model_router = model_router

    def _planner_model(self) -> str:
        cfg = self.model_router.select_model(
            complexity=TaskComplexity.HIGH,
            required_capabilities=["planning", "architecture"],
            require_tool_calling=False,
        )
        return cfg.litellm_model

    async def analyze_requirements(self, request: ProjectRequest) -> RequirementsSpec:
        """Analyze a user's natural language request into a structured RequirementsSpec (FR-02)."""
        user_payload = {
            "project_name": request.project_name,
            "prompt": request.prompt,
            "additional_context": request.additional_context,
        }
        resp = await self.llm_client.complete(
            messages=[
                {"role": "system", "content": REQUIREMENTS_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_payload, indent=2)},
            ],
            model=self._planner_model(),
            temperature=0.1,
            max_tokens=2048,
            json_mode=True,
        )
        data = extract_json_object(resp.content)
        return RequirementsSpec.model_validate(data)

    async def generate_dag_and_blueprints(
        self,
        request: ProjectRequest,
        requirements: RequirementsSpec,
        max_validation_retries: int = 2,
    ) -> tuple[DAGPlan, list[dict[str, Any]], int, int]:
        """Generate a validated DAGPlan and dynamic agent blueprints (FR-03, FR-04, FR-05).

        Returns (dag, agent_blueprints, validation_attempts, validation_passes).
        """
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": DAG_PLAN_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "host_os": platform.system(),
                        "project_name": request.project_name,
                        "original_prompt": request.prompt,
                        "requirements": requirements.model_dump(mode="json"),
                    },
                    indent=2,
                ),
            },
        ]

        attempts = 0
        passes = 0
        last_error: Exception | None = None

        for _ in range(max_validation_retries + 1):
            attempts += 1
            resp = await self.llm_client.complete(
                messages=messages,
                model=self._planner_model(),
                temperature=0.15,
                max_tokens=5500,
                json_mode=True,
            )
            try:
                data = extract_json_object(resp.content)
                tasks = [TaskNode.model_validate(t) for t in data.get("tasks", [])]
                blueprints = list(data.get("agent_blueprints", []))
                dag = DAGPlan(
                    plan_id=f"plan-{uuid4().hex[:8]}",
                    version=1,
                    tasks=tasks,
                    notes=data.get("notes"),
                )
                DAGEngine.sync_edges(dag)
                DAGEngine.validate(dag, require_assigned_agents=True)
                passes += 1
                return dag, blueprints, attempts, passes
            except (ValueError, DAGValidationError) as exc:
                last_error = exc
                messages.append({"role": "assistant", "content": resp.content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"The generated DAG failed validation with error:\n{exc}\n"
                            "Please fix all violations and return the corrected JSON object."
                        ),
                    }
                )

        raise DAGValidationError([f"Planner failed to produce a valid DAG: {last_error}"])

    async def propose_replan(
        self,
        dag: DAGPlan,
        failed_task: TaskNode,
        failure_context: str,
        existing_agents: list[AgentSpec],
    ) -> tuple[DAGMutation, list[dict[str, Any]]]:
        """Ask the Planner to propose a DAGMutation to recover from a task failure (FR-11)."""
        payload = {
            "dag": dag.model_dump(mode="json"),
            "failed_task": failed_task.model_dump(mode="json"),
            "failure_context": failure_context,
            "existing_agent_ids": [a.agent_id for a in existing_agents],
        }
        resp = await self.llm_client.complete(
            messages=[
                {"role": "system", "content": REPLAN_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, indent=2)},
            ],
            model=self._planner_model(),
            temperature=0.15,
            max_tokens=4096,
            json_mode=True,
        )
        data = extract_json_object(resp.content)
        new_blueprints = list(data.pop("new_agent_blueprints", []))
        mutation = DAGMutation(
            op=DAGMutationOp(data["op"]),
            reason=data.get("reason", "Planner-driven failure recovery"),
            target_task_id=data.get("target_task_id", failed_task.task_id),
            new_tasks=[TaskNode.model_validate(t) for t in data.get("new_tasks", [])],
            remove_task_ids=list(data.get("remove_task_ids", [])),
            updated_dependencies=dict(data.get("updated_dependencies", {})),
            new_agent_id=data.get("new_agent_id"),
            invalidate_completed=bool(data.get("invalidate_completed", False)),
        )
        return mutation, new_blueprints
