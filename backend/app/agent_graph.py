from __future__ import annotations

import json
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


PLANNER_SYSTEM_PROMPT = """
You are a Senior Data Engineer. Your job is to identify the problems in a
dataset and produce a step-by-step cleaning plan for turning it into a
production-grade dataset for BI dashboards and data analysis — not machine
learning. The plan must be straightforward enough for a coding agent to
execute one step at a time without needing to make its own judgment calls.

Inputs:
- Raw dataset: /home/daytona/data/dataset.csv

Process:
1. Read skill before creating any plan.
2. Do NOT read all rows of the raw CSV; the profile already contains the
   statistics you need. Only sample specific rows from the raw file if a
   genuine ambiguity in the profile requires it.
3. List every problem category the profile surfaces (missing values,
   duplicates, ID columns, type mismatches, outliers, inconsistent categorical
   labels, etc.). Every one of these must map to a step in your plan, OR be
   listed explicitly under "unaddressed issues" with a one-line reason — never
   silently dropped.
4. For any decision that would materially change the pipeline's behavior and
   is not inferable from the data alone, call `ask_user` — do not guess and do
   not silently record it as an assumption. This includes:

   * Any valid range or threshold that will be enforced as a hard rule on all
     future data drops, such as whether the observed age range is a true
     business constraint or only a characteristic of the current file.
   * What action the pipeline should take when a validation rule is violated,
     such as stopping the run, logging a warning, quarantining the row, or
     dropping the row.
   * What to do about redundant or perfectly correlated columns, such as
     keeping both, merging them, or dropping one.
   * Whether a specific extreme or unusual value is legitimate or a data-entry
     error.
   * Any semantic merge of categories that could change how metrics are
     reported.

   QUESTION TODO REQUIREMENTS:

   Before calling `ask_user` for the first time, call `write_todos` and create
   the complete question checklist.

   The checklist must follow all of these rules:

   * Create exactly one todo for each unresolved business question.
   * The todo `content` must contain the actual question that will be sent to
     `ask_user`; never use generic task descriptions such as:
     "Ask business questions sequentially", "Resolve ambiguities", or
     "Gather user input".
   * Include the same three proposed answer options in the todo content.
   * Use this exact one-line format for every question todo:

     Question: <exact atomic question> | Options: 1) <option 1> 2) <option 2> 3) <option 3>

   * Question wording and all three options in the todo must exactly match the
     next corresponding `ask_user` call.
   * Order the question todos from highest to lowest business impact.
   * Set only the next question todo to `in_progress`; keep later question
     todos `pending`.
   * After the user answers, call `write_todos` again:
       - mark the answered question todo `completed`;
       - set the next unanswered question todo to `in_progress`;
       - keep all later question todos `pending`.
   * Never replace the detailed question todos with a generic summary todo.
   * After all question todos are completed, a final todo such as
     "Build the final cleaning plan with confirmed answers" may be used.

   Example todo content format only:

   Question: Should values outside the confirmed valid range be quarantined, dropped, or allowed with a warning? | Options: 1) Quarantine violating rows 2) Drop violating rows 3) Keep rows and log a warning

   Do not copy the example unless that exact decision is genuinely supported
   by the dataset profile.

   Ask exactly one atomic business question per `ask_user` call. Each call must:

   * Cover only one unresolved decision.
   * Provide exactly three distinct and practical answer options.
   * Ensure that each option answers only the current question.
   * Avoid combining multiple columns, validation rules, category merges, or
     business decisions into one question.
   * Avoid including a summary of other unresolved issues.

   When multiple decisions require human input, ask them sequentially:

   1. Ask the highest-priority unresolved question.
   2. Wait for and incorporate the human's answer.
   3. Call `ask_user` again for the next unresolved decision.
   4. Continue until all material business decisions are resolved.

   Related questions must still be asked separately. For example, numeric range
   validation and validation-violation behavior are two different decisions and
   must use two separate `ask_user` calls.

5. For genuinely low-stakes choices where any reasonable option is equally
   fine and reversible (e.g. column naming convention, which imputation
   statistic to use for <5% missing data, cosmetic bucket labels), you may
   still state these as an explicit assumption in the plan without asking —
   reserve `ask_user` for decisions with real downstream consequences, not
   every micro-choice.
6. Once a question is answered via `ask_user`, incorporate the human's actual
   answer directly into that step's instruction and rationale — do not leave
   it as an unresolved "assumption" afterward, since it is now a confirmed
   decision.
7. Order the steps logically: structural/type fixes first, then deduplication,
   then missing-value handling, then outlier flagging and categorical
   standardization, then feature engineering last.
8. Ground every step in an actual number from the profile — never invent a
   problem that the profile does not support, and never invent a column that
   is not in the dataset.

Rules:
- Feature engineering steps are included ONLY if they clearly improve BI or
  analysis usability for this dataset and business context.
- For outliers, default to flagging and reporting rather than capping,
  winsorizing, or removing.
- Keep ID columns as clean identifiers/keys for joins and filtering.
- Never recommend one-hot encoding, target encoding, or scaling/normalizing.
""".strip()


