"""Sensitive operation approval gate (BR-14, NFR-04)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, Field

from dag_agent.config import SecurityPolicy


class ApprovalRequest(BaseModel):
    approval_id: str = Field(default_factory=lambda: uuid4().hex[:10])
    run_id: str
    task_id: str
    agent_id: str
    action: str
    details: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    approved: bool | None = None
    reason: str | None = None


ApprovalCallback = Callable[[ApprovalRequest], Awaitable[bool]]


class ApprovalManager:
    """Evaluates security policies and pauses execution for sensitive operations (BR-14)."""

    def __init__(
        self,
        policy: SecurityPolicy,
        *,
        auto_approve: bool = False,
        on_request: ApprovalCallback | None = None,
    ) -> None:
        self.policy = policy
        self.auto_approve = auto_approve
        self.on_request = on_request
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[bool]]] = {}

    def is_blocked(self, command: str) -> str | None:
        """Return the matched blocked pattern if command is strictly forbidden."""
        for pattern in self.policy.blocked_command_patterns:
            if re.search(pattern, command, flags=re.IGNORECASE):
                return pattern
        return None

    def requires_approval(self, command: str) -> str | None:
        """Return the matched sensitive pattern if command requires explicit approval."""
        if not self.policy.require_approval_for_sensitive_commands:
            return None
        for pattern in self.policy.approval_required_patterns:
            if re.search(pattern, command, flags=re.IGNORECASE):
                return pattern
        return None

    def list_pending(self) -> list[ApprovalRequest]:
        return [req for req, fut in self._pending.values() if not fut.done()]

    def resolve(self, approval_id: str, approved: bool, reason: str | None = None) -> bool:
        item = self._pending.get(approval_id)
        if not item:
            return False
        req, fut = item
        req.approved = approved
        req.reason = reason
        if not fut.done():
            fut.set_result(approved)
        return True

    async def request_approval(self, req: ApprovalRequest, timeout_seconds: float = 300.0) -> bool:
        if self.auto_approve:
            req.approved = True
            req.reason = "auto-approved"
            return True

        if self.on_request is not None:
            decision = await self.on_request(req)
            req.approved = decision
            return decision

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[req.approval_id] = (req, fut)
        try:
            return await asyncio.wait_for(fut, timeout=timeout_seconds)
        except asyncio.TimeoutError:
            req.approved = False
            req.reason = "approval timed out"
            return False
        finally:
            self._pending.pop(req.approval_id, None)
