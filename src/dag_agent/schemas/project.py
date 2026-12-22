"""Project request and requirements analysis schemas (FR-01, FR-02)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProjectRequest(BaseModel):
    """User-submitted natural language software development request (FR-01)."""

    run_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    prompt: str = Field(..., min_length=3, description="Natural language development request")
    project_name: str = Field(default="generated-project")
    target_workspace: str | None = Field(
        default=None, description="Optional existing or target workspace directory"
    )
    additional_context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class ClarificationQuestion(BaseModel):
    """Question raised by the Planner when essential info is missing (FR-02)."""

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    question: str
    reason: str
    blocking: bool = True
    suggested_options: list[str] = Field(default_factory=list)
    answer: str | None = None


class RequirementsSpec(BaseModel):
    """Structured requirements analysis produced by the Planner (FR-02)."""

    project_summary: str
    objectives: list[str] = Field(default_factory=list)
    functional_requirements: list[str] = Field(default_factory=list)
    technical_requirements: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    expected_deliverables: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    missing_information: list[ClarificationQuestion] = Field(default_factory=list)
    analyzed_at: datetime = Field(default_factory=utc_now)

    @property
    def has_blocking_questions(self) -> bool:
        return any(q.blocking and not q.answer for q in self.missing_information)
