"""Sequential (Concurrency = 1) FFmpeg transcoding queue worker.

Enforces single-job execution to avoid contending on Raspberry Pi 4's
V4L2 hardware H.264 encoder (/dev/video11) and to keep memory/thermal usage predictable.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings, settings
from database import Database, db
from metrics import sampler

logger = logging.getLogger("transcode.worker")

# Audio codecs safe to stream-copy directly into an MP4 container for browser playback
_MP4_COPYABLE_AUDIO_CODECS: frozenset[str] = frozenset({"aac", "mp3"})
_MAX_STDERR_LINES = 200
_MAX_ERROR_CHARS = 4000


@dataclass(frozen=True)
class MediaProbeInfo:
    duration_sec: float | None
    audio_codec: str | None


def _parse_hhmmss(value: str) -> float | None:
    """Parse FFmpeg out_time string 'HH:MM:SS.ffffff' into seconds."""
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        hours = float(parts[0])
        minutes = float(parts[1])
        seconds = float(parts[2])
        total = hours * 3600.0 + minutes * 60.0 + seconds
        return total if total >= 0.0 else None
    except ValueError:
        return None


def _safe_unlink(path_str: str | None) -> None:
    """Remove a file if it exists, ignoring filesystem errors."""
    if not path_str:
        return
    try:
        path = Path(path_str)
        if path.is_file():
            path.unlink()
            logger.info("Removed partial/orphan output file: %s", path)
    except OSError as exc:
        logger.warning("Could not delete file %s: %s", path_str, exc)


def probe_media(input_path: str, ffprobe_path: str) -> MediaProbeInfo:
    """Inspect video duration and audio codec using ffprobe."""
    cmd = [
        ffprobe_path,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,duration",
        "-of",
        "json",
        input_path,
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffprobe binary not found at '{ffprobe_path}'") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ffprobe timed out while inspecting input media") from exc

    if result.returncode != 0:
        err = (result.stderr or "").strip() or f"ffprobe exited with code {result.returncode}"
        raise RuntimeError(f"ffprobe failed: {err}")

    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("ffprobe returned invalid JSON output") from exc

    duration_sec: float | None = None
    fmt_duration = (payload.get("format") or {}).get("duration")
    if fmt_duration not in (None, "", "N/A"):
        try:
            parsed = float(fmt_duration)
            if parsed > 0:
                duration_sec = round(parsed, 3)
        except ValueError:
            pass

    audio_codec: str | None = None
    for stream in payload.get("streams") or []:
        codec_type = stream.get("codec_type")
        if codec_type == "audio" and audio_codec is None:
            codec_name = stream.get("codec_name")
            if isinstance(codec_name, str) and codec_name:
                audio_codec = codec_name.lower()

        if duration_sec is None:
            s_dur = stream.get("duration")
            if s_dur not in (None, "", "N/A"):
                try:
                    parsed = float(s_dur)
                    if parsed > 0:
                        duration_sec = round(parsed, 3)
                except ValueError:
                    pass

    return MediaProbeInfo(duration_sec=duration_sec, audio_codec=audio_codec)


def scale_args(height) -> list[str]:
    """Downscale to the requested height (never upscale); width keeps the aspect ratio."""
    return ["-vf", f"scale=-2:'trunc(min({int(height)},ih)/2)*2'"] if height else []


def video_encoder_args(mode: str, cfg: Settings, bitrate_k=None) -> list[str]:
    """H.264 encoder options shared by file transcoding and live streaming."""
    if mode == "hw":
        args = ["-c:v", "h264_v4l2m2m"]
    elif mode == "sw":
        args = ["-c:v", "libx264", "-preset", cfg.sw_preset]
    else:
        raise ValueError(f"Unsupported transcoding mode: {mode}")
    # Same target bitrate for HW and SW so the comparison is fair
    rate = f"{int(bitrate_k)}k" if bitrate_k else cfg.hw_video_bitrate
    return [*args, "-b:v", rate, "-pix_fmt", "yuv420p"]


def resolve_trim(start, end, source_duration):
    """Return (start, end, clip_duration) for an optional trim range, validated against the source."""
    s = float(start) if start else 0.0
    e = float(end) if end is not None else None
    if source_duration and s >= source_duration:
        raise ValueError(f"Trim start ({s:.1f}s) is beyond the end of the video ({source_duration:.1f}s).")
    if e is not None and source_duration:
        e = min(e, source_duration)
    if e is not None and e <= s:
        raise ValueError("Trim end must be later than trim start.")
    last = e if e is not None else source_duration
    clip = (last - s) if last else None
    return (s or None), e, clip


def build_ffmpeg_command(
    input_path: str,
    output_path: str,
    mode: str,
    audio_codec: str | None,
    cfg: Settings,
    trim_start: float | None = None,
    trim_end: float | None = None,
    height: float | None = None,
    bitrate_k: float | None = None,
) -> list[str]:
    """Build the FFmpeg command for hardware ('hw') or software ('sw') H.264 transcoding."""
    cmd: list[str] = [
        cfg.ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "warning",
    ]
    # Optional trim: seek on the input, then stop after the clip length
    if trim_start:
        cmd.extend(["-ss", f"{trim_start:.3f}"])
    if trim_end is not None:
        cmd.extend(["-t", f"{trim_end - (trim_start or 0.0):.3f}"])
    cmd.extend(["-i", input_path])

    cmd.extend([*scale_args(height), *video_encoder_args(mode, cfg, bitrate_k)])

    # Copy MP4-compatible audio directly; transcode incompatible codecs (e.g., Opus/Vorbis/PCM) to AAC
    if audio_codec is None:
        cmd.extend(["-c:a", "copy"])
    elif audio_codec in _MP4_COPYABLE_AUDIO_CODECS:
        cmd.extend(["-c:a", "copy"])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])

    # Enable faststart (moov atom at file start) for immediate HTML5 <video> seeking/streaming
    cmd.extend(
        [
            "-movflags",
            "+faststart",
            "-progress",
            "pipe:1",
            "-nostats",
            output_path,
        ]
    )
    return cmd


class TranscodeWorker:
    """Single-threaded background worker processing jobs strictly one at a time."""

    def __init__(self, database: Database | None = None, cfg: Settings | None = None) -> None:
        self._db = database or db
        self._cfg = cfg or settings
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc_lock = threading.Lock()
        self._active_proc: subprocess.Popen[str] | None = None

    def start(self) -> None:
        """Recover any interrupted jobs and start the background worker thread."""
        if self._thread is not None and self._thread.is_alive():
            return

        recovered = self._db.recover_stuck_jobs()
        for job in recovered:
            logger.warning(
                "Recovered stuck job %s (%s) -> Failed after restart.",
                job["id"],
                job["original_filename"],
            )
            _safe_unlink(job.get("output_path"))

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="transcode-worker",
            daemon=True,
        )
        self._thread.start()
        logger.info("TranscodeWorker started (concurrency=1).")

    def notify(self) -> None:
        """Wake the worker immediately when a new job is enqueued."""
        self._wake_event.set()

    def stop(self, timeout: float = 10.0) -> None:
        """Signal the worker to stop and terminate any active FFmpeg process cleanly."""
        self._stop_event.set()
        self._wake_event.set()

        with self._proc_lock:
            proc = self._active_proc

        if proc is not None and proc.poll() is None:
            logger.info("Terminating active FFmpeg process (pid=%s) for shutdown...", proc.pid)
            try:
                proc.terminate()
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                logger.warning("FFmpeg did not exit cleanly; sending SIGKILL.")
                proc.kill()
            except OSError:
                pass

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        logger.info("TranscodeWorker stopped.")

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._db.claim_next_pending_job()
            except Exception as exc:
                logger.exception("Error polling pending jobs: %s", exc)
                self._wait_for_next_poll()
                continue

            if job is None:
                self._wait_for_next_poll()
                continue

            try:
                start = sampler.snapshot()
                self._process_job(job)
                out = Path(job["output_path"])
                size = round(out.stat().st_size / 1048576, 2) if out.is_file() else None
                self._db.save_telemetry(job["id"], {**sampler.averages(start), "size_mb": size})
            except Exception as exc:
                # Defensive catch-all so the worker loop never dies unexpectedly
                logger.exception("Unhandled exception while processing job %s: %s", job["id"], exc)
                _safe_unlink(job.get("output_path"))
                try:
                    self._db.mark_failed(job["id"], f"Unexpected worker error: {exc}")
                except Exception:
                    logger.exception("Failed to mark job %s as Failed", job["id"])

    def _wait_for_next_poll(self) -> None:
        self._wake_event.wait(timeout=self._cfg.worker_poll_interval)
        self._wake_event.clear()

    def _process_job(self, job: dict[str, Any]) -> None:
        job_id: str = job["id"]
        input_path: str = job["input_path"]
        output_path: str = job["output_path"]
        mode: str = job["mode"]

        logger.info(
            "Starting job %s | mode=%s | input=%s | output=%s",
            job_id,
            mode,
            input_path,
            output_path,
        )

        start_mono = time.monotonic()

        if not Path(input_path).is_file():
            self._db.mark_failed(job_id, f"Input file not found: {input_path}", elapsed_sec=0.0)
            return

        # Step 1: Probe source video duration & audio codec via ffprobe
        try:
            probe_info = probe_media(input_path, self._cfg.ffprobe_path)
            t_start, t_end, clip_sec = resolve_trim(
                job.get("trim_start"), job.get("trim_end"), probe_info.duration_sec
            )
            self._db.update_duration(job_id, clip_sec)
        except Exception as exc:
            elapsed = time.monotonic() - start_mono
            logger.error("Job %s ffprobe error: %s", job_id, exc)
            self._db.mark_failed(job_id, str(exc), elapsed_sec=elapsed)
            return

        # Ensure output parent directory exists before launching FFmpeg
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        # Step 2: Build FFmpeg command
        try:
            cmd = build_ffmpeg_command(
                input_path=input_path,
                output_path=output_path,
                mode=mode,
                audio_codec=probe_info.audio_codec,
                cfg=self._cfg,
                trim_start=t_start,
                trim_end=t_end,
                height=job.get("height"),
                bitrate_k=job.get("bitrate_k"),
            )
        except Exception as exc:
            elapsed = time.monotonic() - start_mono
            self._db.mark_failed(job_id, f"Invalid FFmpeg configuration: {exc}", elapsed_sec=elapsed)
            return

        logger.info("Job %s FFmpeg command: %s", job_id, " ".join(cmd))

        # Step 3: Launch FFmpeg subprocess
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except FileNotFoundError:
            elapsed = time.monotonic() - start_mono
            self._db.mark_failed(
                job_id,
                f"FFmpeg binary not found at '{self._cfg.ffmpeg_path}'",
                elapsed_sec=elapsed,
            )
            return
        except OSError as exc:
            elapsed = time.monotonic() - start_mono
            self._db.mark_failed(job_id, f"Failed to start FFmpeg: {exc}", elapsed_sec=elapsed)
            return

        with self._proc_lock:
            self._active_proc = proc

        # Drain stderr in a dedicated daemon thread to prevent pipe buffer deadlocks
        stderr_lines: deque[str] = deque(maxlen=_MAX_STDERR_LINES)

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                for line in proc.stderr:
                    stripped = line.rstrip()
                    if stripped:
                        stderr_lines.append(stripped)
            except Exception:
                pass

        stderr_thread = threading.Thread(
            target=_drain_stderr,
            name=f"ffmpeg-stderr-{job_id[:8]}",
            daemon=True,
        )
        stderr_thread.start()

        # Step 4: Parse structured progress from stdout (-progress pipe:1)
        duration_sec = clip_sec
        current_progress = 0.0
        current_fps = 0.0
        current_frames = 0
        last_db_update = time.monotonic()

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line or "=" not in line:
                    continue

                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()

                if key == "frame":
                    if value and value != "N/A":
                        try:
                            parsed_frame = int(value)
                            if parsed_frame >= 0:
                                current_frames = parsed_frame
                        except ValueError:
                            pass
                elif key == "fps":
                    if value and value != "N/A":
                        try:
                            parsed_fps = float(value)
                            if parsed_fps >= 0.0:
                                current_fps = parsed_fps
                        except ValueError:
                            pass
                elif key == "out_time_us":
                    if duration_sec and duration_sec > 0 and value not in ("", "N/A"):
                        try:
                            out_us = int(value)
                            if out_us >= 0:
                                pct = (out_us / 1_000_000.0) / duration_sec * 100.0
                                current_progress = max(0.0, min(99.9, pct))
                        except ValueError:
                            pass
                elif key == "out_time":
                    if duration_sec and duration_sec > 0 and value not in ("", "N/A"):
                        parsed_sec = _parse_hhmmss(value)
                        if parsed_sec is not None:
                            pct = (parsed_sec / duration_sec) * 100.0
                            current_progress = max(0.0, min(99.9, pct))
                elif key == "progress":
                    now_mono = time.monotonic()
                    if value == "end" or (now_mono - last_db_update) >= self._cfg.progress_update_interval:
                        elapsed_now = now_mono - start_mono
                        reported_fps = (
                            current_fps
                            if current_fps > 0.0
                            else (current_frames / elapsed_now if current_frames > 0 and elapsed_now > 0 else 0.0)
                        )
                        self._db.update_progress(
                            job_id=job_id,
                            progress=current_progress,
                            fps=reported_fps,
                            elapsed_sec=elapsed_now,
                        )
                        last_db_update = now_mono

            returncode = proc.wait()
            stderr_thread.join(timeout=5.0)
        finally:
            with self._proc_lock:
                self._active_proc = None
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

        elapsed_sec = time.monotonic() - start_mono
        out_file = Path(output_path)

        # Step 5: Finalize job status
        if self._stop_event.is_set() and returncode != 0:
            _safe_unlink(output_path)
            self._db.mark_failed(
                job_id,
                "Transcoding interrupted due to server shutdown.",
                elapsed_sec=elapsed_sec,
            )
            logger.warning("Job %s interrupted by server shutdown.", job_id)
            return

        if returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
            final_fps = (
                current_fps
                if current_fps > 0.0
                else (current_frames / elapsed_sec if current_frames > 0 and elapsed_sec > 0 else 0.0)
            )
            self._db.mark_completed(
                job_id=job_id,
                elapsed_sec=elapsed_sec,
                final_fps=final_fps,
            )
            logger.info(
                "Job %s completed in %.2fs (mode=%s, fps=%.2f, size=%d bytes).",
                job_id,
                elapsed_sec,
                mode,
                final_fps,
                out_file.stat().st_size,
            )
        else:
            _safe_unlink(output_path)
            stderr_text = "\n".join(stderr_lines).strip()
            if not stderr_text:
                stderr_text = f"FFmpeg exited with status code {returncode} (no stderr output)."
            if len(stderr_text) > _MAX_ERROR_CHARS:
                stderr_text = "...[truncated]...\n" + stderr_text[-_MAX_ERROR_CHARS:]

            self._db.mark_failed(job_id, stderr_text, elapsed_sec=elapsed_sec)
            logger.error("Job %s failed (code=%s, elapsed=%.2fs).", job_id, returncode, elapsed_sec)


worker = TranscodeWorker()
