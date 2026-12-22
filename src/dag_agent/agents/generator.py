"""Dynamic Subagent Generator (Section 6.3, FR-05, FR-06, BR-08)."""

from __future__ import annotations

from typing import Any

from dag_agent.config import ExecutionPolicy
from dag_agent.llm import ModelRouter
from dag_agent.schemas import (
    AgentSpec,
    DAGPlan,
    ExecutionConstraints,
    RequirementsSpec,
    TaskComplexity,
    TaskNode,
    WorkspacePermission,
)
from dag_agent.tools import ToolRegistry

COMPLEXITY_ORDER = {
    TaskComplexity.LOW: 0,
    TaskComplexity.MEDIUM: 1,
    TaskComplexity.HIGH: 2,
}


class SubagentGenerator:
    """Builds least-privilege, task-specific AgentSpec instances dynamically from Planner blueprints."""

    def __init__(
        self,
        model_router: ModelRouter,
        tool_registry: ToolRegistry,
        execution_policy: ExecutionPolicy,
    ) -> None:
        self.model_router = model_router
        self.tool_registry = tool_registry
        self.execution_policy = execution_policy

    def generate_agents(
        self,
        dag: DAGPlan,
        requirements: RequirementsSpec,
        blueprints: list[dict[str, Any]],
    ) -> list[AgentSpec]:
        """Materialize full AgentSpec objects for every agent referenced in the DAG."""
        tasks_by_agent: dict[str, list[TaskNode]] = {}
        for task in dag.tasks:
            if task.assigned_agent_id:
                tasks_by_agent.setdefault(task.assigned_agent_id, []).append(task)

        bp_by_id = {str(bp.get("agent_id")): bp for bp in blueprints if bp.get("agent_id")}
        available_tools = set(self.tool_registry.available_tool_names())
        specs: list[AgentSpec] = []

        for agent_id, assigned_tasks in tasks_by_agent.items():
            bp = bp_by_id.get(agent_id, {})
            specs.append(
                self._build_agent_spec(
                    agent_id=agent_id,
                    assigned_tasks=assigned_tasks,
                    blueprint=bp,
                    requirements=requirements,
                    available_tools=available_tools,
                )
            )
        return specs

    def build_single_agent(
        self,
        blueprint: dict[str, Any],
        assigned_tasks: list[TaskNode],
        requirements: RequirementsSpec,
    ) -> AgentSpec:
        agent_id = str(blueprint.get("agent_id") or f"agent_{assigned_tasks[0].task_id}")
        return self._build_agent_spec(
            agent_id=agent_id,
            assigned_tasks=assigned_tasks,
            blueprint=blueprint,
            requirements=requirements,
            available_tools=set(self.tool_registry.available_tool_names()),
        )

    def _build_agent_spec(
        self,
        *,
        agent_id: str,
        assigned_tasks: list[TaskNode],
        blueprint: dict[str, Any],
        requirements: RequirementsSpec,
        available_tools: set[str],
    ) -> AgentSpec:
        name = str(blueprint.get("name") or f"Specialist ({agent_id})")
        role = str(blueprint.get("role") or "Specialized Development Subagent")
        responsibilities = list(blueprint.get("responsibilities") or [t.name for t in assigned_tasks])

        # Aggregate capabilities and highest complexity across assigned tasks
        caps_set: set[str] = set(blueprint.get("required_capabilities") or [])
        max_complexity = TaskComplexity.LOW
        owned_paths: list[str] = []
        deliverables: list[str] = []
        criteria: list[str] = []
        needs_cmd = bool(blueprint.get("allow_command_execution", False))

        for task in assigned_tasks:
            caps_set.update(task.required_capabilities)
            if COMPLEXITY_ORDER[task.estimated_complexity] > COMPLEXITY_ORDER[max_complexity]:
                max_complexity = task.estimated_complexity
            owned_paths.extend(task.owned_paths)
            deliverables.extend(task.expected_outputs)
            criteria.extend(task.acceptance_criteria)
            if task.verification_commands:
                needs_cmd = True

        # Filter allowed tools strictly against registered tools (BR-08)
        requested_tools = list(
            blueprint.get("allowed_tools") or ["read_file", "write_file", "list_files", "search_files"]
        )
        if needs_cmd and "run_command" not in requested_tools:
            requested_tools.append("run_command")
        allowed_tools = [t for t in dict.fromkeys(requested_tools) if t in available_tools]
        allow_cmd = "run_command" in allowed_tools and (
            needs_cmd or bool(blueprint.get("allow_command_execution", True))
        )

        # Scope write permissions to owned_paths (fallback to '**' only if no owned_paths declared)
        unique_write_paths = list(dict.fromkeys(owned_paths)) or ["**"]

        # Reserve the high-tier Planner model for planning; execute workers on medium/fast models
        worker_complexity = (
            TaskComplexity.MEDIUM if max_complexity == TaskComplexity.HIGH else max_complexity
        )
        model_cfg = self.model_router.select_model(
            complexity=worker_complexity,
            required_capabilities=sorted(caps_set),
            require_tool_calling=True,
        )

        system_prompt = self._render_system_prompt(
            name=name,
            role=role,
            responsibilities=responsibilities,
            requirements=requirements,
            allowed_tools=allowed_tools,
            write_paths=unique_write_paths,
        )

        constraints = ExecutionConstraints(
            max_steps=self.execution_policy.default_max_agent_steps,
            timeout_seconds=self.execution_policy.default_task_timeout_seconds,
            max_total_tokens=self.execution_policy.default_max_tokens_per_task,
            max_retries=self.execution_policy.default_max_retries,
        )

        return AgentSpec(
            agent_id=agent_id,
            name=name,
            assigned_task_ids=[t.task_id for t in assigned_tasks],
            role=role,
            responsibilities=responsibilities,
            system_prompt=system_prompt,
            required_capabilities=sorted(caps_set),
            model_config_spec=model_cfg,
            allowed_tools=allowed_tools,
            workspace_permissions=WorkspacePermission(
                read_paths=["**"],
                write_paths=unique_write_paths,
                allow_command_execution=allow_cmd,
            ),
            expected_deliverables=list(dict.fromkeys(deliverables)),
            acceptance_criteria=list(dict.fromkeys(criteria)),
            constraints=constraints,
        )

    @staticmethod
    def _render_system_prompt(
        *,
        name: str,
        role: str,
        responsibilities: list[str],
        requirements: RequirementsSpec,
        allowed_tools: list[str],
        write_paths: list[str],
    ) -> str:
        resp_lines = "\n".join(f"- {r}" for r in responsibilities)
        tech_stack = ", ".join(requirements.tech_stack) or "As specified in requirements"
        return (
            f"You are {name}, a dynamically generated specialized subagent.\n"
            f"Role: {role}\n\n"
            f"Project Summary: {requirements.project_summary}\n"
            f"Tech Stack: {tech_stack}\n\n"
            f"Responsibilities:\n{resp_lines}\n\n"
            f"Authorized Tools: {', '.join(allowed_tools)}\n"
            f"Authorized Write Paths: {', '.join(write_paths)}\n\n"
            "Instructions:\n"
            "1. Call list_files at most ONCE at the beginning if you need to inspect existing files. Never repeat identical list_files or read_file calls.\n"
            "2. Implement clean, complete, production-quality code matching every acceptance criterion.\n"
            "3. Only write files within your authorized write paths.\n"
            "4. As soon as all expected output files are written (and verified if commands are specified), stop calling tools immediately and return a concise final summary."
        )
