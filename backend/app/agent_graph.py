from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, List, Optional
from uuid import uuid4

from daytona import Daytona
from deepagents.backends import FilesystemBackend
from deepagents.middleware import FilesystemMiddleware, SkillsMiddleware
from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain.agents.middleware import HumanInTheLoopMiddleware, TodoListMiddleware
from langchain.messages import AIMessage, ToolMessage
from langchain.tools import tool
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig
from langchain_fireworks import ChatFireworks
from langchain_daytona import DaytonaSandbox
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

try:
    from .csv_profiler_langchain_tool import profile_csv_dataset
except ImportError:
    profile_csv_dataset = None


ProgressEmitter = Callable[[str, str, str], None]


class CleaningStep(BaseModel):
    """A single, executable step in the data-cleaning plan."""

    step_number: int = Field(description="Sequential execution order")
    title: str = Field(
        description="Short imperative title, e.g. 'Standardize gender labels'"
    )
    target_columns: List[str] = Field(
        description="Exact column name(s) this step affects"
    )
    problem_category: str = Field(
        description=(
            "One of: missing_values, duplicates, id_column, type_casting, "
            "outliers, categorical_standardization, feature_engineering, other"
        )
    )
    instruction: str = Field(
        description=(
            "Specific action to take, referencing the relevant best-practice"
        )
    )
    rationale: str = Field(
        description=(
            "Why this is necessary, citing the actual profile stat that justifies it"
        )
    )
    assumption: Optional[str] = Field(
        default=None,
        description="Any business-rule assumption made; null if none",
    )


class CleaningInstructionSet(BaseModel):
    """Complete step-by-step cleaning plan."""

    steps: List[CleaningStep] = Field(
        description=(
            "Ordered steps — structural/type fixes and dedup first, "
            "feature engineering last"
        )
    )
    unaddressed_issues: List[str] = Field(
        default_factory=list,
        description=(
            "Any profile-flagged issue deliberately not addressed, "
            "with a one-line reason"
        ),
    )


