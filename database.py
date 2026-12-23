"""SQLite database access layer configured with WAL mode for concurrent API + Worker access."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import settings


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thread-safe SQLite repository for transcoding jobs."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or settings.db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,  # explicit transaction control
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create jobs table and indexes if they do not exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("BEGIN")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS jobs (
                        id TEXT PRIMARY KEY,
                        original_filename TEXT NOT NULL,
                        input_path TEXT NOT NULL,
                        output_path TEXT,
                        mode TEXT NOT NULL CHECK (mode IN ('hw', 'sw')),
                        status TEXT NOT NULL CHECK (status IN ('Pending', 'Processing', 'Completed', 'Failed')),
                        progress REAL NOT NULL DEFAULT 0.0,
                        fps REAL NOT NULL DEFAULT 0.0,
                        duration_sec REAL,
                        elapsed_sec REAL,
                        error_message TEXT,
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        completed_at TEXT
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_jobs_status_created
                    ON jobs (status, created_at ASC);
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_jobs_created_desc
                    ON jobs (created_at DESC);
                    """
                )
                have = {r[1] for r in conn.execute("PRAGMA table_info(jobs);")}
                for col in ("trim_start", "trim_end", "power_w", "cpu_avg", "temp_avg", "height", "bitrate_k", "size_mb"):
                    if col not in have:
                        conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} REAL;")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def create_job(
        self,
        job_id: str,
        original_filename: str,
        input_path: str,
        output_path: str,
        mode: str,
        trim_start: float | None = None,
        trim_end: float | None = None,
        height: int | None = None,
        bitrate_k: int | None = None,
    ) -> dict[str, Any]:
        """Insert a new Pending job and return the created record."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, original_filename, input_path, output_path, mode,
                        status, progress, fps, duration_sec, elapsed_sec,
                        error_message, created_at, started_at, completed_at
                    )
                    VALUES (?, ?, ?, ?, ?, 'Pending', 0.0, 0.0, NULL, NULL, NULL, ?, NULL, NULL);
                    """,
                    (job_id, original_filename, input_path, output_path, mode, now),
                )
                conn.execute(
                    "UPDATE jobs SET trim_start = ?, trim_end = ?, height = ?, bitrate_k = ? WHERE id = ?;",
                    (trim_start, trim_end, height, bitrate_k, job_id),
                )
                row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Fetch a single job by ID."""
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            return dict(row) if row is not None else None

    def list_jobs(self) -> list[dict[str, Any]]:
        """Return all jobs ordered from newest to oldest."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC;"
            ).fetchall()
            return [dict(row) for row in rows]

    def recover_stuck_jobs(self) -> list[dict[str, Any]]:
        """Mark jobs left in 'Processing' from an unexpected shutdown as 'Failed'.

        Returns the list of recovered jobs so the caller can clean up partial output files.
        """
        now = utc_now_iso()
        reason = "Server restarted unexpectedly while job was processing."
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                stuck_rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = 'Processing';"
                ).fetchall()
                if stuck_rows:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'Failed',
                            error_message = ?,
                            completed_at = ?
                        WHERE status = 'Processing';
                        """,
                        (reason, now),
                    )
                conn.execute("COMMIT")
                return [dict(row) for row in stuck_rows]
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def claim_next_pending_job(self) -> dict[str, Any] | None:
        """Atomically claim the oldest Pending job and transition it to Processing."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status = 'Pending'
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT 1;
                    """
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return None

                job_id = row["id"]
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'Processing',
                        progress = 0.0,
                        fps = 0.0,
                        started_at = ?,
                        error_message = NULL
                    WHERE id = ?;
                    """,
                    (now, job_id),
                )
                updated = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
                conn.execute("COMMIT")
                return dict(updated)
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def save_telemetry(self, job_id: str, values: dict) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE jobs SET power_w = :power_w, cpu_avg = :cpu_avg, temp_avg = :temp_avg, size_mb = :size_mb WHERE id = :id;",
                {**values, "id": job_id},
            )

    def update_duration(self, job_id: str, duration_sec: float | None) -> None:
        """Persist probed input duration."""
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE jobs SET duration_sec = ? WHERE id = ?;",
                    (duration_sec, job_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def update_progress(
        self,
        job_id: str,
        progress: float,
        fps: float,
        elapsed_sec: float | None = None,
    ) -> None:
        """Update real-time transcoding progress and FPS."""
        clamped_progress = max(0.0, min(100.0, round(progress, 2)))
        clean_fps = max(0.0, round(fps, 2))
        clean_elapsed = round(elapsed_sec, 3) if elapsed_sec is not None else None
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE jobs
                    SET progress = ?, fps = ?, elapsed_sec = COALESCE(?, elapsed_sec)
                    WHERE id = ? AND status = 'Processing';
                    """,
                    (clamped_progress, clean_fps, clean_elapsed, job_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def mark_completed(
        self,
        job_id: str,
        elapsed_sec: float,
        final_fps: float | None = None,
    ) -> None:
        """Mark job as Completed with 100% progress and elapsed benchmark time."""
        now = utc_now_iso()
        clean_elapsed = round(max(0.0, elapsed_sec), 3)
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if final_fps is not None:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'Completed',
                            progress = 100.0,
                            fps = ?,
                            elapsed_sec = ?,
                            error_message = NULL,
                            completed_at = ?
                        WHERE id = ?;
                        """,
                        (round(max(0.0, final_fps), 2), clean_elapsed, now, job_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'Completed',
                            progress = 100.0,
                            elapsed_sec = ?,
                            error_message = NULL,
                            completed_at = ?
                        WHERE id = ?;
                        """,
                        (clean_elapsed, now, job_id),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def mark_failed(
        self,
        job_id: str,
        error_message: str,
        elapsed_sec: float | None = None,
    ) -> None:
        """Mark job as Failed and store diagnostic error message."""
        now = utc_now_iso()
        clean_elapsed = round(max(0.0, elapsed_sec), 3) if elapsed_sec is not None else None
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'Failed',
                        error_message = ?,
                        elapsed_sec = COALESCE(?, elapsed_sec),
                        completed_at = ?
                    WHERE id = ?;
                    """,
                    (error_message, clean_elapsed, now, job_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise


db = Database()
