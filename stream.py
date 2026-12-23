"""Webcam to HLS: FFmpeg process manager and its REST routes."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from config import settings
from metrics import sampler
from worker import scale_args, video_encoder_args

logger = logging.getLogger(__name__)


class StreamManager:
    def __init__(self) -> None:
        self.root = settings.storage_dir / "live"
        self.device = os.getenv("WEBCAM_DEVICE", "/dev/video0")
        self.size = os.getenv("WEBCAM_SIZE", "1280x720")
        self.fps = int(os.getenv("WEBCAM_FPS", "30"))
        self._operations = threading.Lock()
        self._state = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._relay: subprocess.Popen | None = None
        self._session: str | None = None
        self._mode: str | None = None
        self._stats: dict[str, str] = {}
        self._error: str | None = None

    def _command(self, mode: str, directory: Path, height: int = 0, bitrate_k: int = 0) -> list[str]:
        cmd = [
            settings.ffmpeg_path, "-hide_banner", "-loglevel", "warning",
            "-progress", "pipe:1", "-nostats",
            "-f", "v4l2", "-video_size", self.size, "-framerate", str(self.fps),
            "-i", self.device,
        ]
        for output in (("hw", "sw") if mode == "both" else (mode,)):
            folder = directory / output
            folder.mkdir(parents=True, exist_ok=True)
            encoder = [*scale_args(height), *video_encoder_args(output, settings, bitrate_k)]
            if output == "sw":
                encoder += ["-tune", "zerolatency"]
            if output == "hw":
                cmd.extend(["-map", "0:v:0", "-an", *encoder, "-g", str(self.fps),
                            "-f", "h264", "-y", str(folder / "raw.h264")])
                continue
            cmd.extend([
                "-map", "0:v:0", "-an", *encoder,
                "-g", str(self.fps), "-f", "hls", "-hls_time", "1",
                "-hls_list_size", "5", "-hls_flags", "delete_segments+temp_file",
                "-hls_segment_filename", str(folder / "segment_%06d.ts"),
                str(folder / "index.m3u8"),
            ])
        return cmd

    def _start_relay(self, directory: Path) -> subprocess.Popen:
        """Package the HW stream in a second FFmpeg.

        h264_v4l2m2m sends SPS/PPS only once. Reading its raw output lets FFmpeg
        learn them, and dump_extra then repeats them on every keyframe.
        """
        folder = directory / "hw"
        folder.mkdir(parents=True, exist_ok=True)
        os.mkfifo(folder / "raw.h264")
        cmd = [
            settings.ffmpeg_path, "-hide_banner", "-loglevel", "warning",
            "-probesize", "200000", "-analyzeduration", "0",
            "-f", "h264", "-framerate", str(self.fps), "-i", str(folder / "raw.h264"),
            "-c:v", "copy", "-bsf:v", f"dump_extra,setts=ts=N/({self.fps}*TB)",
            "-f", "hls", "-hls_time", "1", "-hls_list_size", "5",
            "-hls_flags", "delete_segments+temp_file",
            "-hls_segment_filename", str(folder / "segment_%06d.ts"), str(folder / "index.m3u8"),
        ]
        with (folder / "relay.log").open("w") as log:
            return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stderr=log)

    def _stop_relay(self) -> None:
        relay, self._relay = self._relay, None
        if relay is not None:
            try:
                relay.wait(timeout=3)  # it ends by itself when the encoder closes the FIFO
            except subprocess.TimeoutExpired:
                relay.kill()
                relay.wait()

    def start(self, mode: str, height: int = 0, bitrate_k: int = 0) -> dict:
        if mode not in ("hw", "sw", "both"):
            raise ValueError("Mode must be hw, sw or both.")
        with self._operations:
            if self._proc is not None and self._proc.poll() is None:
                raise RuntimeError("A webcam stream is already running.")
            self._stop_relay()
            self._remove_session()
            session = str(uuid.uuid4())
            directory = self.root / session
            directory.mkdir(parents=True, exist_ok=True)
            try:
                if mode != "sw":
                    self._relay = self._start_relay(directory)
                with (directory / "ffmpeg.log").open("w") as log:
                    proc = subprocess.Popen(
                        self._command(mode, directory, height, bitrate_k), stdout=subprocess.PIPE,
                        stderr=log, text=True, encoding="utf-8", errors="replace",
                    )
            except OSError:
                if self._relay is not None:
                    self._relay.kill()
                self._stop_relay()
                shutil.rmtree(directory, ignore_errors=True)
                raise
            with self._state:
                self._proc, self._session, self._mode = proc, session, mode
                self._stats, self._error = {}, None
            threading.Thread(target=self._monitor, args=(proc, session),
                             daemon=True, name="webcam-progress").start()
            return self.status()

    def _monitor(self, proc: subprocess.Popen[str], session: str) -> None:
        assert proc.stdout is not None
        with proc.stdout:
            for line in proc.stdout:
                key, sep, value = line.strip().partition("=")
                if sep and key in ("frame", "fps", "speed", "drop_frames"):
                    with self._state:
                        if self._session == session:
                            self._stats[key] = value
        code = proc.wait()
        with self._operations:
            if self._session == session:
                self._stop_relay()
        if code:
            try:
                with (self.root / session / "ffmpeg.log").open("rb") as log:
                    log.seek(0, 2)
                    log.seek(max(0, log.tell() - 4000))
                    error = log.read().decode("utf-8", errors="replace").strip()
            except OSError:
                error = ""
            with self._state:
                if self._session == session:
                    self._error = error or f"FFmpeg exited with code {code}."

    def status(self) -> dict:
        with self._state:
            running = self._proc is not None and self._proc.poll() is None
            modes = ("hw", "sw") if self._mode == "both" else (self._mode,) if self._mode else ()
            playlists = {
                mode: f"/api/streams/{self._session}/{mode}/index.m3u8"
                for mode in modes
                if running and self._session and (self.root / self._session / mode / "index.m3u8").is_file()
            }
            ready = bool(modes) and len(playlists) == len(modes)
            return {
                "running": running, "ready": running and ready,
                "session_id": self._session, "mode": self._mode,
                "playlists": playlists,
                "stats": dict(self._stats),
                "power_w": sampler.power, "error": self._error,
            }

    def _remove_session(self) -> None:
        with self._state:
            session = self._session
            self._proc = self._session = self._mode = None
            self._stats, self._error = {}, None
        if session:
            shutil.rmtree(self.root / session, ignore_errors=True)

    def stop(self) -> dict:
        with self._operations:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self._stop_relay()
            self._remove_session()
            return self.status()


stream_manager = StreamManager()


router = APIRouter(prefix="/api/streams", tags=["Webcam streaming"])


class StreamStart(BaseModel):
    mode: Literal["hw", "sw", "both"] = "both"
    height: Literal[0, 1080, 720, 480, 360] = 0
    bitrate_k: int = Field(0, ge=0, le=20000)


@router.post("/start")
def start_stream(body: StreamStart) -> dict:
    try:
        return stream_manager.start(body.mode, body.height, body.bitrate_k)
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
