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

SESSIONS_CSS = r"""
<style>
.ofs {
    --ofs-c1: var(--of-accent);
    --ofs-c2: #60a5fa;
    --ofs-c3: #4ade80;
    --ofs-c4: #f87171;
    --ofs-c5: #a78bfa;
    --ofs-c6: #22d3ee;
    --ofs-hover: rgba(242, 241, 236, 0.05);
    --ofs-sel: rgba(212, 175, 55, 0.14);
    --ofs-media: #050505;
    --ofs-gold: var(--of-accent);
    color: var(--of-text);
    font-variant-numeric: tabular-nums;
}
body.body--light .ofs {
    --ofs-c2: #2563eb;
    --ofs-c3: #15803d;
    --ofs-c4: #dc2626;
    --ofs-c5: #7c3aed;
    --ofs-c6: #0891b2;
    --ofs-hover: rgba(20, 20, 15, 0.05);
    --ofs-sel: rgba(212, 175, 55, 0.2);
    --ofs-gold: #8a6d12;
}
.ofs * { box-sizing: border-box; }
.ofs button, .ofs input { font: inherit; color: inherit; }
.ofs h2, .ofs h3 { margin: 0; line-height: 1.3; }
.ofs code, .ofs .ofs-mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.ofs-layout {
    display: grid;
    grid-template-columns: 300px minmax(0, 1fr);
    gap: 12px;
    align-items: start;
}
.ofs-content { display: grid; gap: 12px; min-width: 0; }

.ofs-panel {
    background: var(--of-surface);
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    overflow: hidden;
    min-width: 0;
}
.ofs-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    min-height: 52px;
    padding: 6px 12px;
    border-bottom: 1px solid var(--of-border-soft);
}
.ofs-head h2 {
    font-size: 0.85rem;
    text-transform: uppercase;
    letter-spacing: 0.14em;
    font-weight: 600;
    color: var(--of-text-muted);
}
.ofs-hint { color: var(--of-text-faint); font-size: 0.78rem; }
.ofs-muted { color: var(--of-text-muted); }

/* Session list */
.ofs-sessions { max-height: calc(100vh - 170px); overflow-y: auto; }
.ofs-session {
    display: block;
    width: 100%;
    text-align: left;
    background: transparent;
    border: 0;
    border-bottom: 1px solid var(--of-border-soft);
    padding: 12px 14px;
    min-height: 64px;
    cursor: pointer;
}
.ofs-session:last-child { border-bottom: 0; }
.ofs-session:hover { background: var(--ofs-hover); }
.ofs-session.active {
    background: var(--ofs-sel);
    box-shadow: inset 3px 0 var(--of-accent);
}
.ofs-session-top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
}
.ofs-session strong { font-size: 1rem; font-weight: 600; }
.ofs-session small {
    display: block;
    color: var(--of-text-muted);
    font-size: 0.8rem;
    margin-top: 2px;
}
.ofs-loc, .ofs-tag {
    color: var(--of-accent);
    font-size: 0.7rem;
    text-transform: uppercase;
    letter-spacing: 0.14em;
    font-weight: 700;
}
.ofs-tag {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border: 1px solid var(--of-accent);
    border-radius: var(--of-radius);
}

.ofs-empty {
    padding: 40px 20px;
    text-align: center;
    color: var(--of-text-muted);
}
.ofs-empty h2 {
    color: var(--of-text);
    font-size: 1.15rem;
    font-weight: 600;
    margin-bottom: 8px;
}
.ofs-empty p { max-width: 56ch; margin: 6px auto; line-height: 1.55; }

/* Buttons: same look as the manager's Quasar buttons. */
.ofs-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    min-height: 44px;
    min-width: 44px;
    padding: 0 14px;
    border: 1px solid var(--of-border);
    border-radius: var(--of-radius);
    background: transparent;
    color: var(--of-text);
    font-size: 0.8rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    cursor: pointer;
    white-space: nowrap;
}
.ofs-btn:hover { background: var(--ofs-hover); }
.ofs-btn:disabled { opacity: 0.35; cursor: default; }
.ofs-btn.primary {
    background: var(--of-accent);
    border-color: var(--of-accent);
    color: var(--of-accent-fg);
}
.ofs-btn.primary:hover { filter: brightness(1.06); }
.ofs-btn.on {
    border-color: var(--of-accent);
    color: var(--ofs-gold);
    background: var(--ofs-sel);
}
.ofs-btn .material-icons { font-size: 20px; }
.ofs-back { display: none; }
.ofs-btn.ofs-danger { color: #ef4444; border-color: rgba(239, 68, 68, 0.6); }
.ofs-btn.ofs-danger:hover { background: rgba(239, 68, 68, 0.12); }
.ofs-btn.ofs-danger-solid { background: #ef4444; border-color: #ef4444; color: #fff; }
.ofs-modal {
    position: fixed;
    inset: 0;
    z-index: 6000;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 16px;
    background: rgba(0, 0, 0, 0.6);
}
.ofs-modal-card {
    width: min(480px, 100%);
    background: var(--of-surface);
    color: var(--of-text);
    border: 1px solid var(--of-border);
    border-radius: var(--of-radius);
    padding: 18px 18px 14px;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
}
.ofs-modal-card h3 {
    margin: 0 0 6px;
    font-size: 1.05rem;
    font-weight: 700;
    letter-spacing: 0.04em;
}
.ofs-modal-card p { margin: 4px 0; color: var(--of-text-muted); line-height: 1.45; }
.ofs-modal-card .ofs-modal-what { color: var(--of-text); font-weight: 600; }
.ofs-modal-actions { display: flex; gap: 10px; margin-top: 14px; }
.ofs-modal-actions .ofs-btn { flex: 1; min-height: 48px; }

/* Session header */
.ofs-intro { padding: 12px 14px 14px; }
.ofs-intro-head {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 12px;
}
.ofs-intro-title { flex: 1; min-width: 0; }
.ofs-intro h2 {
    font-size: 1.25rem;
    font-weight: 600;
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
}
.ofs-path {
    color: var(--of-text-faint);
    font-size: 0.72rem;
    margin-top: 2px;
    overflow-wrap: anywhere;
}
.ofs-chips { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
.ofs-chip {
    display: inline-flex;
    gap: 5px;
    align-items: center;
    padding: 4px 10px;
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    color: var(--of-text-muted);
    font-size: 0.78rem;
    white-space: nowrap;
}
.ofs-chip b { color: var(--of-text); font-weight: 600; }
.ofs-metrics {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
}
.ofs-metric {
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    padding: 8px 10px;
}
.ofs-metric label {
    display: block;
    color: var(--of-text-faint);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.12em;
    white-space: nowrap;
}
.ofs-metric b {
    display: block;
    margin-top: 2px;
    font-size: 1.35rem;
    font-weight: 600;
    color: var(--ofs-gold);
}
.ofs-metric b.none { color: var(--of-text-faint); }
.ofs-metric u {
    margin-left: 3px;
    color: var(--of-text-muted);
    font-size: 0.75rem;
    text-decoration: none;
    font-weight: 400;
}

/* Main grid: replay first on the kiosk, side by side when wide. */
.ofs-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
    align-items: start;
}
@media (min-width: 1280px) and (min-height: 721px) {
    .ofs-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
}

/* Shot table */
.ofs-filter {
    background: transparent;
    border: 1px solid var(--of-border);
    border-radius: var(--of-radius);
    padding: 0 12px;
    min-height: 44px;
    width: 180px;
    outline: none;
}
.ofs-filter:focus { border-color: var(--of-accent); }
.ofs-head-tools { display: flex; gap: 8px; align-items: center; }
.ofs-tablewrap { overflow: auto; max-height: 360px; }
.ofs table {
    width: 100%;
    border-collapse: collapse;
    white-space: nowrap;
}
.ofs th, .ofs td {
    text-align: right;
    padding: 0 10px;
    height: 44px;
    border-bottom: 1px solid var(--of-border-soft);
}
.ofs th {
    position: sticky;
    top: 0;
    z-index: 1;
    background: var(--of-surface);
    color: var(--of-text-faint);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.1em;
    font-weight: 600;
}
.ofs th.sortable { cursor: pointer; }
.ofs th.sortable:hover { color: var(--of-text); }
.ofs th.sorted { color: var(--of-accent); }
.ofs td.left, .ofs th.left { text-align: left; }
.ofs td.center, .ofs th.center { text-align: center; }
.ofs tbody tr { cursor: pointer; }
.ofs tbody tr:hover { background: var(--ofs-hover); }
.ofs tbody tr.selected { background: var(--ofs-sel); }
.ofs tbody tr.selected td:first-child {
    color: var(--of-accent);
    box-shadow: inset 3px 0 var(--of-accent);
}
.ofs-clip {
    display: inline-block;
    padding: 1px 6px;
    border: 1px solid currentColor;
    border-radius: var(--of-radius);
    font-size: 0.65rem;
    font-weight: 700;
    letter-spacing: 0.08em;
}
.ofs-clip.mp4 { color: var(--of-accent); }
.ofs-clip.npz { color: var(--ofs-c2); }
@media (max-width: 900px) {
    .ofs .ofs-wide { display: none; }
}

/* Trend chart */
.ofs-seg { display: flex; gap: 6px; flex-wrap: wrap; }
.ofs-seg .ofs-btn { min-height: 36px; padding: 0 10px; font-size: 0.72rem; }
.ofs-chart-wrap { position: relative; padding: 8px 8px 4px; }
.ofs-chart { display: block; width: 100%; height: 220px; cursor: pointer; }
.ofs-tip {
    position: absolute;
    z-index: 3;
    pointer-events: none;
    padding: 5px 9px;
    border-radius: var(--of-radius);
    background: var(--of-bg);
    border: 1px solid var(--of-border);
    font-size: 0.78rem;
    white-space: nowrap;
    opacity: 0;
}
.ofs-tip.show { opacity: 1; }

/* Replay */
.ofs-replay-body { padding: 12px; }
.ofs-shotnav {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
}
.ofs-shotnav .ofs-shotname {
    flex: 1;
    text-align: center;
    font-weight: 600;
    font-size: 1.05rem;
}
.ofs-shotnav .ofs-shotname small {
    display: block;
    color: var(--of-text-muted);
    font-weight: 400;
    font-size: 0.78rem;
}
.ofs-media {
    position: relative;
    display: grid;
    place-items: center;
    background: var(--ofs-media);
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    overflow: hidden;
    min-height: 160px;
}
.ofs-media video,
.ofs-media canvas {
    display: block;
    width: 100%;
    max-height: 46vh;
    object-fit: contain;
    transform-origin: center;
}
.ofs-media canvas { image-rendering: pixelated; }
.ofs-controls { display: grid; gap: 8px; margin-top: 10px; }
.ofs-row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.ofs-row .ofs-label {
    color: var(--of-text-faint);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.12em;
    margin-right: 2px;
}
.ofs-seek { flex-wrap: nowrap; }
.ofs-seek input[type=range] {
    flex: 1;
    min-width: 90px;
    height: 44px;
    accent-color: var(--of-accent);
}
.ofs-counter {
    font-size: 0.75rem;
    color: var(--of-text-muted);
    white-space: nowrap;
    min-width: 92px;
    text-align: right;
}
.ofs-player-meta {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-top: 6px;
    color: var(--of-text-faint);
    font-size: 0.72rem;
}
.ofs-player-meta span { overflow-wrap: anywhere; }

/* Short screens (the 7-inch kiosk): video left, every control in a
 * column on the right, so the whole player fits on one screen. */
@media (min-width: 640px) and (max-height: 720px) {
    .ofs-replay-panel > .ofs-head { display: none; }
    .ofs-replay-body { padding: 8px 10px; }
    .ofs-shotnav { margin-bottom: 8px; }
    .ofs-shotnav .ofs-btn { min-height: 40px; }
    .ofs-shotnav .ofs-shotname { font-size: 0.95rem; }
    .ofs-replaybox.ofs-has-player {
        display: grid;
        grid-template-columns: minmax(0, 1fr) 304px;
        grid-template-rows: auto 1fr;
        gap: 0 10px;
    }
    .ofs-replaybox .ofs-media { grid-column: 1; grid-row: 1; }
    .ofs-replaybox .ofs-player-meta { grid-column: 1; grid-row: 2; }
    .ofs-replaybox .ofs-controls {
        grid-column: 2;
        grid-row: 1 / span 2;
        margin-top: 0;
        align-content: start;
        gap: 6px;
    }
    .ofs-media { min-height: 0; }
    .ofs-media video, .ofs-media canvas { max-height: calc(100vh - 200px); }
    .ofs-controls .ofs-row { flex-wrap: nowrap; gap: 5px; }
    .ofs-transport .ofs-btn { padding: 0 10px; }
    .ofs-transport [data-act="toggle"] span { display: none; }
    .ofs-transport [data-act="toggle"] { flex: 1; }
    .ofs-speed .ofs-label { display: none; }
    .ofs-speed .ofs-btn, .ofs-toggles .ofs-btn {
        flex: 1;
        padding: 0 4px;
        min-height: 40px;
        font-size: 0.7rem;
        letter-spacing: 0.04em;
    }
    .ofs-seek input[type=range] { height: 40px; }
    .ofs-counter { min-width: 0; font-size: 0.7rem; }
}

/* Shot details */
.ofs-detail-body { padding: 12px 14px; }
.ofs-detail-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 14px 22px;
}
.ofs-detail-grid h3 {
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.14em;
    color: var(--of-accent);
    margin-bottom: 4px;
}
.ofs-kv {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    padding: 5px 0;
    border-bottom: 1px solid var(--of-border-soft);
    font-size: 0.85rem;
}
.ofs-kv:last-child { border-bottom: 0; }
.ofs-kv span { color: var(--of-text-muted); flex: none; }
.ofs-kv b { font-weight: 600; text-align: right; overflow-wrap: anywhere; }
.ofs-raw { margin-top: 12px; border-top: 1px solid var(--of-border-soft); }
.ofs-raw summary {
    cursor: pointer;
    min-height: 44px;
    display: flex;
    align-items: center;
    color: var(--of-text-muted);
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.1em;
    font-weight: 600;
}
.ofs-raw pre {
    margin: 0;
    padding: 10px;
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    max-height: 300px;
    overflow-y: auto;
    color: var(--of-text-muted);
    font-size: 0.72rem;
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
}

.ofs-notice {
    padding: 12px;
    border: 1px solid var(--of-border);
    border-left: 3px solid #fbbf24;
    border-radius: var(--of-radius);
    color: var(--of-text-muted);
    font-size: 0.85rem;
    line-height: 1.5;
}
.ofs-notice.error { border-left-color: #ef4444; }
.ofs-notice code, .ofs-empty code {
    font-size: 0.78rem;
    padding: 0 4px;
    border: 1px solid var(--of-border-soft);
    border-radius: var(--of-radius);
    overflow-wrap: anywhere;
}
.ofs-spinner {
    display: inline-block;
    width: 14px;
    height: 14px;
    border: 2px solid var(--of-border-soft);
    border-top-color: var(--of-accent);
    border-radius: 50%;
    animation: ofs-spin 0.8s linear infinite;
    vertical-align: -2px;
    margin-right: 8px;
}
@keyframes ofs-spin { to { transform: rotate(360deg); } }

/* Kiosk width: one column, list and session as two pages. */
@media (max-width: 1099px) {
    .ofs-layout { grid-template-columns: minmax(0, 1fr); }
    .ofs[data-view="session"] .ofs-list { display: none; }
    .ofs[data-view="list"] .ofs-content { display: none; }
    .ofs-back { display: inline-flex; }
    .ofs-sessions { max-height: none; overflow: visible; }
}
@media (max-width: 700px) {
    .ofs-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .ofs-filter { width: 130px; }
}
</style>
"""