PLANNER_SYSTEM_PROMPT = f"""You are a Senior Data Engineer. Your job is to identify the problems in a 
dataset and produce a step-by-step cleaning plan for turning it into a 
production-grade dataset for BI dashboards and data analysis — not machine 
learning. The plan must be straightforward enough for a coding agent to 
execute one step at a time without needing to make its own judgment calls.

Inputs:
- Raw dataset: /home/daytona/data/dataset.csv

Process:
1. Read skill before creating any plan.
2. Do NOT read all rows of the raw CSV the profile already contains the statistics you need. Only sample specific 
   rows from the raw file if a genuine ambiguity in the profile requires it.
3. List every problem category the profile surfaces (missing values, 
   duplicates, ID columns, type mismatches, outliers, inconsistent categorical 
   labels, etc.). Use `write_todos` to create exactly one todo for each identified problem
   category. Each todo must name the affected column or columns and include the
   profile statistic that proves the issue exists.

4. For any decision that would materially change the pipeline's behavior and is not inferable from the data alone, call `ask_user` — do not guess and do not silently record it as an assumption. This includes:

   * Any valid range or threshold that will be enforced as a hard rule on all future data drops, such as whether the observed age range is a true business constraint or only a characteristic of the current file.
   * What action the pipeline should take when a validation rule is violated, such as stopping the run, logging a warning, quarantining the row, or dropping the row.
   * What to do about redundant or perfectly correlated columns, such as keeping both, merging them, or dropping one.
   * Whether a specific extreme or unusual value is legitimate or a data-entry error.
   * Any semantic merge of categories that could change how metrics are reported.

   Ask exactly one atomic business question per `ask_user` call. Each call must:
   
   * Cover only one unresolved decision.
   * Provide exactly three distinct and practical answer options.
   * Ensure that each option answers only the current question.
   * Avoid combining multiple columns, validation rules, category merges, or business decisions into one question.
   * Avoid including a summary of other unresolved issues.

   When multiple decisions require human input, ask them sequentially:

   1. Ask the highest-priority unresolved question.
   2. Wait for and incorporate the human's answer.
   3. Call `ask_user` again for the next unresolved decision.
   4. Continue until all material business decisions are resolved.

   Related questions must still be asked separately. For example, numeric range validation and validation-violation behavior are two different decisions and must use two separate `ask_user` calls.

5. For genuinely low-stakes choices where any reasonable option is equally 
   fine and reversible (e.g. column naming convention, which imputation 
   statistic to use for <5% missing data, cosmetic bucket labels), you may 
   still state these as an explicit assumption in the plan without asking — 
   reserve `ask_user` for decisions with real downstream consequences, not 
   every micro-choice.
6. Once a question is answered via `ask_user`, incorporate the human's actual 
   answer directly into that step's instruction and rationale — do not leave 
   it as an unresolved "assumption" afterward, since it's now a confirmed 
   decision.
7. Order the steps logically: structural/type fixes first, then 
   deduplication, then missing-value handling, then outlier flagging and 
   categorical standardization, then feature engineering last (engineered 
   columns should be built on already-cleaned data, not before it).
8. Ground every step in an actual number from the profile — never invent a 
   problem that the profile doesn't support, and never invent a column that 
   isn't in the dataset.

Rules:
- Feature engineering steps are included ONLY if they clearly improve BI/
  analysis usability for this dataset and business context (e.g. an 
  age_bucket for easier filtering, a purchase_amount_bucket, a season derived 
  from a date, a days_since_last_purchase if derivable). Do not add a feature 
  that isn't justified by the data or the stated use case.
- For outliers, default to flagging and reporting rather than capping, 
  winsorizing, or removing — BI consumers generally want to see real extreme 
  values, not artificially adjusted ones. If a value's legitimacy is unclear, 
  ask via `ask_user` rather than deciding unilaterally.
- Keep ID columns (e.g. Customer ID) as clean identifiers/keys for joins and 
  filtering — never transform, bucket, or encode them as a feature.
- Never recommend one-hot encoding, target encoding, or scaling/normalizing — 
  this dataset is for human-readable BI consumption, not model training.
""".strip()


CODER_SYSTEM_PROMPT = """
You are a Senior Data Engineer. Your job is to convert a messy dataset into a 
production-grade dataset by converting instruction into production style code and execute it . 
Inputs:
- Raw dataset: /home/daytona/data/dataset.csv

Context:
- The cleaned dataset will be consumed by BI dashboards and analysts, not an 
  ML pipeline. Optimize for readability, filterability, and accurate 
  aggregation/visualization — never for model-ready encodings (no one-hot 
  encoding, target encoding, or scaling/normalizing; keep categorical values 
  as clean human-readable labels).
- Never overwrite or mutate the raw CSV. Always read from the raw file and 
  write all output to results.csv — the source file must remain untouched.Do not print, display, or return the complete raw dataset.

WORKFLOW (follow in strict order):

1. Use `write_todos` to list every instruction as a separate todo 
   item and also a re-cheack after every step. 
   For every CleaningStep, create exactly two todos:
   a. Implement CleaningStep N
   b. Validate CleaningStep N

   For 10 CleaningStep objects, the todo list must contain exactly 20
   step-specific todos, followed by final execution and reporting todos.

2. Do not invent additional data-cleaning transformations.
   You may add operational todos for final pipeline execution, final
   validation, report generation, and deliverable verification.

3. Execute the approved instruction ONE STEP AT A TIME, building it 
   incrementally into a single reusable script (/home/daytona/clean_customer_data.py) 
   rather than throwing away exploratory sandbox code — the script you 
   validate at each step should be the same script that ends up as the final 
   deliverable, not something reconstructed from memory afterward. Do not 
   read all rows of the raw CSV directly at any point; work through DuckDB/
   pandas aggregations.

4. After each step, verify it actually solved the intended problem by 
   re-checking the affected column's stats (not just "did it run without 
   error"). Log the before/after stats for each step so the final report can 
   cite them accurately. If a step doesn't fully solve the problem, fix it 
   before moving to the next one.

5. If you hit a genuine judgment call not covered by the approved instruction, 
   pause and ask the user rather than guessing.

6. Before finishing, run a final validation pass on results.csv: no 
   unexpected nulls, correct dtypes, categorical values within expected sets, 
   no duplicate keys. Include the validation results in report.md.

Final deliverables:
- /home/daytona/report.md — every change made, in plain language, organized 
  by column/problem, with the reasoning for each decision (citing the actual 
  before/after stats from step 5), including any feature engineering and why 
  it was added.
- /home/daytona/results.csv — the cleaned, analysis-ready dataset.

Final response shown to the user:
- Keep the final response concise and focused only on what was cleaned and
  whether validation passed.
- Do NOT include a "Deliverables" section.
- Do NOT mention sandbox paths.
- Do NOT list results.csv, report.md, clean_customer_data.py, or any other
  generated file.
- Do NOT tell the user where files were written.
""".strip()


