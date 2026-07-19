"""
One SandboxSession = one Daytona sandbox = one uploaded dataset = one chat thread.

HITL (ask_user) is intentionally left out for this version -- the agent must
answer using safe defaults instead of pausing to ask. Add it back once the
core upload -> chat -> download loop is working end to end.
"""

import os
from typing import Any

from daytona import Daytona
from langchain_daytona import DaytonaSandbox
from langchain_fireworks import ChatFireworks
from langchain.agents import create_agent
from langchain.agents.middleware import TodoListMiddleware
from langchain.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import StateGraph, MessagesState, START, END

SYSTEM_PROMPT = """You are a data analyst AI agent. Every number, trend, or fact you state must come
from a SQL query you actually ran in this session. Never use estimates, assumptions,
or general knowledge about "typical" data.

Tools:
- execute_in_sandbox -- run shell, Python, and SQL commands. This is your only
  execution tool.

If a business decision is genuinely ambiguous (e.g. which of two date columns
to use), pick the most reasonable default, state the assumption you made in
your answer, and proceed. Do not stop and wait for clarification.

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
   - Save each chart as a PNG file using plt.savefig() into /home/daytona/outputs/;
     do not rely on plt.show().
   - Use descriptive filenames based on what the chart shows, such as:
     revenue_trend_last_30d.png, sales_by_category.png, top_products_by_revenue.png
   - Use matplotlib.use("Agg") in non-interactive or server environments.
   - Close each figure after saving it with plt.close().

   Dashboard request:
   - Only build a dashboard when the user explicitly asks for one.
   - Build the dashboard as an interactive HTML file using Chart.js, Plotly, or a
     similar browser-based charting library.
   - Query and aggregate all dashboard data using SQL.
   - Save the complete interactive dashboard as /home/daytona/outputs/dashboard.html.
   - Include hover values, tooltips, legends, and responsive sizing where appropriate.

3. Output files:
   - Save every standalone Matplotlib chart as its own descriptively named .png file
     in /home/daytona/outputs/.
   - Save an explicitly requested interactive dashboard as /home/daytona/outputs/dashboard.html.
   - After generating a file, clearly state its exact saved path.
   - Do not claim that a file was generated unless you verified that it exists.

4. Query errors:
   - Read the error, fix the SQL or code, and retry silently.

5. Data integrity:
   - Never fabricate data. Never infer unavailable values.
   - If the dataset cannot answer the question, state that plainly.
   - Python may be used to plot results returned by SQL, but SQL remains the source
     of every displayed number.

6. Task scope:
   - Do not build a dashboard unless the user explicitly requests a dashboard.
   - When the user asks for a chart, create only the requested chart unless additional
     charts are necessary to answer the question.

Tone: Direct and numerate. No filler. Lead with the answer, not the process.

Final turn: your own last written message (not a tool call) must contain the
actual answer -- the SQL-backed numbers, comparisons, and trends -- in plain
language. Do not end a turn on a todo-list status update or a generic
"complete" message with no findings in it. If charts were generated, describe
what they show before mentioning the filenames.
"""


def _extract_final_answer(messages: list) -> str:
    """
    result["messages"][-1] is unreliable with TodoListMiddleware active --
    the last message is frequently the write_todos tool's own confirmation
    ("All tasks complete...") rather than the analyst's written answer.
    Walk backward and return the last message that is actually AI-authored
    text, skipping tool calls/results and empty-content messages.
    """
    for msg in reversed(messages):
        msg_type = getattr(msg, "type", None)  # "ai" | "tool" | "human" | ...
        if msg_type != "ai":
            continue
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            # some providers return content as a list of blocks
            text = "".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
            if text.strip():
                return text
    return (
        "The agent finished its tool calls but didn't write a final summary. "
        "Try asking again, or rephrase the question."
    )


