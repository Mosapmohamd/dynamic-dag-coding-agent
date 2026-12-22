"""Integration engine for merging verified task branches into main (Section 6.8, FR-13, BR-10)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from dag_agent.schemas import IntegrationResult
from dag_agent.workspace import WorkspaceManager


class IntegrationEngine:
    """Safely merges verified task worktrees into main and rolls back on compatibility failure."""

    def __init__(self, workspace_manager: WorkspaceManager) -> None:
        self.workspace_manager = workspace_manager

    async def integrate_task(
        self,
        task_id: str,
        branch_name: str,
        worktree_path: Path,
        post_merge_commands: list[str] | None = None,
        cleanup_on_success: bool = True,
    ) -> IntegrationResult:
        before_sha = self.workspace_manager.get_head_sha()
        result = await self.workspace_manager.merge_task_branch(
            task_id=task_id,
            branch_name=branch_name,
            worktree_path=worktree_path,
        )
        if not result.merged:
            return result

        # Optional post-merge compatibility checks on main
        for cmd in post_merge_commands or []:
            ok, output = await self._run_check(cmd, self.workspace_manager.workspace_root)
            if not ok:
                await self.workspace_manager.rollback_main(before_sha)
                return IntegrationResult(
                    task_id=task_id,
                    branch_name=branch_name,
                    merged=False,
                    modified_files=result.modified_files,
                    error=f"Post-merge check '{cmd}' failed (rolled back): {output}",
                )

        if cleanup_on_success:
            self.workspace_manager.cleanup_worktree(
                worktree_path, branch_name=branch_name, delete_branch=True
            )

        return result

    @staticmethod
    async def _run_check(command: str, cwd: Path, timeout: int = 120) -> tuple[bool, str]:
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            combined = (
                out_b.decode("utf-8", errors="replace")
                + "\n"
                + err_b.decode("utf-8", errors="replace")
            ).strip()
            return proc.returncode == 0, combined[:1500]
        except Exception as exc:
            return False, str(exc)
