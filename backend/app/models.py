from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkflowMode(str, Enum):
    CLEANING = "cleaning"
    ANALYSIS = "analysis"


class RunStatus(str, Enum):
    UPLOADING = "uploading"
    READY = "ready"
    RUNNING = "running"
    WAITING_FOR_HUMAN = "waiting_for_human"
    COMPLETED = "completed"
    FAILED = "failed"


class AnalystStatus(str, Enum):
    INACTIVE = "inactive"
    RUNNING = "running"
    READY = "ready"
    WAITING_FOR_HUMAN = "waiting_for_human"
    FAILED = "failed"


class ProgressEvent(BaseModel):
    id: str
    created_at: str = Field(default_factory=utc_now_iso)
    role: Literal["system", "agent", "user", "error"]
    stage: str
    message: str


class HumanQuestion(BaseModel):
    id: str
    question: str
    options: list[str] = Field(min_length=3, max_length=3)


class AnalystFileInfo(BaseModel):
    id: str
    filename: str
    media_type: Literal["image/png", "text/html"]
    size_bytes: int


class ChatMessage(BaseModel):
    id: str
    created_at: str = Field(default_factory=utc_now_iso)
    role: Literal["user", "assistant"]
    content: str
    files: list[AnalystFileInfo] = Field(default_factory=list)


class ArtifactInfo(BaseModel):
    name: str
    size_bytes: int


class RunSnapshot(BaseModel):
    id: str
    thread_id: str
    workflow_mode: WorkflowMode
    problem_statement: str
    original_filename: str
    status: RunStatus
    events: list[ProgressEvent]
    pending_question: HumanQuestion | None = None
    final_response: str | None = None
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    error: str | None = None

    analyst_status: AnalystStatus = AnalystStatus.INACTIVE
    analyst_messages: list[ChatMessage] = Field(default_factory=list)
    analyst_pending_question: HumanQuestion | None = None
    analyst_error: str | None = None

    created_at: str
    updated_at: str


class StartRunRequest(BaseModel):
    problem_statement: str = Field(min_length=1, max_length=20_000)


class AnswerRequest(BaseModel):
    question_id: str = Field(min_length=1)
    answer: str = Field(min_length=1, max_length=10_000)


class AnalystMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)