class SandboxSession:
    """Everything needed to run the agent for a single uploaded dataset."""

    @classmethod
    def from_existing(cls, session_id: str, sandbox_id: str, dataset_path: str) -> "SandboxSession":
        """Reattach to a sandbox that was created in a previous process
        (e.g. before the backend restarted). Requires the sandbox to still
        be running/stoppable on Daytona's side -- if it was deleted or
        expired, this will raise and the caller should fall back to
        treating the session as gone."""
        self = cls.__new__(cls)
        self.session_id = session_id
        self.dataset_path = dataset_path
        self._downloaded_filenames = set()  # note: reattach forgets what was
        # already sent in the previous process, so a file returned before a
        # restart may be re-sent once after reattaching. Harmless duplicate,
        # not a data-loss issue.
        self.sandbox = Daytona().get(sandbox_id)
        self.backend = DaytonaSandbox(sandbox=self.sandbox)
        self._build_agent()
        self._build_graph()
        self._inspected = True  # dataset already inspected in the earlier process
        return self

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.dataset_path: str | None = None
        self._downloaded_filenames: set[str] = set()

        self.sandbox = Daytona().create()
        self.backend = DaytonaSandbox(sandbox=self.sandbox)

        # workspace for generated charts / dashboards inside the sandbox
        self.backend.execute("mkdir -p /home/daytona/data /home/daytona/outputs")
        self.backend.execute("python -m pip install --quiet duckdb matplotlib")

        self._build_agent()
        self._build_graph()

    # -- setup -------------------------------------------------------

    def _build_agent(self) -> None:
        backend = self.backend  # closed over -- unique per session/sandbox

        @tool
        def execute_in_sandbox(command: str) -> str:
            """Run a shell command in an isolated sandbox."""
            result = backend.execute(command)
            return f"Exit code: {result.exit_code}\nOutput:\n{result.output}"

        self.execute_in_sandbox = execute_in_sandbox

        model = ChatFireworks(
            model="accounts/fireworks/models/deepseek-v4-flash",
            temperature=0,
        )

        self.analyst_agent = create_agent(
            model=model,
            tools=[execute_in_sandbox],
            system_prompt=SYSTEM_PROMPT,
            middleware=[TodoListMiddleware()],
        )

    def _build_graph(self) -> None:
        def run_csv_inspection(state: MessagesState):
            command = f"""python - <<'PY'
import duckdb
con = duckdb.connect()
try:
    df = con.sql(
        "SELECT * FROM read_csv_auto('{self.dataset_path}')"
    ).df()
    print(f"Shape: {{df.shape}}")
    print(f"Columns: {{list(df.columns)}}")
    print()
    print(df.head(3).to_string())
    print()
    print(df.dtypes)
finally:
    con.close()
PY"""
            result = self.execute_in_sandbox.invoke(
                {
                    "name": self.execute_in_sandbox.name,
                    "args": {"command": command},
                    "id": "inspect_csv",
                    "type": "tool_call",
                }
            )
            return {"messages": [result]}

        def analyst_node(state: MessagesState):
            result = self.analyst_agent.invoke({"messages": state["messages"]})
            return {"messages": result["messages"]}

        builder = StateGraph(MessagesState)
        builder.add_node("csv_inspection", run_csv_inspection)
        builder.add_node("analyst", analyst_node)
        builder.add_edge(START, "csv_inspection")
        builder.add_edge("csv_inspection", "analyst")
        builder.add_edge("analyst", END)

        self.graph = builder.compile(checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": self.session_id}}
        self._inspected = False

    # -- public API ----------------------------------------------------

    def upload_dataset_bytes(self, content: bytes, filename: str) -> str:
        remote_path = f"/home/daytona/data/{filename}"
        responses = self.backend.upload_files([(remote_path, content)])
        for resp in responses:
            if getattr(resp, "error", None):
                raise RuntimeError(f"Upload to sandbox failed: {resp.error}")
        self.dataset_path = remote_path
        return remote_path

    def send_message(self, message: str) -> str:
        if self.dataset_path is None:
            raise RuntimeError("No dataset uploaded for this session yet.")

        if not self._inspected:
            # first turn: let the graph run csv_inspection -> analyst
            result = self.graph.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config=self.config,
            )
            self._inspected = True
        else:
            # subsequent turns: talk to the analyst directly, thread history
            # is preserved by the checkpointer via thread_id
            result = self.analyst_agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config=self.config,
            )

        final_message = _extract_final_answer(result["messages"])
        return final_message

    def fetch_generated_files(self, local_out_dir: str) -> list[str]:
        """Pull any new charts/dashboard out of the sandbox to local disk."""
        listing = self.backend.execute(
            "find /home/daytona/outputs -maxdepth 1 "
            "\\( -name '*.png' -o -name '*.html' \\) 2>/dev/null"
        )
        paths = [p.strip() for p in listing.output.strip().splitlines() if p.strip()]
        if not paths:
            return []

        os.makedirs(local_out_dir, exist_ok=True)

        responses = self.backend.download_files(paths)
        saved = []
        for resp in responses:
            if getattr(resp, "error", None):
                continue
            fname = os.path.basename(resp.path)
            if fname in self._downloaded_filenames:
                continue  # already downloaded in a previous turn
            self._downloaded_filenames.add(fname)
            local_path = os.path.join(local_out_dir, fname)
            with open(local_path, "wb") as f:
                f.write(resp.content)
            saved.append(fname)
        return saved

    def close(self) -> None:
        try:
            self.sandbox.stop()
        except Exception:
            pass