"""System hardware metrics collection (temperature, CPU, RAM, USB storage)."""

from __future__ import annotations

import re
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from config import settings
from database import utc_now_iso

_VCGENCMD_TEMP_RE = re.compile(r"temp=([0-9]+(?:\.[0-9]+)?)'C")
_THERMAL_ZONE_PATH = Path("/sys/class/thermal/thermal_zone0/temp")

# CPU-load -> board power polynomials for Raspberry Pi 4B (coefficients of x^0..x^n, x = load 0..1).
# Source: Joular Core (LGPL-3.0), src/linux/joular_core-rpi.adb  https://github.com/joular/joularcore
_MODELS = {  # 32-bit rev 1.1 falls back to the 1.2 model
    ("1.1", 64): (3.405685008777926, -11.834416, 137.312822, -775.891511, 2563.399671,
                  -4783.024354, 4974.960753, -2691.923074, 590.355251),
    ("1.2", 64): (3.039940056604439, -3.074225, 47.753114, -271.974551, 879.966571,
                  -1437.466442, 1133.325791, -345.134888),
    ("1.2", 32): (2.58542069543335, 12.335449, -248.010554, 2379.832320, -11962.419149,
                  34444.268647, -58455.266502, 57698.685016, -30618.557703, 6752.265368),
}


def _select_model():
    try:
        board = Path("/proc/device-tree/model").read_text().rstrip("\0")
    except OSError:
        board = ""
    if "Raspberry Pi 4 Model B" not in board:
        return None, board or "unknown host"
    bits = struct.calcsize("P") * 8
    rev = "1.1" if "Rev 1.1" in board and bits == 64 else "1.2"
    return _MODELS[(rev, bits)], f"{board} ({bits}-bit, model rev {rev})"


class Sampler:
    """One background thread sampling CPU, temperature and estimated power every second.

    Keeps running totals so a job's averages are the difference of two snapshots.
    """

    def __init__(self) -> None:
        self.coeffs, self.board = _select_model()
        self.cpu, self.power, self.temp = 0.0, None, (None, None, None)
        self._totals = [0.0] * 5  # seconds, cpu*s, joules, temp*s, temp seconds
        self._lock = threading.Lock()
        psutil.cpu_percent(interval=None)
        threading.Thread(target=self._run, daemon=True, name="sampler").start()

    def _run(self) -> None:
        last = time.monotonic()
        while True:
            time.sleep(1.0)
            now = time.monotonic()
            dt, last = now - last, now
            cpu = psutil.cpu_percent(interval=None)  # only caller in the app
            temp = read_pi_temperature()
            x = cpu / 100.0
            power = None if self.coeffs is None else sum(c * x**i for i, c in enumerate(self.coeffs))
            with self._lock:
                self.cpu, self.temp = cpu, temp
                self.power = None if power is None else round(power, 2)
                for i, v in enumerate((dt, cpu * dt, (power or 0) * dt,
                                       (temp[0] or 0) * dt, dt if temp[0] else 0)):
                    self._totals[i] += v

    def snapshot(self) -> list[float]:
        with self._lock:
            return list(self._totals)

    def averages(self, start: list[float]) -> dict[str, float | None]:
        t, cpu, joules, temp, temp_t = (b - a for a, b in zip(start, self.snapshot()))
        return {
            "cpu_avg": round(cpu / t, 1) if t else None,
            "power_w": round(joules / t, 2) if t and self.coeffs else None,
            "temp_avg": round(temp / temp_t, 1) if temp_t else None,
        }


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

    temp_c, temp_source, temp_warning = sampler.temp

    cpu_percent = round(sampler.cpu, 1)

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
        "power_w": sampler.power,
        "power_model": sampler.board,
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


sampler = Sampler()
