"""Git worktree-based Workspace Manager for isolated parallel agent execution (Section 6.7, FR-13, BR-09)."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path

from dag_agent.schemas import IntegrationResult


class WorkspaceError(RuntimeError):
    """Raised when a Git or workspace isolation operation fails."""


class WorkspaceManager:
    """Manages the target project's Git repository and per-task isolated worktrees."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.worktrees_dir = self.workspace_root / ".worktrees"
        self._merge_lock = asyncio.Lock()

    def _run_git(self, args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        target_cwd = cwd or self.workspace_root
        result = subprocess.run(
            ["git", *args],
            cwd=str(target_cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check and result.returncode != 0:
            raise WorkspaceError(
                f"git {' '.join(args)} failed (code {result.returncode}): {result.stderr.strip() or result.stdout.strip()}"
            )
        return result

    def initialize(self) -> Path:
        """Initialize the workspace directory and Git repo on branch 'main' with an initial commit."""
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        git_dir = self.workspace_root / ".git"

        if not git_dir.exists():
            self._run_git(["init", "-b", "main"])

        # Ensure local git identity exists so commits never fail in clean environments
        name_check = self._run_git(["config", "--get", "user.name"], check=False)
        if not name_check.stdout.strip():
            self._run_git(["config", "user.name", "DAG Coding Agent"])
        email_check = self._run_git(["config", "--get", "user.email"], check=False)
        if not email_check.stdout.strip():
            self._run_git(["config", "user.email", "dag-agent@local"])

        # Ensure transient build/cache/worktree artifacts are ignored inside the generated repo
        gitignore = self.workspace_root / ".gitignore"
        existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
        required_ignores = [
            ".worktrees/",
            "__pycache__/",
            "*.py[cod]",
            ".pytest_cache/",
            "node_modules/",
            ".next/",
            "dist/",
        ]
        missing = [pat for pat in required_ignores if pat not in existing]
        if missing:
            prefix = "\n" if existing and not existing.endswith("\n") else ""
            gitignore.write_text(existing + prefix + "\n".join(missing) + "\n", encoding="utf-8")

        # Create initial commit if HEAD does not exist yet
        head_check = self._run_git(["rev-parse", "--verify", "HEAD"], check=False)
        if head_check.returncode != 0:
            self._run_git(["add", ".gitignore"])
            self._run_git(["commit", "-m", "chore: initialize project workspace"])

        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        return self.workspace_root

    @staticmethod
    def _sanitize_name(value: str) -> str:
        return re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-") or "task"

    def get_head_sha(self, cwd: Path | None = None) -> str:
        return self._run_git(["rev-parse", "HEAD"], cwd=cwd).stdout.strip()

    def create_task_worktree(self, task_id: str, attempt: int = 1) -> tuple[Path, str]:
        """Create an isolated Git worktree branched from current main for a task attempt."""
        safe = self._sanitize_name(task_id)
        branch_name = f"task/{safe}-a{attempt}"
        wt_path = self.worktrees_dir / f"{safe}-a{attempt}"

        if wt_path.exists():
            self.cleanup_worktree(wt_path, branch_name=branch_name, delete_branch=True)

        # Delete stale branch if it somehow exists
        branch_exists = self._run_git(["rev-parse", "--verify", branch_name], check=False)
        if branch_exists.returncode == 0:
            self._run_git(["branch", "-D", branch_name], check=False)

        self._run_git(["worktree", "add", "-b", branch_name, str(wt_path), "main"])
        return wt_path.resolve(), branch_name

    def get_modified_files(self, worktree_path: Path) -> list[str]:
        """List modified or untracked files inside a worktree."""
        res = self._run_git(["status", "--porcelain"], cwd=worktree_path)
        files: list[str] = []
        for line in res.stdout.splitlines():
            if len(line) >= 4:
                path_part = line[3:].strip()
                if " -> " in path_part:
                    path_part = path_part.split(" -> ", 1)[1].strip()
                files.append(path_part.replace("\\", "/"))
        return files

    def commit_worktree(self, worktree_path: Path, message: str) -> tuple[str | None, list[str]]:
        """Stage and commit all changes inside a task worktree. Returns (commit_sha, modified_files)."""
        modified = self.get_modified_files(worktree_path)
        if not modified:
            return None, []
        self._run_git(["add", "-A"], cwd=worktree_path)
        self._run_git(["commit", "-m", message], cwd=worktree_path)
        sha = self.get_head_sha(cwd=worktree_path)
        return sha, modified

    async def merge_task_branch(
        self, task_id: str, branch_name: str, worktree_path: Path
    ) -> IntegrationResult:
        """Commit worktree changes and merge branch into main under a lock, aborting cleanly on conflict (BR-10)."""
        commit_sha, modified_files = self.commit_worktree(
            worktree_path, f"feat({task_id}): complete task deliverables"
        )

        # Also collect files committed earlier inside the branch relative to main
        diff_res = self._run_git(["diff", "--name-only", f"main...{branch_name}"], check=False)
        branch_files = [
            f.strip().replace("\\", "/") for f in diff_res.stdout.splitlines() if f.strip()
        ]
        all_modified = sorted(set(modified_files) | set(branch_files))

        if not all_modified and commit_sha is None:
            return IntegrationResult(
                task_id=task_id,
                branch_name=branch_name,
                merged=True,
                commit_sha=self.get_head_sha(),
                modified_files=[],
            )

        async with self._merge_lock:
            merge_res = self._run_git(
                ["merge", "--no-ff", branch_name, "-m", f"merge({task_id}): integrate {branch_name}"],
                check=False,
            )
            if merge_res.returncode != 0:
                conflict_res = self._run_git(
                    ["diff", "--name-only", "--diff-filter=U"], check=False
                )
                conflicts = [
                    c.strip().replace("\\", "/")
                    for c in conflict_res.stdout.splitlines()
                    if c.strip()
                ]
                self._run_git(["merge", "--abort"], check=False)
                return IntegrationResult(
                    task_id=task_id,
                    branch_name=branch_name,
                    merged=False,
                    modified_files=all_modified,
                    conflicts=conflicts,
                    error=merge_res.stderr.strip() or merge_res.stdout.strip() or "Merge conflict",
                )

            merged_sha = self.get_head_sha()
            return IntegrationResult(
                task_id=task_id,
                branch_name=branch_name,
                merged=True,
                commit_sha=merged_sha,
                modified_files=all_modified,
            )

    async def rollback_main(self, target_sha: str) -> None:
        """Rollback main to a previous known-good commit SHA if post-merge checks fail."""
        async with self._merge_lock:
            self._run_git(["reset", "--hard", target_sha])

    def cleanup_worktree(
        self, worktree_path: Path, branch_name: str | None = None, delete_branch: bool = False
    ) -> None:
        """Remove a task worktree and optionally delete its branch."""
        self._run_git(["worktree", "remove", "--force", str(worktree_path)], check=False)
        self._run_git(["worktree", "prune"], check=False)
        if delete_branch and branch_name:
            self._run_git(["branch", "-D", branch_name], check=False)

    @staticmethod
    def resolve_safe_path(worktree_root: Path, relative_path: str) -> Path:
        """Resolve a path strictly inside worktree_root, blocking traversal attacks (BR-09, NFR-04)."""
        root = Path(worktree_root).resolve()
        candidate = (root / relative_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied: path '{relative_path}' escapes authorized workspace '{root}'."
            ) from exc
        return candidate
