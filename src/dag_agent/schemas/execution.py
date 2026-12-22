"""Execution tracking, verification, integration, trace, and KPI schemas (FR-09..16)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from dag_agent.schemas.dag import TaskStatus


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class EventType(str, Enum):
    RUN_STARTED = "run_started"
    REQUIREMENTS_ANALYZED = "requirements_analyzed"
    CLARIFICATION_REQUESTED = "clarification_requested"
    CLARIFICATION_RECEIVED = "clarification_received"
    DAG_GENERATED = "dag_generated"
    DAG_VALIDATED = "dag_validated"
    DAG_MUTATED = "dag_mutated"
    AGENTS_GENERATED = "agents_generated"
    TASK_DISPATCHED = "task_dispatched"
    TOOL_CALLED = "tool_called"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_DECIDED = "approval_decided"
    TASK_EXECUTED = "task_executed"
    TASK_VERIFIED = "task_verified"
    TASK_INTEGRATED = "task_integrated"
    TASK_FAILED = "task_failed"
    TASK_RETRIED = "task_retried"
    REPLAN_TRIGGERED = "replan_triggered"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"


class ExecutionEvent(BaseModel):
    """Structured event emitted into the trace store and WebSocket stream (FR-15)."""

    event_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    run_id: str
    timestamp: datetime = Field(default_factory=utc_now)
    event_type: EventType
    task_id: str | None = None
    agent_id: str | None = None
    message: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


class ToolCallRecord(BaseModel):
    """Trace record of a single tool invocation (FR-09)."""

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    success: bool
    output_preview: str = ""
    error: str | None = None
    duration_ms: float = 0.0
    timestamp: datetime = Field(default_factory=utc_now)


class VerificationCheck(BaseModel):
    """Individual check within task verification (FR-12)."""

    name: str
    passed: bool
    details: str = ""
    command: str | None = None


class VerificationResult(BaseModel):
    """Aggregated verification result for a task (FR-12, BR-10)."""

    task_id: str
    passed: bool
    checks: list[VerificationCheck] = Field(default_factory=list)
    summary: str = ""
    verified_at: datetime = Field(default_factory=utc_now)


class IntegrationResult(BaseModel):
    """Result of merging a verified task worktree into main (FR-13, BR-10)."""

    task_id: str
    branch_name: str
    merged: bool
    commit_sha: str | None = None
    modified_files: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    error: str | None = None
    integrated_at: datetime = Field(default_factory=utc_now)


class TaskRunRecord(BaseModel):
    """Full execution record for a single task attempt (FR-09)."""

    run_id: str
    task_id: str
    agent_id: str
    attempt: int = 1
    status: TaskStatus = TaskStatus.RUNNING
    started_at: datetime = Field(default_factory=utc_now)
    ended_at: datetime | None = None
    worktree_path: str | None = None
    branch_name: str | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    generated_files: list[str] = Field(default_factory=list)
    summary: str = ""
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    verification: VerificationResult | None = None
    integration: IntegrationResult | None = None

    @property
    def duration_seconds(self) -> float:
        if not self.ended_at:
            return 0.0
        return max(0.0, (self.ended_at - self.started_at).total_seconds())


class KPIReport(BaseModel):
    """Quantitative metrics defined in Section 12 of the BRD."""

    dag_validity_rate: float = 1.0
    task_completion_rate: float = 0.0
    parallelization_speedup: float = 1.0
    recovery_success_rate: float = 0.0
    test_pass_rate: float = 0.0
    integration_success_rate: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_estimated_cost_usd: float = 0.0
    total_wall_time_seconds: float = 0.0
    total_task_cpu_time_seconds: float = 0.0


class FinalReport(BaseModel):
    """Final user-facing delivery report (FR-16)."""

    run_id: str
    project_name: str
    workspace_path: str
    status: str
    project_summary: str
    deliverables: list[str] = Field(default_factory=list)
    completed_tasks: list[str] = Field(default_factory=list)
    failed_tasks: list[str] = Field(default_factory=list)
    blocked_tasks: list[str] = Field(default_factory=list)
    test_results: list[VerificationResult] = Field(default_factory=list)
    integration_results: list[IntegrationResult] = Field(default_factory=list)
    kpis: KPIReport = Field(default_factory=KPIReport)
    limitations: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=utc_now)
