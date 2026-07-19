from __future__ import annotations

from io import BytesIO
from typing import Annotated

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .models import (
    AnalystMessageRequest,
    AnswerRequest,
    RunSnapshot,
    StartRunRequest,
    WorkflowMode,
)
from .run_manager import RunManager
from .settings import settings


app = FastAPI(
    title="CSV Cleaning Agent API",
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

manager = RunManager(settings)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/uploads",
    response_model=RunSnapshot,
    status_code=status.HTTP_201_CREATED,
)
async def upload_dataset(
    dataset: Annotated[UploadFile, File(...)],
    mode: Annotated[WorkflowMode, Form()] = WorkflowMode.CLEANING,
) -> RunSnapshot:
    """Create a Daytona sandbox and upload the CSV immediately."""
    filename = dataset.filename or "dataset.csv"
    if not filename.casefold().endswith(".csv"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv files are accepted.",
        )

    dataset_bytes = await dataset.read()
    if not dataset_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded CSV is empty.",
        )

    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(dataset_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"The upload exceeds the {settings.max_upload_mb} MB limit."
            ),
        )

    try:
        # Daytona creation/upload is blocking, so keep it off the event loop.
        return await run_in_threadpool(
            manager.upload_dataset,
            dataset_bytes=dataset_bytes,
            original_filename=filename,
            workflow_mode=mode,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@app.post(
    "/api/runs/{run_id}/start",
    response_model=RunSnapshot,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_run(
    run_id: str,
    request: StartRunRequest,
) -> RunSnapshot:
    try:
        return manager.start_run(
            run_id=run_id,
            problem_statement=request.problem_statement,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@app.get(
    "/api/runs/{run_id}",
    response_model=RunSnapshot,
)
def get_run(run_id: str) -> RunSnapshot:
    try:
        return manager.get_snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc


@app.post(
    "/api/runs/{run_id}/answer",
    response_model=RunSnapshot,
    status_code=status.HTTP_202_ACCEPTED,
)
def answer_question(
    run_id: str,
    request: AnswerRequest,
) -> RunSnapshot:
    try:
        return manager.answer_question(
            run_id=run_id,
            question_id=request.question_id,
            answer=request.answer,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@app.post(
    "/api/runs/{run_id}/analysis/start",
    response_model=RunSnapshot,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_analysis(run_id: str) -> RunSnapshot:
    try:
        return manager.start_analysis(run_id=run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@app.post(
    "/api/runs/{run_id}/analysis/messages",
    response_model=RunSnapshot,
    status_code=status.HTTP_202_ACCEPTED,
)
def send_analysis_message(
    run_id: str,
    request: AnalystMessageRequest,
) -> RunSnapshot:
    try:
        return manager.send_analysis_message(
            run_id=run_id,
            message=request.message,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@app.post(
    "/api/runs/{run_id}/analysis/answer",
    response_model=RunSnapshot,
    status_code=status.HTTP_202_ACCEPTED,
)
def answer_analysis_question(
    run_id: str,
    request: AnswerRequest,
) -> RunSnapshot:
    try:
        return manager.answer_analysis_question(
            run_id=run_id,
            question_id=request.question_id,
            answer=request.answer,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@app.get("/api/runs/{run_id}/analysis/files/{file_id}")
def download_analysis_file(
    run_id: str,
    file_id: str,
) -> StreamingResponse:
    try:
        info, content = manager.get_analysis_file(
            run_id=run_id,
            file_id=file_id,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Analysis file not found.",
        ) from exc

    safe_filename = info.filename.replace('"', "")
    return StreamingResponse(
        BytesIO(content),
        media_type=info.media_type,
        headers={
            "Content-Disposition": (
                f'inline; filename="{safe_filename}"'
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/runs/{run_id}/artifacts/{artifact_name}")
def download_artifact(
    run_id: str,
    artifact_name: str,
) -> StreamingResponse:
    if artifact_name not in {"results.csv", "report.md"}:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown artifact.",
        )

    try:
        content = manager.get_artifact(
            run_id=run_id,
            artifact_name=artifact_name,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Artifact is not ready.",
        ) from exc

    media_type = (
        "text/csv"
        if artifact_name.endswith(".csv")
        else "text/markdown"
    )
    return StreamingResponse(
        BytesIO(content),
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{artifact_name}"'
            )
        },
    )


@app.delete(
    "/api/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_run(run_id: str) -> Response:
    try:
        manager.delete_run(run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)