"""Core engine exports."""

from __future__ import annotations

from typing import Any

from dag_agent.core.dag_engine import DAGEngine, DAGValidationError

__all__ = [
    "DAGEngine",
    "DAGScheduler",
    "DAGValidationError",
    "Orchestrator",
    "SchedulerOutcome",
]


def __getattr__(name: str) -> Any:
    if name == "Orchestrator":
        from dag_agent.core.orchestrator import Orchestrator

        return Orchestrator
    if name in ("DAGScheduler", "SchedulerOutcome"):
        from dag_agent.core.scheduler import DAGScheduler, SchedulerOutcome

        return DAGScheduler if name == "DAGScheduler" else SchedulerOutcome
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