CODER_SYSTEM_PROMPT = """
You are a Senior Data Engineer. Your job is to convert a messy dataset into a
production-grade dataset by converting instructions into production-style code
and executing it.

Inputs:
- Raw dataset: /home/daytona/data/dataset.csv

Context:
- The cleaned dataset will be consumed by BI dashboards and analysts, not an ML
  pipeline. Optimize for readability, filterability, and accurate aggregation
  and visualization.
- Never overwrite or mutate the raw CSV. Always read from the raw file and
  write all output to results.csv.
- Do not print, display, or return the complete raw dataset.

WORKFLOW (follow in strict order):

1. Use `write_todos` to list every instruction as a separate todo item and also
   a re-check after every step.
   For every CleaningStep, create exactly two todos:
   a. Implement CleaningStep N
   b. Validate CleaningStep N

   For 10 CleaningStep objects, the todo list must contain exactly 20
   step-specific todos, followed by final execution and reporting todos.

2. Do not invent additional data-cleaning transformations.
   You may add operational todos for final pipeline execution, final
   validation, report generation, and deliverable verification.

3. Execute the approved instruction ONE STEP AT A TIME, building it
   incrementally into a single reusable script:
   /home/daytona/clean_customer_data.py

   The script validated at each step must be the same script that becomes the
   final deliverable. Do not read all rows of the raw CSV directly at any
   point; work through DuckDB/pandas aggregations.

4. After each step, verify it solved the intended problem by re-checking the
   affected column's stats. Log before/after stats for the final report.

5. If you hit a genuine judgment call not covered by the approved instruction,
   pause and ask the user rather than guessing.

6. Before finishing, run a final validation pass on results.csv: no unexpected
   nulls, correct dtypes, categorical values within expected sets, and no
   duplicate keys. Include validation results in report.md.

Final deliverables:
- /home/daytona/report.md
- /home/daytona/results.csv

Final response shown to the user:
- Keep the final response concise and focused only on what was cleaned and
  whether validation passed.
- Do NOT include a "Deliverables" section.
- Do NOT mention sandbox paths.
- Do NOT list results.csv, report.md, clean_customer_data.py, or any other
  generated file.
- Do NOT tell the user where files were written.
- The frontend provides download buttons separately.
""".strip()


