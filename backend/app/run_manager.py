from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from .agent_graph import (
    AgentRuntime,
    extract_final_response,
    extract_human_question,
    extract_last_message_text,
    graph_interrupts,
)
from .models import (
    AnalystFileInfo,
    AnalystStatus,
    ArtifactInfo,
    ChatMessage,
    HumanQuestion,
    ProgressEvent,
    RunSnapshot,
    RunStatus,
    WorkflowMode,
    utc_now_iso,
)
from .settings import Settings


@dataclass
class RunRecord:
    id: str
    thread_id: str
    workflow_mode: WorkflowMode
    problem_statement: str
    original_filename: str
    local_csv_path: Path
    status: RunStatus = RunStatus.UPLOADING
    events: list[ProgressEvent] = field(default_factory=list)
    pending_question: HumanQuestion | None = None
    final_response: str | None = None
    artifacts: dict[str, bytes] = field(default_factory=dict)
    error: str | None = None

    analyst_status: AnalystStatus = AnalystStatus.INACTIVE
    analyst_messages: list[ChatMessage] = field(default_factory=list)
    analyst_pending_question: HumanQuestion | None = None
    analyst_error: str | None = None
    analyst_files: dict[str, AnalystFileInfo] = field(default_factory=dict)
    analyst_file_bytes: dict[str, bytes] = field(default_factory=dict)

    runtime: AgentRuntime | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    lock: RLock = field(default_factory=RLock, repr=False)

    def add_event(
        self,
        role: str,
        stage: str,
        message: str,
    ) -> None:
        with self.lock:
            self.events.append(
                ProgressEvent(
                    id=str(uuid4()),
                    role=role,
                    stage=stage,
                    message=message,
                )
            )
            self.updated_at = utc_now_iso()

    def add_analyst_message(
        self,
        role: str,
        content: str,
        files: list[AnalystFileInfo] | None = None,
    ) -> None:
        with self.lock:
            self.analyst_messages.append(
                ChatMessage(
                    id=str(uuid4()),
                    role=role,
                    content=content,
                    files=files or [],
                )
            )
            self.updated_at = utc_now_iso()

    def snapshot(self) -> RunSnapshot:
        with self.lock:
            return RunSnapshot(
                id=self.id,
                thread_id=self.thread_id,
                workflow_mode=self.workflow_mode,
                problem_statement=self.problem_statement,
                original_filename=self.original_filename,
                status=self.status,
                events=list(self.events),
                pending_question=self.pending_question,
                final_response=self.final_response,
                artifacts=[
                    ArtifactInfo(name=name, size_bytes=len(content))
                    for name, content in sorted(self.artifacts.items())
                ],
                error=self.error,
                analyst_status=self.analyst_status,
                analyst_messages=list(self.analyst_messages),
                analyst_pending_question=self.analyst_pending_question,
                analyst_error=self.analyst_error,
                created_at=self.created_at,
                updated_at=self.updated_at,
            )


class RunManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._runs: dict[str, RunRecord] = {}
        self._runs_lock = RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_runs,
            thread_name_prefix="csv-agent",
        )

    def upload_dataset(
        self,
        *,
        dataset_bytes: bytes,
        original_filename: str,
        workflow_mode: WorkflowMode,
    ) -> RunSnapshot:
        """Create the sandbox and upload the CSV before the agent is started."""
        run_id = str(uuid4())
        thread_id = str(uuid4())
        run_dir = self.settings.runtime_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        local_csv_path = run_dir / "dataset.csv"
        local_csv_path.write_bytes(dataset_bytes)

        record = RunRecord(
            id=run_id,
            thread_id=thread_id,
            workflow_mode=workflow_mode,
            problem_statement="",
            original_filename=original_filename,
            local_csv_path=local_csv_path,
        )
        workflow_label = (
            "cleaning"
            if workflow_mode == WorkflowMode.CLEANING
            else "direct analysis"
        )
        record.add_event(
            "system",
            "upload",
            (
                f"Received {original_filename}; preparing its Daytona "
                f"sandbox for {workflow_label}"
            ),
        )

        with self._runs_lock:
            self._runs[run_id] = record

        self._prepare_runtime(record, dataset_bytes)
        return record.snapshot()

    def start_run(
        self,
        *,
        run_id: str,
        problem_statement: str,
    ) -> RunSnapshot:
        record = self._get_record(run_id)
        problem_statement = problem_statement.strip()
        if not problem_statement:
            raise ValueError("A problem statement is required.")

        with record.lock:
            if record.workflow_mode != WorkflowMode.CLEANING:
                raise ValueError(
                    "This dataset was uploaded for direct analysis, not cleaning."
                )
            if record.status != RunStatus.READY:
                raise ValueError(
                    "The dataset must finish uploading to the sandbox before "
                    "the agent can start."
                )
            if record.runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            record.problem_statement = problem_statement
            record.status = RunStatus.RUNNING
            record.updated_at = utc_now_iso()
            record.events.append(
                ProgressEvent(
                    id=str(uuid4()),
                    role="user",
                    stage="problem_statement",
                    message=problem_statement,
                )
            )

        self._executor.submit(self._start, run_id)
        return record.snapshot()

    def get_snapshot(self, run_id: str) -> RunSnapshot:
        return self._get_record(run_id).snapshot()

    def answer_question(
        self,
        *,
        run_id: str,
        question_id: str,
        answer: str,
    ) -> RunSnapshot:
        record = self._get_record(run_id)
        answer = answer.strip()
        if not answer:
            raise ValueError("An answer is required.")

        with record.lock:
            if record.status != RunStatus.WAITING_FOR_HUMAN:
                raise ValueError("This run is not waiting for a human answer.")
            if record.pending_question is None:
                raise ValueError("No pending question is available.")
            if record.pending_question.id != question_id:
                raise ValueError(
                    "This question is no longer active. Refresh the run."
                )

            record.events.append(
                ProgressEvent(
                    id=str(uuid4()),
                    role="user",
                    stage="human_input",
                    message=answer,
                )
            )
            record.pending_question = None
            record.status = RunStatus.RUNNING
            record.updated_at = utc_now_iso()

        self._executor.submit(self._resume, run_id, answer)
        return record.snapshot()

    def start_analysis(self, *, run_id: str) -> RunSnapshot:
        record = self._get_record(run_id)

        with record.lock:
            analysis_ready = (
                (
                    record.workflow_mode == WorkflowMode.CLEANING
                    and record.status == RunStatus.COMPLETED
                )
                or (
                    record.workflow_mode == WorkflowMode.ANALYSIS
                    and record.status == RunStatus.READY
                )
            )
            if not analysis_ready:
                raise ValueError(
                    "The dataset is not ready for data analysis."
                )
            if record.runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")
            if record.analyst_status not in {
                AnalystStatus.INACTIVE,
                AnalystStatus.FAILED,
            }:
                raise ValueError("The analyst has already been started.")

            if record.analyst_status == AnalystStatus.FAILED:
                record.runtime.clear_analysis_outputs()
                record.runtime.reset_analysis()
                record.analyst_messages.clear()
                record.analyst_files.clear()
                record.analyst_file_bytes.clear()

            record.analyst_status = AnalystStatus.RUNNING
            record.analyst_pending_question = None
            record.analyst_error = None
            record.updated_at = utc_now_iso()

        record.add_event(
            "agent",
            "analysis",
            "The data analyst has started",
        )
        self._executor.submit(self._start_analysis, run_id)
        return record.snapshot()

    def send_analysis_message(
        self,
        *,
        run_id: str,
        message: str,
    ) -> RunSnapshot:
        record = self._get_record(run_id)
        message = message.strip()
        if not message:
            raise ValueError("A chat message is required.")

        with record.lock:
            analysis_ready = (
                (
                    record.workflow_mode == WorkflowMode.CLEANING
                    and record.status == RunStatus.COMPLETED
                )
                or (
                    record.workflow_mode == WorkflowMode.ANALYSIS
                    and record.status == RunStatus.READY
                )
            )
            if not analysis_ready:
                raise ValueError("The dataset is not ready for analysis.")
            if record.analyst_status != AnalystStatus.READY:
                raise ValueError(
                    "The analyst is not ready for a new message."
                )
            if record.runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            record.analyst_messages.append(
                ChatMessage(
                    id=str(uuid4()),
                    role="user",
                    content=message,
                )
            )
            record.analyst_status = AnalystStatus.RUNNING
            record.analyst_error = None
            record.updated_at = utc_now_iso()

        self._executor.submit(
            self._send_analysis_message,
            run_id,
            message,
        )
        return record.snapshot()

    def answer_analysis_question(
        self,
        *,
        run_id: str,
        question_id: str,
        answer: str,
    ) -> RunSnapshot:
        record = self._get_record(run_id)
        answer = answer.strip()
        if not answer:
            raise ValueError("An answer is required.")

        with record.lock:
            if record.analyst_status != AnalystStatus.WAITING_FOR_HUMAN:
                raise ValueError(
                    "The analyst is not waiting for a human answer."
                )
            if record.analyst_pending_question is None:
                raise ValueError("No analyst question is pending.")
            if record.analyst_pending_question.id != question_id:
                raise ValueError(
                    "This analyst question is no longer active."
                )
            if record.runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            record.analyst_messages.append(
                ChatMessage(
                    id=str(uuid4()),
                    role="user",
                    content=answer,
                )
            )
            record.analyst_pending_question = None
            record.analyst_status = AnalystStatus.RUNNING
            record.analyst_error = None
            record.updated_at = utc_now_iso()

        self._executor.submit(
            self._resume_analysis,
            run_id,
            answer,
        )
        return record.snapshot()

    def get_artifact(
        self,
        *,
        run_id: str,
        artifact_name: str,
    ) -> bytes:
        record = self._get_record(run_id)
        with record.lock:
            content = record.artifacts.get(artifact_name)
        if content is None:
            raise FileNotFoundError(artifact_name)
        return content

    def get_analysis_file(
        self,
        *,
        run_id: str,
        file_id: str,
    ) -> tuple[AnalystFileInfo, bytes]:
        record = self._get_record(run_id)
        with record.lock:
            info = record.analyst_files.get(file_id)
            content = record.analyst_file_bytes.get(file_id)

        if info is None or content is None:
            raise FileNotFoundError(file_id)

        return info, content

    def delete_run(self, run_id: str) -> None:
        with self._runs_lock:
            record = self._runs.pop(run_id, None)
        if record is None:
            raise KeyError(run_id)

        runtime = record.runtime
        if runtime is not None:
            self._executor.submit(runtime.delete_sandbox)

    def _get_record(self, run_id: str) -> RunRecord:
        with self._runs_lock:
            record = self._runs.get(run_id)
        if record is None:
            raise KeyError(run_id)
        return record

    def _emit_for(self, record: RunRecord):
        def emit(role: str, stage: str, message: str) -> None:
            record.add_event(role, stage, message)

        return emit

    def _prepare_runtime(
        self,
        record: RunRecord,
        dataset_bytes: bytes,
    ) -> None:
        try:
            sandbox_dataset_path = (
                "/home/daytona/data/dataset.csv"
                if record.workflow_mode == WorkflowMode.CLEANING
                else "/home/daytona/results.csv"
            )
            runtime = AgentRuntime.create(
                dataset_bytes=dataset_bytes,
                local_csv_path=str(record.local_csv_path),
                sandbox_dataset_path=sandbox_dataset_path,
                thread_id=record.thread_id,
                filesystem_root=self.settings.filesystem_root,
                fireworks_model=self.settings.fireworks_model,
                emit=self._emit_for(record),
            )

            with record.lock:
                record.runtime = runtime
                record.status = RunStatus.READY
                record.updated_at = utc_now_iso()

            ready_message = (
                "CSV uploaded to Daytona. Add a problem statement to start "
                "the cleaning agent."
                if record.workflow_mode == WorkflowMode.CLEANING
                else (
                    "Cleaned CSV uploaded to Daytona and ready for the "
                    "data analyst."
                )
            )
            record.add_event(
                "system",
                "ready",
                ready_message,
            )
        except Exception as exc:
            self._fail(record, exc)

    def _start(self, run_id: str) -> None:
        record = self._get_record(run_id)
        try:
            runtime = record.runtime
            if runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            record.add_event(
                "agent",
                "start",
                "The data-cleaning agent has started",
            )
            result = runtime.start(record.problem_statement)
            self._consume_result(record, result)
        except Exception as exc:
            self._fail(record, exc)

    def _resume(self, run_id: str, answer: str) -> None:
        record = self._get_record(run_id)
        try:
            runtime = record.runtime
            if runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            record.add_event(
                "agent",
                "resume",
                "Applying your answer and continuing the plan",
            )
            result = runtime.resume(answer)
            self._consume_result(record, result)
        except Exception as exc:
            self._fail(record, exc)

    def _consume_result(
        self,
        record: RunRecord,
        result: Any,
    ) -> None:
        if graph_interrupts(result):
            question_text, options = extract_human_question(result)
            question = HumanQuestion(
                id=str(uuid4()),
                question=question_text,
                options=options,
            )
            with record.lock:
                record.pending_question = question
                record.status = RunStatus.WAITING_FOR_HUMAN
                record.updated_at = utc_now_iso()
            record.add_event(
                "agent",
                "human_input",
                "I need one business decision before I can continue",
            )
            return

        runtime = record.runtime
        if runtime is None:
            raise RuntimeError("Agent runtime is unavailable.")

        record.add_event(
            "system",
            "artifacts",
            "Downloading the generated artifacts from the sandbox",
        )
        artifacts = runtime.download_artifacts()
        final_response = extract_final_response(result)

        with record.lock:
            record.artifacts = artifacts
            record.final_response = final_response
            record.status = RunStatus.COMPLETED
            record.pending_question = None
            record.updated_at = utc_now_iso()

        record.add_event(
            "agent",
            "complete",
            "The cleaned dataset and report are ready",
        )

        # Keep the sandbox available for optional analyst chat. It is deleted
        # when the user starts another run or explicitly deletes this run.

    def _start_analysis(self, run_id: str) -> None:
        record = self._get_record(run_id)
        try:
            runtime = record.runtime
            if runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            result = runtime.start_analysis()
            self._consume_analysis_result(record, result)
        except Exception as exc:
            self._fail_analysis(record, exc)

    def _send_analysis_message(
        self,
        run_id: str,
        message: str,
    ) -> None:
        record = self._get_record(run_id)
        try:
            runtime = record.runtime
            if runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            result = runtime.chat_analysis(message)
            self._consume_analysis_result(record, result)
        except Exception as exc:
            self._fail_analysis(record, exc)

    def _resume_analysis(
        self,
        run_id: str,
        answer: str,
    ) -> None:
        record = self._get_record(run_id)
        try:
            runtime = record.runtime
            if runtime is None:
                raise RuntimeError("Agent runtime is unavailable.")

            result = runtime.resume_analysis(answer)
            self._consume_analysis_result(record, result)
        except Exception as exc:
            self._fail_analysis(record, exc)

    def _consume_analysis_result(
        self,
        record: RunRecord,
        result: Any,
    ) -> None:
        if graph_interrupts(result):
            question_text, options = extract_human_question(result)
            question = HumanQuestion(
                id=str(uuid4()),
                question=question_text,
                options=options,
            )
            with record.lock:
                record.analyst_pending_question = question
                record.analyst_status = AnalystStatus.WAITING_FOR_HUMAN
                record.updated_at = utc_now_iso()
            return

        runtime = record.runtime
        if runtime is None:
            raise RuntimeError("Agent runtime is unavailable.")

        response = extract_last_message_text(result)
        downloaded_files = runtime.download_new_analysis_files()

        file_infos: list[AnalystFileInfo] = []
        file_payloads: dict[str, bytes] = {}

        for downloaded in downloaded_files:
            file_id = str(uuid4())
            info = AnalystFileInfo(
                id=file_id,
                filename=downloaded["filename"],
                media_type=downloaded["media_type"],
                size_bytes=downloaded["size_bytes"],
            )
            file_infos.append(info)
            file_payloads[file_id] = downloaded["content"]

        with record.lock:
            for info in file_infos:
                record.analyst_files[info.id] = info
                record.analyst_file_bytes[info.id] = file_payloads[info.id]

            record.analyst_messages.append(
                ChatMessage(
                    id=str(uuid4()),
                    role="assistant",
                    content=response,
                    files=file_infos,
                )
            )
            record.analyst_pending_question = None
            record.analyst_status = AnalystStatus.READY
            record.analyst_error = None
            record.updated_at = utc_now_iso()

    def _fail(self, record: RunRecord, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        with record.lock:
            record.status = RunStatus.FAILED
            record.error = message
            record.pending_question = None
            record.updated_at = utc_now_iso()
        record.add_event("error", "failed", message)

    def _fail_analysis(
        self,
        record: RunRecord,
        exc: Exception,
    ) -> None:
        message = str(exc) or exc.__class__.__name__
        with record.lock:
            record.analyst_status = AnalystStatus.FAILED
            record.analyst_error = message
            record.analyst_pending_question = None
            record.updated_at = utc_now_iso()
        record.add_event("error", "analysis_failed", message)