SESSIONS_JS = r"""
(function () {
'use strict';
if (window.OFSessions) { return; }

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const esc = (value) => String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[c]));
const finite = (v) => typeof v === 'number' && Number.isFinite(v);
const num = (v) => (v == null || v === '' ? NaN : Number(v));
const fmt = (v, digits = 1, fallback = '—') => {
  const n = num(v);
  return Number.isFinite(n) ? n.toFixed(digits) : fallback;
};
const avg = (values) => {
  const v = values.map(num).filter(Number.isFinite);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const basename = (p) => String(p || '').split(/[\\/]/).pop();
const dateOf = (v) => {
  if (v == null || v === '') return null;
  const d = v instanceof Date ? v : new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
};
const dateLabel = (d) => (d ? d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }) : '');
const timeLabel = (d) => (d ? d.toLocaleTimeString([], { hour12: false, hour: '2-digit', minute: '2-digit' }) : '');
const clockLabel = (d) => (d ? d.toLocaleTimeString([], { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
const durLabel = (seconds) => {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${r}s`;
  return `${r}s`;
};
const secondsOfDay = (d) => (d ? d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds() + d.getMilliseconds() / 1000 : null);
const icon = (name) => `<i class="material-icons" aria-hidden="true">${name}</i>`;
const fileUrl = (path) => '/of-sessions/file?path=' + encodeURIComponent(path);

const state = {
  root: null,
  loaded: false,
  loading: false,
  logDir: '',
  sessions: [],
  active: null,
  shot: null,
  cameras: new Map(),
  cameraFolders: [],
  parsed: new Map(),
  filter: '',
  sort: { key: 'shot_number', dir: 1 },
  chartMetric: 'ball_speed_mph',
  replayMode: 'auto',
  renderToken: 0,
  player: null,
  playerSpeed: 0.5,
  loop: true,
  stretch: true,
  mirror: null,
  npz: null,
  metaCache: new Map()
};

const q = (sel) => (state.root ? $(sel, state.root) : null);
const qa = (sel) => (state.root ? $$(sel, state.root) : []);
const visible = () => !!(state.root && state.root.offsetParent !== null);

function toast(message, type) {
  if (window.Quasar && Quasar.Notify) {
    Quasar.Notify.create({ message, type: type || 'warning', position: 'bottom', timeout: 6000 });
  } else {
    console.warn(message);
  }
}

/* ------------------------------------------------------------------ *
 * Skeleton
 * ------------------------------------------------------------------ */
function skeleton() {
  state.root.innerHTML = `
    <div class="ofs" data-view="list">
      <div class="ofs-layout">
        <aside class="ofs-panel ofs-list">
          <div class="ofs-head">
            <h2>Sessions</h2>
            <span class="ofs-hint" data-role="count"></span>
            <button type="button" class="ofs-btn" data-act="refresh" title="Reload sessions">${icon('refresh')}</button>
          </div>
          <div class="ofs-sessions" data-role="sessions">
            <div class="ofs-empty"><span class="ofs-spinner"></span>Reading sessions…</div>
          </div>
        </aside>
        <section class="ofs-content" data-role="content"></section>
      </div>
    </div>`;
  q('[data-act="refresh"]').addEventListener('click', () => refresh());
  showEmpty('Session replay', 'Pick a session to see its shots, trends and camera replays.');
}

function setView(view) {
  const el = q('.ofs');
  if (el) el.dataset.view = view;
}

function showEmpty(title, text) {
  const content = q('[data-role="content"]');
  if (content) content.innerHTML = `<div class="ofs-panel ofs-empty"><h2>${esc(title)}</h2><p>${text || ''}</p></div>`;
}

/* ------------------------------------------------------------------ *
 * Loading
 * ------------------------------------------------------------------ */
async function refresh() {
  if (state.loading) return;
  state.loading = true;
  const list = q('[data-role="sessions"]');
  if (list && !state.sessions.length) list.innerHTML = '<div class="ofs-empty"><span class="ofs-spinner"></span>Reading sessions…</div>';
  let index;
  try {
    const response = await fetch('/of-sessions/index', { cache: 'no-store' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    index = await response.json();
  } catch (err) {
    state.loading = false;
    toast('Could not read the session logs: ' + (err && err.message ? err.message : err), 'negative');
    if (list) list.innerHTML = '<div class="ofs-empty">Could not read the session logs.</div>';
    return;
  }
  state.loading = false;
  state.loaded = true;
  state.logDir = index.root || '';

  state.cameras = new Map();
  state.cameraFolders = [];
  for (const cam of index.cameras || []) {
    const files = new Map();
    for (const name of cam.files || []) {
      files.set(name.toLowerCase(), { name, path: cam.path + '/' + name, url: fileUrl(cam.path + '/' + name) });
    }
    state.cameras.set(cam.name.toLowerCase(), { name: cam.name, path: cam.path, files });
    state.cameraFolders.push({ name: cam.name, seconds: folderSeconds(cam.name) });
  }

  state.sessions = (index.sessions || []).map((s) => {
    const match = /session_(\d{8})_(\d{6})_([^.]+)\.jsonl$/i.exec(s.name);
    return Object.assign({}, s, {
      location: match ? match[3] : null,
      startedDate: dateOf(s.started) || new Date(s.mtime * 1000)
    });
  });

  // Keep the open session if it still exists (reloaded from disk).
  const activePath = state.active ? state.active.path : null;
  renderSessions();

  if (!index.exists) {
    showEmpty('No session logs yet', `OpenFlight saves a session log every time it runs with session logging on. None were found in <code>${esc(state.logDir)}</code>.`);
    setView('list');
    return;
  }
  if (!state.sessions.length) {
    showEmpty('No session logs yet', `No <code>session_*.jsonl</code> files were found in <code>${esc(state.logDir)}</code>.`);
    setView('list');
    return;
  }
  const again = activePath && state.sessions.find((s) => s.path === activePath);
  if (again) {
    // Unchanged on disk and already on screen: leave the replay alone.
    const cached = state.parsed.get(again.path);
    const key = `${again.path}:${again.size}:${again.mtime}`;
    if (cached && cached.key === key && q('[data-role="shotrows"]')) {
      markActiveSession();
      return;
    }
    await selectSession(again, { keepView: true });
  } else if (window.matchMedia('(min-width: 1100px)').matches) {
    await selectSession(state.sessions[0], { keepView: true });
  }
}

async function loadSession(summary) {
  const key = `${summary.path}:${summary.size}:${summary.mtime}`;
  const cached = state.parsed.get(summary.path);
  if (cached && cached.key === key) return cached.session;
  const response = await fetch(fileUrl(summary.path), { cache: 'no-store' });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  const session = parseSession(await response.text(), summary);
  state.parsed.set(summary.path, { key, session });
  return session;
}

function parseSession(text, summary) {
  const entries = [];
  let skipped = 0;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    try {
      const obj = JSON.parse(line);
      if (obj && typeof obj === 'object') entries.push(obj);
    } catch {
      skipped++;
    }
  }

  const start = entries.find((e) => e.type === 'session_start') || {};
  const end = entries.find((e) => e.type === 'session_end') || {};
  const shots = entries.filter((e) => e.type === 'shot_detected');
  const triggers = entries.filter((e) => e.type === 'trigger_event');
  const captures = new Map();
  for (const e of entries) {
    if (e.type === 'camera_capture') captures.set(e.shot_number, e);
  }
  const speeds = shots.map((s) => s.ball_speed_mph).filter(finite);

  return {
    summary,
    path: summary.path,
    name: summary.path,
    id: start.session_id || summary.session_id || summary.name,
    location: summary.location,
    entries,
    skipped,
    start,
    end,
    started: dateOf(start.start_time || start.ts) || summary.startedDate,
    ended: dateOf(end.end_time || end.ts),
    shots,
    triggers,
    captures,
    avgBall: avg(speeds),
    topBall: speeds.length ? Math.max(...speeds) : null,
    _caps: new Map()
  };
}

function folderSeconds(name) {
  const m = /camera_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_(\d{3})/i.exec(name);
  if (!m) return null;
  return (+m[4]) * 3600 + (+m[5]) * 60 + (+m[6]) + (+m[7]) / 1000;
}

/* ------------------------------------------------------------------ *
 * Capture matching
 * ------------------------------------------------------------------ */
function captureFor(session, shot) {
  if (!session || !shot) return null;
  const key = shot.shot_number == null ? session.shots.indexOf(shot) : shot.shot_number;
  if (session._caps.has(key)) return session._caps.get(key);

  const event = session.captures.get(shot.shot_number) || null;
  let folder = event && event.capture_path ? basename(event.capture_path) : null;
  const error = event ? (event.capture_error || null) : null;

  // Older/partial logs may omit the camera_capture event. Fall back to
  // the nearest camera folder in time, but never override a logged error.
  if (!folder && !event) {
    const shotSec = secondsOfDay(
      finite(shot.impact_timestamp) ? new Date(shot.impact_timestamp * 1000) : dateOf(shot.timestamp)
    );
    if (shotSec != null) {
      let best = null, bestDelta = 3.0;
      for (const candidate of state.cameraFolders) {
        if (candidate.seconds == null) continue;
        const delta = Math.abs(candidate.seconds - shotSec);
        if (delta < bestDelta) { bestDelta = delta; best = candidate; }
      }
      if (best) folder = best.name;
    }
  }

  const dir = folder ? (state.cameras.get(folder.toLowerCase()) || null) : null;
  const files = dir ? dir.files : new Map();
  const info = {
    event,
    folder,
    dir,
    error,
    framesFile: files.get('frames.npz') || null,
    videoFile: files.get('replay.mp4') || null,
    metaFile: files.get('metadata.json') || null
  };
  session._caps.set(key, info);
  return info;
}

function getMeta(file) {
  if (!file) return Promise.resolve(null);
  if (!state.metaCache.has(file.path)) {
    state.metaCache.set(file.path, fetch(file.url)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null));
  }
  return state.metaCache.get(file.path);
}

function replayInfo(shot, meta) {
  const cr = (shot && shot.camera_replay) || {};
  const settings = (meta && meta.settings) || {};
  const sourceFps = num(meta && meta.delivered_fps);
  const fps = finite(num(cr.playback_fps)) ? num(cr.playback_fps) : 60;
  const trigger = finite(num(cr.trigger_frame)) ? num(cr.trigger_frame)
    : (finite(num(meta && meta.pre_trigger_frames)) ? num(meta.pre_trigger_frames) - 1 : null);
  return {
    fps,
    sourceFps: Number.isFinite(sourceFps) ? sourceFps : null,
    trigger: trigger == null ? null : Math.max(0, Math.round(trigger)),
    mirror: cr.display_mirror_horizontal != null ? !!cr.display_mirror_horizontal : !!settings.mirror_horizontal,
    rotate: !!settings.rotate_180
  };
}

function countReplays(session) {
  let n = 0;
  for (const shot of session.shots) {
    const cap = captureFor(session, shot);
    if (cap && (cap.videoFile || cap.framesFile)) n++;
  }
  return n;
}

/* ------------------------------------------------------------------ *
 * Session list
 * ------------------------------------------------------------------ */
function renderSessions() {
  const root = q('[data-role="sessions"]');
  const count = q('[data-role="count"]');
  if (!root) return;
  if (count) count.textContent = state.sessions.length ? `${state.sessions.length}` : '';
  if (!state.sessions.length) {
    root.innerHTML = '<div class="ofs-empty">No sessions found.</div>';
    return;
  }
  root.innerHTML = '';
  for (const summary of state.sessions) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ofs-session' + (state.active && state.active.path === summary.path ? ' active' : '');
    btn.dataset.path = summary.path;
    const d = summary.startedDate;
    const loc = summary.location ? `<span class="ofs-loc">${esc(summary.location)}</span>` : '';
    const avgText = summary.avg_ball == null ? '' : ` · ${fmt(summary.avg_ball, 1)} mph avg`;
    btn.innerHTML = `
      <span class="ofs-session-top"><strong>${esc(dateLabel(d))} · ${esc(timeLabel(d))}</strong>${loc}</span>
      <small>${summary.shots} shot${summary.shots === 1 ? '' : 's'}${avgText}</small>`;
    btn.addEventListener('click', () => selectSession(summary));
    root.appendChild(btn);
  }
}

/* ------------------------------------------------------------------ *
 * Delete a session (log + its camera captures), after confirming
 * ------------------------------------------------------------------ */
function sessionCaptureDirs(session) {
  const dirs = new Set();
  for (const shot of session.shots || []) {
    const cap = captureFor(session, shot);
    if (cap && cap.dir && cap.dir.path) dirs.add(cap.dir.path);
  }
  return Array.from(dirs);
}

function confirmDeleteSession(session) {
  if (!session || document.querySelector('.ofs-modal')) return;
  const captures = sessionCaptureDirs(session);
  const when = session.started ? `${dateLabel(session.started)} · ${timeLabel(session.started)}` : session.id;
  const shots = session.shots.length;
  const modal = document.createElement('div');
  modal.className = 'ofs ofs-modal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.innerHTML = `
    <div class="ofs-modal-card">
      <h3>Delete this session?</h3>
      <p class="ofs-modal-what">${esc(when)}${session.location ? ' · ' + esc(session.location) : ''}</p>
      <p>${shots} shot${shots === 1 ? '' : 's'} and ${captures.length} camera capture${captures.length === 1 ? '' : 's'} will be removed from the rig. This can't be undone.</p>
      <div class="ofs-modal-actions">
        <button type="button" class="ofs-btn" data-act="cancel">Cancel</button>
        <button type="button" class="ofs-btn ofs-danger-solid" data-act="confirm">${icon('delete')}Delete</button>
      </div>
    </div>`;
  const close = () => modal.remove();
  modal.addEventListener('click', (e) => { if (e.target === modal) close(); });
  modal.querySelector('[data-act="cancel"]').addEventListener('click', close);
  modal.querySelector('[data-act="confirm"]').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.innerHTML = '<span class="ofs-spinner"></span>Deleting';
    const ok = await deleteSession(session, captures);
    close();
    if (ok) toast(`Session ${when} deleted.`, 'positive');
  });
  document.body.appendChild(modal);
}

async function deleteSession(session, captures) {
  let response;
  try {
    response = await fetch('/of-sessions/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: session.path, captures })
    });
  } catch (err) {
    toast('Could not delete the session: ' + (err && err.message ? err.message : err), 'negative');
    return false;
  }
  if (!response.ok) {
    let detail = 'HTTP ' + response.status;
    try { detail = (await response.json()).detail || detail; } catch (_) { /* keep status */ }
    toast('Could not delete the session: ' + detail, 'negative');
    return false;
  }
  stopPlayer();
  state.parsed.delete(session.path);
  if (state.active && state.active.path === session.path) {
    state.active = null;
    state.shot = null;
  }
  setView('list');
  showEmpty('Session replay', 'Pick a session to see its shots, trends and camera replays.');
  window.scrollTo({ top: 0 });
  await refresh();
  return true;
}

function markActiveSession() {
  qa('.ofs-session').forEach((b) => b.classList.toggle('active', !!state.active && b.dataset.path === state.active.path));
}

async function selectSession(summary, opts = {}) {
  if (!summary) return;
  state.renderToken++;
  const token = state.renderToken;
  stopPlayer();
  if (!opts.keepView) setView('session');
  const content = q('[data-role="content"]');
  if (content && (!state.active || state.active.path !== summary.path)) {
    content.innerHTML = '<div class="ofs-panel ofs-empty"><span class="ofs-spinner"></span>Reading session…</div>';
  }
  let session;
  try {
    session = await loadSession(summary);
  } catch (err) {
    if (token !== state.renderToken) return;
    showEmpty('Could not open that session', esc(err && err.message ? err.message : err));
    return;
  }
  if (token !== state.renderToken) return;
  const previousShot = state.active && state.active.path === session.path && state.shot
    ? state.shot.shot_number : undefined;
  state.active = session;
  state.shot = null;
  state.replayMode = 'auto';
  state.npz = null;
  if (previousShot === undefined) {
    state.filter = '';
    state.sort = { key: 'shot_number', dir: 1 };
  }
  markActiveSession();
  renderSession();
  const keep = previousShot !== undefined && session.shots.find((s) => s.shot_number === previousShot);
  if (keep) selectShot(keep);
  else if (session.shots.length) {
    // Open on the latest shot that has a replay to show.
    const withClip = session.shots.slice().reverse().find((shot) => {
      const cap = captureFor(session, shot);
      return cap && (cap.videoFile || cap.framesFile);
    });
    selectShot(withClip || session.shots[session.shots.length - 1]);
  }
  if (!opts.keepView) {
    window.scrollTo({ top: 0 });
    requestAnimationFrame(revealReplay);
  }
}

/* ------------------------------------------------------------------ *
 * Session view
 * ------------------------------------------------------------------ */
const METRICS = {
  ball_speed_mph: { label: 'Ball speed', unit: 'mph', digits: 1, color: '--ofs-c1' },
  club_speed_mph: { label: 'Club speed', unit: 'mph', digits: 1, color: '--ofs-c2' },
  estimated_carry_yards: { label: 'Carry', unit: 'yd', digits: 1, color: '--ofs-c3' },
  smash_factor: { label: 'Smash', unit: '', digits: 2, color: '--ofs-c4' },
  launch_angle_vertical: { label: 'Launch', unit: '°', digits: 1, color: '--ofs-c5' },
  spin_rpm: { label: 'Spin', unit: 'rpm', digits: 0, color: '--ofs-c6' }
};

function renderSession() {
  const session = state.active;
  const content = q('[data-role="content"]');
  if (!session || !content) return;

  const shots = session.shots;
  const stats = (session.end && session.end.stats) || {};
  const triggersTotal = stats.triggers_total != null ? stats.triggers_total : session.triggers.length;
  const accepted = stats.triggers_accepted;
  const replayCount = countReplays(session);
  const duration = session.started && session.ended ? (session.ended - session.started) / 1000 : null;
  const version = session.start.app_version || '';

  const tile = (label, value, digits = 1, unit = '') => {
    const n = num(value);
    const text = Number.isFinite(n) ? n.toFixed(digits) : '—';
    return `<div class="ofs-metric"><label>${esc(label)}</label><b class="${Number.isFinite(n) ? '' : 'none'}">${text}${Number.isFinite(n) && unit ? `<u>${esc(unit)}</u>` : ''}</b></div>`;
  };

  content.innerHTML = `
    <section class="ofs-panel ofs-intro">
      <div class="ofs-intro-head">
        <button type="button" class="ofs-btn ofs-back" data-act="back">${icon('arrow_back')}Sessions</button>
        <div class="ofs-intro-title">
          <h2>${esc(session.started ? dateLabel(session.started) + ' · ' + timeLabel(session.started) : session.id)}
            ${session.location ? `<span class="ofs-tag">${esc(session.location)}</span>` : ''}</h2>
          <div class="ofs-path ofs-mono">${esc(state.logDir ? state.logDir.replace(/\/$/, '') + '/' + session.path : session.path)}</div>
        </div>
        <button type="button" class="ofs-btn ofs-danger" data-act="deletesession" title="Delete this session">${icon('delete')}Delete</button>
      </div>
      <div class="ofs-chips">
          <span class="ofs-chip"><b>${shots.length}</b> shots</span>
          ${accepted != null ? `<span class="ofs-chip"><b>${accepted}</b>/<b>${triggersTotal}</b> triggers</span>` : `<span class="ofs-chip"><b>${session.triggers.length}</b> triggers</span>`}
          <span class="ofs-chip"><b>${replayCount}</b> replays</span>
          <span class="ofs-chip"><b>${durLabel(duration)}</b></span>
          ${version ? `<span class="ofs-chip">v${esc(version)}</span>` : ''}
      </div>
      <div class="ofs-metrics">
        ${tile('Avg ball', session.avgBall, 1, 'mph')}
        ${tile('Top ball', session.topBall, 1, 'mph')}
        ${tile('Avg club', avg(shots.map((s) => s.club_speed_mph)), 1, 'mph')}
        ${tile('Smash', avg(shots.map((s) => s.smash_factor)), 2)}
        ${tile('Avg carry', avg(shots.map((s) => s.estimated_carry_yards)), 1, 'yd')}
        ${tile('Avg spin', avg(shots.map((s) => s.spin_rpm)), 0, 'rpm')}
        ${tile('Launch', avg(shots.map((s) => s.launch_angle_vertical)), 1, '°')}
        ${tile('Shots', shots.length, 0)}
      </div>
    </section>

    <div class="ofs-grid">
      <section class="ofs-panel ofs-replay-panel">
        <div class="ofs-head"><h2>Camera replay</h2><span class="ofs-hint ofs-mono" data-role="replaykind"></span></div>
        <div class="ofs-replay-body">
          <div class="ofs-shotnav">
            <button type="button" class="ofs-btn" data-act="prevshot" title="Previous shot">${icon('chevron_left')}</button>
            <div class="ofs-shotname" data-role="shotname"></div>
            <button type="button" class="ofs-btn" data-act="nextshot" title="Next shot">${icon('chevron_right')}</button>
          </div>
          <div class="ofs-replaybox" data-role="replaybox"></div>
        </div>
      </section>

      <section class="ofs-panel">
        <div class="ofs-head">
          <h2>Shot by shot</h2>
          <div class="ofs-head-tools">
            <input class="ofs-filter" data-role="filter" type="search" placeholder="Filter shots" autocomplete="off">
            <span class="ofs-hint" data-role="rowcount"></span>
          </div>
        </div>
        <div class="ofs-tablewrap">
          <table>
            <thead data-role="shothead"></thead>
            <tbody data-role="shotrows"></tbody>
          </table>
        </div>
      </section>

      <section class="ofs-panel">
        <div class="ofs-head">
          <h2 data-role="charttitle">Shot trend</h2>
          <div class="ofs-seg" data-role="metrictabs"></div>
        </div>
        <div class="ofs-chart-wrap">
          <canvas class="ofs-chart" data-role="chart"></canvas>
          <div class="ofs-tip" data-role="charttip"></div>
        </div>
      </section>

      <section class="ofs-panel">
        <div class="ofs-head"><h2 data-role="detailtitle">Shot details</h2><span class="ofs-hint ofs-mono" data-role="detailhint"></span></div>
        <div class="ofs-detail-body" data-role="shotdetail"></div>
      </section>
    </div>`;

  q('[data-act="back"]').addEventListener('click', () => {
    stopPlayer();
    setView('list');
    window.scrollTo({ top: 0 });
  });
  q('[data-act="deletesession"]').addEventListener('click', () => confirmDeleteSession(session));
  q('[data-act="prevshot"]').addEventListener('click', () => stepShot(-1));
  q('[data-act="nextshot"]').addEventListener('click', () => stepShot(1));

  const tabs = q('[data-role="metrictabs"]');
  for (const [key, metric] of Object.entries(METRICS)) {
    const b = document.createElement('button');
    b.type = 'button';
    b.dataset.metric = key;
    b.textContent = metric.label;
    b.className = 'ofs-btn' + (key === state.chartMetric ? ' on' : '');
    b.addEventListener('click', () => {
      state.chartMetric = key;
      qa('[data-role="metrictabs"] button').forEach((x) => x.classList.toggle('on', x.dataset.metric === key));
      drawChart();
    });
    tabs.appendChild(b);
  }

  const filter = q('[data-role="filter"]');
  filter.value = state.filter;
  filter.addEventListener('input', () => {
    state.filter = filter.value;
    renderRows();
  });

  renderTableHead();
  renderRows();
  drawChart();
  bindChart();
  drawDetails();
  showReplayPrompt();
}

/* ------------------------------------------------------------------ *
 * Shot table
 * ------------------------------------------------------------------ */
const COLUMNS = [
  { key: 'shot_number', label: '#', className: 'left', sort: true },
  { key: 'time', label: 'Time', className: 'left ofs-wide', sort: true },
  { key: 'ball_speed_mph', label: 'Ball mph', sort: true },
  { key: 'club_speed_mph', label: 'Club mph', sort: true },
  { key: 'smash_factor', label: 'Smash', sort: true },
  { key: 'launch_angle_vertical', label: 'Launch °', sort: true },
  { key: 'launch_angle_horizontal', label: 'Side °', className: 'ofs-wide', sort: true },
  { key: 'spin_rpm', label: 'Spin rpm', sort: true },
  { key: 'estimated_carry_yards', label: 'Carry yd', sort: true },
  { key: 'club', label: 'Club', className: 'left ofs-wide', sort: true },
  { key: 'replay', label: 'Clip', className: 'center', sort: false }
];

function renderTableHead() {
  const head = q('[data-role="shothead"]');
  if (!head) return;
  head.innerHTML = '<tr>' + COLUMNS.map((c) => {
    const active = state.sort.key === c.key;
    const arrow = active ? (state.sort.dir > 0 ? ' ▲' : ' ▼') : '';
    return `<th data-key="${c.key}" class="${c.sort ? 'sortable' : ''} ${active ? 'sorted' : ''} ${c.className || ''}">${c.label}${arrow}</th>`;
  }).join('') + '</tr>';
  qa('[data-role="shothead"] th.sortable').forEach((th) => {
    th.addEventListener('click', () => {
      const key = th.dataset.key;
      if (state.sort.key === key) state.sort.dir *= -1;
      else state.sort = { key, dir: 1 };
      renderTableHead();
      renderRows();
    });
  });
}

function visibleShots() {
  const session = state.active;
  if (!session) return [];
  let rows = session.shots.map((shot, idx) => ({ shot, idx }));
  if (state.filter.trim()) {
    const needle = state.filter.trim().toLowerCase();
    rows = rows.filter(({ shot }) => JSON.stringify(shot).toLowerCase().includes(needle));
  }
  const { key, dir } = state.sort;
  rows.sort((a, b) => {
    if (key === 'time') {
      const at = dateOf(a.shot.timestamp), bt = dateOf(b.shot.timestamp);
      return ((at ? at.getTime() : 0) - (bt ? bt.getTime() : 0)) * dir;
    }
    const av = a.shot[key], bv = b.shot[key];
    const an = av != null && av !== '' && Number.isFinite(Number(av));
    const bn = bv != null && bv !== '' && Number.isFinite(Number(bv));
    if (an && bn) return (Number(av) - Number(bv)) * dir;
    if (an) return -1;
    if (bn) return 1;
    return String(av == null ? '' : av).localeCompare(String(bv == null ? '' : bv)) * dir;
  });
  return rows;
}

function renderRows() {
  const body = q('[data-role="shotrows"]');
  const session = state.active;
  if (!body || !session) return;
  const rows = visibleShots();
  const count = q('[data-role="rowcount"]');
  if (count) count.textContent = state.filter.trim() ? `${rows.length} of ${session.shots.length}` : '';

  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="left ofs-muted">${session.shots.length ? 'No shots match this filter.' : 'No shots were detected in this session.'}</td></tr>`;
    return;
  }

  body.innerHTML = '';
  for (const { shot, idx } of rows) {
    const tr = document.createElement('tr');
    tr.dataset.idx = String(idx);
    if (shot === state.shot) tr.className = 'selected';
    const cap = captureFor(session, shot);
    const clip = cap && cap.videoFile ? '<span class="ofs-clip mp4">MP4</span>'
      : cap && cap.framesFile ? '<span class="ofs-clip npz">NPZ</span>' : '';
    const impact = finite(shot.impact_timestamp) ? new Date(shot.impact_timestamp * 1000) : dateOf(shot.timestamp);
    tr.innerHTML = `
      <td class="left">#${esc(shot.shot_number == null ? idx + 1 : shot.shot_number)}</td>
      <td class="left ofs-wide">${esc(clockLabel(impact))}</td>
      <td>${fmt(shot.ball_speed_mph, 1)}</td>
      <td>${fmt(shot.club_speed_mph, 1)}</td>
      <td>${fmt(shot.smash_factor, 2)}</td>
      <td>${fmt(shot.launch_angle_vertical, 1)}</td>
      <td class="ofs-wide">${fmt(shot.launch_angle_horizontal, 1)}</td>
      <td>${fmt(shot.spin_rpm, 0)}</td>
      <td>${fmt(shot.estimated_carry_yards, 1)}</td>
      <td class="left ofs-wide">${esc(shot.club || '—')}</td>
      <td class="center">${clip}</td>`;
    tr.addEventListener('click', () => { selectShot(shot); revealReplay(); });
    body.appendChild(tr);
  }
}

function updateRowSelection(scroll) {
  const session = state.active;
  if (!session) return;
  const idx = state.shot ? session.shots.indexOf(state.shot) : -1;
  qa('[data-role="shotrows"] tr').forEach((tr) => {
    const on = Number(tr.dataset.idx) === idx;
    tr.classList.toggle('selected', on);
    if (on && scroll) {
      const wrap = tr.closest('.ofs-tablewrap');
      if (wrap) {
        const top = tr.offsetTop - wrap.clientHeight / 2;
        wrap.scrollTop = Math.max(0, top);
      }
    }
  });
}

function stepShot(dir) {
  const rows = visibleShots();
  if (!rows.length) return;
  let pos = rows.findIndex((r) => r.shot === state.shot);
  pos = pos < 0 ? 0 : clamp(pos + dir, 0, rows.length - 1);
  selectShot(rows[pos].shot, { scroll: true });
}

function updateShotNav() {
  const session = state.active;
  const name = q('[data-role="shotname"]');
  if (!session || !name) return;
  const shot = state.shot;
  const rows = visibleShots();
  const pos = rows.findIndex((r) => r.shot === shot);
  const prev = q('[data-act="prevshot"]');
  const next = q('[data-act="nextshot"]');
  if (prev) prev.disabled = pos <= 0;
  if (next) next.disabled = pos < 0 || pos >= rows.length - 1;
  if (!shot) { name.innerHTML = 'No shot selected'; return; }
  const n = shot.shot_number == null ? session.shots.indexOf(shot) + 1 : shot.shot_number;
  const bits = [];
  if (finite(num(shot.ball_speed_mph))) bits.push(`${fmt(shot.ball_speed_mph, 1)} mph`);
  if (finite(num(shot.estimated_carry_yards))) bits.push(`${fmt(shot.estimated_carry_yards, 1)} yd`);
  if (shot.club) bits.push(esc(shot.club));
  name.innerHTML = `Shot #${esc(n)}<small>${bits.join(' · ') || '&nbsp;'}</small>`;
}

// The 7-inch kiosk: the player only fits on screen when its panel
// sits right under the header, so bring it there when a shot opens.
const compact = () => window.matchMedia('(min-width: 640px) and (max-height: 720px)').matches;

function revealReplay() {
  const panel = q('.ofs-replay-panel');
  if (!panel || !compact()) return;
  const header = document.querySelector('.q-header');
  const top = header ? header.getBoundingClientRect().bottom : 0;
  window.scrollBy({ top: panel.getBoundingClientRect().top - top - 8 });
}

function selectShot(shot, opts = {}) {
  if (!shot) return;
  state.shot = shot;
  state.replayMode = 'auto';
  updateRowSelection(!!opts.scroll);
  updateShotNav();
  drawChart();
  drawDetails();
  renderReplay();
}

/* ------------------------------------------------------------------ *
 * Trend chart
 * ------------------------------------------------------------------ */
let chartGeom = null;
let resizeTimer = null;

function cssVar(name, fallback) {
  const el = q('.ofs') || document.body;
  const value = getComputedStyle(el).getPropertyValue(name).trim();
  return value || fallback;
}

function drawChart() {
  const canvas = q('[data-role="chart"]');
  const session = state.active;
  if (!canvas || !session || !canvas.parentElement.clientWidth) return;
  const wrap = canvas.parentElement;
  const metric = METRICS[state.chartMetric] || METRICS.ball_speed_mph;
  const title = q('[data-role="charttitle"]');
  if (title) title.textContent = `Trend · ${metric.label}`;

  const color = cssVar(metric.color, '#d4af37');
  const faint = cssVar('--of-text-faint', 'rgba(242,241,236,.45)');
  const grid = cssVar('--of-border-soft', 'rgba(242,241,236,.2)');
  const text = cssVar('--of-text', '#fff');
  const font = '12px Outfit, system-ui, sans-serif';

  const cssW = Math.max(240, Math.floor(wrap.clientWidth - 16));
  const cssH = 220;
  const dpr = Math.max(1, Math.min(2.5, window.devicePixelRatio || 1));
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  canvas.style.width = cssW + 'px';
  canvas.style.height = cssH + 'px';
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const shots = session.shots;
  const values = shots.map((s) => {
    const v = num(s[metric.key || state.chartMetric]);
    return Number.isFinite(v) ? v : null;
  });
  const valid = values.filter((v) => v != null);
  if (!valid.length) {
    ctx.fillStyle = faint;
    ctx.font = font;
    ctx.fillText(`No ${metric.label.toLowerCase()} values in this session`, 16, 36);
    chartGeom = null;
    return;
  }

  const pad = { l: 48, r: 16, t: 16, b: 30 };
  const plotW = cssW - pad.l - pad.r;
  const plotH = cssH - pad.t - pad.b;
  let lo = Math.min(...valid), hi = Math.max(...valid);
  const span = hi - lo || Math.abs(hi) || 1;
  lo -= span * 0.12;
  hi += span * 0.12;
  if (Math.min(...valid) >= 0 && lo < 0) lo = 0;
  if (Math.max(...valid) <= 0 && hi > 0) hi = 0;

  const yFor = (v) => pad.t + plotH * (hi - v) / (hi - lo);
  const xFor = (i) => (shots.length === 1 ? pad.l + plotW / 2 : pad.l + plotW * i / (shots.length - 1));

  const axisDigits = (hi - lo) < 2 ? 2 : (hi - lo) < 40 ? 1 : 0;
  ctx.font = font;
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  for (let n = 0; n <= 4; n++) {
    const value = hi - (hi - lo) * n / 4;
    const y = pad.t + plotH * n / 4;
    ctx.strokeStyle = grid;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(cssW - pad.r, y);
    ctx.stroke();
    ctx.fillStyle = faint;
    ctx.fillText(value.toFixed(axisDigits), pad.l - 8, y);
  }

  const mean = valid.reduce((a, b) => a + b, 0) / valid.length;
  const meanY = yFor(mean);
  ctx.save();
  ctx.setLineDash([5, 5]);
  ctx.strokeStyle = faint;
  ctx.beginPath();
  ctx.moveTo(pad.l, meanY);
  ctx.lineTo(cssW - pad.r, meanY);
  ctx.stroke();
  ctx.restore();
  ctx.fillStyle = faint;
  ctx.textAlign = 'left';
  ctx.fillText(`avg ${metric.digits === 0 ? Math.round(mean) : mean.toFixed(metric.digits)}`, pad.l + 4, meanY - 9);

  ctx.strokeStyle = color;
  ctx.lineWidth = 2.4;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.beginPath();
  let started = false;
  values.forEach((v, i) => {
    if (v == null) { started = false; return; }
    const x = xFor(i), y = yFor(v);
    if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
  });
  ctx.stroke();

  chartGeom = { points: [], cssW, cssH };
  values.forEach((v, i) => {
    if (v == null) return;
    const x = xFor(i), y = yFor(v);
    chartGeom.points.push({ x, y, value: v, shot: shots[i], index: i });
    const selected = shots[i] === state.shot;
    ctx.beginPath();
    ctx.arc(x, y, selected ? 5.5 : 3.2, 0, Math.PI * 2);
    ctx.fillStyle = selected ? text : color;
    ctx.fill();
    if (selected) {
      ctx.beginPath();
      ctx.arc(x, y, 8.5, 0, Math.PI * 2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  });

  ctx.fillStyle = faint;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  const step = Math.max(1, Math.ceil(shots.length / 10));
  shots.forEach((shot, i) => {
    if (i % step !== 0 && i !== shots.length - 1) return;
    ctx.fillText(shot.shot_number == null ? String(i + 1) : String(shot.shot_number), xFor(i), cssH - pad.b + 7);
  });
  ctx.textAlign = 'left';
  ctx.fillText('shot #', 6, cssH - pad.b + 7);
}
Object.keys(METRICS).forEach((k) => { METRICS[k].key = k; });

function chartHit(clientX, clientY) {
  const canvas = q('[data-role="chart"]');
  if (!canvas || !chartGeom) return null;
  const rect = canvas.getBoundingClientRect();
  const x = (clientX - rect.left) * (chartGeom.cssW / rect.width);
  const y = (clientY - rect.top) * (chartGeom.cssH / rect.height);
  let best = null, bestD = Infinity;
  for (const p of chartGeom.points) {
    // Touch: favour the horizontal position, fingers are imprecise.
    const d = Math.hypot(p.x - x, (p.y - y) * 0.35);
    if (d < bestD) { bestD = d; best = p; }
  }
  return bestD <= 30 ? best : null;
}

function bindChart() {
  const canvas = q('[data-role="chart"]');
  const tip = q('[data-role="charttip"]');
  if (!canvas || !tip) return;
  const showTip = (hit, clientX, clientY) => {
    const metric = METRICS[state.chartMetric] || METRICS.ball_speed_mph;
    tip.textContent = `Shot ${hit.shot.shot_number == null ? hit.index + 1 : hit.shot.shot_number} · ${fmt(hit.value, metric.digits)}${metric.unit ? ' ' + metric.unit : ''}`;
    const wrapRect = tip.parentElement.getBoundingClientRect();
    let x = clientX - wrapRect.left + 12;
    let y = clientY - wrapRect.top - 36;
    tip.classList.add('show');
    if (x + tip.offsetWidth > wrapRect.width - 6) x = clientX - wrapRect.left - tip.offsetWidth - 12;
    if (y < 2) y = clientY - wrapRect.top + 20;
    tip.style.left = Math.max(2, x) + 'px';
    tip.style.top = Math.max(2, y) + 'px';
  };
  canvas.addEventListener('mousemove', (ev) => {
    const hit = chartHit(ev.clientX, ev.clientY);
    if (!hit) { tip.classList.remove('show'); return; }
    showTip(hit, ev.clientX, ev.clientY);
  });
  canvas.addEventListener('mouseleave', () => tip.classList.remove('show'));
  canvas.addEventListener('click', (ev) => {
    const hit = chartHit(ev.clientX, ev.clientY);
    if (hit) {
      selectShot(hit.shot, { scroll: true });
      revealReplay();
      showTip(hit, ev.clientX, ev.clientY);
    }
  });
}

window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => { if (visible()) drawChart(); }, 150);
});

/* ------------------------------------------------------------------ *
 * Replay
 * ------------------------------------------------------------------ */
function showReplayPrompt() {
  const box = q('[data-role="replaybox"]');
  const kind = q('[data-role="replaykind"]');
  if (kind) kind.textContent = '';
  if (box) box.innerHTML = '<p class="ofs-muted" style="margin:0">Select a shot to view its camera replay.</p>';
  updateShotNav();
}

async function renderReplay() {
  const box = q('[data-role="replaybox"]');
  const kind = q('[data-role="replaykind"]');
  if (!box) return;
  const token = ++state.renderToken;
  stopPlayer();
  box.classList.remove('ofs-has-player');
  const session = state.active;
  const shot = state.shot;
  if (!shot) { showReplayPrompt(); return; }

  const cap = captureFor(session, shot);
  if (kind) kind.textContent = cap && cap.folder ? cap.folder : '';
  box.innerHTML = '<p class="ofs-muted" style="margin:0"><span class="ofs-spinner"></span>Reading camera capture…</p>';

  const meta = await getMeta(cap && cap.metaFile);
  if (token !== state.renderToken) return;

  let mode = state.replayMode;
  if (mode === 'video' && !(cap && cap.videoFile)) mode = cap && cap.framesFile ? 'frames' : 'none';
  if (mode === 'frames' && !(cap && cap.framesFile)) mode = cap && cap.videoFile ? 'video' : 'none';
  if (mode === 'auto') mode = cap && cap.videoFile ? 'video' : cap && cap.framesFile ? 'frames' : 'none';

  if (mode === 'video') { showVideo(cap, shot, meta); return; }
  if (mode === 'frames') { showFrames(cap, shot, meta); return; }
  showNoReplay(cap);
}

function showNoReplay(cap) {
  const box = q('[data-role="replaybox"]');
  if (!box) return;
  let message;
  if (cap && cap.error === 'no_matching_camera_capture') {
    message = 'The camera did not capture this shot (<code>no_matching_camera_capture</code>). The radar data is still shown below.';
  } else if (cap && cap.error) {
    message = `The camera capture failed for this shot: <code>${esc(cap.error)}</code>.`;
  } else if (cap && cap.folder && !cap.dir) {
    message = `The camera folder <code>${esc(cap.folder)}</code> is no longer on this device.`;
  } else if (cap && cap.folder) {
    message = `The camera folder <code>${esc(cap.folder)}</code> has no <code>frames.npz</code> or <code>replay.mp4</code>.`;
  } else {
    message = 'No camera capture is linked to this shot.';
  }
  box.innerHTML = `<div class="ofs-notice">${message}</div>`;
}

function speedButtons() {
  return [1, 0.5, 0.25, 0.1].map((v) =>
    `<button type="button" class="ofs-btn${Math.abs(v - state.playerSpeed) < 1e-9 ? ' on' : ''}" data-speed="${v}">${v}×</button>`
  ).join('');
}

function controlsHtml(opts) {
  return `
    <div class="ofs-row ofs-transport">
      <button type="button" class="ofs-btn primary" data-act="toggle">${icon('play_arrow')}<span>Play</span></button>
      <button type="button" class="ofs-btn" data-act="prev" title="Previous frame">−1</button>
      <button type="button" class="ofs-btn" data-act="next" title="Next frame">+1</button>
      <button type="button" class="ofs-btn" data-act="impact"${opts.trigger == null ? ' disabled' : ''}>Impact</button>
      <button type="button" class="ofs-btn" data-act="restart" title="Restart">${icon('replay')}</button>
    </div>
    <div class="ofs-row ofs-seek">
      <input type="range" data-act="seek" min="0" max="${opts.max}" step="1" value="0" aria-label="Replay position">
      <span class="ofs-counter ofs-mono" data-role="counter"></span>
    </div>
    <div class="ofs-row ofs-speed">
      <span class="ofs-label">Speed</span>${speedButtons()}
    </div>
    <div class="ofs-row ofs-toggles">
      <button type="button" class="ofs-btn${state.loop ? ' on' : ''}" data-act="loop">Loop</button>
      <button type="button" class="ofs-btn${opts.mirror ? ' on' : ''}" data-act="mirror">Mirror</button>
      ${opts.stretch ? `<button type="button" class="ofs-btn${state.stretch ? ' on' : ''}" data-act="stretch">Contrast</button>` : ''}
      ${opts.altLabel ? `<button type="button" class="ofs-btn" data-act="alt">${opts.altLabel}</button>` : ''}
    </div>`;
}

function setToggleLabel(btn, playing) {
  btn.innerHTML = playing ? `${icon('pause')}<span>Pause</span>` : `${icon('play_arrow')}<span>Play</span>`;
}

function bindToggles(controls, handlers) {
  controls.querySelectorAll('[data-speed]').forEach((b) => b.addEventListener('click', () => {
    state.playerSpeed = Number(b.dataset.speed);
    controls.querySelectorAll('[data-speed]').forEach((x) => x.classList.toggle('on', x === b));
    handlers.speed(state.playerSpeed);
  }));
  const loop = controls.querySelector('[data-act="loop"]');
  loop.addEventListener('click', () => {
    state.loop = !state.loop;
    loop.classList.toggle('on', state.loop);
    if (handlers.loop) handlers.loop(state.loop);
  });
  const mirror = controls.querySelector('[data-act="mirror"]');
  mirror.addEventListener('click', () => {
    const on = !mirror.classList.contains('on');
    mirror.classList.toggle('on', on);
    state.mirror = on;
    handlers.mirror(on);
  });
  const stretch = controls.querySelector('[data-act="stretch"]');
  if (stretch) stretch.addEventListener('click', () => {
    state.stretch = !state.stretch;
    stretch.classList.toggle('on', state.stretch);
    handlers.stretch(state.stretch);
  });
  const alt = controls.querySelector('[data-act="alt"]');
  if (alt) alt.addEventListener('click', handlers.alt);
}

function showVideo(cap, shot, meta) {
  const box = q('[data-role="replaybox"]');
  if (!box) return;
  const info = replayInfo(shot, meta);
  const mirrored = !!state.mirror;
  box.innerHTML = '';
  box.classList.add('ofs-has-player');

  const wrap = document.createElement('div');
  wrap.className = 'ofs-media';
  const video = document.createElement('video');
  video.muted = true;
  video.loop = state.loop;
  video.playsInline = true;
  video.preload = 'auto';
  video.src = cap.videoFile.url;
  video.style.transform = orientationTransform(mirrored, info.rotate);
  wrap.appendChild(video);
  box.appendChild(wrap);

  const controls = document.createElement('div');
  controls.className = 'ofs-controls';
  controls.innerHTML = controlsHtml({
    trigger: info.trigger, max: 1000, mirror: mirrored, stretch: false,
    altLabel: cap.framesFile ? 'Frames' : ''
  });
  box.appendChild(controls);

  const metaLine = document.createElement('div');
  metaLine.className = 'ofs-player-meta';
  const srcFps = info.sourceFps ? `${fmt(info.sourceFps, 0)} fps source` : 'source fps unknown';
  const setMeta = () => {
    const dims = video.videoWidth ? `${video.videoWidth}×${video.videoHeight}` : 'video';
    metaLine.innerHTML = `<span>${dims}</span><span>${esc(srcFps)} · MP4 replay</span>`;
  };
  setMeta();
  box.appendChild(metaLine);

  video.playbackRate = state.playerSpeed;
  const toggle = controls.querySelector('[data-act="toggle"]');
  const seek = controls.querySelector('[data-act="seek"]');
  const counter = controls.querySelector('[data-role="counter"]');
  let scrubbing = false;

  const updateCounter = () => {
    const d = Number.isFinite(video.duration) ? video.duration : 0;
    counter.textContent = `${video.currentTime.toFixed(2)} s${d ? ' / ' + d.toFixed(2) + ' s' : ''}`;
  };
  const seekTo = (t) => {
    const d = Number.isFinite(video.duration) ? video.duration : 0;
    video.currentTime = clamp(t, 0, d || 0);
    updateCounter();
  };

  toggle.addEventListener('click', () => {
    if (video.paused) video.play().catch(() => {});
    else video.pause();
  });
  controls.querySelector('[data-act="restart"]').addEventListener('click', () => {
    seekTo(0);
    video.play().catch(() => {});
  });
  controls.querySelector('[data-act="prev"]').addEventListener('click', () => {
    video.pause();
    seekTo(video.currentTime - 1 / info.fps);
  });
  controls.querySelector('[data-act="next"]').addEventListener('click', () => {
    video.pause();
    seekTo(video.currentTime + 1 / info.fps);
  });
  controls.querySelector('[data-act="impact"]').addEventListener('click', () => {
    if (info.trigger == null) return;
    video.pause();
    seekTo(info.trigger / info.fps);
  });
  bindToggles(controls, {
    speed: (v) => { video.playbackRate = v; video.play().catch(() => {}); },
    loop: (on) => { video.loop = on; },
    mirror: (on) => { video.style.transform = orientationTransform(on, info.rotate); },
    alt: () => { state.replayMode = 'frames'; renderReplay(); }
  });

  seek.addEventListener('input', () => {
    scrubbing = true;
    const d = Number.isFinite(video.duration) ? video.duration : 0;
    video.pause();
    seekTo((Number(seek.value) / 1000) * d);
  });
  seek.addEventListener('change', () => { scrubbing = false; });

  video.addEventListener('play', () => setToggleLabel(toggle, true));
  video.addEventListener('pause', () => setToggleLabel(toggle, false));
  video.addEventListener('loadedmetadata', () => {
    setMeta();
    video.playbackRate = state.playerSpeed;
    updateCounter();
  });
  video.addEventListener('timeupdate', () => {
    updateCounter();
    if (!scrubbing && Number.isFinite(video.duration) && video.duration > 0) {
      seek.value = String(Math.round((video.currentTime / video.duration) * 1000));
    }
  });
  video.addEventListener('error', () => {
    if (cap.framesFile) {
      state.replayMode = 'frames';
      renderReplay();
      return;
    }
    box.innerHTML = '<div class="ofs-notice error">This screen could not play <code>replay.mp4</code> and the capture has no raw frames.</div>';
  });

  state.player = {
    toggle: () => toggle.click(),
    step: (dir) => { video.pause(); seekTo(video.currentTime + dir / info.fps); },
    pause: () => video.pause(),
    destroy: () => {
      video.pause();
      video.removeAttribute('src');
      try { video.load(); } catch { /* ignore */ }
    }
  };

  updateCounter();
  if (visible()) video.play().catch(() => setToggleLabel(toggle, false));
}

async function showFrames(cap, shot, meta) {
  const box = q('[data-role="replaybox"]');
  if (!box) return;
  const info = replayInfo(shot, meta);
  const token = state.renderToken;

  let frames;
  try {
    frames = await decodeNpz(cap.framesFile);
  } catch (err) {
    if (token !== state.renderToken) return;
    box.innerHTML = `<div class="ofs-notice error">Could not read <code>frames.npz</code>: ${esc(err && err.message ? err.message : err)}</div>`;
    return;
  }
  if (token !== state.renderToken) return;

  const { count, width, height, channels } = frames;
  if (!count || !width || !height) {
    box.innerHTML = '<div class="ofs-notice error">This capture has an unsupported frame shape.</div>';
    return;
  }
  let trigger = info.trigger == null ? null : clamp(info.trigger, 0, count - 1);
  if (trigger == null) {
    const pre = frames.arrays && frames.arrays.pre_trigger_count;
    if (pre && pre.data && pre.data.length) trigger = clamp(Number(pre.data[0]) - 1, 0, count - 1);
  }
  const mirrored = !!state.mirror;
  box.innerHTML = '';
  box.classList.add('ofs-has-player');

  const wrap = document.createElement('div');
  wrap.className = 'ofs-media';
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  canvas.style.aspectRatio = `${width} / ${height}`;
  canvas.style.transform = orientationTransform(mirrored, info.rotate);
  wrap.appendChild(canvas);
  box.appendChild(wrap);

  const controls = document.createElement('div');
  controls.className = 'ofs-controls';
  controls.innerHTML = controlsHtml({
    trigger, max: count - 1, mirror: mirrored, stretch: true,
    altLabel: cap.videoFile ? 'MP4' : ''
  });
  box.appendChild(controls);

  const metaLine = document.createElement('div');
  metaLine.className = 'ofs-player-meta';
  metaLine.innerHTML = `<span>${count} frames · ${width}×${height}</span><span>${info.sourceFps ? fmt(info.sourceFps, 0) + ' fps source' : 'source fps unknown'} · ${fmt(info.fps, 0)} fps playback${trigger != null ? ' · impact at frame ' + (trigger + 1) : ''}</span>`;
  box.appendChild(metaLine);

  const ctx = canvas.getContext('2d', { alpha: false });
  const image = ctx.createImageData(width, height);
  const pixels = width * height;
  const data = frames.data;
  const scale = frames.scale;
  const offset = frames.offset;
  const seek = controls.querySelector('[data-act="seek"]');
  const counter = controls.querySelector('[data-role="counter"]');
  const toggle = controls.querySelector('[data-act="toggle"]');
  const lut = buildLut(frames, trigger == null ? 0 : trigger);
  const identity = new Uint8Array(256);
  for (let i = 0; i < 256; i++) identity[i] = i;

  let index = 0;
  let raf = null;
  let last = 0;
  let acc = 0;
  let playing = false;

  function draw(i) {
    index = clamp(Math.round(i), 0, count - 1);
    const table = state.stretch ? lut : identity;
    const base = index * pixels * channels;
    const out = image.data;
    if (channels === 1) {
      for (let p = 0; p < pixels; p++) {
        const v = table[clamp(Math.round(data[base + p] * scale + offset), 0, 255)];
        const o = p * 4;
        out[o] = v; out[o + 1] = v; out[o + 2] = v; out[o + 3] = 255;
      }
    } else {
      for (let p = 0; p < pixels; p++) {
        const s = base + p * channels;
        const o = p * 4;
        out[o] = table[clamp(Math.round(data[s] * scale + offset), 0, 255)];
        out[o + 1] = table[clamp(Math.round(data[s + 1] * scale + offset), 0, 255)];
        out[o + 2] = table[clamp(Math.round(data[s + 2] * scale + offset), 0, 255)];
        out[o + 3] = 255;
      }
    }
    ctx.putImageData(image, 0, 0);
    seek.value = String(index);
    counter.textContent = `${index + 1} / ${count}${trigger != null && index === trigger ? ' · IMPACT' : ''}`;
  }

  function setPlaying(value) {
    if (playing === value) return;
    playing = value;
    setToggleLabel(toggle, playing);
    if (playing) {
      if (index >= count - 1 && !state.loop) index = 0;
      last = 0; acc = 0;
      raf = requestAnimationFrame(tick);
    } else if (raf) {
      cancelAnimationFrame(raf); raf = null;
    }
  }

  function tick(now) {
    if (!playing) return;
    if (!last) last = now;
    acc += now - last;
    last = now;
    const interval = 1000 / Math.max(1, info.fps * (state.playerSpeed || 1));
    while (acc >= interval) {
      acc -= interval;
      if (index >= count - 1) {
        if (state.loop) { index = -1; } else { draw(count - 1); setPlaying(false); return; }
      }
      index++;
      draw(index);
    }
    raf = requestAnimationFrame(tick);
  }

  toggle.addEventListener('click', () => setPlaying(!playing));
  controls.querySelector('[data-act="restart"]').addEventListener('click', () => { draw(0); if (!playing) setPlaying(true); });
  controls.querySelector('[data-act="prev"]').addEventListener('click', () => { setPlaying(false); draw(index - 1); });
  controls.querySelector('[data-act="next"]').addEventListener('click', () => { setPlaying(false); draw(index + 1); });
  controls.querySelector('[data-act="impact"]').addEventListener('click', () => {
    if (trigger == null) return;
    setPlaying(false);
    draw(trigger);
  });
  seek.addEventListener('input', () => { setPlaying(false); draw(Number(seek.value)); });
  bindToggles(controls, {
    speed: () => { if (!playing) setPlaying(true); },
    mirror: (on) => { canvas.style.transform = orientationTransform(on, info.rotate); },
    stretch: () => draw(index),
    alt: () => { state.replayMode = 'video'; renderReplay(); }
  });

  state.player = {
    toggle: () => setPlaying(!playing),
    step: (dir) => { setPlaying(false); draw(index + dir); },
    pause: () => setPlaying(false),
    destroy: () => {
      playing = false;
      if (raf) { cancelAnimationFrame(raf); raf = null; }
    }
  };

  draw(trigger == null ? 0 : trigger);
}

function orientationTransform(mirror, rotate) {
  const sx = mirror ? -1 : 1;
  const sy = rotate ? -1 : 1;
  return sx < 0 || sy < 0 ? `scale(${sx},${sy})` : '';
}

function stopPlayer() {
  if (state.player) {
    try { state.player.destroy(); } catch { /* ignore */ }
    state.player = null;
  }
}

/* ------------------------------------------------------------------ *
 * NPZ / NPY / ZIP decoding (no third-party library, works offline)
 * ------------------------------------------------------------------ */
async function decodeNpz(file) {
  if (state.npz && state.npz.key === file.path) return state.npz.data;

  // Older WebKit builds have no DecompressionStream; the manager then
  // sends an uncompressed copy of the archive instead.
  const url = typeof DecompressionStream === 'undefined'
    ? '/of-sessions/npz?path=' + encodeURIComponent(file.path)
    : file.url;
  const response = await fetch(url);
  if (!response.ok) throw new Error('HTTP ' + response.status);
  const bytes = new Uint8Array(await response.arrayBuffer());
  const entries = await readZip(bytes);
  const arrays = {};
  for (const [name, entry] of entries) {
    if (!/\.npy$/i.test(name)) continue;
    try {
      arrays[name.slice(0, -4)] = parseNpy(entry.data);
    } catch (err) {
      console.warn('Could not parse ' + name, err);
    }
  }

  const array = findFrameArray(arrays);
  if (!array) {
    throw new Error('No 3D frame array found (arrays: ' + Object.keys(arrays).join(', ') + ')');
  }
  const result = Object.assign({ arrays }, normalizeFrames(array));
  state.npz = { key: file.path, data: result };
  return result;
}

async function readZip(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const u16 = (o) => view.getUint16(o, true);
  const u32 = (o) => view.getUint32(o, true);
  let eocd = -1;
  const floor = Math.max(0, bytes.length - 65557);
  for (let i = bytes.length - 22; i >= floor; i--) {
    if (u32(i) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error('Not a valid .npz/ZIP archive');
  const count = u16(eocd + 10);
  let offset = u32(eocd + 16);
  if (offset + 4 > bytes.length || count === 0) throw new Error('Empty ZIP archive');

  const entries = new Map();
  for (let n = 0; n < count; n++) {
    if (offset + 46 > bytes.length) throw new Error('Truncated ZIP directory');
    if (u32(offset) !== 0x02014b50) throw new Error('Invalid ZIP directory entry');
    const method = u16(offset + 10);
    const compressedSize = u32(offset + 20);
    const nameLength = u16(offset + 28);
    const extraLength = u16(offset + 30);
    const commentLength = u16(offset + 32);
    const localOffset = u32(offset + 42);
    const name = new TextDecoder().decode(bytes.subarray(offset + 46, offset + 46 + nameLength));
    const localNameLength = u16(localOffset + 26);
    const localExtraLength = u16(localOffset + 28);
    const dataStart = localOffset + 30 + localNameLength + localExtraLength;
    let data = bytes.subarray(dataStart, dataStart + compressedSize);
    if (method === 8) data = await inflateRaw(data);
    else if (method !== 0) throw new Error('Unsupported ZIP compression method ' + method);
    entries.set(name, { data });
    offset += 46 + nameLength + extraLength + commentLength;
  }
  return entries;
}

async function inflateRaw(data) {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('This browser cannot decompress deflated NPZ data');
  }
  const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

function parseNpy(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes.length < 10 || view.getUint8(0) !== 0x93) throw new Error('Invalid NPY array');
  const major = view.getUint8(6);
  const headerLength = major >= 2 ? view.getUint32(8, true) : view.getUint16(8, true);
  const headerStart = major >= 2 ? 12 : 10;
  if (headerStart + headerLength > bytes.length) throw new Error('Truncated NPY header');
  const header = new TextDecoder().decode(bytes.subarray(headerStart, headerStart + headerLength));

  const descr = (header.match(/'descr'\s*:\s*'([^']+)'/) || [])[1];
  if (!descr) throw new Error('Unsupported NPY header');
  const fortran = /'fortran_order'\s*:\s*True/.test(header);
  const shapeText = (header.match(/'shape'\s*:\s*\(([^)]*)\)/) || [])[1] || '';
  const shape = shapeText.split(',').map((x) => parseInt(x.trim(), 10)).filter(Number.isFinite);
  const raw = bytes.subarray(headerStart + headerLength);

  const code = descr.replace(/^[<>=|]/, '');
  const bigEndian = descr[0] === '>';
  const specs = {
    u1: [Uint8Array, 1], i1: [Int8Array, 1],
    u2: [Uint16Array, 2], i2: [Int16Array, 2],
    u4: [Uint32Array, 4], i4: [Int32Array, 4],
    i8: [BigInt64Array, 8],
    f4: [Float32Array, 4], f8: [Float64Array, 8]
  };
  const spec = specs[code];
  if (!spec) throw new Error('Unsupported NPY dtype: ' + descr);
  const Ctor = spec[0], size = spec[1];
  const count = Math.floor(raw.byteLength / size);
  let data;

  if (code === 'u1' || code === 'i1') {
    data = new Ctor(raw.buffer, raw.byteOffset, count);
  } else {
    const copy = new Uint8Array(count * size);
    copy.set(raw.subarray(0, count * size));
    if (!bigEndian) {
      data = new Ctor(copy.buffer);
    } else {
      const src = new DataView(copy.buffer);
      data = new Ctor(count);
      for (let i = 0; i < count; i++) {
        const o = i * size;
        if (code === 'u2') data[i] = src.getUint16(o, false);
        else if (code === 'i2') data[i] = src.getInt16(o, false);
        else if (code === 'u4') data[i] = src.getUint32(o, false);
        else if (code === 'i4') data[i] = src.getInt32(o, false);
        else if (code === 'i8') data[i] = src.getBigInt64(o, false);
        else if (code === 'f4') data[i] = src.getFloat32(o, false);
        else data[i] = src.getFloat64(o, false);
      }
    }
  }
  return { shape, data, fortran, code };
}

function findFrameArray(arrays) {
  const isFrames = (a) => a && Array.isArray(a.shape) && a.shape.length >= 3;
  for (const name of ['frames', 'images', 'frames_gray', 'video']) {
    if (isFrames(arrays[name])) return arrays[name];
  }
  for (const value of Object.values(arrays)) {
    if (isFrames(value)) return value;
  }
  return null;
}

function normalizeFrames(array) {
  const shape = array.shape.slice();
  if (shape.length < 3) throw new Error('Frame array must have at least 3 dimensions');
  const color = shape.length >= 4;
  let channels = color ? shape[shape.length - 1] : 1;
  if (color && channels !== 3 && channels !== 4) channels = 3;
  const count = shape[0];
  const height = shape[1];
  const width = shape[2];
  if (!count || !width || !height) throw new Error('Frame array has a zero dimension');
  const expected = count * height * width * channels;
  let data = array.data;
  if (array.fortran) data = toCArray(data, [count, height, width].concat(color ? [channels] : []), array.data.constructor);

  let scale = 1;
  let offset = 0;
  if (array.code === 'u2') {
    let max = 0;
    for (let i = 0; i < data.length; i += 997) max = Math.max(max, data[i]);
    scale = max > 255 ? 1 / 257 : 1;
  } else if (array.code === 'i2') {
    scale = 1 / 128; offset = 128;
  } else if (array.code === 'i4') {
    scale = 1 / 8388608; offset = 128;
  } else if (array.code === 'f4' || array.code === 'f8') {
    let max = 0;
    for (let i = 0; i < data.length; i += 997) max = Math.max(max, data[i]);
    scale = max <= 1.5 ? 255 : 1;
  }
  if (data.length < expected) throw new Error('Frame data is shorter than its shape');

  return { count, width, height, channels, data, scale, offset };
}

function toCArray(source, shape, Ctor) {
  const [d0, d1, d2, d3] = shape;
  const out = new Ctor(source.length);
  let k = 0;
  if (shape.length === 3) {
    for (let t = 0; t < d0; t++)
      for (let y = 0; y < d1; y++)
        for (let x = 0; x < d2; x++)
          out[k++] = source[t + d0 * (y + d1 * x)];
  } else {
    for (let t = 0; t < d0; t++)
      for (let y = 0; y < d1; y++)
        for (let x = 0; x < d2; x++)
          for (let c = 0; c < d3; c++)
            out[k++] = source[t + d0 * (y + d1 * (x + d2 * c))];
  }
  return out;
}

function buildLut(frames, frameIndex) {
  const hist = new Uint32Array(256);
  const { data, width, height, channels, scale, offset, count } = frames;
  const frame = clamp(frameIndex, 0, count - 1);
  const total = width * height;
  const base = frame * total * channels;
  const step = Math.max(1, Math.floor(total / 24000));
  let samples = 0;
  for (let p = 0; p < total; p += step) {
    const o = base + p * channels;
    let v;
    if (channels === 1) v = data[o] * scale + offset;
    else v = (data[o] * scale + offset) * 0.299 + (data[o + 1] * scale + offset) * 0.587 + (data[o + 2] * scale + offset) * 0.114;
    hist[clamp(Math.round(v), 0, 255)]++;
    samples++;
  }
  let lo = 0, hi = 255, acc = 0;
  const lowTarget = samples * 0.01, highTarget = samples * 0.99;
  for (let i = 0; i < 256; i++) { acc += hist[i]; if (acc >= lowTarget) { lo = i; break; } }
  acc = 0;
  for (let i = 0; i < 256; i++) { acc += hist[i]; if (acc >= highTarget) { hi = i; break; } }
  if (hi <= lo + 1) { lo = 0; hi = 255; }
  const lut = new Uint8Array(256);
  for (let i = 0; i < 256; i++) lut[i] = clamp(Math.round((i - lo) * 255 / (hi - lo)), 0, 255);
  return lut;
}

/* ------------------------------------------------------------------ *
 * Shot details
 * ------------------------------------------------------------------ */
function drawDetails() {
  const box = q('[data-role="shotdetail"]');
  const session = state.active;
  const shot = state.shot;
  if (!box) return;
  const title = q('[data-role="detailtitle"]');
  const hint = q('[data-role="detailhint"]');
  if (!shot || !session) {
    if (title) title.textContent = 'Shot details';
    if (hint) hint.textContent = '';
    box.innerHTML = '<p class="ofs-muted" style="margin:0">Select a shot from the table or trend chart.</p>';
    return;
  }

  const cap = captureFor(session, shot);
  const cr = shot.camera_replay || {};
  const pipeline = shot.pipeline_ms || {};
  if (title) title.textContent = `Shot #${shot.shot_number == null ? '—' : shot.shot_number} details`;
  if (hint) hint.textContent = '';

  const value = (v, digits = 1, unit = '') => {
    const n = num(v);
    return Number.isFinite(n) ? `${n.toFixed(digits)}${unit ? ' ' + unit : ''}` : '—';
  };
  const text = (v) => (v == null || v === '' ? '—' : esc(v));
  const range = Array.isArray(shot.carry_range) && shot.carry_range.length === 2
    ? `${fmt(shot.carry_range[0], 1)}–${fmt(shot.carry_range[1], 1)} yd` : '—';
  const impactDate = finite(shot.impact_timestamp) ? new Date(shot.impact_timestamp * 1000) : dateOf(shot.timestamp);
  const kv = (label, val) => `<div class="ofs-kv"><span>${esc(label)}</span><b>${val}</b></div>`;
  const pipelineRow = (key, label) => (pipeline && pipeline[key] != null ? kv(label, value(pipeline[key], 0, 'ms')) : '');
  const captureKind = cap && cap.videoFile ? 'replay.mp4' : cap && cap.framesFile ? 'frames.npz' : (cap && cap.error ? cap.error : 'not found');

  box.innerHTML = `
    <div class="ofs-detail-grid">
      <section>
        <h3>Ball &amp; club</h3>
        ${kv('Ball speed', value(shot.ball_speed_mph, 1, 'mph'))}
        ${kv('Unfiltered ball', value(shot.ball_speed_raw_mph, 1, 'mph'))}
        ${kv('Club speed', value(shot.club_speed_mph, 1, 'mph'))}
        ${kv('Smash factor', value(shot.smash_factor, 2))}
        ${kv('Club', text(shot.club))}
        ${kv('Profile', text(shot.profile_name))}
      </section>
      <section>
        <h3>Launch</h3>
        ${kv('Vertical', value(shot.launch_angle_vertical, 1, '°'))}
        ${kv('Horizontal', value(shot.launch_angle_horizontal, 1, '°'))}
        ${kv('Vertical confidence', value(shot.launch_angle_vertical_confidence, 2))}
        ${kv('Horizontal confidence', value(shot.launch_angle_horizontal_confidence, 2))}
        ${kv('Landing angle', value(shot.landing_angle_deg, 1, '°'))}
        ${kv('Angle source', text(shot.angle_source || shot.launch_angle_vertical_source))}
      </section>
      <section>
        <h3>Spin</h3>
        ${kv('Spin', value(shot.spin_rpm, 0, 'rpm'))}
        ${kv('Source', text(shot.spin_source))}
        ${kv('Method', text(shot.spin_method))}
        ${kv('Confidence', value(shot.spin_confidence, 2))}
        ${kv('Quality', text(shot.spin_quality))}
        ${kv('Axis', value(shot.spin_axis_deg, 1, '°'))}
      </section>
      <section>
        <h3>Carry</h3>
        ${kv('Estimated carry', value(shot.estimated_carry_yards, 1, 'yd'))}
        ${kv('Carry range', range)}
        ${kv('Spin-adjusted carry', shot.carry_spin_adjusted == null ? '—' : value(shot.carry_spin_adjusted, 1, 'yd'))}
        ${kv('Descent angle', value(shot.descent_angle_deg, 1, '°'))}
        ${kv('Peak magnitude', value(shot.peak_magnitude, 0))}
        ${kv('Readings', value(shot.readings_count, 0))}
      </section>
      <section>
        <h3>Timing</h3>
        ${kv('Impact time', esc(impactDate ? impactDate.toLocaleString() : '—'))}
        ${pipelineRow('iwr6843', 'Radar pipeline')}
        ${pipelineRow('camera_capture', 'Camera capture')}
        ${pipelineRow('camera_analysis', 'Camera analysis')}
        ${kv('IWR horizontal', value(shot.iwr6843_horizontal_deg, 1, '°'))}
        ${kv('IWR confidence', value(shot.iwr6843_horizontal_confidence, 2))}
      </section>
      <section>
        <h3>Camera capture</h3>
        ${kv('Folder', cap && cap.folder ? `<span class="ofs-mono">${esc(cap.folder)}</span>` : '—')}
        ${kv('Frames', value(cr.frame_count, 0))}
        ${kv('Trigger frame', value(cr.trigger_frame, 0))}
        ${kv('Playback fps', value(cr.playback_fps, 0))}
        ${kv('Replay file', esc(captureKind))}
        ${kv('Mirrored', cr.display_mirror_horizontal == null ? '—' : (cr.display_mirror_horizontal ? 'yes' : 'no'))}
      </section>
    </div>
    <details class="ofs-raw">
      <summary>Raw shot JSON</summary>
      <pre class="ofs-mono">${esc(JSON.stringify(shot, null, 2))}</pre>
    </details>`;
}

/* ------------------------------------------------------------------ *
 * Keyboard and lifecycle
 * ------------------------------------------------------------------ */
document.addEventListener('keydown', (ev) => {
  if (!visible()) return;
  const tag = (ev.target && ev.target.tagName ? ev.target.tagName : '').toLowerCase();
  if (tag === 'input' || tag === 'select' || tag === 'textarea' || tag === 'button' || tag === 'a') return;
  const player = state.player;
  if (!player) return;
  if (ev.code === 'Space') { ev.preventDefault(); player.toggle(); }
  else if (ev.code === 'ArrowLeft') { ev.preventDefault(); player.step(-1); }
  else if (ev.code === 'ArrowRight') { ev.preventDefault(); player.step(1); }
  else if (ev.code === 'ArrowUp') { ev.preventDefault(); stepShot(-1); }
  else if (ev.code === 'ArrowDown') { ev.preventDefault(); stepShot(1); }
});

// The chart reads the theme's colours when it draws, so redraw it
// when the light/dark switch flips the body class.
new MutationObserver(() => { if (visible()) drawChart(); })
  .observe(document.body, { attributes: true, attributeFilter: ['class'] });

window.OFSessions = {
  state,
  // Called whenever the Sessions tab is shown.
  show() {
    const root = document.getElementById('of-sessions-root');
    if (!root) return;
    if (state.root !== root || !root.querySelector('.ofs')) {
      state.root = root;
      skeleton();
      if (state.loaded) {
        renderSessions();
        if (state.active) {
          setView('session');
          renderSession();
          if (state.shot) selectShot(state.shot);
        }
      }
    }
    refresh();
    requestAnimationFrame(() => drawChart());
  },
  // Called when another tab is shown: nothing plays off screen.
  hide() {
    if (state.player && state.player.pause) state.player.pause();
  },
  refresh
};
})();
"""
