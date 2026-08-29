# Human-Guided Data Agent

A multi-agent data workflow that turns a raw CSV into a production-grade dataset and then into evidence-backed analysis, with a human approving every business decision along the way.

This project is a demonstration of three things:

- **Multi-agent orchestration** — a LangGraph state machine that hands work between a profiler, a planner, a coder, and an analyst, each a separately configured agent with its own prompt, tool set, and middleware stack.
- **Remote sandboxed execution** — every run gets an isolated Daytona sandbox. All model-authored code (cleaning scripts, DuckDB queries, Matplotlib/Plotly rendering) executes there, never on the host.
- **Agent skills** — reusable, versioned capability files mounted into the agents through a virtual filesystem, so domain knowledge lives in `SKILL.md` documents rather than being baked into prompts.

## System overview

![Architecture](image.png)

A run is created the moment a file is selected: the backend provisions a sandbox, installs the analysis toolchain inside it, and uploads the CSV. The agent graph is built lazily, only once the user submits a problem statement.

## Multi-agent design

The cleaning workflow is a linear `StateGraph`: `csv_profile → planner → coder → END`. State (`WorkflowState`) carries the message history, the local CSV path, the structured plan, and the coder's output between nodes.

### Profiler node

Runs a standalone pandas/numpy profiler (`csv_profiler_langchain_tool.py`) that reports per-column semantic types, missingness classification, cardinality, outlier bounds, ID-column detection, whitespace and pattern anomalies, and column-name issues. The node constructs the `AIMessage` / `ToolMessage` pair by hand and injects the profile into the conversation so downstream agents reason from statistics rather than from raw rows.

### Planner agent

A `create_agent` instance running on Fireworks (`deepseek-v4-flash`, temperature 0) with:

- **Tools** — `execute_in_sandbox` (for spot-checking ambiguous rows) and `ask_user`.
- **Structured output** — emits a `CleaningInstructionSet` (ordered `CleaningStep` objects, each with target columns, problem category, rationale grounded in a profile statistic, and any assumption) via `ToolStrategy`. The Pydantic schema is represented as a tool call rather than a provider-native `response_format`, because Fireworks rejects native structured output when other tools are present.
- **Middleware** — `FilesystemMiddleware` + `SkillsMiddleware` (skill access), `HumanInTheLoopMiddleware` (interrupts on `ask_user`), `TodoListMiddleware` (an enforced question checklist built before the first question is asked).

The planner's contract: every profile-flagged issue maps to a plan step or an explicit "unaddressed" entry; any decision that would change pipeline behaviour on future data goes to the human as one atomic question with exactly three options.

### Coder agent

A `create_agent` with `execute_in_sandbox` and `TodoListMiddleware`. It builds a single reusable cleaning script incrementally inside the sandbox — implementing and validating one `CleaningStep` at a time, logging before/after statistics — and writes `results.csv` and `report.md`. It works through DuckDB and pandas aggregations and never materialises the full raw dataset.

### Analyst agent

Built separately from the graph (`build_analyst_agent`) and stateful across turns via its own checkpointer thread. It reuses the run's existing sandbox, so the cleaned dataset is already present. Every figure it reports is backed by a DuckDB query executed in the same turn. Charts are rendered as standalone PNGs; dashboards are single self-contained HTML files that follow the `dashboard-builder` skill. Generated files are discovered by scanning the output directory and hashing contents, so only new or changed artefacts are pulled back.

## Sandboxing

- **One sandbox per run.** `AgentRuntime.create()` provisions a Daytona sandbox, disables the inactivity autostop (a run can pause indefinitely for human input), installs `duckdb`, `matplotlib`, and `plotly`, then uploads and verifies the CSV.
- **All generated code runs remotely.** The only execution primitive exposed to the models is `execute_in_sandbox(command)`, which shells into the sandbox and returns exit code and output. The host process never runs model-authored code.
- **The sandbox spans phases.** After cleaning completes it stays alive so the analyst can query the same `results.csv` without re-uploading. It is deleted when the run is deleted or a new run starts.
- **Fixed paths.** Raw input at `/home/daytona/data/dataset.csv`, deliverables at `/home/daytona/results.csv` and `/home/daytona/report.md`, analyst visuals under `/home/daytona/analysis_outputs/`.

## Skills

Skills are `SKILL.md` files under `backend/skills/<name>/`. They are mounted read-only into the planner and analyst through a `FilesystemBackend` in virtual mode, exposed to the agent at `/skills/`. The agent reads the relevant skill before acting; the knowledge is never inlined into the system prompt.

- **`data-cleaning-best-practices`** — maps profiler findings (MCAR/MAR/MNAR missingness, exact vs. fuzzy duplicates, ID handling, schema contracts, outlier flagging, categorical canonicalisation, continuous validation) to the industry-standard remedy and the trade-offs the planner must weigh.
- **`dashboard-builder`** — a fixed design-token system (three themes, a bento grid, a widget vocabulary, one signature motion moment per dashboard) that keeps analyst dashboard output consistent across runs.

Changing a skill changes agent behaviour directly.

## Human-in-the-loop

