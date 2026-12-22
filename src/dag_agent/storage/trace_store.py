"""SQLite + JSONL execution trace and artifact persistence (FR-15, Section 11, BR-13)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic import BaseModel

from dag_agent.schemas import (
    AgentSpec,
    DAGPlan,
    ExecutionEvent,
    FinalReport,
    ProjectRequest,
    RequirementsSpec,
    TaskRunRecord,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    project_name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    workspace_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    request_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    task_id TEXT,
    agent_id TEXT,
    message TEXT,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dag_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    dag_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    record_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id);
CREATE INDEX IF NOT EXISTS idx_task_runs_run_id ON task_runs(run_id);
"""


class TraceStore:
    """Persists runs, versioned DAGs, task runs, structured events, and Section 11 artifacts."""

    def __init__(self, runs_dir: Path) -> None:
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.runs_dir / "trace.sqlite3"
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA_SQL)
            await db.commit()
        self._initialized = True

    def run_dir(self, run_id: str) -> Path:
        path = self.runs_dir / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def artifacts_dir(self, run_id: str) -> Path:
        path = self.run_dir(run_id) / "artifacts"
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def create_run(
        self, request: ProjectRequest, workspace_path: str | None = None, status: str = "running"
    ) -> None:
        await self.initialize()
        now = request.created_at.isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO runs
                (run_id, project_name, prompt, status, workspace_path, created_at, updated_at, request_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request.run_id,
                    request.project_name,
                    request.prompt,
                    status,
                    workspace_path,
                    now,
                    now,
                    request.model_dump_json(),
                ),
            )
            await db.commit()
        self.write_artifact(request.run_id, "request.json", request)

    async def update_run_status(
        self, run_id: str, status: str, workspace_path: str | None = None
    ) -> None:
        await self.initialize()
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            if workspace_path is not None:
                await db.execute(
                    "UPDATE runs SET status = ?, workspace_path = ?, updated_at = ? WHERE run_id = ?",
                    (status, workspace_path, now, run_id),
                )
            else:
                await db.execute(
                    "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                    (status, now, run_id),
                )
            await db.commit()

    async def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT run_id, project_name, prompt, status, workspace_path, created_at, updated_at
                FROM runs ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            )
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,))
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def append_event(self, event: ExecutionEvent) -> None:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO events
                (event_id, run_id, timestamp, event_type, task_id, agent_id, message, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.run_id,
                    event.timestamp.isoformat(),
                    event.event_type.value,
                    event.task_id,
                    event.agent_id,
                    event.message,
                    json.dumps(event.payload, default=str),
                ),
            )
            await db.commit()

        trace_file = self.run_dir(event.run_id) / "trace.jsonl"
        with trace_file.open("a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json() + "\n")

    async def get_events(self, run_id: str, limit: int = 500) -> list[ExecutionEvent]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT event_id, run_id, timestamp, event_type, task_id, agent_id, message, payload_json
                FROM events WHERE run_id = ? ORDER BY id ASC LIMIT ?
                """,
                (run_id, limit),
            )
            rows = await cursor.fetchall()
            events: list[ExecutionEvent] = []
            for row in rows:
                events.append(
                    ExecutionEvent(
                        event_id=row["event_id"],
                        run_id=row["run_id"],
                        timestamp=row["timestamp"],
                        event_type=row["event_type"],
                        task_id=row["task_id"],
                        agent_id=row["agent_id"],
                        message=row["message"] or "",
                        payload=json.loads(row["payload_json"]),
                    )
                )
            return events

    async def save_dag_version(self, run_id: str, dag: DAGPlan) -> None:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO dag_versions (run_id, version, created_at, dag_json)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, dag.version, dag.created_at.isoformat(), dag.model_dump_json()),
            )
            await db.commit()
        self.write_artifact(run_id, f"dag_v{dag.version}.json", dag)
        self.write_artifact(run_id, "dag_latest.json", dag)

    async def get_latest_dag(self, run_id: str) -> DAGPlan | None:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT dag_json FROM dag_versions WHERE run_id = ? ORDER BY version DESC, id DESC LIMIT 1",
                (run_id,),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            return DAGPlan.model_validate_json(row[0])

    async def save_task_run(self, record: TaskRunRecord) -> None:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO task_runs
                (run_id, task_id, agent_id, attempt, status, started_at, ended_at, record_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.task_id,
                    record.agent_id,
                    record.attempt,
                    record.status.value,
                    record.started_at.isoformat(),
                    record.ended_at.isoformat() if record.ended_at else None,
                    record.model_dump_json(),
                ),
            )
            await db.commit()

    async def get_task_runs(self, run_id: str) -> list[TaskRunRecord]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT record_json FROM task_runs WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            )
            rows = await cursor.fetchall()
            return [TaskRunRecord.model_validate_json(row[0]) for row in rows]

    def write_artifact(self, run_id: str, filename: str, data: BaseModel | dict[str, Any] | list[Any] | str) -> Path:
        path = self.artifacts_dir(run_id) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, BaseModel):
            path.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        elif isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        return path

    def save_requirements(self, run_id: str, requirements: RequirementsSpec) -> Path:
        return self.write_artifact(run_id, "requirements.json", requirements)

    def save_agents(self, run_id: str, agents: list[AgentSpec]) -> Path:
        payload = [agent.model_dump(mode="json") for agent in agents]
        return self.write_artifact(run_id, "agents.json", payload)

    def save_final_report(self, run_id: str, report: FinalReport) -> Path:
        self.write_artifact(run_id, "final_report.json", report)
        md = self._render_report_markdown(report)
        return self.write_artifact(run_id, "final_report.md", md)

    @staticmethod
    def _render_report_markdown(report: FinalReport) -> str:
        lines = [
            f"# Final Delivery Report: {report.project_name}",
            "",
            f"- **Run ID:** `{report.run_id}`",
            f"- **Status:** `{report.status}`",
            f"- **Workspace:** `{report.workspace_path}`",
            f"- **Generated At:** `{report.generated_at.isoformat()}`",
            "",
            "## Project Summary",
            report.project_summary,
            "",
            "## Task Outcomes",
            f"- **Completed ({len(report.completed_tasks)}):** {', '.join(report.completed_tasks) or 'None'}",
            f"- **Failed ({len(report.failed_tasks)}):** {', '.join(report.failed_tasks) or 'None'}",
            f"- **Blocked ({len(report.blocked_tasks)}):** {', '.join(report.blocked_tasks) or 'None'}",
            "",
            "## Deliverables",
        ]
        if report.deliverables:
            lines.extend(f"- `{item}`" for item in report.deliverables)
        else:
            lines.append("- None recorded")

        k = report.kpis
        lines.extend(
            [
                "",
                "## Execution KPIs (BRD Section 12)",
                f"- **DAG Validity Rate:** {k.dag_validity_rate:.1%}",
                f"- **Task Completion Rate:** {k.task_completion_rate:.1%}",
                f"- **Parallelization Speedup:** {k.parallelization_speedup:.2f}x",
                f"- **Recovery Success Rate:** {k.recovery_success_rate:.1%}",
                f"- **Test Pass Rate:** {k.test_pass_rate:.1%}",
                f"- **Integration Success Rate:** {k.integration_success_rate:.1%}",
                f"- **Tokens (Prompt / Completion):** {k.total_prompt_tokens:,} / {k.total_completion_tokens:,}",
                f"- **Estimated Cost (USD):** ${k.total_estimated_cost_usd:.4f}",
                f"- **Wall Time:** {k.total_wall_time_seconds:.2f}s",
            ]
        )

        if report.limitations:
            lines.extend(["", "## Remaining Limitations"])
            lines.extend(f"- {lim}" for lim in report.limitations)

        return "\n".join(lines) + "\n"
