"""Add 'trim a segment and transcode only that part' to the backend.

Run inside the backend folder:  python3 apply_trim_patch.py
Edits worker.py, database.py, schemas.py and main.py (backups saved as *.bak).
Nothing is written unless every edit matches, so a failed run changes no file.
"""
from pathlib import Path
import sys

RESOLVE = '''def resolve_trim(start, end, source_duration):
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


def build_ffmpeg_command('''

EDITS = {
"worker.py": [
 ("    cfg: Settings,\n) -> list[str]:",
  "    cfg: Settings,\n    trim_start: float | None = None,\n    trim_end: float | None = None,\n) -> list[str]:"),
 ('        "warning",\n        "-i",\n        input_path,\n    ]',
  '        "warning",\n    ]\n    # Optional trim: seek on the input, then stop after the clip length\n'
  '    if trim_start:\n        cmd.extend(["-ss", f"{trim_start:.3f}"])\n'
  '    if trim_end is not None:\n        cmd.extend(["-t", f"{trim_end - (trim_start or 0.0):.3f}"])\n'
  '    cmd.extend(["-i", input_path])'),
 ("def build_ffmpeg_command(", RESOLVE),
 ("            probe_info = probe_media(input_path, self._cfg.ffprobe_path)\n            self._db.update_duration(job_id, probe_info.duration_sec)",
  "            probe_info = probe_media(input_path, self._cfg.ffprobe_path)\n"
  '            t_start, t_end, clip_sec = resolve_trim(\n                job.get("trim_start"), job.get("trim_end"), probe_info.duration_sec\n            )\n'
  "            self._db.update_duration(job_id, clip_sec)"),
 ("                audio_codec=probe_info.audio_codec,\n                cfg=self._cfg,\n            )",
  "                audio_codec=probe_info.audio_codec,\n                cfg=self._cfg,\n                trim_start=t_start,\n                trim_end=t_end,\n            )"),
 ("        duration_sec = probe_info.duration_sec\n", "        duration_sec = clip_sec\n"),
],
"database.py": [
 ('                    ON jobs (created_at DESC);\n                    """\n                )\n                conn.execute("COMMIT")',
  '                    ON jobs (created_at DESC);\n                    """\n                )\n'
  '                have = {r[1] for r in conn.execute("PRAGMA table_info(jobs);")}\n'
  '                for col in ("trim_start", "trim_end"):\n'
  '                    if col not in have:\n'
  '                        conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} REAL;")\n'
  '                conn.execute("COMMIT")'),
 ("        output_path: str,\n        mode: str,\n    ) -> dict[str, Any]:",
  "        output_path: str,\n        mode: str,\n        trim_start: float | None = None,\n        trim_end: float | None = None,\n    ) -> dict[str, Any]:"),
 ("                    (job_id, original_filename, input_path, output_path, mode, now),\n                )\n",
  "                    (job_id, original_filename, input_path, output_path, mode, now),\n                )\n"
  '                conn.execute(\n                    "UPDATE jobs SET trim_start = ?, trim_end = ? WHERE id = ?;",\n                    (trim_start, trim_end, job_id),\n                )\n'),
],
"schemas.py": [
 ('    completed_at: str | None = Field(None, description="UTC ISO 8601 completion/failure timestamp")\n',
  '    completed_at: str | None = Field(None, description="UTC ISO 8601 completion/failure timestamp")\n'
  '    trim_start: float | None = Field(None, description="Clip start in source seconds (null = from beginning)")\n'
  '    trim_end: float | None = Field(None, description="Clip end in source seconds (null = until the end)")\n'),
],
"main.py": [
 ("""    mode: str = Form(..., description="Transcoding mode: 'hw' (h264_v4l2m2m) or 'sw' (libx264)"),\n) -> JobCreateResponse:""",
  """    mode: str = Form(..., description="Transcoding mode: 'hw' (h264_v4l2m2m) or 'sw' (libx264)"),\n"""
  """    start_sec: float | None = Form(None, description="Optional clip start in seconds"),\n"""
  """    end_sec: float | None = Form(None, description="Optional clip end in seconds"),\n) -> JobCreateResponse:"""),
 ("    normalized_mode = mode.strip().lower()\n",
  "    normalized_mode = mode.strip().lower()\n"
  "    if (start_sec is not None and start_sec < 0) or (\n"
  "        end_sec is not None and end_sec <= (start_sec or 0.0)\n    ):\n"
  "        await file.close()\n"
  "        raise HTTPException(\n            status_code=status.HTTP_400_BAD_REQUEST,\n"
  '            detail="Invalid trim range: need 0 <= start < end (in seconds).",\n        )\n'),
 ("        str(output_path),\n        normalized_mode,\n    )\n    worker.notify()",
  "        str(output_path),\n        normalized_mode,\n        start_sec,\n        end_sec,\n    )\n    worker.notify()"),
],
}

root = Path.cwd()
new = {}
for name, edits in EDITS.items():
    p = root / name
    if not p.is_file():
        sys.exit(f"ERROR: {name} not found. Run this script inside the backend folder.")
    s = p.read_text(encoding="utf-8")
    if "trim_start" in s or "start_sec" in s:
        print(f"{name}: already patched, skipped")
        continue
    for old, rep in edits:
        if s.count(old) != 1:
            sys.exit(f"ERROR: could not find the expected text in {name}:\n{old[:120]}\n(No file was changed.)")
        s = s.replace(old, rep)
    new[name] = s
for name, s in new.items():
    (root / name).rename(root / (name + ".bak")) if not (root / (name + ".bak")).exists() else None
    (root / name).write_text(s, encoding="utf-8")
    print(f"{name}: patched")
print("Done. Restart the server.")
