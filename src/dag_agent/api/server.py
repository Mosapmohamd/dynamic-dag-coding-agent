"""FastAPI REST + WebSocket control plane for the Dynamic DAG Coding Agent (Section 6.1, FR-14)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from dag_agent.config import AppSettings
from dag_agent.core import DAGEngine, Orchestrator
from dag_agent.llm import LLMClient
from dag_agent.schemas import ProjectRequest
from dag_agent.storage import TraceStore


class CreateRunPayload(BaseModel):
    prompt: str = Field(..., min_length=3)
    project_name: str = "generated-project"
    target_workspace: str | None = None
    auto_approve: bool = False
    additional_context: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecisionPayload(BaseModel):
    approved: bool
    reason: str | None = None


class RunManager:
    """Manages active Orchestrator runs, live subscribers, and approval gates."""

    def __init__(
        self,
        settings: AppSettings | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.settings = settings or AppSettings()
        self.llm_client = llm_client
        self.trace_store = TraceStore(self.settings.runs_dir)
        self._active_orchestrators: dict[str, Orchestrator] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    async def start_run(self, payload: CreateRunPayload) -> ProjectRequest:
        request = ProjectRequest(
            prompt=payload.prompt,
            project_name=payload.project_name,
            target_workspace=payload.target_workspace,
            additional_context=payload.additional_context,
        )
        orch = Orchestrator(
            settings=self.settings,
            llm_client=self.llm_client,
            trace_store=self.trace_store,
            auto_approve=payload.auto_approve,
        )
        self._active_orchestrators[request.run_id] = orch

        async def _runner() -> None:
            try:
                await orch.run_project(request)
            finally:
                self._tasks.pop(request.run_id, None)

        self._tasks[request.run_id] = asyncio.create_task(_runner())
        return request

    def get_orchestrator(self, run_id: str) -> Orchestrator | None:
        return self._active_orchestrators.get(run_id)


def create_app(
    settings: AppSettings | None = None,
    llm_client: LLMClient | None = None,
) -> FastAPI:
    app = FastAPI(title="Dynamic DAG Coding Agent API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    manager = RunManager(settings=settings, llm_client=llm_client)
    app.state.run_manager = manager

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "dynamic-dag-coding-agent"}

    @app.get("/api/runs")
    async def list_runs(limit: int = 50) -> list[dict[str, Any]]:
        return await manager.trace_store.list_runs(limit=limit)

    @app.post("/api/runs")
    async def create_run(payload: CreateRunPayload) -> dict[str, Any]:
        req = await manager.start_run(payload)
        return {"run_id": req.run_id, "project_name": req.project_name, "status": "running"}

    @app.get("/api/runs/{run_id}")
    async def get_run_detail(run_id: str) -> dict[str, Any]:
        run = await manager.trace_store.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")

        dag = await manager.trace_store.get_latest_dag(run_id)
        layers = DAGEngine.get_parallel_layers(dag) if dag else []
        events = await manager.trace_store.get_events(run_id, limit=500)

        artifacts_dir = manager.trace_store.artifacts_dir(run_id)
        agents_file = artifacts_dir / "agents.json"
        agents = json.loads(agents_file.read_text(encoding="utf-8")) if agents_file.exists() else []

        report_file = artifacts_dir / "final_report.json"
        report = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else None

        orch = manager.get_orchestrator(run_id)
        pending_approvals = (
            [a.model_dump(mode="json") for a in orch.approval_manager.list_pending()]
            if orch
            else []
        )

        return {
            "run": {k: v for k, v in run.items() if k != "request_json"},
            "dag": dag.model_dump(mode="json") if dag else None,
            "parallel_layers": layers,
            "agents": agents,
            "events": [e.model_dump(mode="json") for e in events],
            "report": report,
            "pending_approvals": pending_approvals,
        }

    @app.get("/api/runs/{run_id}/approvals")
    async def get_approvals(run_id: str) -> list[dict[str, Any]]:
        orch = manager.get_orchestrator(run_id)
        if not orch:
            return []
        return [a.model_dump(mode="json") for a in orch.approval_manager.list_pending()]

    @app.post("/api/runs/{run_id}/approvals/{approval_id}")
    async def decide_approval(
        run_id: str, approval_id: str, payload: ApprovalDecisionPayload
    ) -> dict[str, Any]:
        orch = manager.get_orchestrator(run_id)
        if not orch:
            raise HTTPException(status_code=404, detail="Active run not found")
        ok = orch.approval_manager.resolve(approval_id, payload.approved, payload.reason)
        if not ok:
            raise HTTPException(status_code=404, detail="Pending approval not found")
        return {"approval_id": approval_id, "approved": payload.approved}

    @app.websocket("/ws/runs/{run_id}")
    async def run_events_ws(websocket: WebSocket, run_id: str) -> None:
        await websocket.accept()
        orch = manager.get_orchestrator(run_id)
        if not orch:
            # Send existing historical events and close
            events = await manager.trace_store.get_events(run_id, limit=500)
            for ev in events:
                await websocket.send_text(ev.model_dump_json())
            await websocket.close()
            return

        queue = orch.subscribe()
        try:
            while True:
                event = await queue.get()
                await websocket.send_text(event.model_dump_json())
        except WebSocketDisconnect:
            pass
        finally:
            orch.unsubscribe(queue)

    # Serve built React dashboard if web/dist exists
    web_dist = Path("web/dist")
    if web_dist.exists() and web_dist.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")

    return app
