"""Benchmark extras: PSNR / VMAF measurement, stored in SQLite."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading

from fastapi import APIRouter, HTTPException, status

from config import settings
from database import db, utc_now_iso

router = APIRouter(prefix="/api", tags=["Benchmark"])
logger = logging.getLogger("transcode.bench")

_PSNR_RE = re.compile(r"average:([0-9.]+|inf)")
_VMAF_RE = re.compile(r"VMAF score:\s*([0-9.]+)")
_TIMEOUT = float(os.getenv("QUALITY_TIMEOUT", "3600"))  # seconds per ffmpeg run
_VMAF_THREADS = os.getenv("VMAF_THREADS", "4")
_VMAF_SUBSAMPLE = os.getenv("VMAF_SUBSAMPLE", "1")  # 1 = every frame (most accurate)
_PREP = (
    "[0:v]scale=SIZE:flags=bicubic,format=yuv420p,setpts=PTS-STARTPTS[d];"
    "[1:v]format=yuv420p,setpts=PTS-STARTPTS[r];[d][r]"
)

_lock = threading.Lock()  # only one quality measurement at a time
_ready = False


def _ensure() -> None:
    """Create the job_metrics table once per process and clear stale 'Running' flags."""
    global _ready
    if _ready:
        return
    with db.connection() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS job_metrics (
                job_id TEXT PRIMARY KEY, psnr REAL, vmaf REAL, power_w REAL,
                quality_status TEXT, quality_error TEXT, updated_at TEXT)"""
        )
        conn.execute(
            "UPDATE job_metrics SET quality_status='Failed', "
            "quality_error='Server restarted during measurement.' WHERE quality_status='Running'"
        )
    _ready = True


def _upsert(job_id: str, **fields) -> None:
    fields["updated_at"] = utc_now_iso()
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    update = ", ".join(f"{k}=excluded.{k}" for k in fields)
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            f"INSERT INTO job_metrics (job_id, {cols}) VALUES (?, {marks}) "
            f"ON CONFLICT(job_id) DO UPDATE SET {update}",
            (job_id, *fields.values()),
        )
        conn.execute("COMMIT")


def _source_size(path: str) -> str:
    out = subprocess.run([settings.ffprobe_path, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
    width, height = out.stdout.strip().split(",")[:2]
    return f"{int(width)}:{int(height)}"


def _run_filter(graph: str, job: dict) -> tuple[int, str]:
    graph = graph.replace("SIZE", _source_size(job["input_path"]))
    # Cut the reference exactly like the transcode, so trimmed clips compare the same frames
    start, end = job.get("trim_start") or 0.0, job.get("trim_end")
    cut = ["-ss", f"{start:.3f}"] if start else []
    if end is not None:
        cut += ["-t", f"{end - start:.3f}"]
    cmd = [
        settings.ffmpeg_path, "-hide_banner", "-nostats",
        "-i", job["output_path"], *cut, "-i", job["input_path"], "-lavfi", graph, "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT)
    return result.returncode, result.stderr


def _measure(job: dict) -> None:
    job_id = job["id"]
    with _lock:
        try:
            code, err = _run_filter(_PREP + "psnr", job)
            match = _PSNR_RE.search(err)
            if code != 0 or not match:
                raise RuntimeError("PSNR failed: " + err.strip()[-300:])
            psnr = 100.0 if match.group(1) == "inf" else min(100.0, float(match.group(1)))
            _upsert(job_id, psnr=round(psnr, 2))

            graph = _PREP + f"libvmaf=n_threads={_VMAF_THREADS}:n_subsample={_VMAF_SUBSAMPLE}"
            code, err = _run_filter(graph, job)
            match = _VMAF_RE.search(err)
            if code != 0 or not match:
                note = (
                    "PSNR done. VMAF unavailable: this FFmpeg build has no libvmaf."
                    if "libvmaf" in err and "No such filter" in err
                    else "PSNR done. VMAF failed: " + err.strip()[-250:]
                )
                _upsert(job_id, quality_status="Done", quality_error=note)
            else:
                _upsert(job_id, vmaf=round(float(match.group(1)), 2),
                        quality_status="Done", quality_error=None)
        except Exception as exc:  # noqa: BLE001 - report any failure to the UI
            logger.exception("Quality measurement failed for job %s", job_id)
            _upsert(job_id, quality_status="Failed", quality_error=str(exc)[:400])


@router.get("/benchmarks")
def list_benchmarks() -> dict[str, dict]:
    """Return PSNR / VMAF values keyed by job id."""
    _ensure()
    with db.connection() as conn:
        return {r["job_id"]: dict(r) for r in conn.execute("SELECT * FROM job_metrics")}


@router.post("/jobs/{job_id}/quality", status_code=status.HTTP_202_ACCEPTED)
def start_quality(job_id: str) -> dict:
    """Start measuring PSNR and VMAF of a completed job against its source video."""
    _ensure()
    job = db.get_job(job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Job '{job_id}' not found.")
    if job["status"] != "Completed":
        raise HTTPException(status.HTTP_409_CONFLICT, "Job is not completed yet.")
    if any(j["status"] in ("Pending", "Processing") for j in db.list_jobs()):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Wait until the queue is idle so the measurement does not disturb the benchmark.",
        )
    for key in ("input_path", "output_path"):
        if not job.get(key) or not os.path.isfile(job[key]):
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{key} file is missing on storage.")
    with db.connection() as conn:
        row = conn.execute(
            "SELECT quality_status FROM job_metrics WHERE job_id=?", (job_id,)
        ).fetchone()
    if row and row["quality_status"] == "Running":
        return {"job_id": job_id, "quality_status": "Running"}
    _upsert(job_id, quality_status="Running", quality_error=None, psnr=None, vmaf=None)
    threading.Thread(target=_measure, args=(job,), daemon=True).start()
    return {"job_id": job_id, "quality_status": "Running"}
