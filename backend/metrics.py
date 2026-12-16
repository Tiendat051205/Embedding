"""System hardware metrics collection (temperature, CPU, RAM, USB storage)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import psutil

from config import settings
from database import utc_now_iso

_VCGENCMD_TEMP_RE = re.compile(r"temp=([0-9]+(?:\.[0-9]+)?)'C")
_THERMAL_ZONE_PATH = Path("/sys/class/thermal/thermal_zone0/temp")

# Prime psutil CPU percent baseline on module import
psutil.cpu_percent(interval=None)


def read_pi_temperature() -> tuple[float | None, str | None, str | None]:
    """Read SoC temperature via `vcgencmd measure_temp`, falling back safely on non-Pi hosts.

    Returns:
        (temperature_c, source, warning)
    """
    # 1. Preferred on Raspberry Pi OS: vcgencmd measure_temp
    try:
        result = subprocess.run(
            ["vcgencmd", "measure_temp"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if result.returncode == 0 and result.stdout:
            match = _VCGENCMD_TEMP_RE.search(result.stdout.strip())
            if match:
                return round(float(match.group(1)), 1), "vcgencmd", None
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired, OSError):
        pass

    # 2. Linux sysfs thermal fallback
    try:
        if _THERMAL_ZONE_PATH.is_file():
            raw = _THERMAL_ZONE_PATH.read_text(encoding="utf-8").strip()
            if raw:
                temp_c = round(float(raw) / 1000.0, 1)
                return (
                    temp_c,
                    "thermal_zone0",
                    "vcgencmd unavailable; using /sys/class/thermal/thermal_zone0/temp fallback.",
                )
    except (PermissionError, ValueError, OSError):
        pass

    # 3. Graceful degradation — never crash the metrics endpoint
    return (
        None,
        None,
        "Temperature sensor unavailable (neither vcgencmd nor thermal_zone0 accessible).",
    )


def get_system_metrics(storage_dir: Path | None = None) -> dict[str, Any]:
    """Collect current CPU, RAM, temperature, and storage usage metrics."""
    target_dir = storage_dir or settings.storage_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    temp_c, temp_source, temp_warning = read_pi_temperature()

    # Short interval gives an accurate instantaneous snapshot without stalling the API
    cpu_percent = round(psutil.cpu_percent(interval=0.1), 1)

    mem = psutil.virtual_memory()
    mib = 1024 * 1024
    gib = 1024 * 1024 * 1024

    disk = psutil.disk_usage(str(target_dir))

    return {
        "temperature_c": temp_c,
        "temperature_source": temp_source,
        "temperature_warning": temp_warning,
        "cpu_percent": cpu_percent,
        "ram_percent": round(mem.percent, 1),
        "ram_used_mb": round(mem.used / mib, 1),
        "ram_total_mb": round(mem.total / mib, 1),
        "storage": {
            "path": str(target_dir),
            "total_gb": round(disk.total / gib, 2),
            "used_gb": round(disk.used / gib, 2),
            "free_gb": round(disk.free / gib, 2),
            "free_mb": round(disk.free / mib, 1),
            "used_percent": round(disk.percent, 1),
        },
        "timestamp": utc_now_iso(),
    }
