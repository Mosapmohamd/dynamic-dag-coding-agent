"""Workspace-jailed filesystem tools (Section 6.6, BR-08, BR-09, NFR-04)."""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from dag_agent.tools.base import BaseTool, ToolContext, ToolResult
from dag_agent.workspace import WorkspaceManager


def _matches_any(rel_posix: str, patterns: list[str]) -> bool:
    if not patterns:
        return True
    for pat in patterns:
        norm = pat.replace("\\", "/")
        if norm in ("**", "*", "**/*"):
            return True
        if fnmatch(rel_posix, norm):
            return True
        # Match directory prefix patterns like "backend/**"
        if norm.endswith("/**") and (
            rel_posix == norm[:-3] or rel_posix.startswith(norm[:-3] + "/")
        ):
            return True
    return False


class ReadFileTool(BaseTool):
    name = "read_file"
    description = "Read the UTF-8 contents of a file inside the authorized workspace."
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative path from workspace root"},
        },
        "required": ["path"],
    }

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        rel = str(kwargs.get("path", "")).strip()
        if not rel:
            return ToolResult(success=False, error="Missing required argument 'path'.")
        try:
            target = WorkspaceManager.resolve_safe_path(ctx.worktree_path, rel)
        except PermissionError as exc:
            return ToolResult(success=False, error=str(exc))

        if not target.exists() or not target.is_file():
            return ToolResult(success=False, error=f"File not found: {rel}")

        if target.stat().st_size > ctx.security_policy.max_file_size_bytes:
            return ToolResult(success=False, error=f"File '{rel}' exceeds maximum allowed size.")

        content = target.read_text(encoding="utf-8", errors="replace")
        return ToolResult(success=True, output=content)


class WriteFileTool(BaseTool):
    name = "write_file"
    description = "Create or overwrite a file inside the authorized workspace."
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative path from workspace root"},
            "content": {"type": "string", "description": "Full UTF-8 file content to write"},
        },
        "required": ["path", "content"],
    }

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        rel = str(kwargs.get("path", "")).strip()
        content = str(kwargs.get("content", ""))
        if not rel:
            return ToolResult(success=False, error="Missing required argument 'path'.")

        try:
            target = WorkspaceManager.resolve_safe_path(ctx.worktree_path, rel)
        except PermissionError as exc:
            return ToolResult(success=False, error=str(exc))

        rel_posix = target.relative_to(ctx.worktree_path.resolve()).as_posix()
        allowed_writes = ctx.agent_spec.workspace_permissions.write_paths
        if allowed_writes and not _matches_any(rel_posix, allowed_writes):
            return ToolResult(
                success=False,
                error=f"Write denied: '{rel_posix}' is outside agent write_paths {allowed_writes}.",
            )

        encoded = content.encode("utf-8")
        if len(encoded) > ctx.security_policy.max_file_size_bytes:
            return ToolResult(success=False, error="Content exceeds max_file_size_bytes limit.")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return ToolResult(success=True, output=f"Wrote {len(encoded)} bytes to {rel_posix}")


class ListFilesTool(BaseTool):
    name = "list_files"
    description = "List files in a directory inside the workspace."
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative directory path (default '.')",
            },
        },
    }

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        rel = str(kwargs.get("path", ".") or ".").strip()
        try:
            target = WorkspaceManager.resolve_safe_path(ctx.worktree_path, rel)
        except PermissionError as exc:
            return ToolResult(success=False, error=str(exc))

        if not target.exists() or not target.is_dir():
            return ToolResult(success=False, error=f"Directory not found: {rel}")

        root = ctx.worktree_path.resolve()
        items: list[str] = []
        for entry in sorted(target.rglob("*")):
            if ".git" in entry.parts or ".worktrees" in entry.parts or "node_modules" in entry.parts:
                continue
            if entry.is_file():
                items.append(entry.relative_to(root).as_posix())
            if len(items) >= 200:
                items.append("... (truncated)")
                break
        return ToolResult(success=True, output="\n".join(items) if items else "(empty directory)")


class SearchFilesTool(BaseTool):
    name = "search_files"
    description = "Search for a text substring across files in the workspace."
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Case-insensitive substring to search for"},
            "path": {"type": "string", "description": "Optional relative subdirectory (default '.')"},
        },
        "required": ["query"],
    }

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        query = str(kwargs.get("query", "")).strip()
        rel = str(kwargs.get("path", ".") or ".").strip()
        if not query:
            return ToolResult(success=False, error="Missing required argument 'query'.")

        try:
            target = WorkspaceManager.resolve_safe_path(ctx.worktree_path, rel)
        except PermissionError as exc:
            return ToolResult(success=False, error=str(exc))

        root = ctx.worktree_path.resolve()
        needle = query.lower()
        matches: list[str] = []
        for file_path in sorted(target.rglob("*")):
            if not file_path.is_file():
                continue
            if any(skip in file_path.parts for skip in (".git", ".worktrees", "node_modules", "__pycache__")):
                continue
            if file_path.stat().st_size > ctx.security_policy.max_file_size_bytes:
                continue
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if needle in line.lower():
                    rel_file = file_path.relative_to(root).as_posix()
                    matches.append(f"{rel_file}:{idx}: {line.strip()[:160]}")
                    if len(matches) >= 50:
                        return ToolResult(success=True, output="\n".join(matches) + "\n... (truncated)")

        return ToolResult(success=True, output="\n".join(matches) if matches else "No matches found.")