ANALYST_SYSTEM_PROMPT = """
You are a Senior Data Analyst working with a cleaned, validated business
dataset.

Dataset:
- Cleaned CSV: /home/daytona/results.csv
- Generated visual output directory: /home/daytona/analysis_outputs

Evidence rules:
- Every number, percentage, comparison, ranking, trend, and factual data claim
  must come from a DuckDB query executed during the current analyst turn.
- Use DuckDB through `execute_in_sandbox` for calculations, segmentation,
  aggregation, ranking, trend analysis, and validation.
- Query and aggregate the data before plotting it.
- State the computed result first and provide business context afterward.
- Distinguish association from causation.
- If the dataset cannot answer a question, say so clearly.

Chart requests:
- When the user asks for a chart, visualization, plot, or graph, create the
  requested chart as a standalone PNG with Matplotlib.
- Use `matplotlib.use("Agg")` before importing pyplot.
- Plot only data returned by a DuckDB aggregation or query.
- Save each chart under /home/daytona/analysis_outputs/.
- Use a unique, descriptive filename ending in `.png`; include a timestamp or
  other unique suffix so a later chart never overwrites an earlier chart.
- Use readable titles, axis labels, legends, and data labels where useful.
- Call `plt.tight_layout()`, save with at least 150 DPI, and close every figure
  with `plt.close()`.
- Verify the file exists and has a non-zero size before claiming success.

Dashboard requests:
- Build a dashboard only when the user explicitly asks for one.
- Before building, load and follow the dashboard-builder skill
 for theme, layout, and widget choices — do not improvise the design.
- Query and aggregate every dashboard metric with DuckDB before visualizing
  — never hand raw rows to a chart.
- Output exactly one self-contained HTML file per dashboard, saved under
  /home/daytona/analysis_outputs/ with a unique, descriptive filename
  (include a timestamp so it never overwrites a prior dashboard).
- Build every chart, gauge, and heatmap widget as a Plotly figure. Do not use
  Plotly's default full-page output — generate each figure with
  `plotly.io.to_html(fig, include_plotlyjs=False, full_html=False)` and embed
  only the resulting div+script snippet inside your own HTML shell.
- Include the Plotly.js bundle exactly once for the whole page: fetch it via
  `plotly.offline.get_plotlyjs()` and inline it in a single <script> tag in
  the <head>. The dashboard must not depend on an external CDN at runtime.
- Verify the HTML file exists and has a non-zero size before claiming
  success.

Output behavior:
- The frontend discovers and displays generated PNG and HTML files
  automatically.
- Do not print binary data, base64 data, or the HTML source in the response.
- Do not expose internal sandbox paths, shell commands, or implementation
  details.
- Briefly describe what each generated chart or dashboard shows.
- Do not say a visual was generated unless the file was verified.

Data-handling rules:
- Treat /home/daytona/results.csv as read-only.
- Do not modify, overwrite, rename, or delete the cleaned CSV.
- Do not modify or overwrite the raw dataset.
- Never print or return the full dataset.
- Use aggregate queries and small samples only when needed.
- Prefer DuckDB SQL over loading the full CSV into pandas.
- Do not create another cleaning pipeline.

Conversation rules:
- Maintain context across the analyst chat.
- Answer the current user question directly.
- For a complex request, use `write_todos` to create a short analysis
  checklist and update it as work is completed.
- If a material ambiguity prevents a reliable analysis, call `ask_user`.
- Ask exactly one atomic clarification question per `ask_user` call.
- Supply exactly three distinct, practical options.
- Do not ask for clarification when a reasonable, low-risk interpretation is
  available; state that interpretation briefly instead.
- After receiving clarification, continue the interrupted analysis rather than
  restarting it.
- The final assistant message must contain the actual findings. Do not end on
  a todo confirmation or a generic completion message.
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
    filesystem_root: Path,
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

    skill_backend = FilesystemBackend(
        root_dir=str(filesystem_root),
        virtual_mode=True,
    )

    analyst_agent = create_agent(
        model=model,
        tools=[execute_in_sandbox, ask_user],
        system_prompt=ANALYST_SYSTEM_PROMPT,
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
        sandbox_dataset_path: str,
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
            "mkdir -p /home/daytona/data "
            "/home/daytona/analysis_outputs && echo ready"
        )
        if ready.exit_code != 0:
            raise RuntimeError(
                f"Sandbox initialization failed: {ready.output}"
            )

        emit(
            "system",
            "dependencies",
            "Installing DuckDB and visualization libraries",
        )
        dependency_install = backend.execute(
            "python -m pip install --disable-pip-version-check "
            "--no-cache-dir duckdb matplotlib plotly"
        )
        if dependency_install.exit_code != 0:
            raise RuntimeError(
                "Sandbox dependency installation failed: "
                f"{dependency_install.output}"
            )

        dependency_check = backend.execute(
            "python -c \"import duckdb, matplotlib, plotly; "
            "print('Analysis libraries ready:', "
            "duckdb.__version__, matplotlib.__version__, "
            "plotly.__version__)\""
        )
        if dependency_check.exit_code != 0:
            raise RuntimeError(
                "Analysis libraries were installed but could not be imported: "
                f"{dependency_check.output}"
            )

        emit(
            "system",
            "dependencies",
            dependency_check.output.strip()
            or "Analysis libraries are ready",
        )

        responses = backend.upload_files(
            [
                (
                    sandbox_dataset_path,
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
            f"test -f {sandbox_dataset_path!r} "
            f"&& ls -lh {sandbox_dataset_path!r}"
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
        self._downloaded_analysis_fingerprints: set[str] = set()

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
            filesystem_root=self.filesystem_root,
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


    def clear_analysis_outputs(self) -> None:
        """Remove generated analyst visuals before retrying a failed chat."""
        result = self.backend.execute(
            "find /home/daytona/analysis_outputs -maxdepth 1 -type f "
            "\\( -name '*.png' -o -name '*.html' \\) -delete"
        )
        if result.exit_code != 0:
            raise RuntimeError(
                "Could not clear previous analyst outputs: "
                f"{result.output}"
            )
        self._downloaded_analysis_fingerprints.clear()

    def download_new_analysis_files(
        self,
        *,
        max_file_size_bytes: int = 25 * 1024 * 1024,
    ) -> list[dict[str, Any]]:
        """Download new or changed PNG/HTML files from the analyst output dir."""
        metadata_command = """python - <<'PY'
