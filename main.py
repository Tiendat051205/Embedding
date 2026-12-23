"""FastAPI REST API for Project 9: Hardware-Accelerated Media Transcoding Server (Raspberry Pi 4)."""

from __future__ import annotations
from fastapi.staticfiles import StaticFiles
from bench_api import router as bench_router
from stream import router as stream_router, stream_manager
import asyncio
import logging
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse

from config import ALLOWED_EXTENSIONS, ALLOWED_HEIGHTS, ALLOWED_MODES, settings
from database import db
from metrics import get_system_metrics
from schemas import JobCreateResponse, JobResponse, SystemMetricsResponse
from worker import worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("transcode.api")

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_stem(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = _SAFE_STEM_RE.sub("_", stem).strip("._-")
    return cleaned[:80] if cleaned else "video"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize storage, SQLite WAL database, and sequential worker on startup."""
    logger.info("Initializing Media Transcoding Server...")
    settings.ensure_directories()
    db.init_db()
    worker.start()
    logger.info(
        "Server ready | storage=%s | db=%s | ffmpeg=%s",
        settings.storage_dir,
        settings.db_path,
        settings.ffmpeg_path,
    )
    try:
        yield
    finally:
        logger.info("Shutting down Media Transcoding Server...")
        stream_manager.stop()
        worker.stop()


app = FastAPI(
    title="Hardware-Accelerated Media Transcoding Server",
    description=(
        "Backend REST API & Sequential FFmpeg Queue Worker (Concurrency = 1) "
        "for Raspberry Pi 4 (h264_v4l2m2m / libx264)."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Simple liveness endpoint."""
    return {"status": "ok"}


@app.post(
    "/api/transcode",
    response_model=JobCreateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Jobs"],
)
async def create_transcode_job(
    file: UploadFile = File(..., description="Source video file (.mp4, .mkv, .mov, .avi, .webm)"),
    mode: str = Form(..., description="Transcoding mode: 'hw' (h264_v4l2m2m) or 'sw' (libx264)"),
    start_sec: float | None = Form(None, description="Optional clip start in seconds"),
    end_sec: float | None = Form(None, description="Optional clip end in seconds"),
    height: int = Form(0, description="Target height: 0 (source), 1080, 720, 480, 360"),
    bitrate_k: int = Form(0, ge=0, le=20000, description="Video bitrate in kbps, 0 = default"),
) -> JobCreateResponse:
    """Stream-upload a video to STORAGE_DIR/uploads/ and enqueue a Pending transcode job."""
    normalized_mode = mode.strip().lower()
    if height not in ALLOWED_HEIGHTS:
        await file.close()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Unsupported height.")
    if (start_sec is not None and start_sec < 0) or (
        end_sec is not None and end_sec <= (start_sec or 0.0)
    ):
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid trim range: need 0 <= start < end (in seconds).",
        )
    if normalized_mode not in ALLOWED_MODES:
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid mode '{mode}'. Supported modes are: 'hw', 'sw'.",
        )

    if not file.filename:
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must have a valid filename.",
        )

    original_filename = Path(file.filename).name
    ext = Path(original_filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        await file.close()
        allowed_list = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file extension '{ext or '(none)'}'. Allowed: {allowed_list}.",
        )

    settings.ensure_directories()

    job_id = str(uuid.uuid4())
    safe_stem = _sanitize_stem(original_filename)
    input_path = settings.uploads_dir / f"{job_id}{ext}"
    output_path = settings.outputs_dir / f"{job_id}_{safe_stem}_{normalized_mode}.mp4"

    total_bytes = 0
    try:
        with input_path.open("wb") as out_fp:
            while True:
                chunk = await file.read(settings.upload_chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                await asyncio.to_thread(out_fp.write, chunk)
    except Exception as exc:
        if input_path.exists():
            input_path.unlink(missing_ok=True)
        logger.exception("Failed while streaming upload for job %s: %s", job_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save uploaded video file to storage.",
        ) from exc
    finally:
        await file.close()

    if total_bytes == 0:
        input_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty (0 bytes).",
        )

    job = await asyncio.to_thread(
        db.create_job,
        job_id,
        original_filename,
        str(input_path),
        str(output_path),
        normalized_mode,
        start_sec,
        end_sec,
        height or None,
        bitrate_k or None,
    )
    worker.notify()

    logger.info(
        "Enqueued job %s | filename=%s | mode=%s | size=%d bytes",
        job_id,
        original_filename,
        normalized_mode,
        total_bytes,
    )
    return JobCreateResponse(job_id=job["id"], **job)


@app.get("/api/jobs", response_model=list[JobResponse], tags=["Jobs"])
async def list_jobs() -> list[JobResponse]:
    """Return all transcoding jobs ordered newest first."""
    jobs = await asyncio.to_thread(db.list_jobs)
    return [JobResponse(**job) for job in jobs]


@app.get("/api/jobs/{job_id}", response_model=JobResponse, tags=["Jobs"])
async def get_job(job_id: str) -> JobResponse:
    """Return real-time status, progress, FPS, and benchmark telemetry for a single job."""
    job = await asyncio.to_thread(db.get_job, job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )
    return JobResponse(**job)


@app.get("/api/metrics", response_model=SystemMetricsResponse, tags=["Metrics"])
async def read_system_metrics() -> SystemMetricsResponse:
    """Return Raspberry Pi temperature, CPU/RAM usage, and USB storage free space."""
    data = await asyncio.to_thread(get_system_metrics)
    return SystemMetricsResponse(**data)


@app.api_route("/api/download/{job_id}", methods=["GET", "HEAD"], tags=["Download"])
async def download_transcoded_video(
    job_id: str,
    download: bool = Query(
        False,
        description="Set true to force file download (Content-Disposition: attachment)",
    ),
) -> Response:
    """Stream or download the completed MP4 video with full HTTP Range Request support."""
    job = await asyncio.to_thread(db.get_job, job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )

    if job["status"] != "Completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' is not completed yet (current status: {job['status']}).",
        )

    output_path_str = job.get("output_path")
    if not output_path_str:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Output file path is missing for job '{job_id}'.",
        )

    output_path = Path(output_path_str)
    if not output_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Output video file not found on storage for job '{job_id}'.",
        )

    stem = Path(job["original_filename"]).stem or "video"
    # FileResponse handles HEAD and HTTP Range (206/416) itself
    return FileResponse(
        output_path,
        media_type="video/mp4",
        filename=f"{stem}_{job['mode']}.mp4",
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": "no-cache"},
    )


app.include_router(bench_router)    
app.include_router(stream_router)
STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="web")

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )
