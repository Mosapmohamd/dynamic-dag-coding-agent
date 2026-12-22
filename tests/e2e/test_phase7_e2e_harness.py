"""Phase 7 verification tests for the NTI Training Platform benchmark harness."""

from __future__ import annotations

from tests.e2e.nti_benchmark import build_nti_request, build_smoke_request


def test_nti_benchmark_request_covers_brd_section_14() -> None:
    req = build_nti_request()
    assert req.project_name == "nti-training-platform"
    for keyword in (
        "Next.js",
        "FastAPI",
        "PostgreSQL",
        "Authentication",
        "Student",
        "Instructor",
        "Admin",
        "Assignment",
        "Notifications",
    ):
        assert keyword in req.prompt


def test_smoke_benchmark_request() -> None:
    req = build_smoke_request()
    assert req.project_name == "smoke-todo-api"
    assert "FastAPI" in req.prompt