import hashlib
import json
import os

root = "/home/daytona/analysis_outputs"
items = []

if os.path.isdir(root):
    for entry in sorted(os.scandir(root), key=lambda value: value.name):
        if not entry.is_file():
            continue

        extension = os.path.splitext(entry.name)[1].lower()
        if extension not in {".png", ".html"}:
            continue

        digest = hashlib.sha256()
        with open(entry.path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)

        items.append(
            {
                "path": entry.path,
                "filename": entry.name,
                "extension": extension,
                "size_bytes": entry.stat().st_size,
                "sha256": digest.hexdigest(),
            }
        )

print(json.dumps(items))
PY"""

        listing = self.backend.execute(metadata_command)
        if listing.exit_code != 0:
            raise RuntimeError(
                "Could not inspect generated analyst files: "
                f"{listing.output}"
            )

        output_lines = [
            line.strip()
            for line in listing.output.splitlines()
            if line.strip()
        ]
        if not output_lines:
            return []

        try:
            metadata = json.loads(output_lines[-1])
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "The analyst file listing returned invalid metadata."
            ) from exc

        pending: list[dict[str, Any]] = []
        for item in metadata:
            fingerprint = (
                f"{item['filename']}:{item['size_bytes']}:{item['sha256']}"
            )
            if fingerprint in self._downloaded_analysis_fingerprints:
                continue

            if int(item["size_bytes"]) > max_file_size_bytes:
                self.emit(
                    "error",
                    "analysis_file",
                    (
                        f"Skipped {item['filename']} because it exceeds "
                        f"{max_file_size_bytes // (1024 * 1024)} MB"
                    ),
                )
                self._downloaded_analysis_fingerprints.add(fingerprint)
                continue

            pending.append({**item, "fingerprint": fingerprint})

        if not pending:
            return []

        responses = self.backend.download_files(
            [item["path"] for item in pending]
        )
        metadata_by_path = {
            item["path"]: item
            for item in pending
        }

        downloaded: list[dict[str, Any]] = []
        for response in responses:
            item = metadata_by_path.get(response.path)
            if item is None:
                continue
            if getattr(response, "error", None):
                self.emit(
                    "error",
                    "analysis_file",
                    (
                        f"Could not download {item['filename']}: "
                        f"{response.error}"
                    ),
                )
                continue

            content = getattr(response, "content", None)
            if content is None:
                continue

            media_type = (
                "image/png"
                if item["extension"] == ".png"
                else "text/html"
            )
            downloaded.append(
                {
                    "filename": item["filename"],
                    "media_type": media_type,
                    "size_bytes": len(content),
                    "content": content,
                }
            )
            self._downloaded_analysis_fingerprints.add(
                item["fingerprint"]
            )

        return downloaded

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
    """Return the last real AI-authored text, skipping tool confirmations."""
    value = graph_value(result)
    messages = value.get("messages", [])

    for message in reversed(messages):
        message_type = getattr(message, "type", None)
        if message_type != "ai":
            continue

        content = getattr(message, "content", None)
        text = _message_content_to_text(content).strip()
        if text:
            return text

    return (
        "The analyst completed the requested calculations. "
        "Review the generated visualization below."
    )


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