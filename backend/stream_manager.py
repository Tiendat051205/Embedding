"""Manage one Linux webcam to HLS FFmpeg process."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import uuid
from pathlib import Path

from config import settings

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
        self._session: str | None = None
        self._mode: str | None = None
        self._stats: dict[str, str] = {}
        self._error: str | None = None

    def _command(self, mode: str, directory: Path) -> list[str]:
        cmd = [
            settings.ffmpeg_path, "-hide_banner", "-loglevel", "warning",
            "-progress", "pipe:1", "-nostats",
            "-f", "v4l2", "-video_size", self.size, "-framerate", str(self.fps),
            "-i", self.device,
        ]
        for output in (("hw", "sw") if mode == "both" else (mode,)):
            folder = directory / output
            folder.mkdir(parents=True, exist_ok=True)
            encoder = (
                ["-c:v", "h264_v4l2m2m", "-b:v", settings.hw_video_bitrate]
                if output == "hw"
                else ["-c:v", "libx264", "-preset", settings.sw_preset,
                      "-tune", "zerolatency", "-b:v", settings.hw_video_bitrate]
            )
            cmd.extend([
                "-map", "0:v:0", "-an", *encoder, "-pix_fmt", "yuv420p",
                "-g", str(self.fps), "-f", "hls", "-hls_time", "1",
                "-hls_list_size", "5", "-hls_flags", "delete_segments+temp_file",
                "-hls_segment_filename", str(folder / "segment_%06d.ts"),
                str(folder / "index.m3u8"),
            ])
        return cmd

    def start(self, mode: str) -> dict:
        if mode not in ("hw", "sw", "both"):
            raise ValueError("Mode must be hw, sw or both.")
        with self._operations:
            if self._proc is not None and self._proc.poll() is None:
                raise RuntimeError("A webcam stream is already running.")
            self._remove_session()
            session = str(uuid.uuid4())
            directory = self.root / session
            directory.mkdir(parents=True, exist_ok=True)
            try:
                with (directory / "ffmpeg.log").open("w") as log:
                    proc = subprocess.Popen(
                        self._command(mode, directory), stdout=subprocess.PIPE,
                        stderr=log, text=True, encoding="utf-8", errors="replace",
                    )
            except OSError:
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
                "stats": dict(self._stats), "error": self._error,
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
            self._remove_session()
            return self.status()


stream_manager = StreamManager()
