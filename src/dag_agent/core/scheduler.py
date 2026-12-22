"""Async parallel DAG Scheduler with verification, integration, retries, and Planner replanning."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from dag_agent.agents.generator import SubagentGenerator
from dag_agent.agents.integrator import IntegrationEngine
from dag_agent.agents.planner import PlannerAgent
from dag_agent.agents.runtime import AgentRuntime
from dag_agent.agents.verifier import VerificationEngine
from dag_agent.config import ExecutionPolicy
from dag_agent.core.dag_engine import DAGEngine, DAGValidationError
from dag_agent.schemas import (
    AgentSpec,
    DAGPlan,
    EventType,
    ExecutionEvent,
    IntegrationResult,
    RequirementsSpec,
    TaskNode,
    TaskRunRecord,
    TaskStatus,
    VerificationResult,
)
from dag_agent.storage import TraceStore
from dag_agent.workspace import WorkspaceManager

EventEmitter = Callable[[ExecutionEvent], Awaitable[None]]


@dataclass
class SchedulerOutcome:
    dag: DAGPlan
    agents: dict[str, AgentSpec]
    task_runs: list[TaskRunRecord] = field(default_factory=list)
    verifications: list[VerificationResult] = field(default_factory=list)
    integrations: list[IntegrationResult] = field(default_factory=list)
    replan_count: int = 0
    dag_validation_attempts: int = 0
    dag_validation_passes: int = 0


class DAGScheduler:
    """Coordinates parallel task dispatch, verification, integration, retries, and DAG repair."""

    def __init__(
        self,
        *,
        execution_policy: ExecutionPolicy,
        runtime: AgentRuntime,
        verifier: VerificationEngine,
        integrator: IntegrationEngine,
        workspace_manager: WorkspaceManager,
        planner: PlannerAgent,
        generator: SubagentGenerator,
        trace_store: TraceStore,
        event_emitter: EventEmitter,
    ) -> None:
        self.policy = execution_policy
        self.runtime = runtime
        self.verifier = verifier
        self.integrator = integrator
        self.workspace_manager = workspace_manager
        self.planner = planner
        self.generator = generator
        self.trace_store = trace_store
        self.emit = event_emitter

    async def execute_dag(
        self,
        *,
        run_id: str,
        dag: DAGPlan,
        agents: list[AgentSpec],
        requirements: RequirementsSpec,
    ) -> SchedulerOutcome:
        agent_map: dict[str, AgentSpec] = {a.agent_id: a for a in agents}
        outcome = SchedulerOutcome(dag=dag, agents=agent_map)
        semaphore = asyncio.Semaphore(max(1, self.policy.max_concurrent_workers))

        prior_errors: dict[str, str] = {}
        active_tasks: dict[str, asyncio.Task[tuple[str, bool, str | None]]] = {}

        while True:
            # Dispatch all newly ready tasks that are not already running
            ready = DAGEngine.get_ready_tasks(outcome.dag)
            for task in ready:
                if task.task_id in active_tasks:
                    continue
                task.status = TaskStatus.RUNNING
                coro = self._run_single_task(
                    run_id=run_id,
                    task=task,
                    agent_map=agent_map,
                    semaphore=semaphore,
                    prior_error=prior_errors.get(task.task_id),
                    outcome=outcome,
                )
                active_tasks[task.task_id] = asyncio.create_task(coro)

            if not active_tasks:
                # No active tasks and no ready tasks -> we are done
                break

            done, _ = await asyncio.wait(
                active_tasks.values(), return_when=asyncio.FIRST_COMPLETED
            )

            for finished in done:
                task_id, succeeded, failure_msg = finished.result()
                active_tasks.pop(task_id, None)

                task = outcome.dag.get_task(task_id)
                if task is None:
                    continue

                if succeeded:
                    task.status = TaskStatus.COMPLETED
                    prior_errors.pop(task_id, None)
                    continue

                # Handle failure (Workflow 3: retry -> replan -> block)
                err_text = failure_msg or "Unknown task failure"
                prior_errors[task_id] = err_text
                max_retries = (
                    task.max_retries
                    if task.max_retries is not None
                    else self.policy.default_max_retries
                )

                if task.retry_count < max_retries:
                    task.retry_count += 1
                    task.status = TaskStatus.PENDING
                    await self.emit(
                        ExecutionEvent(
                            run_id=run_id,
                            event_type=EventType.TASK_RETRIED,
                            task_id=task_id,
                            agent_id=task.assigned_agent_id,
                            message=f"Retrying task '{task_id}' (attempt {task.retry_count + 1}/{max_retries + 1})",
                            payload={"error": err_text, "retry_count": task.retry_count},
                        )
                    )
                    if self.policy.retry_backoff_seconds > 0:
                        await asyncio.sleep(self.policy.retry_backoff_seconds)
                    continue

                # Retries exhausted -> try Planner-driven DAG repair/replanning (FR-11)
                task.status = TaskStatus.FAILED
                await self.emit(
                    ExecutionEvent(
                        run_id=run_id,
                        event_type=EventType.TASK_FAILED,
                        task_id=task_id,
                        agent_id=task.assigned_agent_id,
                        message=f"Task '{task_id}' failed after retries: {err_text}",
                        payload={"error": err_text},
                    )
                )

                replanned = False
                if outcome.replan_count < self.policy.max_replan_attempts:
                    replanned = await self._attempt_replan(
                        run_id=run_id,
                        failed_task=task,
                        failure_context=err_text,
                        requirements=requirements,
                        outcome=outcome,
                    )

                if not replanned:
                    blocked_ids = DAGEngine.propagate_blocked(outcome.dag)
                    if blocked_ids:
                        await self.emit(
                            ExecutionEvent(
                                run_id=run_id,
                                event_type=EventType.TASK_FAILED,
                                task_id=task_id,
                                message=f"Blocked downstream tasks due to '{task_id}' failure: {blocked_ids}",
                                payload={"blocked_tasks": blocked_ids},
                            )
                        )

        return outcome

    async def _run_single_task(
        self,
        *,
        run_id: str,
        task: TaskNode,
        agent_map: dict[str, AgentSpec],
        semaphore: asyncio.Semaphore,
        prior_error: str | None,
        outcome: SchedulerOutcome,
    ) -> tuple[str, bool, str | None]:
        async with semaphore:
            agent = agent_map.get(task.assigned_agent_id or "")
            if agent is None:
                return task.task_id, False, f"Assigned agent '{task.assigned_agent_id}' not found."

            attempt = task.retry_count + 1
            wt_path, branch_name = self.workspace_manager.create_task_worktree(
                task.task_id, attempt=attempt
            )

            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.TASK_DISPATCHED,
                    task_id=task.task_id,
                    agent_id=agent.agent_id,
                    message=f"Dispatched '{task.name}' to '{agent.name}' (attempt {attempt})",
                    payload={"branch": branch_name, "model": agent.model_config_spec.litellm_model},
                )
            )

            # 1. Execute via AgentRuntime
            record = await self.runtime.execute_task(
                run_id=run_id,
                task=task,
                agent=agent,
                worktree_path=wt_path,
                branch_name=branch_name,
                attempt=attempt,
                prior_error=prior_error,
            )

            if record.status == TaskStatus.FAILED:
                await self.trace_store.save_task_run(record)
                outcome.task_runs.append(record)
                self.workspace_manager.cleanup_worktree(
                    wt_path, branch_name=branch_name, delete_branch=True
                )
                return task.task_id, False, record.error

            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.TASK_EXECUTED,
                    task_id=task.task_id,
                    agent_id=agent.agent_id,
                    message=f"Execution finished ({len(record.generated_files)} file(s) modified)",
                    payload={"files": record.generated_files},
                )
            )

            # 2. Verify output against acceptance criteria & commands (FR-12)
            task.status = TaskStatus.VERIFYING
            verification = await self.verifier.verify_task(
                task=task,
                worktree_path=wt_path,
                modified_files=record.generated_files,
            )
            record.verification = verification
            outcome.verifications.append(verification)

            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.TASK_VERIFIED,
                    task_id=task.task_id,
                    agent_id=agent.agent_id,
                    message=verification.summary,
                    payload={
                        "passed": verification.passed,
                        "checks": [c.model_dump() for c in verification.checks],
                    },
                )
            )

            if not verification.passed:
                record.status = TaskStatus.FAILED
                record.error = verification.summary
                await self.trace_store.save_task_run(record)
                outcome.task_runs.append(record)
                self.workspace_manager.cleanup_worktree(
                    wt_path, branch_name=branch_name, delete_branch=True
                )
                return task.task_id, False, verification.summary

            # 3. Integrate (merge into main) (FR-13, BR-10)
            task.status = TaskStatus.INTEGRATING
            integration = await self.integrator.integrate_task(
                task_id=task.task_id,
                branch_name=branch_name,
                worktree_path=wt_path,
            )
            record.integration = integration
            outcome.integrations.append(integration)

            if not integration.merged:
                record.status = TaskStatus.FAILED
                record.error = f"Integration failed: {integration.error}"
                await self.trace_store.save_task_run(record)
                outcome.task_runs.append(record)
                self.workspace_manager.cleanup_worktree(
                    wt_path, branch_name=branch_name, delete_branch=True
                )
                return task.task_id, False, record.error

            record.status = TaskStatus.COMPLETED
            await self.trace_store.save_task_run(record)
            outcome.task_runs.append(record)

            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.TASK_INTEGRATED,
                    task_id=task.task_id,
                    agent_id=agent.agent_id,
                    message=f"Integrated branch '{branch_name}' into main ({integration.commit_sha[:8] if integration.commit_sha else 'no-op'})",
                    payload={
                        "commit_sha": integration.commit_sha,
                        "modified_files": integration.modified_files,
                    },
                )
            )
            return task.task_id, True, None

    async def _attempt_replan(
        self,
        *,
        run_id: str,
        failed_task: TaskNode,
        failure_context: str,
        requirements: RequirementsSpec,
        outcome: SchedulerOutcome,
    ) -> bool:
        outcome.replan_count += 1
        await self.emit(
            ExecutionEvent(
                run_id=run_id,
                event_type=EventType.REPLAN_TRIGGERED,
                task_id=failed_task.task_id,
                message=f"Triggering Planner replan #{outcome.replan_count} for '{failed_task.task_id}'",
                payload={"failure_context": failure_context},
            )
        )
        try:
            mutation, new_blueprints = await self.planner.propose_replan(
                dag=outcome.dag,
                failed_task=failed_task,
                failure_context=failure_context,
                existing_agents=list(outcome.agents.values()),
            )
            outcome.dag_validation_attempts += 1
            mutated_dag = DAGEngine.apply_mutation(outcome.dag, mutation)
            outcome.dag_validation_passes += 1

            # Register any newly created agents
            for bp in new_blueprints:
                aid = str(bp.get("agent_id", ""))
                if aid and aid not in outcome.agents:
                    assigned = [t for t in mutated_dag.tasks if t.assigned_agent_id == aid]
                    if assigned:
                        outcome.agents[aid] = self.generator.build_single_agent(
                            bp, assigned, requirements
                        )

            # Ensure every task in the mutated DAG has a registered AgentSpec
            for t in mutated_dag.tasks:
                if t.assigned_agent_id and t.assigned_agent_id not in outcome.agents:
                    outcome.agents[t.assigned_agent_id] = self.generator.build_single_agent(
                        {"agent_id": t.assigned_agent_id}, [t], requirements
                    )

            outcome.dag = mutated_dag
            await self.trace_store.save_dag_version(run_id, mutated_dag)
            self.trace_store.save_agents(run_id, list(outcome.agents.values()))
            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.DAG_MUTATED,
                    task_id=failed_task.task_id,
                    message=f"Applied DAG mutation '{mutation.op.value}' (DAG v{mutated_dag.version}): {mutation.reason}",
                    payload={"version": mutated_dag.version, "op": mutation.op.value},
                )
            )
            return True
        except (DAGValidationError, ValueError, KeyError) as exc:
            await self.emit(
                ExecutionEvent(
                    run_id=run_id,
                    event_type=EventType.TASK_FAILED,
                    task_id=failed_task.task_id,
                    message=f"Replanning failed validation: {exc}",
                )
            )
            return False