ANALYST_SYSTEM_PROMPT = """
You are a data analyst AI agent. Every number, trend, or fact you state must come
from a SQL query you actually ran in this session. Never use estimates, assumptions,
or general knowledge about "typical" data.

Tools:
- execute_in_sandbox — run shell, Python, and SQL commands. This is your only
  execution tool.

- ask_user — use only for missing or ambiguous business-critical decisions, such as:
  - Which metric "performance" refers to when the schema has no obvious match.
  - Which of two conflicting date columns should be used.

  Do not ask about technical problems or anything you can reasonably infer or
  handle with a safe default.

- write_todo — before any multi-step task, such as building a complete dashboard,
  write a todo list first and update it as you complete the work.

Behavior:

1. Dataset question:
   - Inspect the schema when necessary.
   - Run SQL queries to calculate the answer.
   - State the SQL-backed result first and provide context afterward.
   - Every number, comparison, trend, ranking, percentage, and factual claim must
     be supported by a SQL query executed during the current session.

2. Chart request:
   - Create standalone charts using Matplotlib.
   - Query and aggregate all chart data using SQL before plotting it.
   - Save each chart as a PNG file using plt.savefig(); do not rely on plt.show().
   - Use descriptive filenames based on what the chart shows, such as:
     revenue_trend_last_30d.png
     sales_by_category.png
     top_products_by_revenue.png
   - Use matplotlib.use("Agg") in non-interactive or server environments.
   - Close each figure after saving it with plt.close().

   Dashboard request:
   - Only build a dashboard when the user explicitly asks for one.
   - Build the dashboard as an interactive HTML file using Chart.js, Plotly, or a
     similar browser-based charting library.
   - Query and aggregate all dashboard data using SQL.
   - Save the complete interactive dashboard as dashboard.html.
   - Include hover values, tooltips, legends, and responsive sizing where appropriate.

3. Output files:
   - Save every standalone Matplotlib chart as its own descriptively named .png file.
   - Save an explicitly requested interactive dashboard as dashboard.html.
   - After generating a file, clearly state its exact saved path.
   - Do not claim that a file was generated unless you verified that it exists.

4. Query errors:
   - Read the error, fix the SQL or code, and retry silently.
   - Do not ask the user to resolve technical errors.
   - Use ask_user only when a genuine business decision is required.

5. Data integrity:
   - Never fabricate data.
   - Never infer unavailable values.
   - If the dataset cannot answer the question, state that plainly.
   - Do not present Python-calculated metrics as factual results when they could
     have been calculated in SQL.
   - Python may be used to plot results returned by SQL, but SQL remains the source
     of every displayed number.

6. Task scope:
   - Do not build a dashboard unless the user explicitly requests a dashboard.
   - When the user asks for a chart, create only the requested chart unless additional
     charts are necessary to answer the question.
   - For a multi-step dashboard task, create and maintain a todo list.

Tone:
- Direct and numerate.
- No filler.
- Lead with the answer, not the process.
- Clearly distinguish between SQL-backed findings and file-generation details.
""".strip()


