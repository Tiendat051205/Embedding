"""Pydantic response schemas for the Media Transcoding Server REST API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

JobMode = Literal["hw", "sw"]
JobStatus = Literal["Pending", "Processing", "Completed", "Failed"]


class JobResponse(BaseModel):
    """Public representation of a transcoding job."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(..., description="Unique UUID of the transcoding job")
    original_filename: str = Field(..., description="Original uploaded video filename")
    mode: JobMode = Field(..., description="Encoding mode: 'hw' (h264_v4l2m2m) or 'sw' (libx264)")
    status: JobStatus = Field(..., description="Current lifecycle status")
    progress: float = Field(0.0, ge=0.0, le=100.0, description="Completion percentage (0-100)")
    fps: float = Field(0.0, ge=0.0, description="Current or last reported encoding FPS")
    duration_sec: float | None = Field(None, description="Source video duration in seconds")
    elapsed_sec: float | None = Field(None, description="Actual transcoding wall-clock duration in seconds")
    error_message: str | None = Field(None, description="FFmpeg/worker error log if Failed")
    created_at: str = Field(..., description="UTC ISO 8601 creation timestamp")
    started_at: str | None = Field(None, description="UTC ISO 8601 processing start timestamp")
    completed_at: str | None = Field(None, description="UTC ISO 8601 completion/failure timestamp")
    height: int | None = Field(None, description="Target height (null = source)")
    bitrate_k: int | None = Field(None, description="Target video bitrate, kbps (null = default)")
    size_mb: float | None = None
    power_w: float | None = Field(None, description="Estimated average power (W)")
    cpu_avg: float | None = None
    temp_avg: float | None = None
    trim_start: float | None = Field(None, description="Clip start in source seconds (null = from beginning)")
    trim_end: float | None = Field(None, description="Clip end in source seconds (null = until the end)")


class JobCreateResponse(JobResponse):
    """Response returned by POST /api/transcode (HTTP 201)."""

    job_id: str = Field(..., description="Alias of id for convenient client consumption")


class StorageMetrics(BaseModel):
    """Disk usage metrics for the configured STORAGE_DIR."""

    path: str
    total_gb: float
    used_gb: float
    free_gb: float
    free_mb: float
    used_percent: float


class SystemMetricsResponse(BaseModel):
    """Real-time hardware telemetry for Raspberry Pi 4 / Linux host."""

    temperature_c: float | None = Field(None, description="SoC/CPU temperature in Celsius")
    temperature_source: str | None = Field(
        None, description="Source of temperature reading: 'vcgencmd', 'thermal_zone0', or null"
    )
    temperature_warning: str | None = Field(
        None, description="Diagnostic note if temperature sensor is unavailable or using fallback"
    )
    cpu_percent: float = Field(..., description="Overall CPU utilization percentage")
    ram_percent: float = Field(..., description="RAM utilization percentage")
    ram_used_mb: float = Field(..., description="Used memory in MiB")
    ram_total_mb: float = Field(..., description="Total memory in MiB")
    power_w: float | None = Field(None, description="Estimated board power (W), Pi 4 only")
    power_model: str = ""
    storage: StorageMetrics = Field(..., description="Disk metrics for STORAGE_DIR")
    timestamp: str = Field(..., description="UTC ISO 8601 timestamp when metrics were collected")
