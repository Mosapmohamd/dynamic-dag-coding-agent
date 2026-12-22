"""Typer + Rich CLI for the Dynamic DAG Coding Agent (Section 6.1)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer
import uvicorn
from dotenv import load_dotenv
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from dag_agent.api import create_app
from dag_agent.config import AppSettings
from dag_agent.core import Orchestrator
from dag_agent.schemas import ClarificationQuestion, ProjectRequest
from dag_agent.storage import TraceStore
from dag_agent.tools import ApprovalRequest

app = typer.Typer(name="dag-agent", help="Dynamic DAG Coding Agent CLI")
console = Console()


@app.command()
def run(
    prompt: str = typer.Argument(..., help="Natural language software development request"),
    name: str = typer.Option("generated-project", "--name", "-n", help="Project name"),
    workspace: str | None = typer.Option(
        None, "--workspace", "-w", help="Target workspace directory"
    ),
    auto_approve: bool = typer.Option(
        False, "--auto-approve", help="Automatically approve sensitive commands"
    ),
) -> None:
    """Execute a software development request using dynamic planning, subagents, and DAG scheduling."""
    load_dotenv()
    settings = AppSettings()

    async def _on_clarification(questions: list[ClarificationQuestion]) -> dict[str, str]:
        console.print(Panel("The Planner needs clarification before generating the DAG:", style="yellow"))
        answers: dict[str, str] = {}
        for q in questions:
            opts = f" (options: {', '.join(q.suggested_options)})" if q.suggested_options else ""
            answers[q.id] = Prompt.ask(f"[bold cyan]{q.question}[/bold cyan]{opts}")
        return answers

    async def _on_approval(req: ApprovalRequest) -> bool:
        console.print(
            Panel(
                f"Agent [bold]{req.agent_id}[/bold] (task `{req.task_id}`) requests approval:\n{req.details}",
                title="Sensitive Action Approval (BR-14)",
                style="bold red",
            )
        )
        return Confirm.ask("Approve this action?", default=False)

    async def _execute() -> None:
        orch = Orchestrator(
            settings=settings,
            auto_approve=auto_approve,
            on_approval_request=_on_approval,
            on_clarification=_on_clarification,
        )
        queue = orch.subscribe()
        request = ProjectRequest(prompt=prompt, project_name=name, target_workspace=workspace)

        async def _printer() -> None:
            while True:
                ev = await queue.get()
                tag = f"[{ev.event_type.value}]"
                task_info = f" ({ev.task_id})" if ev.task_id else ""
                console.print(f"[dim]{ev.timestamp.strftime('%H:%M:%S')}[/dim] [bold cyan]{tag}[/bold cyan]{task_info} {ev.message}")

        printer_task = asyncio.create_task(_printer())
        try:
            report = await orch.run_project(request)
        finally:
            await asyncio.sleep(0.05)
            printer_task.cancel()
            orch.unsubscribe(queue)

        console.print()
        console.print(
            Panel(
                f"Status: [bold]{report.status}[/bold]\n"
                f"Workspace: `{report.workspace_path}`\n"
                f"Completed: {len(report.completed_tasks)} | Failed: {len(report.failed_tasks)} | Blocked: {len(report.blocked_tasks)}\n"
                f"Tokens: {report.kpis.total_prompt_tokens + report.kpis.total_completion_tokens:,} | "
                f"Est. Cost: ${report.kpis.total_estimated_cost_usd:.4f} | "
                f"Wall Time: {report.kpis.total_wall_time_seconds:.2f}s",
                title=f"Run Complete: {report.project_name} ({report.run_id})",
                style="green" if report.status == "completed" else "yellow",
            )
        )

    asyncio.run(_execute())


@app.command()
def runs(limit: int = typer.Option(20, help="Max runs to display")) -> None:
    """List recent execution runs."""
    settings = AppSettings()
    store = TraceStore(settings.runs_dir)
    rows = asyncio.run(store.list_runs(limit=limit))

    table = Table(title="Dynamic DAG Agent Runs")
    table.add_column("Run ID", style="cyan")
    table.add_column("Project", style="bold")
    table.add_column("Status")
    table.add_column("Created At", style="dim")
    for r in rows:
        table.add_row(r["run_id"], r["project_name"], r["status"], r["created_at"])
    console.print(table)


@app.command()
def report(run_id: str = typer.Argument(..., help="Run ID to display report for")) -> None:
    """Render the Final Delivery Report for a run."""
    settings = AppSettings()
    md_path = Path(settings.runs_dir) / run_id / "artifacts" / "final_report.md"
    if not md_path.exists():
        console.print(f"[red]Report not found for run '{run_id}'.[/red]")
        raise typer.Exit(code=1)
    console.print(Markdown(md_path.read_text(encoding="utf-8")))


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Host interface"),
    port: int = typer.Option(8000, help="Port number"),
) -> None:
    """Start the FastAPI control plane and Local Web Dashboard."""
    load_dotenv()
    console.print(f"[bold green]Starting Dynamic DAG Coding Agent server at http://{host}:{port}[/bold green]")
    uvicorn.run(create_app(), host=host, port=port)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
