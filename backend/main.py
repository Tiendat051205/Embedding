"""FastAPI REST API for Project 9: Hardware-Accelerated Media Transcoding Server (Raspberry Pi 4)."""

from __future__ import annotations
from fastapi.staticfiles import StaticFiles
from bench_api import router as bench_router
from stream_api import router as stream_router
from stream_manager import stream_manager
import asyncio
import logging
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Iterator
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from config import ALLOWED_EXTENSIONS, ALLOWED_MODES, settings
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
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _sanitize_stem(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = _SAFE_STEM_RE.sub("_", stem).strip("._-")
    return cleaned[:80] if cleaned else "video"


def _build_content_disposition(download: bool, display_filename: str, ascii_fallback: str) -> str:
    disposition = "attachment" if download else "inline"
    encoded = quote(display_filename, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def _parse_range_header(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse single HTTP byte range header. Returns (start, end) inclusive, or None if invalid."""
    match = _RANGE_RE.match(range_header.strip())
    if not match:
        return None

    start_str, end_str = match.groups()
    if not start_str and not end_str:
        return None

    if file_size <= 0:
        return None

    if start_str == "":
        # Suffix byte range: bytes=-N (last N bytes)
        suffix_len = int(end_str)
        if suffix_len <= 0:
            return None
        start = max(0, file_size - suffix_len)
        end = file_size - 1
    else:
        start = int(start_str)
        if start >= file_size:
            return None
        if end_str == "":
            end = file_size - 1
        else:
            end = min(int(end_str), file_size - 1)
            if end < start:
                return None

    return start, end


def _iter_file_range(file_path: Path, start: int, end: int, chunk_size: int) -> Iterator[bytes]:
    """Stream bytes [start, end] inclusive from disk in fixed-size chunks."""
    remaining = end - start + 1
    with file_path.open("rb") as f:
        f.seek(start)
        while remaining > 0:
            read_size = min(chunk_size, remaining)
            data = f.read(read_size)
            if not data:
                break
            remaining -= len(data)
            yield data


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

# Allow all origins so any Web UI host/port can connect seamlessly
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length", "Content-Disposition"],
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
) -> JobCreateResponse:
    """Stream-upload a video to STORAGE_DIR/uploads/ and enqueue a Pending transcode job."""
    normalized_mode = mode.strip().lower()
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
    request: Request,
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

    file_size = output_path.stat().st_size
    orig_stem = Path(job["original_filename"]).stem or "video"
    display_name = f"{orig_stem}_{job['mode']}.mp4"
    ascii_name = f"{_sanitize_stem(job['original_filename'])}_{job['mode']}.mp4"

    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": _build_content_disposition(download, display_name, ascii_name),
        "Cache-Control": "no-cache",
    }

    range_header = request.headers.get("range")
    if range_header:
        parsed_range = _parse_range_header(range_header, file_size)
        if parsed_range is None:
            return Response(
                status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                },
            )

        start, end = parsed_range
        content_length = end - start + 1
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(content_length),
        }

        if request.method == "HEAD":
            return Response(
                status_code=status.HTTP_206_PARTIAL_CONTENT,
                media_type="video/mp4",
                headers=headers,
            )

        return StreamingResponse(
            _iter_file_range(output_path, start, end, settings.stream_chunk_size),
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            media_type="video/mp4",
            headers=headers,
        )

    # Full file response (200 OK)
    headers = {
        **base_headers,
        "Content-Length": str(file_size),
    }

    if request.method == "HEAD":
        return Response(
            status_code=status.HTTP_200_OK,
            media_type="video/mp4",
            headers=headers,
        )

    return StreamingResponse(
        _iter_file_range(output_path, 0, file_size - 1, settings.stream_chunk_size),
        status_code=status.HTTP_200_OK,
        media_type="video/mp4",
        headers=headers,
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
