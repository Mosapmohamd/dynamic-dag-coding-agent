"""KPI calculation aligned with Section 12 of the BRD."""

from __future__ import annotations

from dag_agent.schemas import (
    DAGPlan,
    IntegrationResult,
    KPIReport,
    TaskRunRecord,
    TaskStatus,
    VerificationResult,
)


def compute_kpis(
    dag: DAGPlan,
    task_runs: list[TaskRunRecord],
    verifications: list[VerificationResult],
    integrations: list[IntegrationResult],
    wall_time_seconds: float,
    dag_validation_attempts: int = 1,
    dag_validation_passes: int = 1,
) -> KPIReport:
    """Compute Section 12 KPIs from run artifacts."""
    total_tasks = len(dag.tasks)
    completed_tasks = sum(1 for t in dag.tasks if t.status == TaskStatus.COMPLETED)
    task_completion_rate = (completed_tasks / total_tasks) if total_tasks > 0 else 0.0

    dag_validity_rate = (
        dag_validation_passes / dag_validation_attempts if dag_validation_attempts > 0 else 1.0
    )

    total_cpu_time = sum(r.duration_seconds for r in task_runs)
    parallelization_speedup = (
        total_cpu_time / wall_time_seconds if wall_time_seconds > 0 and total_cpu_time > 0 else 1.0
    )

    # Recovery success: tasks that failed on an earlier attempt and later succeeded
    attempts_by_task: dict[str, list[TaskRunRecord]] = {}
    for rec in task_runs:
        attempts_by_task.setdefault(rec.task_id, []).append(rec)

    failed_at_least_once = 0
    recovered = 0
    for task_id, records in attempts_by_task.items():
        had_failure = any(r.status == TaskStatus.FAILED for r in records)
        if had_failure:
            failed_at_least_once += 1
            if records[-1].status == TaskStatus.COMPLETED:
                recovered += 1
    recovery_success_rate = (recovered / failed_at_least_once) if failed_at_least_once > 0 else 1.0

    total_checks = sum(len(v.checks) for v in verifications)
    passed_checks = sum(sum(1 for c in v.checks if c.passed) for v in verifications)
    test_pass_rate = (passed_checks / total_checks) if total_checks > 0 else 0.0

    total_integrations = len(integrations)
    passed_integrations = sum(1 for i in integrations if i.merged)
    integration_success_rate = (
        passed_integrations / total_integrations if total_integrations > 0 else 0.0
    )

    total_prompt_tokens = sum(r.prompt_tokens for r in task_runs)
    total_completion_tokens = sum(r.completion_tokens for r in task_runs)
    total_cost = sum(r.estimated_cost_usd for r in task_runs)

    return KPIReport(
        dag_validity_rate=dag_validity_rate,
        task_completion_rate=task_completion_rate,
        parallelization_speedup=round(parallelization_speedup, 3),
        recovery_success_rate=recovery_success_rate,
        test_pass_rate=test_pass_rate,
        integration_success_rate=integration_success_rate,
        total_prompt_tokens=total_prompt_tokens,
        total_completion_tokens=total_completion_tokens,
        total_estimated_cost_usd=round(total_cost, 6),
        total_wall_time_seconds=round(wall_time_seconds, 3),
        total_task_cpu_time_seconds=round(total_cpu_time, 3),
    )
