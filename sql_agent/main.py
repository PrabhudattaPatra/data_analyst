import json
import os
import uuid
from typing import Dict

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent import SandboxSession

app = FastAPI(title="Sandbox Data Analyst API")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Without this, an uncaught exception anywhere returns Starlette's
    # default plain-text "Internal Server Error" body, which breaks any
    # client that assumes every response is JSON (e.g. resp.json() in
    # the Streamlit frontend).
    return JSONResponse(status_code=500, content={"detail": f"{type(exc).__name__}: {exc}"})

# Streamlit runs on a different port -- allow it during local dev.
# Lock this down to your actual frontend origin in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

OUTPUT_DIR = "outputs"
os.makedirs(OUTPUT_DIR, exist_ok=True)

# GET /files/{session_id}/{filename} serves generated charts/dashboards
app.mount("/files", StaticFiles(directory=OUTPUT_DIR), name="files")

# in-memory session registry: session_id -> SandboxSession (live connection)
# NOTE: single-process only. For multiple backend workers/replicas you need
# a shared store (e.g. Redis) instead of SESSIONS_FILE, since each
# SandboxSession holds a live Daytona connection object in memory that
# can't be shared across processes -- only the *metadata* below can.
SESSIONS: Dict[str, SandboxSession] = {}

# durable metadata: session_id -> {sandbox_id, dataset_path}. This survives
# backend restarts (uvicorn --reload, crashes, redeploys) so a session can
# be reattached instead of forcing the user to re-upload. Swap this for a
# real DB/Redis table in production -- a local JSON file doesn't handle
# concurrent writers safely.
SESSIONS_FILE = "sessions.json"


def _load_session_meta() -> dict:
    if not os.path.exists(SESSIONS_FILE):
        return {}
    with open(SESSIONS_FILE, "r") as f:
        return json.load(f)


def _save_session_meta(session_id: str, sandbox_id: str, dataset_path: str) -> None:
    meta = _load_session_meta()
    meta[session_id] = {"sandbox_id": sandbox_id, "dataset_path": dataset_path}
    with open(SESSIONS_FILE, "w") as f:
        json.dump(meta, f)


def _get_or_reattach_session(session_id: str) -> SandboxSession:
    """Return the live session, reconnecting to its sandbox if the backend
    process restarted since the session was created."""
    session = SESSIONS.get(session_id)
    if session is not None:
        return session

    meta = _load_session_meta().get(session_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Unknown session_id -- upload a dataset first.")

    try:
        session = SandboxSession.from_existing(
            session_id=session_id,
            sandbox_id=meta["sandbox_id"],
            dataset_path=meta["dataset_path"],
        )
    except Exception as e:
        raise HTTPException(
            status_code=410,
            detail=f"Session's sandbox is no longer reachable ({e}). Please upload the dataset again.",
        )

    SESSIONS[session_id] = session
    return session


class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.post("/upload")
async def upload_dataset(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only .csv files are supported right now.")

    session_id = str(uuid.uuid4())
    content = await file.read()  # stays in memory, never touches local disk

    try:
        session = SandboxSession(session_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sandbox creation failed: {e}")

    try:
        session.upload_dataset_bytes(content, file.filename)
    except Exception as e:
        session.close()
        raise HTTPException(status_code=500, detail=f"Sandbox upload failed: {e}")

    SESSIONS[session_id] = session
    _save_session_meta(session_id, session.sandbox.id, session.dataset_path)
    os.makedirs(os.path.join(OUTPUT_DIR, session_id), exist_ok=True)

    return {
        "session_id": session_id,
        "message": f"'{file.filename}' uploaded to sandbox. Ask me anything about it.",
    }


@app.post("/chat")
async def chat(req: ChatRequest):
    session = _get_or_reattach_session(req.session_id)

    try:
        reply_text = session.send_message(req.message)
    except Exception as e:
        print(f"[chat] session_id={req.session_id} send_message FAILED: {e}")
        raise HTTPException(status_code=500, detail=f"Agent error: {e}")

    session_out_dir = os.path.join(OUTPUT_DIR, req.session_id)
    try:
        new_filenames = session.fetch_generated_files(session_out_dir)
    except Exception as e:
        print(f"[chat] session_id={req.session_id} fetch_generated_files FAILED: {e}")
        new_filenames = []

    download_urls = [f"/files/{req.session_id}/{fname}" for fname in new_filenames]

    print(f"[chat] session_id={req.session_id} reply_len={len(reply_text)} files={new_filenames}")
    return {"reply": reply_text, "files": download_urls}


@app.post("/session/{session_id}/close")
async def close_session(session_id: str):
    session = SESSIONS.pop(session_id, None)
    if session:
        session.close()

    meta = _load_session_meta()
    if session_id in meta:
        del meta[session_id]
        with open(SESSIONS_FILE, "w") as f:
            json.dump(meta, f)

    return {"closed": session is not None}


@app.get("/health")
async def health():
    return {"status": "ok", "active_sessions": len(SESSIONS)}