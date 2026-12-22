"""Phase 1 unit tests: configuration, Pydantic schemas, TraceStore, and KPIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from dag_agent.config import load_models_config, load_policies_config
from dag_agent.schemas import (
    AgentSpec,
    ClarificationQuestion,
    DAGEdge,
    DAGPlan,
    EventType,
    ExecutionEvent,
    FinalReport,
    IntegrationResult,
    ModelConfig,
    ProjectRequest,
    RequirementsSpec,
    TaskNode,
    TaskRunRecord,
    TaskStatus,
    VerificationCheck,
    VerificationResult,
)
from dag_agent.storage import TraceStore, compute_kpis


def test_load_configs() -> None:
    models_cfg = load_models_config(Path("configs"))
    assert models_cfg.default_provider == "groq"
    assert any(m.provider == "groq" and m.enabled for m in models_cfg.models)

    policies_cfg = load_policies_config(Path("configs"))
    assert policies_cfg.execution.max_concurrent_workers >= 1
    assert policies_cfg.security.require_approval_for_sensitive_commands is True


def test_task_node_requires_acceptance_criteria() -> None:
    with pytest.raises(ValidationError):
        TaskNode(
            task_id="t1",
            name="Invalid Task",
            description="Missing acceptance criteria violates BR-03",
            acceptance_criteria=[],
        )


def test_requirements_blocking_questions() -> None:
    req = RequirementsSpec(
        project_summary="Build API",
        missing_information=[
            ClarificationQuestion(
                question="Which database?",
                reason="Schema depends on DB engine",
                blocking=True,
            )
        ],
    )
    assert req.has_blocking_questions is True
    req.missing_information[0].answer = "PostgreSQL"
    assert req.has_blocking_questions is False


@pytest.mark.asyncio
async def test_trace_store_and_kpis(tmp_path: Path) -> None:
    store = TraceStore(tmp_path / "runs")
    request = ProjectRequest(prompt="Build a REST API", project_name="demo-api")
    await store.create_run(request, workspace_path=str(tmp_path / "ws"))

    dag = DAGPlan(
        plan_id="plan-1",
        version=1,
        tasks=[
            TaskNode(
                task_id="t1",
                name="Init project",
                description="Create scaffolding",
                acceptance_criteria=["pyproject.toml exists"],
                assigned_agent_id="agent-1",
                status=TaskStatus.COMPLETED,
            ),
            TaskNode(
                task_id="t2",
                name="Build endpoint",
                description="Add /health",
                acceptance_criteria=["GET /health returns 200"],
                dependencies=["t1"],
                assigned_agent_id="agent-1",
                status=TaskStatus.COMPLETED,
            ),
        ],
        edges=[DAGEdge(source="t1", target="t2")],
    )
    await store.save_dag_version(request.run_id, dag)

    loaded_dag = await store.get_latest_dag(request.run_id)
    assert loaded_dag is not None
    assert len(loaded_dag.tasks) == 2

    event = ExecutionEvent(
        run_id=request.run_id,
        event_type=EventType.DAG_GENERATED,
        message="Generated initial DAG",
        payload={"task_count": 2},
    )
    await store.append_event(event)
    events = await store.get_events(request.run_id)
    assert len(events) == 1
    assert events[0].event_type == EventType.DAG_GENERATED
    assert (store.run_dir(request.run_id) / "trace.jsonl").exists()

    now = datetime.now(timezone.utc)
    rec1_fail = TaskRunRecord(
        run_id=request.run_id,
        task_id="t1",
        agent_id="agent-1",
        attempt=1,
        status=TaskStatus.FAILED,
        started_at=now,
        ended_at=now + timedelta(seconds=2),
        prompt_tokens=100,
        completion_tokens=50,
    )
    rec1_ok = TaskRunRecord(
        run_id=request.run_id,
        task_id="t1",
        agent_id="agent-1",
        attempt=2,
        status=TaskStatus.COMPLETED,
        started_at=now + timedelta(seconds=2),
        ended_at=now + timedelta(seconds=5),
        prompt_tokens=120,
        completion_tokens=80,
    )
    rec2_ok = TaskRunRecord(
        run_id=request.run_id,
        task_id="t2",
        agent_id="agent-1",
        attempt=1,
        status=TaskStatus.COMPLETED,
        started_at=now + timedelta(seconds=5),
        ended_at=now + timedelta(seconds=9),
        prompt_tokens=150,
        completion_tokens=100,
    )
    for rec in (rec1_fail, rec1_ok, rec2_ok):
        await store.save_task_run(rec)

    verifications = [
        VerificationResult(
            task_id="t1",
            passed=True,
            checks=[VerificationCheck(name="file_exists", passed=True)],
        ),
        VerificationResult(
            task_id="t2",
            passed=True,
            checks=[VerificationCheck(name="pytest", passed=True)],
        ),
    ]
    integrations = [
        IntegrationResult(task_id="t1", branch_name="task/t1", merged=True, commit_sha="abc123"),
        IntegrationResult(task_id="t2", branch_name="task/t2", merged=True, commit_sha="def456"),
    ]
    kpis = compute_kpis(
        dag=dag,
        task_runs=[rec1_fail, rec1_ok, rec2_ok],
        verifications=verifications,
        integrations=integrations,
        wall_time_seconds=6.0,
    )
    assert kpis.task_completion_rate == 1.0
    assert kpis.recovery_success_rate == 1.0
    assert kpis.test_pass_rate == 1.0
    assert kpis.integration_success_rate == 1.0
    assert kpis.total_prompt_tokens == 370

    agent = AgentSpec(
        agent_id="agent-1",
        name="Scaffold Agent",
        assigned_task_ids=["t1", "t2"],
        role="Backend scaffolding",
        system_prompt="Build clean FastAPI code.",
        model_config_spec=ModelConfig(
            model_id="groq-llama-70b",
            litellm_model="groq/llama-3.3-70b-versatile",
        ),
        allowed_tools=["read_file", "write_file"],
    )
    agents_path = store.save_agents(request.run_id, [agent])
    assert agents_path.exists()

    report = FinalReport(
        run_id=request.run_id,
        project_name="demo-api",
        workspace_path=str(tmp_path / "ws"),
        status="completed",
        project_summary="Built demo API",
        completed_tasks=["t1", "t2"],
        kpis=kpis,
    )
    md_path = store.save_final_report(request.run_id, report)
    assert md_path.exists()
    assert "Final Delivery Report: demo-api" in md_path.read_text(encoding="utf-8")
