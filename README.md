# Dynamic DAG Coding Agent

A local-first, Python-based **Dynamic Multi-Agent Software Development System** that transforms natural-language software requests into verified deliverables using dynamic planning, on-demand specialized subagents, DAG-based parallel execution, Git worktree isolation, automated verification, and failure-driven DAG replanning.

## Key Capabilities

- **Dynamic Team & DAG Generation (No Fixed Roles):** The Planner Agent analyzes requirements, detects blocking ambiguities, decomposes work into tasks with explicit acceptance criteria, and generates specialized subagents tailored to the project.
- **Validated & Mutable DAG Engine:** Built on `NetworkX`, enforcing acyclicity, valid dependencies, and atomic runtime mutations (`split_task`, `add_task`, `remove_task`, `merge_tasks`, `update_dependencies`, `reassign_task`, `replace_agent`) while preserving completed tasks.
- **Unified LLM Routing (Groq Default):** Powered by `LiteLLM` with Groq pre-configured (`groq/llama-3.3-70b-versatile`, `groq/qwen/qwen3-32b`, `groq/llama-3.1-8b-instant`) plus optional local Ollama / OpenAI / Gemini / Anthropic support via `configs/models.yaml`.
- **Parallel Git Worktree Isolation:** Independent DAG tasks run concurrently in isolated `git worktree` branches and merge cleanly into `main` with conflict detection and rollback on failed verification.
- **Least-Privilege Tool Security & Approval Gates:** Workspace path jailing, per-agent tool allowlists, write-path scoping, blocked dangerous commands, and interactive human approval gates for sensitive operations.
- **CLI & Local Web Dashboard:** Live Rich CLI (`dag-agent`) + FastAPI/WebSocket control plane + React/Vite dashboard showing live DAG stages, generated subagents, execution traces, pending approvals, and Section 12 KPIs.

## Quick Start

### 1. Configure Environment & Groq API Key

```bash
cp .env.example .env
# Edit .env and set your GROQ_API_KEY
```

### 2. Install Python Dependencies

```bash
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
```

### 3. Build the Web Dashboard (Optional for `dag-agent serve`)

```bash
npm --prefix web install
npm --prefix web run build
```

## Usage

### Run a Project via CLI

```bash
.venv/Scripts/dag-agent run "Build a FastAPI Todo REST API with pytest tests" --name todo-api
```

### Start the Local Web Dashboard & API Server

```bash
.venv/Scripts/dag-agent serve --port 8000
# Open http://127.0.0.1:8000 in your browser
```

### Inspect Past Runs & Reports

```bash
.venv/Scripts/dag-agent runs
.venv/Scripts/dag-agent report <run_id>
```

### Run the Validation Benchmarks (BRD Section 14)

```bash
# Quick smoke benchmark (FastAPI Todo API)
.venv/Scripts/python tests/e2e/nti_benchmark.py smoke

# Full NTI Training Platform validation (Next.js + FastAPI + PostgreSQL)
.venv/Scripts/python tests/e2e/nti_benchmark.py nti
```

## Running Tests

```bash
.venv/Scripts/pytest -v
```