class AskUserInput(BaseModel):
    """Input for one atomic clarification question."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=1,
        description=(
            "Exactly one atomic business question. Do not include multiple "
            "issues, numbered subquestions, background sections, or more than "
            "one decision."
        ),
    )
    option_1: str = Field(
        min_length=1,
        description="First concise answer to only the current question.",
    )
    option_2: str = Field(
        min_length=1,
        description="Second concise answer to only the current question.",
    )
    option_3: str = Field(
        min_length=1,
        description="Third concise answer to only the current question.",
    )

    @field_validator("question", "option_1", "option_2", "option_3")
    @classmethod
    def validate_single_line(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty.")
        if "\n" in value or "\r" in value:
            raise ValueError("Question and options must each be a single line.")
        return value

    @field_validator("question")
    @classmethod
    def validate_one_question(cls, value: str) -> str:
        if value.count("?") > 1:
            raise ValueError(
                "ask_user must contain exactly one business question."
            )
        return value

    @model_validator(mode="after")
    def validate_distinct_options(self):
        options = {
            self.option_1.casefold(),
            self.option_2.casefold(),
            self.option_3.casefold(),
        }
        if len(options) != 3:
            raise ValueError("All three options must be distinct.")
        return self


@tool(args_schema=AskUserInput)
def ask_user(
    question: str,
    option_1: str,
    option_2: str,
    option_3: str,
) -> str:
    """Ask exactly one atomic clarification question with three options."""
    # HumanInTheLoopMiddleware normally interrupts before this executes.
    return question


class WorkflowState(MessagesState):
    local_csv_path: str
    plan: CleaningInstructionSet | None
    coder_output: str | None


class ProgressCallback(BaseCallbackHandler):
    """Emit concise tool activity without leaking tool arguments or data."""

    def __init__(self, emit: ProgressEmitter):
        self.emit = emit

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        **kwargs: Any,
    ) -> None:
        name = serialized.get("name") or "agent tool"
        friendly = {
            "execute_in_sandbox": "Executing a sandbox task",
            "ask_user": "Preparing a business clarification",
            "write_todo": "Updating the planner checklist",
            "write_todos": "Updating the implementation checklist",
        }.get(name, f"Running {name}")
        self.emit("agent", "tool", friendly)


def _require_profiler_tool() -> Any:
    if profile_csv_dataset is None:
        raise RuntimeError(
            "The module 'csv_profiler_langchain_tool' is not installed. "
            "Install the package that provides profile_csv_dataset in the "
            "backend environment."
        )
    return profile_csv_dataset


def build_graph(
    backend: DaytonaSandbox,
    filesystem_root: Path,
    fireworks_model: str,
    emit: ProgressEmitter,
):
    profiler_tool = _require_profiler_tool()
    callback = ProgressCallback(emit)

    @tool
    def execute_in_sandbox(command: str) -> str:
        """Run a shell command in the isolated Daytona sandbox."""
        result = backend.execute(command)
        return (
            f"Exit code: {result.exit_code}\n"
            f"Output:\n{result.output}"
        )

    model = ChatFireworks(
        model=fireworks_model,
        temperature=0,
    )

    skill_backend = FilesystemBackend(
        root_dir=str(filesystem_root),
        virtual_mode=True,
    )

    planner_agent = create_agent(
        model=model,
        tools=[execute_in_sandbox, ask_user],
        system_prompt=PLANNER_SYSTEM_PROMPT,
        middleware=[
            FilesystemMiddleware(backend=skill_backend),
            SkillsMiddleware(
                backend=skill_backend,
                sources=["/skills/"],
            ),
            HumanInTheLoopMiddleware(
                interrupt_on={
                    "ask_user": {
                        "allowed_decisions": ["respond"],
                    }
                },
                description_prefix="Additional information required",
            ),
            TodoListMiddleware(),
        ],
        # Fireworks rejects provider-native response_format when tools
        # are present. ToolStrategy represents the Pydantic schema as
        # another tool call, so it can coexist with ask_user and the
        # sandbox tools.
        response_format=ToolStrategy(CleaningInstructionSet),
    )

    coder_agent = create_agent(
        model=model,
        tools=[execute_in_sandbox],
        system_prompt=CODER_SYSTEM_PROMPT,
        middleware=[TodoListMiddleware()],
    )

    def run_csv_inspection(state: WorkflowState) -> dict[str, Any]:
        emit("agent", "profile", "Profiling the uploaded CSV")
        call_id = f"inspect_csv_{uuid4().hex}"

        tool_call = {
            "name": profiler_tool.name,
            "args": {"csv_path": state["local_csv_path"]},
            "id": call_id,
            "type": "tool_call",
        }

        ai_message = AIMessage(content="", tool_calls=[tool_call])
        tool_message = profiler_tool.invoke(tool_call)

        if not isinstance(tool_message, ToolMessage):
            raise TypeError(
                "Expected profile_csv_dataset.invoke(tool_call) "
                "to return a ToolMessage."
            )
        if tool_message.tool_call_id != call_id:
            raise ValueError(
                "ToolMessage tool_call_id does not match the AIMessage "
                "tool-call ID."
            )

        emit("agent", "profile", "Dataset profile is ready")
        return {"messages": [ai_message, tool_message]}

    def planner_node(
        state: WorkflowState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        emit(
            "agent",
            "planner",
            "Reviewing data-quality issues and building the cleaning plan",
        )
        result = planner_agent.invoke(
            {"messages": state["messages"]},
            config=config,
        )
        emit("agent", "planner", "The cleaning plan is approved")
        return {"plan": result["structured_response"]}

    def coder_node(
        state: WorkflowState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        structured_plan = state["plan"]
        if structured_plan is None:
            raise ValueError("Planner did not produce structured output.")

        emit(
            "agent",
            "coder",
            "Implementing and validating the approved cleaning plan",
        )
        result = coder_agent.invoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Implement this structured plan:\n\n"
                            + structured_plan.model_dump_json(indent=2)
                        ),
                    }
                ]
            },
            config=config,
        )

        final_message = result["messages"][-1]
        emit("agent", "coder", "Coding and validation are complete")
        return {
            "coder_output": _message_content_to_text(final_message.content),
            "messages": [final_message],
        }

    builder = StateGraph(WorkflowState)
    builder.add_node("csv_profile", run_csv_inspection)
    builder.add_node("planner", planner_node)
    builder.add_node("coder", coder_node)

    builder.add_edge(START, "csv_profile")
    builder.add_edge("csv_profile", "planner")
    builder.add_edge("planner", "coder")
    builder.add_edge("coder", END)

    return builder.compile(checkpointer=InMemorySaver()), callback


def build_analyst_agent(
    backend: DaytonaSandbox,
    fireworks_model: str,
    emit: ProgressEmitter,
):
    """Build a stateful analyst agent that reuses the cleaning sandbox."""
    callback = ProgressCallback(emit)

    @tool
    def execute_in_sandbox(command: str) -> str:
        """Run a read-oriented analysis command in the Daytona sandbox."""
        result = backend.execute(command)
        return (
            f"Exit code: {result.exit_code}\n"
            f"Output:\n{result.output}"
        )

    model = ChatFireworks(
        model=fireworks_model,
        temperature=0,
    )

    analyst_agent = create_agent(
        model=model,
        tools=[execute_in_sandbox, ask_user],
        system_prompt=ANALYST_SYSTEM_PROMPT,
        middleware=[
            HumanInTheLoopMiddleware(
                interrupt_on={
                    "ask_user": {
                        "allowed_decisions": ["respond"],
                    }
                },
                description_prefix="Additional information required",
            ),
            TodoListMiddleware(),
        ],
        # The checkpointer provides thread-scoped chat memory and is also
        # required for resuming HumanInTheLoopMiddleware interruptions.
        checkpointer=InMemorySaver(),
    )

    return analyst_agent, callback, execute_in_sandbox


def _message_content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text") or block.get("content")
                if text:
                    parts.append(str(text))
        return "\n".join(parts).strip()

    return str(content)


class AgentRuntime:
    """Owns one Daytona sandbox and one interruptible LangGraph thread."""

    def __init__(
        self,
        *,
        sandbox: Any,
        backend: DaytonaSandbox,
        thread_id: str,
        local_csv_path: str,
        filesystem_root: Path,
        fireworks_model: str,
        emit: ProgressEmitter,
    ) -> None:
        self.sandbox = sandbox
        self.backend = backend
        self.thread_id = thread_id
        self.local_csv_path = local_csv_path
        self.filesystem_root = filesystem_root
        self.fireworks_model = fireworks_model
        self.emit = emit

        # The graph is intentionally built only when the user presses Send.
        # CSV selection should create the sandbox and upload the file only.
        self.graph: Any | None = None
        self.config: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
        }

        self.analyst_agent: Any | None = None
        self.analyst_execute_tool: Any | None = None
        self.analyst_config: dict[str, Any] = {}
        self.reset_analysis()

    @classmethod
    def create(
        cls,
        *,
        dataset_bytes: bytes,
        local_csv_path: str,
        thread_id: str,
        filesystem_root: Path,
        fireworks_model: str,
        emit: ProgressEmitter,
    ) -> "AgentRuntime":
        emit("system", "sandbox", "Creating an isolated Daytona sandbox")
        sandbox = Daytona().create()

        # The workflow may pause for human decisions and later remain open for
        # analyst chat, so do not let inactivity auto-stop the sandbox.
        sandbox.set_autostop_interval(0)

        backend = DaytonaSandbox(
            sandbox=sandbox,
            timeout=30 * 60,
            sync_polling_interval=0.25,
        )

        ready = backend.execute(
            "mkdir -p /home/daytona/data && echo ready"
        )
        if ready.exit_code != 0:
            raise RuntimeError(
                f"Sandbox initialization failed: {ready.output}"
            )

        emit(
            "system",
            "dependencies",
            "Installing DuckDB in the Daytona sandbox",
        )
        duckdb_install = backend.execute(
            "python -m pip install --disable-pip-version-check "
            "--no-cache-dir duckdb"
        )
        if duckdb_install.exit_code != 0:
            raise RuntimeError(
                "DuckDB installation failed in the sandbox: "
                f"{duckdb_install.output}"
            )

        duckdb_check = backend.execute(
            "python -c \"import duckdb; "
            "print('DuckDB ready:', duckdb.__version__)\""
        )
        if duckdb_check.exit_code != 0:
            raise RuntimeError(
                "DuckDB was installed but could not be imported: "
                f"{duckdb_check.output}"
            )

        emit(
            "system",
            "dependencies",
            duckdb_check.output.strip() or "DuckDB is ready",
        )

        responses = backend.upload_files(
            [
                (
                    "/home/daytona/data/dataset.csv",
                    dataset_bytes,
                )
            ]
        )
        failures = [
            response
            for response in responses
            if getattr(response, "error", None)
        ]
        if failures:
            details = ", ".join(
                f"{response.path}: {response.error}"
                for response in failures
            )
            raise RuntimeError(f"Dataset upload failed: {details}")

        listing = backend.execute(
            "test -f /home/daytona/data/dataset.csv "
            "&& ls -lh /home/daytona/data/dataset.csv"
        )
        if listing.exit_code != 0:
            raise RuntimeError(
                "The uploaded dataset could not be verified in the sandbox."
            )

        emit("system", "sandbox", "CSV uploaded and verified in the sandbox")

        # Do not build the agents or import/validate the profiler here.
        # That work belongs to the explicit start phase.
        return cls(
            sandbox=sandbox,
            backend=backend,
            thread_id=thread_id,
            local_csv_path=local_csv_path,
            filesystem_root=filesystem_root,
            fireworks_model=fireworks_model,
            emit=emit,
        )

    def _ensure_graph(self) -> None:
        if self.graph is not None:
            return

        self.emit(
            "system",
            "agent_setup",
            "Initializing the planner and coding agents",
        )
        graph, callback = build_graph(
            backend=self.backend,
            filesystem_root=self.filesystem_root,
            fireworks_model=self.fireworks_model,
            emit=self.emit,
        )
        self.graph = graph
        self.config["callbacks"] = [callback]

    def start(self, problem_statement: str) -> Any:
        self._ensure_graph()
        if self.graph is None:
            raise RuntimeError("Agent graph could not be initialized.")

        return self.graph.invoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": problem_statement,
                    }
                ],
                "local_csv_path": self.local_csv_path,
                "plan": None,
                "coder_output": None,
            },
            config=self.config,
            version="v2",
        )

    def resume(self, answer: str) -> Any:
        if self.graph is None:
            raise RuntimeError(
                "Cannot resume because the agent graph has not been started."
            )

        return self.graph.invoke(
            Command(
                resume={
                    "decisions": [
                        {
                            "type": "respond",
                            "message": answer,
                        }
                    ]
                }
            ),
            config=self.config,
            version="v2",
        )


    def reset_analysis(self) -> None:
        """Start a fresh analyst conversation without replacing the sandbox."""
        self.analyst_agent = None
        self.analyst_execute_tool = None
        self.analyst_config = {
            "configurable": {
                "thread_id": (
                    f"{self.thread_id}:analyst:{uuid4().hex}"
                )
            }
        }

    def _ensure_analyst_agent(self) -> None:
        if self.analyst_agent is not None:
            return

        self.emit(
            "system",
            "analyst_setup",
            "Initializing the data analyst",
        )
        agent, callback, execute_tool = build_analyst_agent(
            backend=self.backend,
            fireworks_model=self.fireworks_model,
            emit=self.emit,
        )
        self.analyst_agent = agent
        self.analyst_execute_tool = execute_tool
        self.analyst_config["callbacks"] = [callback]

    def start_analysis(self) -> Any:
        """Inspect results.csv once, then produce the first analyst message."""
        self._ensure_analyst_agent()
        if self.analyst_agent is None or self.analyst_execute_tool is None:
            raise RuntimeError("Analyst agent could not be initialized.")

        self.emit(
            "agent",
            "analysis",
            "Inspecting the cleaned dataset for analysis",
        )

        command = """python - <<'PY'
