"""Phase 6 integration tests: FastAPI control plane REST endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from dag_agent.api import create_app
from dag_agent.config import AppSettings
from tests.integration.test_phase5_orchestrator_workflows import RoutingMockLLM


@pytest.mark.asyncio
async def test_api_run_lifecycle(tmp_path: Path) -> None:
    settings = AppSettings(runs_dir=tmp_path / "runs", configs_dir=Path("configs"))
    app = create_app(settings=settings, llm_client=RoutingMockLLM(fail_api_first=False))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        create_res = await client.post(
            "/api/runs",
            json={
                "prompt": "Build a mini full-stack app",
                "project_name": "api-demo",
                "auto_approve": True,
            },
        )
        assert create_res.status_code == 200
        run_id = create_res.json()["run_id"]

        # Wait for background run to finish
        detail = None
        for _ in range(100):
            res = await client.get(f"/api/runs/{run_id}")
            if res.status_code == 200:
                detail = res.json()
                if detail["run"]["status"] in ("completed", "partial_failure", "failed"):
                    break
            await asyncio.sleep(0.25)

        assert detail is not None
        assert detail["run"]["status"] == "completed"
        assert detail["dag"] is not None
        assert len(detail["agents"]) == 4
        assert detail["report"]["status"] == "completed"

        runs_res = await client.get("/api/runs")
        assert runs_res.status_code == 200
        assert any(r["run_id"] == run_id for r in runs_res.json())

        # Workspace file browser & ZIP download endpoints
        files_res = await client.get(f"/api/runs/{run_id}/files")
        assert files_res.status_code == 200
        paths = [f["path"] for f in files_res.json()["files"]]
        assert "app/backend.py" in paths

        content_res = await client.get(
            f"/api/runs/{run_id}/files/content", params={"path": "app/backend.py"}
        )
        assert content_res.status_code == 200
        assert "def get_value" in content_res.json()["content"]

        # Path traversal must be blocked
        bad_res = await client.get(
            f"/api/runs/{run_id}/files/content", params={"path": "../../secret.txt"}
        )
        assert bad_res.status_code == 403

        zip_res = await client.get(f"/api/runs/{run_id}/download")
        assert zip_res.status_code == 200
        assert zip_res.headers["content-type"] == "application/zip"
        assert len(zip_res.content) > 50