`HumanInTheLoopMiddleware` interrupts graph execution whenever an agent calls `ask_user`. The run status becomes `waiting_for_human` and the frontend renders a blocking modal. The answer is fed back with `Command(resume=...)` and the `InMemorySaver` checkpointer restores the exact interrupted state. `ask_user` input is schema-validated: one single-line question containing exactly one `?`, and three distinct single-line options.

Progress is surfaced through a `BaseCallbackHandler` that emits short, sanitised activity lines (tool names only, never arguments or data), and the final response is post-processed to strip sandbox paths and file listings.

## Workflow modes

| Mode | Upload target | Path |
|---|---|---|
| **Cleaning** | `/home/daytona/data/dataset.csv` | profile → plan → code → analyst |
| **Analysis** | `/home/daytona/results.csv` | analyst only |

Analysis mode treats the upload as already-clean and goes straight to the analyst agent, skipping the planner and coder.

## API

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/uploads` | Create the sandbox and upload the CSV (`dataset` file, `mode` field) |
| `POST` | `/api/runs/{id}/start` | Start the cleaning graph with a problem statement |
| `GET` | `/api/runs/{id}` | Poll the `RunSnapshot` (events, status, pending question, artifacts, analyst state) |
| `POST` | `/api/runs/{id}/answer` | Answer a planner question and resume |
| `POST` | `/api/runs/{id}/analysis/start` | Start the analyst |
| `POST` | `/api/runs/{id}/analysis/messages` | Send an analyst chat message |
| `POST` | `/api/runs/{id}/analysis/answer` | Answer an analyst question and resume |
| `GET` | `/api/runs/{id}/artifacts/{results.csv\|report.md}` | Download a deliverable |
| `GET` | `/api/runs/{id}/analysis/files/{file_id}` | Fetch a generated chart or dashboard |
| `DELETE` | `/api/runs/{id}` | Delete the run and its sandbox |

Run status: `uploading → ready → running → waiting_for_human ↔ running → completed` (or `failed`).

## Tech stack

- **Orchestration** — LangGraph `StateGraph`, `langchain.agents.create_agent`, `deepagents` filesystem/skills middleware
- **Model** — Fireworks AI (`deepseek-v4-flash`) via `langchain-fireworks`
- **Sandbox** — Daytona via `langchain-daytona`
- **In-sandbox analysis** — DuckDB, pandas, Matplotlib, Plotly
- **Backend** — FastAPI, in-process `RunManager` with per-run `RLock` and a shared `ThreadPoolExecutor`
- **Frontend** — Streamlit (`st.fragment` polling, `st.dialog` decision modals)
- **Tooling** — `uv` for dependency management, Docker Compose for the full stack

## Repository layout

```
backend/
  app/
    main.py                        FastAPI routes
    run_manager.py                 run lifecycle, threading, state
    agent_graph.py                 the graph, agents, prompts, sandbox runtime
    models.py                      Pydantic request/response and enums
    settings.py                    environment configuration
    csv_profiler_langchain_tool.py vendored CSV profiler (also a CLI)
  skills/
    data-cleaning-best-practices/SKILL.md
    dashboard-builder/SKILL.md
frontend/
  app.py                           Streamlit UI
  api_client.py                    typed backend client
sql_agent/                         earlier single-agent prototype (DuckDB only, no HITL)
SQL_agent.ipynb                    initial notebook sketch
docker-compose.yml
```

## Running locally

Requires Python 3.13 and [`uv`](https://docs.astral.sh/uv/). Docker images pin Python 3.12.

```bash
uv sync

# backend  (from backend/)
cp .env.example .env          # set DAYTONA_API_KEY and FIREWORKS_API_KEY
uv run uvicorn app.main:app --reload --port 8000

# frontend (from frontend/, separate terminal)
BACKEND_URL=http://localhost:8000 uv run streamlit run app.py
```

PowerShell frontend command:

```powershell
$env:BACKEND_URL="http://localhost:8000"; uv run streamlit run app.py
```

The Streamlit app opens at `http://localhost:8501`.

### Docker Compose

```bash
cp backend/.env.example backend/.env   # fill in the keys
docker compose up --build
```

Frontend on `http://localhost:8501`, backend on `http://localhost:8000`.

## Environment

| Variable | Default | Purpose |
|---|---|---|
| `DAYTONA_API_KEY` | — | Daytona sandbox provisioning (required) |
| `FIREWORKS_API_KEY` | — | Fireworks model access (required) |
| `FIREWORKS_MODEL` | `accounts/fireworks/models/deepseek-v4-flash` | Model id for every agent |
| `AGENT_FILESYSTEM_ROOT` | `backend/` | Root for the skills virtual filesystem |
| `RUNTIME_DIR` | `backend/runtime/` | Local store for the uploaded CSV copy |
| `MAX_UPLOAD_MB` | `200` | Upload size limit |
| `MAX_CONCURRENT_RUNS` | `4` | `ThreadPoolExecutor` worker count |
| `DELETE_SANDBOX_ON_COMPLETE` | `false` | Whether to drop the sandbox as soon as cleaning finishes |
