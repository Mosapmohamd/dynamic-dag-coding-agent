# Dynamic DAG Coding Agent

> **Dynamic Multi-Agent Software Development System** — Autonomous requirement analysis, dynamic agent team generation, DAG-based parallel execution, Git worktree isolation, automated verification, and failure-driven DAG replanning.

[![CI](https://github.com/Mosapmohamd/dynamic-dag-coding-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Mosapmohamd/dynamic-dag-coding-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Control%20Plane-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React + Vite](https://img.shields.io/badge/React%20%2B%20Vite-Live%20Dashboard-61DAFB?logo=react&logoColor=black)](https://vitejs.dev/)
[![LiteLLM + Groq](https://img.shields.io/badge/LLM-LiteLLM%20%2F%20Groq-F55036)](https://docs.litellm.ai/)

Developed by **Mosap Abdel-Ghany** & **Habiba Zain**.

---

## Overview

Traditional AI coding assistants rely on fixed agent roles and static workflows. **Dynamic DAG Coding Agent**, designed and built by **Mosap Abdel-Ghany** and **Habiba Zain**, takes a fundamentally different approach:

1. **Analyzes** any natural-language software development request and flags blocking ambiguities before writing code (`FR-02`).
2. **Dynamically decomposes** the project into a validated **Directed Acyclic Graph (DAG)** of executable tasks with explicit dependencies, file ownership, and acceptance criteria (`FR-03`, `FR-04`).
3. **Generates a custom team of specialized subagents on the fly**—with no hardcoded roles—assigning each agent a tailored system prompt, least-privilege tool permissions, workspace boundaries, and the right LLM tier (`FR-05`, `FR-06`, `BR-01`, `BR-08`).
4. **Executes independent tasks in parallel** inside isolated **Git worktrees**, verifies deliverables & tests before merging into `main`, and triggers **Planner-driven DAG mutations** on failure (`FR-07`–`FR-13`).
5. **Streams live progress and KPIs** to both a Rich CLI and a local React/FastAPI Web Dashboard (`FR-14`–`FR-16`).

---

## System Architecture

```mermaid
flowchart TD
    UI["CLI (Typer/Rich) & Web Dashboard (React/Vite)"] -->|REST / WebSocket| API["FastAPI Control Plane"]
    API --> ORCH["Orchestrator Controller"]

    ORCH --> PLAN["Planner Agent (gpt-oss-120b)"]
    ORCH --> DAGE["DAG Engine (NetworkX Validation & Mutation)"]
    ORCH --> GEN["Dynamic Subagent Generator"]
    ORCH --> SCHED["Async DAG Scheduler"]

    SCHED --> RT["Agent Runtime Pool (Async ReAct Loop)"]
    RT --> MR["Model Router (LiteLLM + Auto RPD Fallback)"]
    RT --> TM["Tool Manager (Least-Privilege & Approval Gates)"]
    TM --> WM["Workspace Manager (Git Worktrees)"]

    SCHED --> VER["Verification Engine (Files, Syntax, Tests)"]
    VER --> INT["Integration Engine (Git Merge & Rollback)"]
    VER -->|Failure Context| REC["Retry & Planner Replanning"]
    REC -->|Mutate DAG| PLAN

    ORCH --> TRACE["Trace & Artifact Store (SQLite + JSONL)"]
    SCHED --> TRACE
```

---

## Key Capabilities

- **Dynamic Team & DAG Generation (`BR-01`):** No predefined agent team; the Planner creates only the specialized subagents required for the incoming project.
- **Validated & Mutable DAG Engine (`NetworkX`):** Enforces acyclicity (`BR-05`), valid dependency references (`BR-04`), mandatory acceptance criteria (`BR-03`), and supports atomic runtime mutations (`split_task`, `add_task`, `remove_task`, `merge_tasks`, `update_dependencies`, `reassign_task`, `replace_agent`) while preserving completed tasks (`FR-11`).
- **Tiered LLM Routing & Automatic Fallback (`FR-06`, `NFR-08`):** Powered by **LiteLLM** with a Planner-Large / Executor-Small strategy on **Groq** (plus optional local Ollama, OpenAI, Gemini, or Anthropic models):
  | Role / Tier | Default Model (`configs/models.yaml`) | Responsibility |
  |---|---|---|
  | **Planner (`high`)** | `groq/openai/gpt-oss-120b` | Requirement analysis, DAG generation, and failure replanning |
  | **Coding Executor (`medium`)** | `groq/qwen/qwen3.8-27b` | Core coding, API development, testing, verification (+ Planner RPD fallback) |
  | **Fast Executor (`fast`)** | `groq/openai/gpt-oss-20b` | Project scaffolding, documentation, simple tasks (+ final fallback) |
  - Includes automatic `429` TPM retry-after backoff and seamless model fallback on daily RPD exhaustion.
- **Parallel Git Worktree Isolation (`Section 6.7`, `FR-13`):** Every task runs in its own `.worktrees/<task>` branch and merges into `main` only after verification passes, with automatic conflict detection and rollback (`BR-10`).
- **Least-Privilege Security & Approval Gates (`NFR-04`, `BR-08`, `BR-14`):** Strict workspace path jailing (blocking `..` traversal), per-agent tool allowlists, write-path glob scoping, blocked dangerous commands, and human approval prompts for sensitive shell operations.
- **Full Traceability & KPI Reporting (`FR-15`, `FR-16`, `Section 12`):** Persists SQLite + `trace.jsonl` event logs, versioned DAG snapshots, agent specs, and automated `final_report.md` / `final_report.json`.

---

## Verified End-to-End Smoke Benchmark

![Live Web Dashboard — 6/6 Tasks Completed](docs/dashboard-demo.png)

In live validation on Groq (`smoke-todo-api`, Run ID `cf2b690869f2`), the system dynamically planned a 4-stage, 6-task DAG (with a 3-way parallel stage), spawned 6 specialized subagents, generated a complete FastAPI Todo REST API with Pydantic models, in-memory storage, documentation, and a passing `pytest` suite, and merged every branch cleanly into `main` (see full [Evaluation Report](docs/evaluation_report.md)):

| Metric (BRD Section 12) | Measured Result |
|---|---|
| **DAG Validity Rate** | `100.0%` |
| **Task Completion Rate** | `100.0%` (`6 / 6` tasks) |
| **Test Pass Rate** | `100.0%` |
| **Integration Success Rate** | `100.0%` |
| **Recovery Success Rate** | `100.0%` |
| **Estimated LLM Cost** | `$0.0323` (`141,893` total tokens) |

---

## Repository Structure

```text
Dynamic DAG Coding Agent/
├── Business Requirements Document (BRD).md
├── pyproject.toml
├── configs/
│   ├── models.yaml               # Tiered LLM registry (Groq + optional local Ollama)
│   └── policies.yaml             # Concurrency, timeouts, retries, and security policies
├── src/dag_agent/
│   ├── schemas/                  # Pydantic v2 domain models (project, dag, agent, execution)
│   ├── core/                     # DAGEngine, async DAGScheduler, Orchestrator
│   ├── agents/                   # PlannerAgent, SubagentGenerator, AgentRuntime, Verifier, Integrator
│   ├── llm/                      # LiteLLMClient (retry-after & RPD fallback), ModelRouter
│   ├── tools/                    # Sandboxed filesystem, terminal, git tools, ToolRegistry, ApprovalManager
│   ├── workspace/                # Git worktree WorkspaceManager
│   ├── storage/                  # SQLite + JSONL TraceStore & Section 12 KPI metrics
│   ├── api/                      # FastAPI REST + WebSocket control plane
│   └── cli/                      # Typer + Rich CLI (`dag-agent`)
├── web/                          # React + Vite + TypeScript live DAG dashboard
└── tests/
    ├── unit/                     # Schema, DAG engine, worktree, router, tool, planner, runtime tests
    ├── integration/              # Parallel DAG, failure recovery/replan, and FastAPI lifecycle tests
    └── e2e/                      # Smoke & NTI Training Platform (BRD Section 14) benchmark harness
```

---

## Quick Start

### 1. Clone & Configure Environment

```bash
git clone https://github.com/Mosapmohamd/dynamic-dag-coding-agent.git
cd dynamic-dag-coding-agent
cp .env.example .env
# Edit .env and add your GROQ_API_KEY
```

### 2. Install Python Dependencies (`uv`)

```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
```

### 3. Build the Local Web Dashboard

```powershell
npm --prefix web install
npm --prefix web run build
```

---

## Usage

### Launch the Local Web Dashboard & API Server

```powershell
.venv\Scripts\dag-agent.exe serve --port 8000
```
Open **http://127.0.0.1:8000** in your browser to submit requests, watch DAG stages execute in real time, inspect generated subagents, approve sensitive commands, and view KPIs.

### Run a Project Directly via CLI

```powershell
.venv\Scripts\dag-agent.exe run "Build a FastAPI REST API for managing books with SQLite and pytest tests" --name books-api
```
- Use `--workspace <path>` to write generated files to a custom directory (defaults to `.runs/<run_id>/workspace`).
- Use `--auto-approve` to skip interactive approval prompts for sensitive commands.

### Inspect Runs & Final Reports

```powershell
.venv\Scripts\dag-agent.exe runs
.venv\Scripts\dag-agent.exe report <run_id>
```

### Run Validation Benchmarks (BRD Section 14)

```powershell
# Smoke benchmark (FastAPI Todo REST API + pytest)
.venv\Scripts\python.exe tests\e2e\nti_benchmark.py smoke

# Full NTI Training Platform validation (Next.js + FastAPI + PostgreSQL)
.venv\Scripts\python.exe tests\e2e\nti_benchmark.py nti
```

### Run the Automated Test Suite

```powershell
.venv\Scripts\pytest.exe -v
```

---

## Contributors & Project Team

This project was architected, implemented, and validated collaboratively by:

| Contributor | Email | Role |
|---|---|---|
| **Mosap Abdel-Ghany** | [abdelghanymosap@gmail.com](mailto:abdelghanymosap@gmail.com) | Co-Author & Core Systems Engineer |
| **Habiba Zain** | [zain.habiba0@gmail.com](mailto:zain.habiba0@gmail.com) | Co-Author & Contributor |

If you have questions, feedback, or collaboration inquiries, feel free to reach out to **Mosap Abdel-Ghany** or **Habiba Zain** via email or open an issue on the [GitHub repository](https://github.com/Mosapmohamd/dynamic-dag-coding-agent).
