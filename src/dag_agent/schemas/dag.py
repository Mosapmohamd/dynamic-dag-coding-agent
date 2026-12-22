"""DAG task, edge, plan, and mutation schemas (FR-03, FR-04, FR-11, BR-02..06)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TaskStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    VERIFYING = "verifying"
    INTEGRATING = "integrating"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class TaskComplexity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class TaskNode(BaseModel):
    """Executable task node in the DAG (FR-03, BR-02, BR-03)."""

    task_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str
    input_requirements: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(
        default_factory=list, description="Expected file paths or deliverable identifiers"
    )
    acceptance_criteria: list[str] = Field(
        ..., min_length=1, description="Mandatory verification criteria (BR-03)"
    )
    dependencies: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    priority: int = Field(default=5, ge=1, le=10, description="Higher number = higher priority")
    estimated_complexity: TaskComplexity = TaskComplexity.MEDIUM
    assigned_agent_id: str | None = None
    owned_paths: list[str] = Field(
        default_factory=list, description="Workspace path globs owned by this task"
    )
    verification_commands: list[str] = Field(
        default_factory=list, description="Commands to verify task output (e.g. pytest, npm test)"
    )
    status: TaskStatus = TaskStatus.PENDING
    retry_count: int = 0
    max_retries: int | None = None
    timeout_seconds: int | None = None


class DAGEdge(BaseModel):
    """Directed dependency edge: source_task_id -> target_task_id."""

    source: str
    target: str
    reason: str | None = None


class DAGPlan(BaseModel):
    """Versioned Directed Acyclic Graph execution plan (FR-04)."""

    plan_id: str
    version: int = 1
    tasks: list[TaskNode] = Field(default_factory=list)
    edges: list[DAGEdge] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    notes: str | None = None

    def get_task(self, task_id: str) -> TaskNode | None:
        for task in self.tasks:
            if task.task_id == task_id:
                return task
        return None


class DAGMutationOp(str, Enum):
    ADD_TASK = "add_task"
    REMOVE_TASK = "remove_task"
    SPLIT_TASK = "split_task"
    MERGE_TASKS = "merge_tasks"
    UPDATE_DEPENDENCIES = "update_dependencies"
    REASSIGN_TASK = "reassign_task"
    REPLACE_AGENT = "replace_agent"


class DAGMutation(BaseModel):
    """Structured DAG modification emitted by the Planner during recovery/replanning (FR-11)."""

    op: DAGMutationOp
    reason: str
    target_task_id: str | None = None
    new_tasks: list[TaskNode] = Field(default_factory=list)
    remove_task_ids: list[str] = Field(default_factory=list)
    updated_dependencies: dict[str, list[str]] = Field(default_factory=dict)
    new_agent_id: str | None = None
    invalidate_completed: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
