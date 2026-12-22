"""NetworkX-backed DAG validation, scheduling helpers, and safe mutation (Section 6.4, FR-04, FR-11)."""

from __future__ import annotations

from fnmatch import fnmatch

import networkx as nx

from dag_agent.schemas import (
    DAGEdge,
    DAGMutation,
    DAGMutationOp,
    DAGPlan,
    TaskNode,
    TaskStatus,
)


class DAGValidationError(ValueError):
    """Raised when a DAG violates structural or business rules (BR-02..BR-06, BR-11)."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("DAG validation failed:\n- " + "\n- ".join(violations))


class DAGEngine:
    """Validates, queries, and safely mutates DAGPlan instances."""

    @staticmethod
    def build_graph(dag: DAGPlan) -> nx.DiGraph:
        """Build a NetworkX DiGraph from tasks and their dependencies."""
        graph = nx.DiGraph()
        for task in dag.tasks:
            graph.add_node(task.task_id, task=task)

        seen_edges: set[tuple[str, str]] = set()
        for task in dag.tasks:
            for dep in task.dependencies:
                if (dep, task.task_id) not in seen_edges:
                    graph.add_edge(dep, task.task_id)
                    seen_edges.add((dep, task.task_id))

        for edge in dag.edges:
            if (edge.source, edge.target) not in seen_edges:
                graph.add_edge(edge.source, edge.target)
                seen_edges.add((edge.source, edge.target))

        return graph

    @classmethod
    def sync_edges(cls, dag: DAGPlan) -> DAGPlan:
        """Ensure dag.edges and each task.dependencies are synchronized."""
        deps_by_task: dict[str, set[str]] = {t.task_id: set(t.dependencies) for t in dag.tasks}
        for edge in dag.edges:
            if edge.target in deps_by_task:
                deps_by_task[edge.target].add(edge.source)

        synced_edges: list[DAGEdge] = []
        seen: set[tuple[str, str]] = set()
        for task in dag.tasks:
            task.dependencies = sorted(deps_by_task[task.task_id])
            for dep in task.dependencies:
                if (dep, task.task_id) not in seen:
                    synced_edges.append(DAGEdge(source=dep, target=task.task_id))
                    seen.add((dep, task.task_id))
        dag.edges = synced_edges
        return dag

    @classmethod
    def validate(cls, dag: DAGPlan, require_assigned_agents: bool = True) -> list[str]:
        """Validate all BRD DAG invariants. Returns non-fatal warnings or raises DAGValidationError."""
        violations: list[str] = []
        warnings: list[str] = []

        if not dag.tasks:
            violations.append("DAG must contain at least one task.")
            raise DAGValidationError(violations)

        task_ids: set[str] = set()
        for task in dag.tasks:
            if task.task_id in task_ids:
                violations.append(f"Duplicate task_id '{task.task_id}'.")
            task_ids.add(task.task_id)

            if not task.acceptance_criteria:
                violations.append(
                    f"Task '{task.task_id}' has no acceptance_criteria (violates BR-03)."
                )

            if require_assigned_agents and not task.assigned_agent_id:
                violations.append(
                    f"Task '{task.task_id}' has no assigned_agent_id (violates BR-02)."
                )

            for dep in task.dependencies:
                if dep == task.task_id:
                    violations.append(f"Task '{task.task_id}' cannot depend on itself.")

        # Validate dependency references (BR-04)
        for task in dag.tasks:
            for dep in task.dependencies:
                if dep not in task_ids:
                    violations.append(
                        f"Task '{task.task_id}' references unknown dependency '{dep}' (violates BR-04)."
                    )
        for edge in dag.edges:
            if edge.source not in task_ids:
                violations.append(
                    f"Edge source '{edge.source}' does not reference a valid task (violates BR-04)."
                )
            if edge.target not in task_ids:
                violations.append(
                    f"Edge target '{edge.target}' does not reference a valid task (violates BR-04)."
                )
            if edge.source == edge.target:
                violations.append(f"Self-loop edge on task '{edge.source}'.")

        if not violations:
            graph = cls.build_graph(dag)
            if not nx.is_directed_acyclic_graph(graph):
                try:
                    cycle = nx.find_cycle(graph)
                    cycle_str = " -> ".join(u for u, _ in cycle) + f" -> {cycle[0][0]}"
                except nx.NetworkXNoCycle:
                    cycle_str = "unknown cycle"
                violations.append(f"Circular dependency detected: {cycle_str} (violates BR-05).")

        if violations:
            raise DAGValidationError(violations)

        # Non-fatal warning: overlapping owned_paths among potentially parallel tasks
        for layer in cls.get_parallel_layers(dag):
            if len(layer) < 2:
                continue
            layer_tasks = [t for t in dag.tasks if t.task_id in layer]
            for i in range(len(layer_tasks)):
                for j in range(i + 1, len(layer_tasks)):
                    t1, t2 = layer_tasks[i], layer_tasks[j]
                    if cls._paths_overlap(t1.owned_paths, t2.owned_paths):
                        warnings.append(
                            f"Parallel tasks '{t1.task_id}' and '{t2.task_id}' have overlapping owned_paths."
                        )

        return warnings

    @staticmethod
    def _paths_overlap(paths_a: list[str], paths_b: list[str]) -> bool:
        for pa in paths_a:
            for pb in paths_b:
                if pa == pb or fnmatch(pa, pb) or fnmatch(pb, pa):
                    return True
        return False

    @classmethod
    def get_parallel_layers(cls, dag: DAGPlan) -> list[list[str]]:
        """Return topological generations (groups of tasks that can run in parallel)."""
        graph = cls.build_graph(dag)
        return [sorted(gen) for gen in nx.topological_generations(graph)]

    @classmethod
    def get_ready_tasks(cls, dag: DAGPlan) -> list[TaskNode]:
        """Return tasks eligible for execution (all dependencies COMPLETED), ordered by priority."""
        status_by_id = {t.task_id: t.status for t in dag.tasks}
        ready: list[TaskNode] = []
        for task in dag.tasks:
            if task.status not in (TaskStatus.PENDING, TaskStatus.READY):
                continue
            if all(status_by_id.get(dep) == TaskStatus.COMPLETED for dep in task.dependencies):
                task.status = TaskStatus.READY
                ready.append(task)
        ready.sort(key=lambda t: (-t.priority, t.task_id))
        return ready

    @classmethod
    def propagate_blocked(cls, dag: DAGPlan) -> list[str]:
        """Mark downstream dependents of FAILED/BLOCKED tasks as BLOCKED (NFR-02, BR-06)."""
        graph = cls.build_graph(dag)
        task_map = {t.task_id: t for t in dag.tasks}
        newly_blocked: list[str] = []

        for task in dag.tasks:
            if task.status in (TaskStatus.FAILED, TaskStatus.BLOCKED):
                for desc_id in nx.descendants(graph, task.task_id):
                    desc = task_map.get(desc_id)
                    if desc and desc.status in (TaskStatus.PENDING, TaskStatus.READY):
                        desc.status = TaskStatus.BLOCKED
                        newly_blocked.append(desc_id)

        return newly_blocked

    @classmethod
    def apply_mutation(
        cls,
        dag: DAGPlan,
        mutation: DAGMutation,
        require_assigned_agents: bool = True,
    ) -> DAGPlan:
        """Apply a validated DAGMutation, preserving completed tasks unless explicitly invalidated (FR-11, BR-11)."""
        updated = dag.model_copy(deep=True)
        updated.version = dag.version + 1
        updated.notes = f"Mutation ({mutation.op.value}): {mutation.reason}"

        task_map = {t.task_id: t for t in updated.tasks}

        def _guard_completed(tid: str) -> None:
            t = task_map.get(tid)
            if t and t.status == TaskStatus.COMPLETED and not mutation.invalidate_completed:
                raise DAGValidationError(
                    [f"Cannot remove or overwrite completed task '{tid}' without invalidate_completed=True."]
                )

        if mutation.op == DAGMutationOp.ADD_TASK:
            for nt in mutation.new_tasks:
                if nt.task_id in task_map:
                    raise DAGValidationError([f"Task '{nt.task_id}' already exists."])
                updated.tasks.append(nt)
                task_map[nt.task_id] = nt

        elif mutation.op == DAGMutationOp.REMOVE_TASK:
            to_remove = set(mutation.remove_task_ids)
            if mutation.target_task_id:
                to_remove.add(mutation.target_task_id)
            for tid in to_remove:
                _guard_completed(tid)
            updated.tasks = [t for t in updated.tasks if t.task_id not in to_remove]
            for t in updated.tasks:
                t.dependencies = [d for d in t.dependencies if d not in to_remove]
            updated.edges = [
                e for e in updated.edges if e.source not in to_remove and e.target not in to_remove
            ]

        elif mutation.op == DAGMutationOp.SPLIT_TASK:
            if not mutation.target_task_id or mutation.target_task_id not in task_map:
                raise DAGValidationError(["SPLIT_TASK requires a valid target_task_id."])
            if not mutation.new_tasks:
                raise DAGValidationError(["SPLIT_TASK requires non-empty new_tasks."])
            _guard_completed(mutation.target_task_id)

            old_task = task_map[mutation.target_task_id]
            new_ids = [nt.task_id for nt in mutation.new_tasks]

            # Remove old task and insert replacement subtasks
            updated.tasks = [t for t in updated.tasks if t.task_id != old_task.task_id]
            for nt in mutation.new_tasks:
                # Ensure first/root replacement subtasks inherit original dependencies if none set
                if not nt.dependencies and old_task.dependencies:
                    nt.dependencies = list(old_task.dependencies)
                updated.tasks.append(nt)

            # Rewire downstream tasks that depended on old_task to depend on leaf subtasks
            new_dep_sources = {d for nt in mutation.new_tasks for d in nt.dependencies}
            leaf_new_ids = [nid for nid in new_ids if nid not in new_dep_sources] or [new_ids[-1]]
            for t in updated.tasks:
                if old_task.task_id in t.dependencies:
                    t.dependencies = [d for d in t.dependencies if d != old_task.task_id] + leaf_new_ids
                    if t.status == TaskStatus.BLOCKED:
                        t.status = TaskStatus.PENDING
            updated.edges = [
                e for e in updated.edges if e.source != old_task.task_id and e.target != old_task.task_id
            ]

        elif mutation.op == DAGMutationOp.MERGE_TASKS:
            to_merge = set(mutation.remove_task_ids)
            if len(to_merge) < 2 or len(mutation.new_tasks) != 1:
                raise DAGValidationError(
                    ["MERGE_TASKS requires at least 2 remove_task_ids and exactly 1 merged task in new_tasks."]
                )
            for tid in to_merge:
                _guard_completed(tid)
            merged_task = mutation.new_tasks[0]
            inherited_deps: set[str] = set(merged_task.dependencies)
            for tid in to_merge:
                if tid in task_map:
                    for d in task_map[tid].dependencies:
                        if d not in to_merge:
                            inherited_deps.add(d)
            merged_task.dependencies = sorted(inherited_deps)

            updated.tasks = [t for t in updated.tasks if t.task_id not in to_merge]
            updated.tasks.append(merged_task)
            for t in updated.tasks:
                if any(d in to_merge for d in t.dependencies):
                    t.dependencies = [d for d in t.dependencies if d not in to_merge]
                    if merged_task.task_id not in t.dependencies and t.task_id != merged_task.task_id:
                        t.dependencies.append(merged_task.task_id)
            updated.edges = [
                e for e in updated.edges if e.source not in to_merge and e.target not in to_merge
            ]

        elif mutation.op == DAGMutationOp.UPDATE_DEPENDENCIES:
            for tid, new_deps in mutation.updated_dependencies.items():
                if tid not in task_map:
                    raise DAGValidationError([f"Cannot update dependencies of unknown task '{tid}'."])
                task_map[tid].dependencies = list(new_deps)
                if task_map[tid].status == TaskStatus.BLOCKED:
                    task_map[tid].status = TaskStatus.PENDING
            updated.edges = []

        elif mutation.op in (DAGMutationOp.REASSIGN_TASK, DAGMutationOp.REPLACE_AGENT):
            if not mutation.target_task_id or mutation.target_task_id not in task_map:
                raise DAGValidationError([f"{mutation.op.value} requires a valid target_task_id."])
            if not mutation.new_agent_id:
                raise DAGValidationError([f"{mutation.op.value} requires new_agent_id."])
            target = task_map[mutation.target_task_id]
            target.assigned_agent_id = mutation.new_agent_id
            if target.status in (TaskStatus.FAILED, TaskStatus.BLOCKED):
                target.status = TaskStatus.PENDING

        # Also apply any explicit updated_dependencies included alongside ADD_TASK etc.
        if mutation.op != DAGMutationOp.UPDATE_DEPENDENCIES and mutation.updated_dependencies:
            current_map = {t.task_id: t for t in updated.tasks}
            for tid, new_deps in mutation.updated_dependencies.items():
                if tid in current_map:
                    current_map[tid].dependencies = list(new_deps)
                    if current_map[tid].status == TaskStatus.BLOCKED:
                        current_map[tid].status = TaskStatus.PENDING

        cls.sync_edges(updated)
        cls.validate(updated, require_assigned_agents=require_assigned_agents)
        return updated
