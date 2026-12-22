"""Phase 2 unit tests: DAGEngine validation/mutation and WorkspaceManager Git worktrees."""

from __future__ import annotations

from pathlib import Path

import pytest

from dag_agent.core import DAGEngine, DAGValidationError
from dag_agent.schemas import (
    DAGEdge,
    DAGMutation,
    DAGMutationOp,
    DAGPlan,
    TaskNode,
    TaskStatus,
)
from dag_agent.workspace import WorkspaceManager


def _make_task(
    task_id: str,
    deps: list[str] | None = None,
    agent_id: str | None = "agent-1",
    priority: int = 5,
    status: TaskStatus = TaskStatus.PENDING,
    owned_paths: list[str] | None = None,
) -> TaskNode:
    return TaskNode(
        task_id=task_id,
        name=f"Task {task_id}",
        description=f"Do {task_id}",
        acceptance_criteria=[f"{task_id} succeeds"],
        dependencies=deps or [],
        assigned_agent_id=agent_id,
        priority=priority,
        status=status,
        owned_paths=owned_paths or [],
    )


def test_dag_validation_rejects_cycles_and_missing_deps() -> None:
    cyclic = DAGPlan(
        plan_id="p1",
        tasks=[_make_task("a", deps=["b"]), _make_task("b", deps=["a"])],
    )
    with pytest.raises(DAGValidationError, match="Circular dependency"):
        DAGEngine.validate(cyclic)

    missing_dep = DAGPlan(
        plan_id="p2",
        tasks=[_make_task("a", deps=["nonexistent"])],
    )
    with pytest.raises(DAGValidationError, match="unknown dependency"):
        DAGEngine.validate(missing_dep)

    missing_agent = DAGPlan(
        plan_id="p3",
        tasks=[_make_task("a", agent_id=None)],
    )
    with pytest.raises(DAGValidationError, match="assigned_agent_id"):
        DAGEngine.validate(missing_agent, require_assigned_agents=True)


def test_dag_parallel_layers_ready_and_blocking() -> None:
    dag = DAGPlan(
        plan_id="p-layers",
        tasks=[
            _make_task("init", priority=10),
            _make_task("backend", deps=["init"], priority=8, owned_paths=["backend/**"]),
            _make_task("frontend", deps=["init"], priority=6, owned_paths=["frontend/**"]),
            _make_task("e2e", deps=["backend", "frontend"], priority=5),
        ],
    )
    DAGEngine.sync_edges(dag)
    warnings = DAGEngine.validate(dag)
    assert warnings == []

    layers = DAGEngine.get_parallel_layers(dag)
    assert layers == [["init"], ["backend", "frontend"], ["e2e"]]

    ready = DAGEngine.get_ready_tasks(dag)
    assert [t.task_id for t in ready] == ["init"]

    dag.get_task("init").status = TaskStatus.COMPLETED  # type: ignore[union-attr]
    ready = DAGEngine.get_ready_tasks(dag)
    assert [t.task_id for t in ready] == ["backend", "frontend"]

    # Failure in backend must block e2e without blocking frontend
    dag.get_task("backend").status = TaskStatus.FAILED  # type: ignore[union-attr]
    blocked = DAGEngine.propagate_blocked(dag)
    assert blocked == ["e2e"]
    assert dag.get_task("frontend").status == TaskStatus.READY  # type: ignore[union-attr]


def test_dag_mutation_split_preserves_completed_and_rewires() -> None:
    dag = DAGPlan(
        plan_id="p-mut",
        version=1,
        tasks=[
            _make_task("init", status=TaskStatus.COMPLETED),
            _make_task("api", deps=["init"], status=TaskStatus.FAILED),
            _make_task("tests", deps=["api"], status=TaskStatus.BLOCKED),
        ],
        edges=[DAGEdge(source="init", target="api"), DAGEdge(source="api", target="tests")],
    )

    mutation = DAGMutation(
        op=DAGMutationOp.SPLIT_TASK,
        reason="Split complex API task into models and routes",
        target_task_id="api",
        new_tasks=[
            _make_task("api_models", deps=["init"]),
            _make_task("api_routes", deps=["api_models"]),
        ],
    )
    dag_v2 = DAGEngine.apply_mutation(dag, mutation)
    assert dag_v2.version == 2
    assert dag_v2.get_task("init").status == TaskStatus.COMPLETED  # type: ignore[union-attr]
    assert dag_v2.get_task("api") is None
    tests_task = dag_v2.get_task("tests")
    assert tests_task is not None
    assert tests_task.dependencies == ["api_routes"]
    assert tests_task.status == TaskStatus.PENDING

    # Attempting to remove a completed task without invalidate_completed must fail
    bad_mut = DAGMutation(
        op=DAGMutationOp.REMOVE_TASK,
        reason="Try removing completed task",
        target_task_id="init",
    )
    with pytest.raises(DAGValidationError, match="completed task"):
        DAGEngine.apply_mutation(dag_v2, bad_mut)


@pytest.mark.asyncio
async def test_workspace_manager_parallel_worktrees_and_conflict(tmp_path: Path) -> None:
    ws = WorkspaceManager(tmp_path / "project")
    ws.initialize()

    # Path traversal protection (BR-09)
    wt1, branch1 = ws.create_task_worktree("task-a", attempt=1)
    wt2, branch2 = ws.create_task_worktree("task-b", attempt=1)

    with pytest.raises(PermissionError):
        ws.resolve_safe_path(wt1, "../../outside.txt")

    # Parallel non-conflicting edits
    (wt1 / "backend.py").write_text("print('backend')\n", encoding="utf-8")
    (wt2 / "frontend.ts").write_text("console.log('frontend')\n", encoding="utf-8")

    res1 = await ws.merge_task_branch("task-a", branch1, wt1)
    res2 = await ws.merge_task_branch("task-b", branch2, wt2)
    assert res1.merged is True
    assert res2.merged is True
    assert (ws.workspace_root / "backend.py").exists()
    assert (ws.workspace_root / "frontend.ts").exists()

    ws.cleanup_worktree(wt1, branch_name=branch1, delete_branch=True)
    ws.cleanup_worktree(wt2, branch_name=branch2, delete_branch=True)

    # Now test merge conflict detection and clean abort (BR-10)
    wt3, branch3 = ws.create_task_worktree("task-c", attempt=1)
    wt4, branch4 = ws.create_task_worktree("task-d", attempt=1)
    (wt3 / "backend.py").write_text("print('version C')\n", encoding="utf-8")
    (wt4 / "backend.py").write_text("print('version D')\n", encoding="utf-8")

    res3 = await ws.merge_task_branch("task-c", branch3, wt3)
    assert res3.merged is True

    res4 = await ws.merge_task_branch("task-d", branch4, wt4)
    assert res4.merged is False
    assert "backend.py" in res4.conflicts
    # Main must still have version C cleanly
    assert (ws.workspace_root / "backend.py").read_text(encoding="utf-8") == "print('version C')\n"
