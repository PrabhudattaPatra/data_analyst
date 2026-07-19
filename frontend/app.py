from __future__ import annotations

import hashlib
import html
import os
import re
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from api_client import APIError, AgentAPI


APP_DIR = Path(__file__).resolve().parent
BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")


st.set_page_config(
    page_title="CSV Cleaning Agent",
    page_icon="✦",
    layout="wide",
)

st.markdown(
    f"<style>{(APP_DIR / 'styles.css').read_text(encoding='utf-8')}</style>",
    unsafe_allow_html=True,
)
st.markdown(
    """
    <style>
    [data-testid="stMainBlockContainer"] {
        max-width: 1380px;
    }

    /*
     * This application accepts exactly one CSV. Streamlit may still render a
     * small "+" control after a file is selected. Hide that add-file control
     * without hiding the initial Upload button or the selected file's remove
     * button.
     */
    [data-testid="stFileUploader"] button[aria-label="Add file"],
    [data-testid="stFileUploader"] button[aria-label="Add files"],
    [data-testid="stFileUploader"] button[title="Add file"],
    [data-testid="stFileUploader"] button[title="Add files"],
    [data-testid="stFileUploader"] button:has(
        svg[data-testid="stIconMaterialAdd"]
    ) {
        display: none !important;
    }

    /*
     * Structural fallback for Streamlit versions that do not expose an
     * add-file aria-label. Once a selected-file remove control exists, hide
     * the dropzone's button, which is the small "+" control in that state.
     */
    [data-testid="stFileUploader"]:has(
        button[aria-label="Remove file"]
    ) section > button,
    [data-testid="stFileUploader"]:has(
        button[aria-label="Delete file"]
    ) section > button,
    [data-testid="stFileUploader"]:has(
        button[title="Remove file"]
    ) section > button {
        display: none !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def get_client(base_url: str) -> AgentAPI:
    return AgentAPI(base_url)


client = get_client(BACKEND_URL)


def initialize_state() -> None:
    defaults = {
        "workflow_mode": "cleaning",
        "prepared_run_id": None,
        "prepared_snapshot": None,
        "active_run_id": None,
        "last_snapshot": None,
        "uploaded_file_fingerprint": None,
        "upload_error": None,
        "artifact_cache": {},
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _known_run_ids() -> set[str]:
    return {
        run_id
        for run_id in (
            st.session_state.get("prepared_run_id"),
            st.session_state.get("active_run_id"),
        )
        if run_id
    }


def reset_app() -> None:
    for run_id in _known_run_ids():
        try:
            client.delete_run(run_id)
        except APIError:
            pass

    for key in (
        "prepared_run_id",
        "prepared_snapshot",
        "active_run_id",
        "last_snapshot",
        "uploaded_file_fingerprint",
        "upload_error",
        "artifact_cache",
        "dataset_upload",
        "problem_statement_input",
        "workflow_selector",
    ):
        st.session_state.pop(key, None)
    st.rerun()


def discard_prepared_upload() -> None:
    run_id = st.session_state.get("prepared_run_id")
    if run_id:
        try:
            client.delete_run(run_id)
        except APIError:
            pass

    st.session_state["prepared_run_id"] = None
    st.session_state["prepared_snapshot"] = None
    st.session_state["uploaded_file_fingerprint"] = None
    st.session_state["upload_error"] = None


def status_label(status: str) -> str:
    return {
        "uploading": "Uploading to Daytona",
        "ready": "Dataset ready",
        "running": "Agent working",
        "waiting_for_human": "Waiting for your answer",
        "completed": "Completed",
        "failed": "Failed",
    }.get(status, status.replace("_", " ").title())


def render_status_chip(status: str) -> None:
    css_class = {
        "ready": "completed",
        "waiting_for_human": "waiting",
        "completed": "completed",
        "failed": "failed",
    }.get(status, "")

    st.markdown(
        (
            f'<div class="status-chip {css_class}">'
            '<span class="status-dot"></span>'
            f"{html.escape(status_label(status))}"
            "</div>"
        ),
        unsafe_allow_html=True,
    )


def render_events(events: list[dict[str, Any]]) -> None:
    if not events:
        st.info("The agent is preparing the run.")
        return

    blocks: list[str] = ['<div class="event-list">']
    avatar = {
        "system": "S",
        "agent": "AI",
        "user": "You",
        "error": "!",
    }

    for event in events:
        role = event.get("role", "system")
        stage = event.get("stage", "progress")
        message = event.get("message", "")
        blocks.append(
            (
                f'<div class="event {html.escape(role)}">'
                f'<div class="event-avatar">{html.escape(avatar.get(role, "•"))}</div>'
                '<div class="event-bubble">'
                f'<div class="event-stage">{html.escape(stage)}</div>'
                f'<div class="event-message">{html.escape(message)}</div>'
                "</div>"
                "</div>"
            )
        )

    blocks.append("</div>")
    st.markdown("".join(blocks), unsafe_allow_html=True)


def artifact_bytes(
    run_id: str,
    artifact_name: str,
) -> bytes | None:
    cache_key = f"{run_id}:{artifact_name}"
    cache = st.session_state["artifact_cache"]
    if cache_key in cache:
        return cache[cache_key]

    try:
        content = client.get_artifact(
            run_id=run_id,
            artifact_name=artifact_name,
        )
    except APIError as exc:
        st.error(f"Could not download {artifact_name}: {exc}")
        return None

    cache[cache_key] = content
    return content



def analysis_file_bytes(
    run_id: str,
    file_info: dict[str, Any],
) -> bytes | None:
    file_id = file_info["id"]
    cache_key = f"{run_id}:analysis:{file_id}"
    cache = st.session_state["artifact_cache"]

    if cache_key in cache:
        return cache[cache_key]

    try:
        content = client.get_analysis_file(
            run_id=run_id,
            file_id=file_id,
        )
    except APIError as exc:
        st.error(
            f"Could not load {file_info.get('filename', 'analysis file')}: "
            f"{exc}"
        )
        return None

    cache[cache_key] = content
    return content


def render_analysis_files(
    run_id: str,
    files: list[dict[str, Any]],
) -> None:
    png_files = [
        file_info
        for file_info in files
        if file_info.get("media_type") == "image/png"
    ]
    html_files = [
        file_info
        for file_info in files
        if file_info.get("media_type") == "text/html"
    ]

    # Standalone charts: two per row.
    for row_start in range(0, len(png_files), 2):
        columns = st.columns(2)
        for column, file_info in zip(
            columns,
            png_files[row_start : row_start + 2],
        ):
            filename = file_info["filename"]
            content = analysis_file_bytes(run_id, file_info)

            with column:
                if content is None:
                    st.caption(f"Could not display {filename}.")
                    continue

                st.image(
                    content,
                    caption=filename,
                    use_container_width=True,
                )
                st.download_button(
                    label=f"Download {filename}",
                    data=content,
                    file_name=filename,
                    mime="image/png",
                    key=f"download_analysis_{file_info['id']}",
                    use_container_width=True,
                )

    # Interactive dashboards: one full-width dashboard per row.
    for file_info in html_files:
        filename = file_info["filename"]
        content = analysis_file_bytes(run_id, file_info)
        if content is None:
            st.caption(f"Could not display {filename}.")
            continue

        st.markdown(f"**{filename}**")
        dashboard_html = content.decode("utf-8", errors="replace")
        components.html(
            dashboard_html,
            height=700,
            scrolling=True,
        )
        st.download_button(
            label=f"Download {filename}",
            data=content,
            file_name=filename,
            mime="text/html",
            key=f"download_analysis_{file_info['id']}",
            use_container_width=True,
        )

def compact_markdown(value: str) -> str:
    """Remove excessive blank lines without damaging fenced code blocks."""
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()

    output: list[str] = []
    previous_line_was_blank = False
    inside_code_fence = False

    for raw_line in value.split("\n"):
        line = raw_line.rstrip()

        if line.lstrip().startswith("```"):
            inside_code_fence = not inside_code_fence
            output.append(line)
            previous_line_was_blank = False
            continue

        if not inside_code_fence and not line.strip():
            if not previous_line_was_blank:
                output.append("")
            previous_line_was_blank = True
            continue

        output.append(line)
        previous_line_was_blank = False

    compacted = "\n".join(output).strip()

    # Also handle whitespace-only runs that may have survived unusual output.
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", compacted)



def remove_deliverables_from_markdown(value: str) -> str:
    """Hide generated-file details while preserving the work summary."""
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = value.split("\n")

    output: list[str] = []
    skipping_deliverables = False
    inside_code_fence = False

    deliverable_heading = re.compile(
        r"^\s{0,3}#{1,6}\s*(deliverables?|generated files?|output files?)\s*:?\s*$",
        re.IGNORECASE,
    )
    any_heading = re.compile(r"^\s{0,3}#{1,6}\s+\S")
    forbidden_file_reference = re.compile(
        r"(?i)"
        r"(?:/home/daytona/[^\s`*]+)"
        r"|(?:\bresults?\.csv\b)"
        r"|(?:\breport\.md\b)"
        r"|(?:\bclean_customer_data\.py\b)"
    )

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            inside_code_fence = not inside_code_fence
            if not skipping_deliverables:
                output.append(line)
            continue

        if not inside_code_fence and deliverable_heading.match(line):
            skipping_deliverables = True
            continue

        if (
            skipping_deliverables
            and not inside_code_fence
            and any_heading.match(line)
        ):
            skipping_deliverables = False

        if skipping_deliverables:
            continue

        if not inside_code_fence and forbidden_file_reference.search(line):
            continue

        output.append(line)

    cleaned = "\n".join(output).strip()
    cleaned = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", cleaned)

    return cleaned or (
        "The cleaning workflow completed successfully and all final "
        "validation checks passed."
    )


def render_analyst_chat(snapshot: dict[str, Any]) -> None:
    run_id = snapshot["id"]
    analyst_status = snapshot.get("analyst_status", "inactive")
    messages = snapshot.get("analyst_messages", [])

    st.divider()
    st.markdown("### Data analyst")

    if analyst_status == "inactive":
        st.caption(
            "Start a conversational analysis of the cleaned dataset using "
            "the same Daytona sandbox."
        )
        if st.button(
            "Analyze cleaned data",
            type="primary",
            use_container_width=True,
            key=f"start_analysis_{run_id}",
        ):
            try:
                client.start_analysis(run_id)
            except APIError as exc:
                st.error(f"Could not start the analyst: {exc}")
                return
            st.rerun()
        return

    for message in messages:
        role = message.get("role", "assistant")
        with st.chat_message(role):
            st.markdown(compact_markdown(message.get("content", "")))
            render_analysis_files(
                run_id,
                message.get("files", []),
            )

    if analyst_status == "running":
        with st.chat_message("assistant"):
            st.write("Analyzing the cleaned data…")
        st.chat_input(
            "Wait for the analyst to finish",
            disabled=True,
            key=f"analysis_wait_{run_id}",
        )
        return

    if analyst_status == "waiting_for_human":
        st.info("The analyst needs one clarification before continuing.")
        st.chat_input(
            "Answer the clarification dialog",
            disabled=True,
            key=f"analysis_question_wait_{run_id}",
        )
        return

    if analyst_status == "failed":
        st.error(
            snapshot.get("analyst_error")
            or "The analyst encountered an error."
        )
        if st.button(
            "Retry data analysis",
            use_container_width=True,
            key=f"retry_analysis_{run_id}",
        ):
            try:
                client.start_analysis(run_id)
            except APIError as exc:
                st.error(f"Could not restart the analyst: {exc}")
                return
            st.rerun()
        return

    prompt = st.chat_input(
        "Ask a question about the cleaned dataset",
        key=f"analysis_chat_input_{run_id}",
    )
    if prompt:
        try:
            client.send_analysis_message(
                run_id=run_id,
                message=prompt,
            )
        except APIError as exc:
            st.error(f"Could not send the message: {exc}")
            return
        st.rerun()


def render_final(snapshot: dict[str, Any]) -> None:
    run_id = snapshot["id"]
    response_text = remove_deliverables_from_markdown(
        compact_markdown(
            snapshot.get("final_response")
            or "The cleaning workflow completed successfully."
        )
    )

    st.markdown("### Agent response")
    with st.container(border=True):
        st.markdown(response_text)

    left, right = st.columns(2)
    results = artifact_bytes(run_id, "results.csv")
    report = artifact_bytes(run_id, "report.md")

    with left:
        st.download_button(
            "Download results.csv",
            data=results or b"",
            file_name="results.csv",
            mime="text/csv",
            use_container_width=True,
            disabled=results is None,
        )

    with right:
        st.download_button(
            "Download report.md",
            data=report or b"",
            file_name="report.md",
            mime="text/markdown",
            use_container_width=True,
            disabled=report is None,
        )

    render_analyst_chat(snapshot)

    st.divider()
    st.button(
        "Start another run",
        use_container_width=True,
        on_click=reset_app,
    )


@st.dialog(
    "Additional information required",
    dismissible=False,
    width="large",
)
def decision_dialog(
    run_id: str,
    question: dict[str, Any],
) -> None:
    question_id = question["id"]
    st.markdown(
        (
            '<div class="dialog-question">'
            f"{html.escape(question['question'])}"
            "</div>"
        ),
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="dialog-help">Choose one option or enter another answer.</div>',
        unsafe_allow_html=True,
    )

    for index, option in enumerate(question["options"], start=1):
        if st.button(
            option,
            key=f"option_{question_id}_{index}",
            use_container_width=True,
        ):
            try:
                client.answer(
                    run_id=run_id,
                    question_id=question_id,
                    answer=option,
                )
            except APIError as exc:
                st.error(str(exc))
                return
            st.rerun()

    st.divider()
    custom_answer = st.text_input(
        "Other answer",
        key=f"custom_{question_id}",
        placeholder="Type a custom business decision",
    )
    if st.button(
        "Submit custom answer",
        key=f"submit_custom_{question_id}",
        type="primary",
        use_container_width=True,
    ):
        if not custom_answer.strip():
            st.warning("Enter an answer before submitting.")
            return
        try:
            client.answer(
                run_id=run_id,
                question_id=question_id,
                answer=custom_answer.strip(),
            )
        except APIError as exc:
            st.error(str(exc))
            return
        st.rerun()


@st.dialog(
    "Analyst needs clarification",
    dismissible=False,
    width="large",
)
def analyst_decision_dialog(
    run_id: str,
    question: dict[str, Any],
) -> None:
    question_id = question["id"]
    st.markdown(
        (
            '<div class="dialog-question">'
            f"{html.escape(question['question'])}"
            "</div>"
        ),
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="dialog-help">Choose one option or enter another answer.</div>',
        unsafe_allow_html=True,
    )

    for index, option in enumerate(question["options"], start=1):
        if st.button(
            option,
            key=f"analyst_option_{question_id}_{index}",
            use_container_width=True,
        ):
            try:
                client.answer_analysis(
                    run_id=run_id,
                    question_id=question_id,
                    answer=option,
                )
            except APIError as exc:
                st.error(str(exc))
                return
            st.rerun()

    st.divider()
    custom_answer = st.text_input(
        "Other answer",
        key=f"analyst_custom_{question_id}",
        placeholder="Type a custom answer",
    )
    if st.button(
        "Submit custom answer",
        key=f"analyst_submit_custom_{question_id}",
        type="primary",
        use_container_width=True,
    ):
        if not custom_answer.strip():
            st.warning("Enter an answer before submitting.")
            return
        try:
            client.answer_analysis(
                run_id=run_id,
                question_id=question_id,
                answer=custom_answer.strip(),
            )
        except APIError as exc:
            st.error(str(exc))
            return
        st.rerun()


def file_fingerprint(filename: str, content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest()
    return f"{filename}:{len(content)}:{digest}"


def prepare_uploaded_file(
    uploaded: Any,
    workflow_mode: str,
) -> None:
    content = uploaded.getvalue()
    fingerprint = (
        f"{workflow_mode}:"
        f"{file_fingerprint(uploaded.name, content)}"
    )

    if fingerprint == st.session_state.get("uploaded_file_fingerprint"):
        return

    # A changed file gets a fresh sandbox. Remove the previous prepared one.
    discard_prepared_upload()
    st.session_state["uploaded_file_fingerprint"] = fingerprint

    try:
        with st.spinner(
            "Creating a Daytona sandbox and uploading the CSV..."
        ):
            snapshot = client.upload_dataset(
                filename=uploaded.name,
                dataset_bytes=content,
                mode=workflow_mode,
            )
    except APIError as exc:
        st.session_state["upload_error"] = str(exc)
        return

    st.session_state["prepared_run_id"] = snapshot["id"]
    st.session_state["prepared_snapshot"] = snapshot
    st.session_state["upload_error"] = snapshot.get("error")
    st.session_state["artifact_cache"] = {}


def retry_upload() -> None:
    discard_prepared_upload()


def render_landing() -> None:
    st.markdown(
        """
        <div class="hero">
            <div class="hero-kicker">✦ Human-guided data workflow</div>
            <h1>CSV Data Agent</h1>
            <p>
                Clean a raw dataset with human-reviewed decisions, or upload
                an already-cleaned dataset and go directly to analysis,
                charts, and interactive dashboards.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    selected_label = st.radio(
        "Choose a workflow",
        options=["Data cleaning", "Data analysis"],
        horizontal=True,
        key="workflow_selector",
    )
    workflow_mode = (
        "cleaning"
        if selected_label == "Data cleaning"
        else "analysis"
    )
    st.session_state["workflow_mode"] = workflow_mode

    with st.container(border=True):
        if workflow_mode == "cleaning":
            st.markdown("### Clean and prepare a raw dataset")
            uploader_help = (
                "Selecting a file immediately creates a Daytona sandbox and "
                "uploads the raw CSV. The cleaning agent starts only after "
                "you provide a problem statement."
            )
        else:
            st.markdown("### Analyze an already-cleaned dataset")
            uploader_help = (
                "Selecting a file immediately creates a Daytona sandbox and "
                "uploads the CSV as the analyst dataset. The planner and "
                "cleaning coder are skipped."
            )

        uploaded = st.file_uploader(
            "Upload .csv file",
            type=["csv"],
            accept_multiple_files=False,
            key="dataset_upload",
        )
        st.markdown(
            f'<div class="form-caption">{html.escape(uploader_help)}</div>',
            unsafe_allow_html=True,
        )

        if uploaded is not None:
            prepare_uploaded_file(uploaded, workflow_mode)
        elif st.session_state.get("prepared_run_id"):
            discard_prepared_upload()

        snapshot = st.session_state.get("prepared_snapshot")
        upload_error = st.session_state.get("upload_error")

        if upload_error:
            st.error(f"Sandbox upload failed: {upload_error}")
            st.button(
                "Retry sandbox upload",
                use_container_width=True,
                on_click=retry_upload,
            )
        elif snapshot and snapshot.get("status") == "ready":
            destination = (
                "cleaning"
                if workflow_mode == "cleaning"
                else "direct analysis"
            )
            st.success(
                f"{snapshot['original_filename']} is ready for {destination}."
            )
        elif uploaded is not None:
            st.info("Preparing the uploaded CSV in Daytona.")

        upload_ready = bool(
            snapshot
            and snapshot.get("status") == "ready"
            and st.session_state.get("prepared_run_id")
            and snapshot.get("workflow_mode") == workflow_mode
        )

        if workflow_mode == "cleaning":
            problem_statement = st.text_area(
                "Problem statement",
                key="problem_statement_input",
                placeholder=(
                    "Example: Clean this customer dataset for use in our "
                    "executive BI dashboards."
                ),
                height=110,
            )

            statement_ready = bool(problem_statement.strip())
            can_start = upload_ready and statement_ready

            submitted = st.button(
                "Send and start cleaning agent",
                type="primary",
                use_container_width=True,
                disabled=not can_start,
                help=(
                    None
                    if can_start
                    else (
                        "Upload a CSV to Daytona and enter a problem "
                        "statement."
                    )
                ),
            )

            if submitted:
                run_id = st.session_state["prepared_run_id"]
                try:
                    started = client.start_run(
                        run_id=run_id,
                        problem_statement=problem_statement.strip(),
                    )
                except APIError as exc:
                    st.error(f"Could not start the cleaning agent: {exc}")
                    return

                st.session_state["active_run_id"] = run_id
                st.session_state["prepared_run_id"] = None
                st.session_state["prepared_snapshot"] = None
                st.session_state["last_snapshot"] = started
                st.session_state["artifact_cache"] = {}
                st.rerun()
        else:
            submitted = st.button(
                "Open data analyst",
                type="primary",
                use_container_width=True,
                disabled=not upload_ready,
                help=(
                    None
                    if upload_ready
                    else "Upload a cleaned CSV to Daytona first."
                ),
            )

            if submitted:
                run_id = st.session_state["prepared_run_id"]
                try:
                    started = client.start_analysis(run_id)
                except APIError as exc:
                    st.error(f"Could not start the data analyst: {exc}")
                    return

                st.session_state["active_run_id"] = run_id
                st.session_state["prepared_run_id"] = None
                st.session_state["prepared_snapshot"] = None
                st.session_state["last_snapshot"] = started
                st.session_state["artifact_cache"] = {}
                st.rerun()


def render_run_header(snapshot: dict[str, Any]) -> None:
    filename = html.escape(snapshot["original_filename"])
    workflow_mode = snapshot.get("workflow_mode", "cleaning")

    if workflow_mode == "analysis":
        title = "Data analyst workspace"
        card_label = "Dataset mode"
        card_text = (
            "Already-cleaned dataset — planner and cleaning coder skipped"
        )
    else:
        title = "Cleaning agent workspace"
        card_label = "Problem statement"
        card_text = snapshot.get("problem_statement", "")

    st.markdown(
        f"""
        <div class="run-header">
            <div>
                <div class="run-title">{html.escape(title)}</div>
                <div class="form-caption">{filename}</div>
            </div>
            <div class="problem-card">
                <div class="problem-label">{html.escape(card_label)}</div>
                <div class="problem-text">{html.escape(card_text)}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


@st.fragment(run_every="2s")
def live_run_panel(run_id: str) -> None:
    try:
        snapshot = client.get_run(run_id)
    except APIError as exc:
        st.error(f"Could not refresh the run: {exc}")
        if st.button("Return to start", use_container_width=True):
            reset_app()
        return

    st.session_state["last_snapshot"] = snapshot
    workflow_mode = snapshot.get("workflow_mode", "cleaning")

    with st.container(border=True):
        status = snapshot["status"]

        if workflow_mode == "analysis":
            analyst_status = snapshot.get("analyst_status", "inactive")
            analyst_label = {
                "inactive": "Analyst ready",
                "running": "Analyst working",
                "ready": "Analyst ready",
                "waiting_for_human": "Waiting for your answer",
                "failed": "Analysis failed",
            }.get(
                analyst_status,
                analyst_status.replace("_", " ").title(),
            )

            chip_class = {
                "ready": "completed",
                "waiting_for_human": "waiting",
                "failed": "failed",
            }.get(analyst_status, "")
            st.markdown(
                (
                    f'<div class="status-chip {chip_class}">'
                    '<span class="status-dot"></span>'
                    f"{html.escape(analyst_label)}"
                    "</div>"
                ),
                unsafe_allow_html=True,
            )

            render_analyst_chat(snapshot)
            st.divider()
            st.button(
                "Start another run",
                use_container_width=True,
                on_click=reset_app,
                key=f"analysis_new_run_{run_id}",
            )
        else:
            render_status_chip(status)
            render_events(snapshot.get("events", []))

            if status == "running":
                st.caption(
                    "Work in progress — this panel refreshes automatically."
                )
            elif status == "waiting_for_human":
                st.caption(
                    "The workflow is paused until you answer the question."
                )
            elif status == "failed":
                st.error(snapshot.get("error") or "The agent run failed.")
                st.button(
                    "Start another run",
                    use_container_width=True,
                    on_click=reset_app,
                )
            elif status == "completed":
                render_final(snapshot)

    pending = snapshot.get("pending_question")
    if (
        workflow_mode == "cleaning"
        and status == "waiting_for_human"
        and pending
    ):
        decision_dialog(run_id, pending)

    analyst_pending = snapshot.get("analyst_pending_question")
    if (
        snapshot.get("analyst_status") == "waiting_for_human"
        and analyst_pending
    ):
        analyst_decision_dialog(run_id, analyst_pending)


def render_active_run() -> None:
    run_id = st.session_state["active_run_id"]
    snapshot = st.session_state.get("last_snapshot")

    if snapshot is None:
        try:
            snapshot = client.get_run(run_id)
        except APIError as exc:
            st.error(str(exc))
            if st.button("Return to start"):
                reset_app()
            return
        st.session_state["last_snapshot"] = snapshot

    render_run_header(snapshot)
    live_run_panel(run_id)


initialize_state()

if st.session_state["active_run_id"] is None:
    render_landing()
else:
    render_active_run()