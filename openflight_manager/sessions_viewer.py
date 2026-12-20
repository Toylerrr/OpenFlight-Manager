"""
Session viewer and replay for the OpenFlight Control Center.

OpenFlight writes one JSONL log per session to its log directory
(~/openflight_sessions unless --log-dir says otherwise):

    <log dir>/session_YYYYMMDD_HHMMSS_<location>.jsonl
    <log dir>/<location>/camera/camera_YYYYMMDD_HHMMSS_mmm_NNN/
        frames.npz, replay.mp4, metadata.json, trigger.pgm

This module serves those files to the Sessions tab over a few
read-only routes and carries the tab's CSS and JS. The browser side
is a port of the standalone OpenFlight replay viewer: same session
parsing, capture matching, NPZ decoding and players, restyled with
the manager's Instrument Panel theme and sized for the touchscreen.
"""

import io
import json
import os
import zipfile

from pathlib import Path

from .paths import asset_text

DEFAULT_LOG_DIR = Path.home() / "openflight_sessions"

# Only these files are ever served; everything else under the log
# directory (raw radar logs, terminal logs) stays private.
SERVED_SUFFIXES = {".jsonl", ".npz", ".mp4", ".json", ".pgm"}
CAPTURE_FILES = {"frames.npz", "replay.mp4", "metadata.json", "trigger.pgm"}

# Deep enough for <log dir>/<location>/camera/camera_*, shallow
# enough that a log dir pointed somewhere odd is not walked forever.
MAX_DEPTH = 4

_summary_cache = {}


def sessions_root(log_dir_setting=""):
    """The OpenFlight session log directory for the current flags."""

    value = str(log_dir_setting or "").strip()

    return Path(value).expanduser() if value else DEFAULT_LOG_DIR


def _summarize(path):
    """Session-list summary of one JSONL log, cached by mtime/size."""

    stat = path.stat()
    key = str(path)
    cached = _summary_cache.get(key)

    if cached and cached[0] == (stat.st_mtime_ns, stat.st_size):
        return cached[1]

    start = {}
    end = {}
    shots = 0
    speeds = []

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()

            if not line:
                continue

            try:
                entry = json.loads(line)
            except ValueError:
                continue

            if not isinstance(entry, dict):
                continue

            kind = entry.get("type")

            if kind == "session_start" and not start:
                start = entry
            elif kind == "session_end" and not end:
                end = entry
            elif kind == "shot_detected":
                shots += 1
                speed = entry.get("ball_speed_mph")

                if isinstance(speed, (int, float)):
                    speeds.append(float(speed))

    summary = {
        "session_id": start.get("session_id"),
        "started": start.get("start_time") or start.get("ts"),
        "ended": end.get("end_time") or end.get("ts"),
        "shots": shots,
        "avg_ball": sum(speeds) / len(speeds) if speeds else None,
        "top_ball": max(speeds) if speeds else None,
    }

    _summary_cache[key] = ((stat.st_mtime_ns, stat.st_size), summary)

    return summary


def build_index(root):
    """List session logs and camera capture folders under root."""

    result = {
        "root": str(root),
        "exists": root.is_dir(),
        "sessions": [],
        "cameras": [],
    }

    if not result["exists"]:
        return result

    root_depth = len(root.parts)

    for current, dirs, files in os.walk(root):
        here = Path(current)
        depth = len(here.parts) - root_depth

        if here.name.lower().startswith("camera_") and here != root:
            result["cameras"].append({
                "name": here.name,
                "path": here.relative_to(root).as_posix(),
                "files": sorted(
                    name for name in files if name.lower() in CAPTURE_FILES
                ),
            })
            dirs[:] = []
            continue

        if depth >= MAX_DEPTH:
            dirs[:] = []

        # Startup/terminal logs are not sessions.
        dirs[:] = [d for d in dirs if d != "terminal_logs"]

        for name in files:
            lower = name.lower()

            if not (lower.startswith("session_") and lower.endswith(".jsonl")):
                continue

            path = here / name

            try:
                stat = path.stat()
                summary = _summarize(path)
            except OSError:
                continue

            result["sessions"].append({
                "name": name,
                "path": path.relative_to(root).as_posix(),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                **summary,
            })

    result["sessions"].sort(
        key=lambda s: (s.get("started") or "", s["mtime"]),
        reverse=True,
    )

    return result


def _inside(root, relative):
    """Resolved path of relative under root, or None if it escapes."""

    if not relative or "\x00" in str(relative):
        return None

    try:
        base = root.resolve()
        target = (base / relative).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return None

    return target if target != base else None


def delete_session(root, log_path, capture_paths):
    """Delete one session log and its camera capture folders.

    Only a session_*.jsonl file and camera_* folders inside root are
    ever removed. Returns (log_deleted, captures_deleted, skipped).
    """

    import shutil

    log_file = _inside(root, log_path)

    if (
        log_file is None
        or not log_file.is_file()
        or not log_file.name.lower().startswith("session_")
        or log_file.suffix.lower() != ".jsonl"
    ):
        raise FileNotFoundError(log_path)

    removed = 0
    skipped = []

    for relative in dict.fromkeys(capture_paths or []):
        folder = _inside(root, relative)

        if (
            folder is None
            or not folder.is_dir()
            or not folder.name.lower().startswith("camera_")
        ):
            skipped.append(str(relative))
            continue

        try:
            shutil.rmtree(folder)
            removed += 1
        except OSError:
            skipped.append(str(relative))

    log_file.unlink()
    _summary_cache.pop(str(log_file), None)
    _summary_cache.pop(str(root / log_path), None)

    return True, removed, skipped


def resolve_file(root, relative):
    """Map a relative path from the browser to a servable file.

    Returns None for anything outside root, of a type that is not
    served, or missing, so the route can answer 404 without saying
    which it was.
    """

    if not relative or "\x00" in relative:
        return None

    try:
        base = root.resolve()
        target = (base / relative).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return None

    if target.suffix.lower() not in SERVED_SUFFIXES or not target.is_file():
        return None

    return target


def stored_npz(path):
    """Re-pack an .npz without compression.

    The browser decodes NPZ archives itself; deflated members need
    DecompressionStream, which older WebKit builds lack. This copy
    needs no decompression at all.
    """

    out = io.BytesIO()

    with zipfile.ZipFile(path) as source, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_STORED
    ) as target:
        for info in source.infolist():
            target.writestr(info.filename, source.read(info))

    return out.getvalue()


# ============================================================
# Browser side
# ============================================================

SESSIONS_CSS = "<style>\n" + asset_text("css/sessions.css") + "</style>\n"

SESSIONS_JS = asset_text("js/sessions.js")
