# Evaluation Report — Dynamic DAG Coding Agent

**Authors:** Mosap Abdel-Ghany (`abdelghanymosap@gmail.com`) & Habiba Zain (`zain.habiba0@gmail.com`)  
**Reference:** `Business Requirements Document (BRD).md` — Sections 12 (KPIs) & 14 (Validation Project)

---

## 1. Automated Test Suite Verification

All core subsystems were verified with deterministic unit, integration, and harness tests (`pytest -v`):

| Test Suite | Coverage | Result |
|---|---|---|
| `tests/unit/test_phase1_schemas_and_storage.py` | Configs, Pydantic schemas (`BR-03`), blocking clarifications (`FR-02`), SQLite + JSONL `TraceStore`, KPI calculation | Passed |
| `tests/unit/test_phase2_dag_and_workspace.py` | Cycle rejection (`BR-05`), unknown dependency rejection (`BR-04`), parallel layers, blocking propagation (`BR-06`), `SPLIT_TASK` mutation preserving completed nodes (`FR-11`), parallel Git worktrees & conflict rollback (`BR-10`) | Passed |
| `tests/unit/test_phase3_llm_and_tools.py` | Tiered `ModelRouter` (`FR-06`), `429` retry-after parsing, least-privilege tool scoping (`BR-08`), path traversal jailing (`BR-09`), approval gates (`BR-14`) | Passed |
| `tests/unit/test_phase4_planner_and_runtime.py` | `PlannerAgent`, `SubagentGenerator`, and async `AgentRuntime` tool loop | Passed |
| `tests/integration/test_phase5_orchestrator_workflows.py` | Parallel diamond DAG execution (`Workflow 1 & 2`) and failure recovery with Planner DAG mutation (`Workflow 3`) | Passed |
| `tests/integration/test_phase6_api_and_cli.py` | FastAPI control plane, run lifecycle, workspace file browser, path traversal protection, ZIP download | Passed |
| `tests/e2e/test_phase7_e2e_harness.py` | Smoke & NTI Training Platform (Section 14) benchmark definitions | Passed |

---

## 2. Live Groq End-to-End Smoke Benchmark (`smoke-todo-api`)

- **Run ID:** `cf2b690869f2`
- **Model Strategy:**
  - Planner (`high`): `groq/openai/gpt-oss-120b`
  - Coding Executors (`medium`): `groq/qwen/qwen3.8-27b`
  - Fast Executors (`fast`): `groq/openai/gpt-oss-20b`
- **Generated DAG:** 4 stages, 6 tasks (`t1_scaffold` -> parallel [`t2_models`, `t3_storage`, `t6_docs`] -> `t4_api` -> `t5_tests`)
- **Generated Dynamic Team:** 6 specialized subagents (`Project Scaffolder`, `Model Engineer`, `Storage Developer`, `API Developer`, `Test Writer`, `Documentation Writer`)

### Measured KPIs (BRD Section 12)

| KPI | Measured Value | Notes |
|---|---|---|
| **DAG Validity Rate** | `100.0%` | Validated on first generation with zero cycles |
| **Task Completion Rate** | `100.0%` (`6 / 6`) | All 6 tasks passed verification and merged into `main` |
| **Parallelization Speedup** | `1.02x` | Stage 2 ran 3 tasks concurrently under Groq TPM rate limits |
| **Recovery Success Rate** | `100.0%` | Transient tool errors recovered cleanly |
| **Test Pass Rate** | `100.0%` | All deliverable checks, Python syntax checks, and generated `pytest` suite passed |
| **Integration Success Rate** | `100.0%` | 6/6 isolated Git worktree branches merged cleanly into `main` |
| **Total Tokens (Prompt / Completion)** | `122,834 / 19,059` | `141,893` total tokens |
| **Estimated Cost (USD)** | `$0.0323` | Tiered Groq routing kept cost minimal |
| **Wall Time** | `834.66s` | Includes Groq free-tier TPM rate-limit backoff pauses |

---

## 3. NTI Training Platform Validation Harness (BRD Section 14)

The full validation prompt for the **NTI Training Platform** (Next.js + FastAPI + PostgreSQL — public landing page, JWT auth, Student/Instructor/Admin RBAC, courses, dashboards, assignments, submissions, learning materials, notifications, and automated tests) is packaged in `tests/e2e/nti_benchmark.py`.

To execute the full live NTI validation run and generate its KPI report:

```powershell
.venv\Scripts\python.exe tests\e2e\nti_benchmark.py nti
```

All artifacts (`requirements.json`, `dag_v*.json`, `agents.json`, `trace.jsonl`, `final_report.md`, and the integrated Git workspace) are automatically persisted under `.runs/<run_id>/`.
