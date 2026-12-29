"""HTTP routes: shutdown, kiosk reopen, sessions, diagnostics."""

import asyncio
import os
import signal
import threading
import time
from time import sleep

from fastapi import Request
from nicegui import app

from . import birdy, main, openflight, sessions_viewer, shared
from .paths import APP_STAMP, APP_VERSION
from .config import settings
from .logs import _log_diag, log


@app.post("/of-shutdown")
def of_shutdown():
    """Stop the Control Center when the browser kiosk exits.

    The close button calls this from JS in headless builds (where
    there is no native window to destroy). Closing the kiosk browser
    is the whole job: the watcher in launch_kiosk_browser() notices
    the browser dying and shuts the server down. Without a tracked
    browser (no display, or the page opened elsewhere), the server
    stops itself after a short grace period.
    """

    log("Shutdown requested; closing.")

    pid = main.kiosk_browser_pid

    if pid is not None and main._pid_alive(pid):
        # Closing the kiosk window - spawned or attached across a
        # self-update - is the whole job: the watcher notices the
        # browser dying and shuts the server down.
        closing = threading.Thread(
            target=os.kill,
            args=(pid, signal.SIGTERM),
            daemon=True,
        )
        closing.start()

        return {"ok": True}

    def stop():
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=stop, daemon=True).start()

    return {"ok": True}

@app.post("/of-kiosk-reopen")
def of_kiosk_reopen():
    """Bring a parked Control Center window back early.

    A second launch (desktop icon) while OpenFlight runs finds the
    port taken and calls this, so the icon still opens the manager
    instead of doing nothing until OpenFlight exits.
    """

    return {"reopened": main.unpark_kiosk_browser()}

# ============================================================
# Birdy pictures
# ============================================================
#
# Passed on rather than loaded from the Birdy by the page, because a
# browser won't let a page measure a picture from another address, and
# the light and focus checks do.

def _birdy_picture(path):
    from fastapi import HTTPException
    from fastapi.responses import Response

    target = birdy.address()

    if not target:
        raise HTTPException(status_code=404)

    try:
        body = birdy.picture(target, path)
    except birdy.BirdyError:
        raise HTTPException(status_code=503)

    return Response(body, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})

@app.get("/of-birdy/frame.jpg")
def of_birdy_frame():
    """The Birdy's live picture. Wakes its camera."""

    return _birdy_picture("/frame.jpg")

@app.get("/of-birdy/strobe.jpg")
def of_birdy_strobe(putt: int):
    """The ball's positions through one putt."""

    return _birdy_picture(f"/strobe.jpg?{putt}")

# ============================================================
# Session viewer routes (read-only)
# ============================================================

def _sessions_root():
    return sessions_viewer.sessions_root(
        (settings.get("flags") or {}).get("log_dir")
    )

@app.get("/of-sessions/index")
def of_sessions_index():
    """Session logs and camera folders for the Sessions tab."""

    return sessions_viewer.build_index(_sessions_root())

@app.get("/of-sessions/file")
def of_sessions_file(path: str = ""):
    """One session log or capture file, never anything else."""

    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    target = sessions_viewer.resolve_file(_sessions_root(), path)

    if target is None:
        raise HTTPException(status_code=404)

    return FileResponse(target, headers={"Cache-Control": "no-cache"})

@app.post("/of-sessions/delete")
async def of_sessions_delete(request: Request):
    """Delete one session log and its camera captures (Sessions tab)."""

    from fastapi import HTTPException

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Bad request")

    log_path = str(body.get("path") or "")
    captures = [str(item) for item in (body.get("captures") or [])][:500]
    root = _sessions_root()

    target = (root / log_path) if log_path else None

    # The newest log may still be open for writing while OpenFlight runs.
    if openflight.is_running() and target is not None:
        try:
            if time.time() - target.stat().st_mtime < 600:
                raise HTTPException(
                    status_code=409,
                    detail="OpenFlight is running and may still be writing "
                    "this session. Stop it first.",
                )
        except OSError:
            pass

    try:
        _deleted, removed, skipped = await asyncio.to_thread(
            sessions_viewer.delete_session, root, log_path, captures,
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except OSError as error:
        log(f"Session delete failed ({log_path}): {error}")
        raise HTTPException(status_code=500, detail="Delete failed. Check logs.")

    log(
        f"Session deleted: {log_path} ({removed} captures"
        + (f", skipped {len(skipped)}" if skipped else "") + ")"
    )

    return {"deleted": True, "captures": removed, "skipped": skipped}

@app.get("/of-sessions/npz")
def of_sessions_npz(path: str = ""):
    """An uncompressed copy of a frames.npz for older WebKit."""

    from fastapi import HTTPException
    from fastapi.responses import Response

    target = sessions_viewer.resolve_file(_sessions_root(), path)

    if target is None or target.suffix.lower() != ".npz":
        raise HTTPException(status_code=404)

    try:
        data = sessions_viewer.stored_npz(target)
    except Exception:
        raise HTTPException(status_code=422)

    return Response(data, media_type="application/zip")

@app.get("/of-version")
def of_version():
    """Identity of this build for the version-guarded page reload."""

    return {"version": APP_VERSION or APP_STAMP}

@app.get("/of-diag")
def ofh_scroll_diagnostics(coarse: str = "", type: str = "",
                           native: str = "", ua: str = ""):
    """Receive the kiosk browser's pointer/touch probe via JS."""

    if not shared.native_window_seen:
        # First UI connection of any kind — GTK's native window,
        # QtWebEngine, or a browser tab — means the app rendered.
        # Only a run where nothing ever connects is a failure.
        shared.native_window_seen = True
        log("Native window connected")

    _log_diag(
        "scroll diagnostics: coarse-pointer="
        f"{coarse}, first-pointer={type or 'none'}, "
        f"touchstart-supported={native}, engine={ua}"
    )

    return {"ok": True}
