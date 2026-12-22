"""End-to-end validation benchmark harness for the NTI Training Platform (BRD Section 14)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

from dag_agent.config import AppSettings
from dag_agent.core import Orchestrator
from dag_agent.schemas import FinalReport, ProjectRequest

SMOKE_PROMPT = (
    "Build a clean Python FastAPI Todo REST API with in-memory storage, CRUD endpoints "
    "(GET /todos, POST /todos, DELETE /todos/{id}), Pydantic models, and pytest unit tests."
)

NTI_TRAINING_PLATFORM_PROMPT = """Build the NTI Training Platform web application using Next.js (frontend), FastAPI (backend), and PostgreSQL (database).

Required capabilities:
- Public landing page describing training tracks and courses.
- Authentication (register, login, JWT-based session handling).
- Role-based access control for Student, Instructor, and Admin roles.
- Course management (Admin/Instructor create and manage courses) and Course registration (Student enrollment).
- Student and Instructor dashboards.
- Assignment management (Instructor creates assignments) and Assignment submission (Student submits work).
- Learning material management (upload/link and view course materials).
- Notifications system for enrollments, assignments, and announcements.
- Backend REST API with FastAPI + SQLAlchemy/PostgreSQL schema and migrations/init script.
- Automated backend and frontend tests plus a README with local setup instructions.
"""


def build_nti_request(target_workspace: str | None = None) -> ProjectRequest:
    return ProjectRequest(
        project_name="nti-training-platform",
        prompt=NTI_TRAINING_PLATFORM_PROMPT,
        target_workspace=target_workspace,
        additional_context={
            "validation_benchmark": "BRD-Section-14",
            "stack": ["Next.js", "FastAPI", "PostgreSQL"],
        },
    )


def build_smoke_request(target_workspace: str | None = None) -> ProjectRequest:
    return ProjectRequest(
        project_name="smoke-todo-api",
        prompt=SMOKE_PROMPT,
        target_workspace=target_workspace,
    )


async def run_live_benchmark(mode: str = "smoke", target_workspace: str | None = None) -> FinalReport:
    load_dotenv()
    if not os.getenv("GROQ_API_KEY"):
        raise RuntimeError(
            "GROQ_API_KEY is not set. Copy .env.example to .env and add your Groq API key first."
        )
    settings = AppSettings()
    orch = Orchestrator(settings=settings, auto_approve=True)
    request = (
        build_nti_request(target_workspace)
        if mode == "nti"
        else build_smoke_request(target_workspace)
    )
    return await orch.run_project(request)


if __name__ == "__main__":
    import sys

    selected = sys.argv[1] if len(sys.argv) > 1 else "smoke"
    ws = sys.argv[2] if len(sys.argv) > 2 else None
    report = asyncio.run(run_live_benchmark(mode=selected, target_workspace=ws))
    print(f"Benchmark '{selected}' finished: status={report.status}, run_id={report.run_id}")
    print(f"Workspace: {Path(report.workspace_path).resolve()}")
    print(f"KPIs: {report.kpis.model_dump_json(indent=2)}")
