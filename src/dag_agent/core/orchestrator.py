"""End-to-end Orchestrator coordinating all Dynamic DAG Coding Agent subsystems (Workflow 1)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from dag_agent.agents.generator import SubagentGenerator
from dag_agent.agents.integrator import IntegrationEngine
from dag_agent.agents.planner import PlannerAgent
from dag_agent.agents.runtime import AgentRuntime
from dag_agent.agents.verifier import VerificationEngine
from dag_agent.config import (
    AppSettings,
    ModelsRegistryConfig,
    PoliciesConfig,
    load_models_config,
    load_policies_config,
)
from dag_agent.core.dag_engine import DAGEngine
from dag_agent.core.scheduler import DAGScheduler
from dag_agent.llm import LiteLLMClient, LLMClient, ModelRouter
from dag_agent.schemas import (
    ClarificationQuestion,
    EventType,
    ExecutionEvent,
    FinalReport,
    ProjectRequest,
    TaskStatus,
)
from dag_agent.storage import TraceStore, compute_kpis
from dag_agent.tools import ApprovalManager, ApprovalRequest, ToolRegistry
from dag_agent.workspace import WorkspaceManager

ClarificationCallback = Callable[[list[ClarificationQuestion]], Awaitable[dict[str, str]]]


class Orchestrator:
    """Top-level controller that executes a ProjectRequest from natural language to FinalReport."""

    def __init__(
        self,
        *,
        settings: AppSettings | None = None,
        models_config: ModelsRegistryConfig | None = None,
        policies_config: PoliciesConfig | None = None,
        llm_client: LLMClient | None = None,
        trace_store: TraceStore | None = None,
        auto_approve: bool = False,
        on_approval_request: Callable[[ApprovalRequest], Awaitable[bool]] | None = None,
        on_clarification: ClarificationCallback | None = None,
    ) -> None:
        self.settings = settings or AppSettings()
        self.models_config = models_config or load_models_config(self.settings.configs_dir)
        self.policies = policies_config or load_policies_config(self.settings.configs_dir)
        self.llm_client: LLMClient = llm_client or LiteLLMClient(self.models_config)
        self.model_router = ModelRouter(self.models_config)
        self.tool_registry = ToolRegistry.create_default()
        self.trace_store = trace_store or TraceStore(self.settings.runs_dir)
        self.approval_manager = ApprovalManager(
            self.policies.security,
            auto_approve=auto_approve,
            on_request=on_approval_request,
        )
        self.on_clarification = on_clarification
        self._subscribers: list[asyncio.Queue[ExecutionEvent]] = []

    def subscribe(self) -> asyncio.Queue[ExecutionEvent]:
        queue: asyncio.Queue[ExecutionEvent] = asyncio.Queue()
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[ExecutionEvent]) -> None:
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    async def emit_event(self, event: ExecutionEvent) -> None:
        await self.trace_store.append_event(event)
        for q in list(self._subscribers):
            await q.put(event)

    async def run_project(self, request: ProjectRequest) -> FinalReport:
        wall_start = time.perf_counter()

        workspace_path = (
            Path(request.target_workspace)
            if request.target_workspace
            else self.settings.runs_dir / request.run_id / "workspace"
        )
        workspace_manager = WorkspaceManager(workspace_path)
        workspace_manager.initialize()

        await self.trace_store.create_run(
            request, workspace_path=str(workspace_manager.workspace_root), status="running"
        )
        await self.emit_event(
            ExecutionEvent(
                run_id=request.run_id,
                event_type=EventType.RUN_STARTED,
                message=f"Started run '{request.run_id}' for project '{request.project_name}'",
                payload={"workspace": str(workspace_manager.workspace_root)},
            )
        )

        planner = PlannerAgent(self.llm_client, self.model_router)
        generator = SubagentGenerator(
            self.model_router, self.tool_registry, self.policies.execution
        )

        try:
            # 1. Analyze requirements (FR-02)
            requirements = await planner.analyze_requirements(request)
            if requirements.has_blocking_questions and self.on_clarification:
                blocking = [q for q in requirements.missing_information if q.blocking and not q.answer]
                await self.emit_event(
                    ExecutionEvent(
                        run_id=request.run_id,
                        event_type=EventType.CLARIFICATION_REQUESTED,
                        message=f"Requesting clarification for {len(blocking)} blocking question(s)",
                        payload={"questions": [q.model_dump() for q in blocking]},
                    )
                )
                answers = await self.on_clarification(blocking)
                for q in blocking:
                    if q.id in answers:
                        q.answer = answers[q.id]
                request.additional_context["clarifications"] = answers
                await self.emit_event(
                    ExecutionEvent(
                        run_id=request.run_id,
                        event_type=EventType.CLARIFICATION_RECEIVED,
                        message="Clarification answers received.",
                    )
                )

            self.trace_store.save_requirements(request.run_id, requirements)
            await self.emit_event(
                ExecutionEvent(
                    run_id=request.run_id,
                    event_type=EventType.REQUIREMENTS_ANALYZED,
                    message=requirements.project_summary,
                    payload={"tech_stack": requirements.tech_stack},
                )
            )

            # 2. Generate & validate DAG + dynamic agent blueprints (FR-03, FR-04, FR-05)
            dag, blueprints, val_attempts, val_passes = await planner.generate_dag_and_blueprints(
                request, requirements
            )
            await self.trace_store.save_dag_version(request.run_id, dag)
            layers = DAGEngine.get_parallel_layers(dag)
            self.trace_store.write_artifact(
                request.run_id,
                "execution_plan.json",
                {"plan_id": dag.plan_id, "parallel_layers": layers, "notes": dag.notes},
            )
            await self.emit_event(
                ExecutionEvent(
                    run_id=request.run_id,
                    event_type=EventType.DAG_GENERATED,
                    message=f"Generated validated DAG with {len(dag.tasks)} task(s) across {len(layers)} parallel layer(s)",
                    payload={"task_count": len(dag.tasks), "layers": layers},
                )
            )

            # 3. Materialize specialized dynamic subagents (Section 6.3, FR-05)
            agents = generator.generate_agents(dag, requirements, blueprints)
            self.trace_store.save_agents(request.run_id, agents)
            await self.emit_event(
                ExecutionEvent(
                    run_id=request.run_id,
                    event_type=EventType.AGENTS_GENERATED,
                    message=f"Generated {len(agents)} specialized subagent(s)",
                    payload={"agents": [{"id": a.agent_id, "name": a.name, "model": a.model_config_spec.litellm_model} for a in agents]},
                )
            )

            # 4. Execute DAG with parallel scheduler, verification, integration, and recovery
            runtime = AgentRuntime(
                llm_client=self.llm_client,
                tool_registry=self.tool_registry,
                security_policy=self.policies.security,
                approval_manager=self.approval_manager,
                workspace_manager=workspace_manager,
                event_emitter=self.emit_event,
            )
            verifier = VerificationEngine()
            integrator = IntegrationEngine(workspace_manager)
            scheduler = DAGScheduler(
                execution_policy=self.policies.execution,
                runtime=runtime,
                verifier=verifier,
                integrator=integrator,
                workspace_manager=workspace_manager,
                planner=planner,
                generator=generator,
                trace_store=self.trace_store,
                event_emitter=self.emit_event,
            )

            outcome = await scheduler.execute_dag(
                run_id=request.run_id,
                dag=dag,
                agents=agents,
                requirements=requirements,
            )
            await self.trace_store.save_dag_version(request.run_id, outcome.dag)

            # 5. Compute KPIs & produce FinalReport (FR-16, Section 12)
            wall_time = time.perf_counter() - wall_start
            kpis = compute_kpis(
                dag=outcome.dag,
                task_runs=outcome.task_runs,
                verifications=outcome.verifications,
                integrations=outcome.integrations,
                wall_time_seconds=wall_time,
                dag_validation_attempts=val_attempts + outcome.dag_validation_attempts,
                dag_validation_passes=val_passes + outcome.dag_validation_passes,
            )

            completed = [t.task_id for t in outcome.dag.tasks if t.status == TaskStatus.COMPLETED]
            failed = [t.task_id for t in outcome.dag.tasks if t.status == TaskStatus.FAILED]
            blocked = [t.task_id for t in outcome.dag.tasks if t.status == TaskStatus.BLOCKED]
            deliverables = sorted(
                {f for integ in outcome.integrations if integ.merged for f in integ.modified_files}
            )
            run_status = "completed" if not failed and not blocked else "partial_failure"

            limitations: list[str] = []
            if failed:
                limitations.append(f"{len(failed)} task(s) failed: {', '.join(failed)}")
            if blocked:
                limitations.append(f"{len(blocked)} task(s) remained blocked: {', '.join(blocked)}")

            report = FinalReport(
                run_id=request.run_id,
                project_name=request.project_name,
                workspace_path=str(workspace_manager.workspace_root),
                status=run_status,
                project_summary=requirements.project_summary,
                deliverables=deliverables,
                completed_tasks=completed,
                failed_tasks=failed,
                blocked_tasks=blocked,
                test_results=outcome.verifications,
                integration_results=outcome.integrations,
                kpis=kpis,
                limitations=limitations,
            )

            self.trace_store.save_final_report(request.run_id, report)
            await self.trace_store.update_run_status(request.run_id, run_status)
            await self.emit_event(
                ExecutionEvent(
                    run_id=request.run_id,
                    event_type=EventType.RUN_COMPLETED,
                    message=f"Run finished with status '{run_status}' ({len(completed)}/{len(outcome.dag.tasks)} tasks completed)",
                    payload={"status": run_status, "kpis": kpis.model_dump()},
                )
            )
            return report

        except Exception as exc:
            await self.trace_store.update_run_status(request.run_id, "failed")
            await self.emit_event(
                ExecutionEvent(
                    run_id=request.run_id,
                    event_type=EventType.RUN_FAILED,
                    message=f"Run failed with error: {exc}",
                )
            )
            raise
