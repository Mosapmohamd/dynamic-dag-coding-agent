"""Task output verification engine (Section 6.8, FR-12, BR-10)."""

from __future__ import annotations

import asyncio
import py_compile
from pathlib import Path

from dag_agent.schemas import TaskNode, VerificationCheck, VerificationResult


class VerificationEngine:
    """Validates task deliverables, syntax, and automated verification commands."""

    async def verify_task(
        self,
        task: TaskNode,
        worktree_path: Path,
        modified_files: list[str],
        command_timeout_seconds: int = 120,
    ) -> VerificationResult:
        checks: list[VerificationCheck] = []
        root = Path(worktree_path).resolve()

        # 1. Expected deliverable files check
        for expected in task.expected_outputs:
            clean = expected.strip()
            if not clean or " " in clean or "*" in clean:
                continue
            target = (root / clean).resolve()
            exists = target.exists()
            checks.append(
                VerificationCheck(
                    name=f"deliverable_exists:{clean}",
                    passed=exists,
                    details=f"Found {clean}" if exists else f"Missing expected output: {clean}",
                )
            )

        # 2. Fast Python syntax check on modified .py files
        for rel in modified_files:
            if not rel.endswith(".py"):
                continue
            py_path = (root / rel).resolve()
            if not py_path.exists():
                continue
            try:
                py_compile.compile(str(py_path), doraise=True)
                checks.append(
                    VerificationCheck(
                        name=f"python_syntax:{rel}",
                        passed=True,
                        details="Valid Python syntax",
                    )
                )
            except py_compile.PyCompileError as exc:
                checks.append(
                    VerificationCheck(
                        name=f"python_syntax:{rel}",
                        passed=False,
                        details=str(exc),
                    )
                )

        # 3. Task-specific verification commands (unit tests, linters, builds)
        for idx, cmd in enumerate(task.verification_commands, start=1):
            check = await self._run_command_check(
                name=f"verify_cmd_{idx}",
                command=cmd,
                cwd=root,
                timeout=command_timeout_seconds,
            )
            checks.append(check)

        # Ensure at least one check ran if the task produced files or had criteria
        if not checks:
            checks.append(
                VerificationCheck(
                    name="non_empty_execution",
                    passed=True,
                    details=f"Task completed with {len(modified_files)} modified file(s).",
                )
            )

        all_passed = all(c.passed for c in checks)
        failed_names = [c.name for c in checks if not c.passed]
        summary = (
            f"All {len(checks)} verification check(s) passed."
            if all_passed
            else f"Verification failed ({len(failed_names)}/{len(checks)} failed): {', '.join(failed_names)}"
        )

        return VerificationResult(
            task_id=task.task_id,
            passed=all_passed,
            checks=checks,
            summary=summary,
        )

    @staticmethod
    async def _run_command_check(
        name: str, command: str, cwd: Path, timeout: int
    ) -> VerificationCheck:
        # Defensively strip accidental tool prefixes (e.g. "run_command:pytest")
        cleaned_cmd = command.strip()
        for prefix in ("run_command:", "shell:", "bash:", "cmd:"):
            if cleaned_cmd.lower().startswith(prefix):
                cleaned_cmd = cleaned_cmd[len(prefix) :].strip()
                break

        try:
            proc = await asyncio.create_subprocess_shell(
                cleaned_cmd,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return VerificationCheck(
                name=name,
                passed=False,
                command=command,
                details=f"Verification command timed out after {timeout}s.",
            )
        except OSError as exc:
            return VerificationCheck(
                name=name,
                passed=False,
                command=command,
                details=f"Failed to execute verification command: {exc}",
            )

        out = (
            stdout_b.decode("utf-8", errors="replace")
            + "\n"
            + stderr_b.decode("utf-8", errors="replace")
        ).strip()
        if len(out) > 2000:
            out = out[:2000] + "\n... (truncated)"

        return VerificationCheck(
            name=name,
            passed=(proc.returncode == 0),
            command=command,
            details=out or f"Exited with code {proc.returncode}",
        )
