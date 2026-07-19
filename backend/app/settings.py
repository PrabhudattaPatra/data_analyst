from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


BACKEND_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_ROOT / ".env")


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    backend_root: Path
    filesystem_root: Path
    runtime_dir: Path
    fireworks_model: str
    max_upload_mb: int
    max_concurrent_runs: int
    delete_sandbox_on_complete: bool

    @classmethod
    def from_env(cls) -> "Settings":
        filesystem_root_raw = os.getenv("AGENT_FILESYSTEM_ROOT", "").strip()
        runtime_dir_raw = os.getenv("RUNTIME_DIR", "").strip()

        filesystem_root = (
            Path(filesystem_root_raw).expanduser().resolve()
            if filesystem_root_raw
            else BACKEND_ROOT
        )
        runtime_dir = (
            Path(runtime_dir_raw).expanduser().resolve()
            if runtime_dir_raw
            else BACKEND_ROOT / "runtime"
        )
        runtime_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            backend_root=BACKEND_ROOT,
            filesystem_root=filesystem_root,
            runtime_dir=runtime_dir,
            fireworks_model=os.getenv(
                "FIREWORKS_MODEL",
                "accounts/fireworks/models/deepseek-v4-flash",
            ),
            max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "200")),
            max_concurrent_runs=int(os.getenv("MAX_CONCURRENT_RUNS", "4")),
            delete_sandbox_on_complete=_env_bool(
                "DELETE_SANDBOX_ON_COMPLETE",
                False,
            ),
        )


settings = Settings.from_env()