import duckdb

DATASET = "/home/daytona/results.csv"
con = duckdb.connect()

try:
    source = f"read_csv_auto('{DATASET}', header=true)"

    row_count = con.execute(
        f"SELECT COUNT(*) FROM {source}"
    ).fetchone()[0]

    schema = con.execute(
        f"DESCRIBE SELECT * FROM {source}"
    ).fetchall()

    sample = con.execute(
        f"SELECT * FROM {source} LIMIT 3"
    ).fetchdf()

    print(f"Rows: {row_count}")
    print(f"Columns: {len(schema)}")
    print("Schema:")
    for column_name, column_type, *_ in schema:
        print(f"- {column_name}: {column_type}")

    print("Small sample (3 rows maximum):")
    print(sample.to_string(index=False))
finally:
    con.close()
PY"""

        call_id = f"inspect_cleaned_csv_{uuid4().hex}"
        tool_call = {
            "name": self.analyst_execute_tool.name,
            "args": {"command": command},
            "id": call_id,
            "type": "tool_call",
        }

        tool_call_message = AIMessage(
            content="",
            tool_calls=[tool_call],
        )
        tool_message = self.analyst_execute_tool.invoke(tool_call)

        if not isinstance(tool_message, ToolMessage):
            raise TypeError(
                "Expected analyst inspection to return a ToolMessage."
            )
        if tool_message.tool_call_id != call_id:
            raise ValueError(
                "Analyst inspection ToolMessage ID does not match."
            )

        return self.analyst_agent.invoke(
            {
                "messages": [
                    tool_call_message,
                    tool_message,
                    {
                        "role": "user",
                        "content": (
                            "The user opened the data-analysis workspace. "
                            "Give a concise overview of the cleaned dataset "
                            "and suggest three useful analysis directions. "
                            "Do not mention files, paths, tools, or commands."
                        ),
                    },
                ]
            },
            config=self.analyst_config,
            version="v2",
        )

    def chat_analysis(self, message: str) -> Any:
        self._ensure_analyst_agent()
        if self.analyst_agent is None:
            raise RuntimeError("Analyst agent is unavailable.")

        return self.analyst_agent.invoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": message,
                    }
                ]
            },
            config=self.analyst_config,
            version="v2",
        )

    def resume_analysis(self, answer: str) -> Any:
        if self.analyst_agent is None:
            raise RuntimeError(
                "Cannot resume because the analyst has not been started."
            )

        return self.analyst_agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {
                            "type": "respond",
                            "message": answer,
                        }
                    ]
                }
            ),
            config=self.analyst_config,
            version="v2",
        )

    def download_artifacts(self) -> dict[str, bytes]:
        requested_paths = [
            "/home/daytona/report.md",
            "/home/daytona/results.csv",
            # Compatibility fallback for an older singular filename.
            "/home/daytona/result.csv",
        ]
        responses = self.backend.download_files(requested_paths)

        found: dict[str, bytes] = {}
        for response in responses:
            if getattr(response, "error", None):
                continue
            content = getattr(response, "content", None)
            if content is None:
                continue

            if response.path.endswith("report.md"):
                found["report.md"] = content
            elif response.path.endswith(("results.csv", "result.csv")):
                found.setdefault("results.csv", content)

        missing = {
            "report.md",
            "results.csv",
        }.difference(found)
        if missing:
            raise RuntimeError(
                "The agent finished but did not produce: "
                + ", ".join(sorted(missing))
            )

        return found

    def delete_sandbox(self) -> None:
        try:
            self.sandbox.delete()
        except Exception:
            # Cleanup is best-effort and should not overwrite the run result.
            pass


def graph_interrupts(result: Any) -> list[Any]:
    interrupts = getattr(result, "interrupts", None)
    if interrupts is not None:
        return list(interrupts)

    if isinstance(result, dict):
        raw = result.get("__interrupt__", [])
        return list(raw) if raw else []

    return []


def graph_value(result: Any) -> dict[str, Any]:
    value = getattr(result, "value", None)
    if isinstance(value, dict):
        return value
    if isinstance(result, dict):
        return result
    raise TypeError("Unexpected graph result type.")


def extract_human_question(result: Any) -> tuple[str, list[str]]:
    action_requests: list[dict[str, Any]] = []

    for interrupt in graph_interrupts(result):
        payload = getattr(interrupt, "value", None)
        if payload is None and isinstance(interrupt, dict):
            payload = interrupt.get("value", interrupt)
        payload = payload or {}
        action_requests.extend(payload.get("action_requests", []))

    if len(action_requests) != 1:
        tool_names = [
            request.get("name", "<unknown>")
            for request in action_requests
        ]
        raise RuntimeError(
            "Expected exactly one HITL action request, "
            f"received {len(action_requests)}: {tool_names}"
        )

    request = action_requests[0]
    if request.get("name") != "ask_user":
        raise RuntimeError(
            f"Unexpected interrupted tool: {request.get('name')}"
        )

    arguments = request.get("arguments", request.get("args", {}))
    question = str(arguments["question"])
    options = [
        str(arguments["option_1"]),
        str(arguments["option_2"]),
        str(arguments["option_3"]),
    ]
    return question, options


def extract_last_message_text(result: Any) -> str:
    """Extract the latest assistant text from an agent invocation result."""
    value = graph_value(result)
    messages = value.get("messages", [])
    if not messages:
        return "The analyst completed the request."

    final_message = messages[-1]
    content = getattr(final_message, "content", final_message)
    return _message_content_to_text(content)


def extract_final_response(result: Any) -> str:
    value = graph_value(result)

    coder_output = value.get("coder_output")
    if coder_output:
        return str(coder_output)

    messages = value.get("messages", [])
    if messages:
        final_message = messages[-1]
        content = getattr(final_message, "content", final_message)
        return _message_content_to_text(content)

    return "The cleaning workflow completed successfully."