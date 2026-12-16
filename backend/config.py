"""Application configuration loaded from environment variables and .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load variables from .env file in project root (if present) without overriding existing env vars
load_dotenv()

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mkv", ".mov", ".avi", ".webm"})
ALLOWED_MODES: frozenset[str] = frozenset({"hw", "sw"})


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings for the transcoding server."""

    ffmpeg_path: str
    ffprobe_path: str
    storage_dir: Path
    db_path: Path
    host: str
    port: int
    hw_video_bitrate: str
    sw_preset: str
    worker_poll_interval: float
    progress_update_interval: float
    upload_chunk_size: int
    stream_chunk_size: int

    @property
    def uploads_dir(self) -> Path:
        return self.storage_dir / "uploads"

    @property
    def outputs_dir(self) -> Path:
        return self.storage_dir / "outputs"

    def ensure_directories(self) -> None:
        """Ensure storage directories (uploads/ and outputs/) and DB parent directory exist."""
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """Build Settings from current environment variables."""
    return Settings(
        ffmpeg_path=os.getenv("FFMPEG_PATH", "ffmpeg").strip() or "ffmpeg",
        ffprobe_path=os.getenv("FFPROBE_PATH", "ffprobe").strip() or "ffprobe",
        storage_dir=Path(os.getenv("STORAGE_DIR", "./transcode_data")).expanduser().resolve(),
        db_path=Path(os.getenv("DB_PATH", "./transcode.db")).expanduser().resolve(),
        host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
        port=_get_int("PORT", 8000),
        hw_video_bitrate=os.getenv("HW_VIDEO_BITRATE", "4M").strip() or "4M",
        sw_preset=os.getenv("SW_PRESET", "medium").strip() or "medium",
        worker_poll_interval=_get_float("WORKER_POLL_INTERVAL", 1.0),
        progress_update_interval=_get_float("PROGRESS_UPDATE_INTERVAL", 0.75),
        upload_chunk_size=_get_int("UPLOAD_CHUNK_SIZE", 1024 * 1024),  # 1 MiB
        stream_chunk_size=_get_int("STREAM_CHUNK_SIZE", 512 * 1024),  # 512 KiB
    )


settings: Settings = load_settings()
