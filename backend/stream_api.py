"""Control and serve the live webcam HLS stream."""

import re
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Literal

from stream_manager import stream_manager

router = APIRouter(prefix="/api/streams", tags=["Webcam streaming"])


class StreamStart(BaseModel):
    mode: Literal["hw", "sw", "both"] = "both"


@router.post("/start")
def start_stream(body: StreamStart) -> dict:
    try:
        return stream_manager.start(body.mode)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not start FFmpeg: {exc}") from exc


@router.post("/stop")
def stop_stream() -> dict:
    return stream_manager.stop()


@router.get("/status")
def stream_status() -> dict:
    return stream_manager.status()


@router.get("/{session_id}/{mode}/{filename}")
def stream_segment(session_id: UUID, mode: Literal["hw", "sw"], filename: str) -> FileResponse:
    current = stream_manager.status()
    if str(session_id) != current["session_id"] or mode not in current["playlists"]:
        raise HTTPException(status_code=404, detail="Stream is not running.")
    if filename != "index.m3u8" and not re.fullmatch(r"segment_\d+\.ts", filename):
        raise HTTPException(status_code=404, detail="Unknown stream file.")
    path = stream_manager.root / str(session_id) / mode / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Stream file is not ready.")
    media_type = "application/vnd.apple.mpegurl" if filename.endswith(".m3u8") else "video/mp2t"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})
