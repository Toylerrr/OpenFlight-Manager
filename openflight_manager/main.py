"""Process startup: window or kiosk browser, then ui.run."""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic, sleep

from nicegui import ui

from . import config, execution, page, profiles, self_update, shared
from .paths import APP_STAMP, LOGO_FILE, ROOT
from .config import settings
from .logs import log

# routes is imported for its side effect: its @app.get / @app.post
# decorators register the HTTP endpoints (sessions, shutdown, kiosk
# reopen, diagnostics) when the module loads. Nothing else imports
# it, so this line is what keeps those endpoints alive.
from . import routes

HTTP_ROUTES = routes


# ============================================================
# Main
# ============================================================

def kill_window_processes():
    """Terminate the spawned native-window child before a hard exit.

    The window process runs daemon-style, so a normal interpreter
    teardown terminates it — but the hard exits in main() skip that
    cleanup, and os._exit would leave the child alive. An orphaned
    child is exactly what keeps running in the background when
    startup fails: it loops waiting for the server port, or inherits
    the terminal after its parent is gone.
    """

    if not sys.platform.startswith("linux"):
        return

    targets = []

    for entry in Path("/proc/self/task").glob("*/children"):
        try:
            child_pids = [int(pid) for pid in entry.read_text().split()]
        except OSError:
            continue

        for pid in child_pids:
            try:
                text = Path(f"/proc/{pid}/cmdline").read_bytes().decode(
                    errors="replace")
            except OSError:
                continue

            # Multiprocessing spawn children (--multiprocessing-fork)
            # are the window process; the resource tracker matters
            # for the execv restart, which replaces the image before
            # atexit can tell the tracker to finish up.
            if ("multiprocessing-fork" in text
                    or "spawn_main" in text
                    or "resource_tracker" in text):
                targets.append(pid)

    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    deadline = monotonic() + 1.0

    for pid in targets:
        while monotonic() < deadline:
            try:
                os.kill(pid, 0)

            except OSError:  # gone
                break

            sleep(0.1)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

def gui_backend_available():
    """Whether a pywebview backend can load in this interpreter.

    The same two families pywebview itself probes: GTK (PyGObject —
    available when app.py runs from source on the Pi) and Qt (qtpy
    with a Qt binding — available when one is pip-installed or
    bundled). A frozen build without either has no window to open;
    main() then serves the UI headless instead of failing, like the
    released binaries always did.
    """

    import importlib

    for name in ("gi", "qtpy"):
        try:
            importlib.import_module(name)

        except ImportError:
            continue

        return True

    return False

# Browser process PID tracked by the kiosk watcher, used by
# /of-shutdown to close the window the app owns (spawned or
# attached across a self-update restart).
kiosk_browser_pid = None

# Parking: while OpenFlight runs, its own kiosk owns the screen and
# needs the memory (radar, camera). The manager's browser is then
# closed outright, freeing a few hundred MB, and reopened when
# OpenFlight exits. The server keeps running meanwhile, so it still
# logs OpenFlight's output and notices the exit.
#
# States: "open" (normal), "parking" (browser told to close),
# "parked" (closed, waiting), "reopen" (OpenFlight gone, respawn).
# The watcher only shuts the manager down when the browser closes
# in the "open" state, i.e. when the operator closed it.
kiosk_state = {"mode": "open"}
kiosk_condition = threading.Condition()

# Seconds to wait after starting OpenFlight before closing the
# manager's browser, so OpenFlight's kiosk is on screen first and
# a launch that fails at once never closes anything.
KIOSK_PARK_DELAY = 5.0

def park_kiosk_browser(proc):
    """Close the manager's kiosk browser while proc (OpenFlight) runs.

    Only applies to the chromium kiosk of headless builds; native
    windows keep the minimize/restore behaviour.
    """

    if proc.poll() is not None or shared.process is not proc:
        return

    with kiosk_condition:
        pid = kiosk_browser_pid

        if (kiosk_state["mode"] != "open" or pid is None
                or not _pid_alive(pid)):
            return

        kiosk_state["mode"] = "parking"

    log("Closing the Control Center window while OpenFlight runs "
        "to free memory; it reopens when OpenFlight exits.")

    try:
        os.kill(pid, signal.SIGTERM)

    except OSError as error:
        log(f"Could not close the Control Center window: {error}")

        with kiosk_condition:
            if kiosk_state["mode"] == "parking":
                kiosk_state["mode"] = "open"

def schedule_kiosk_park(proc):
    """Park the kiosk browser once OpenFlight has had time to show."""

    if kiosk_browser_pid is None:
        return

    timer = threading.Timer(KIOSK_PARK_DELAY, park_kiosk_browser,
                            args=(proc,))
    timer.daemon = True
    timer.start()

def unpark_kiosk_browser():
    """Reopen the manager's kiosk browser if it was parked."""

    with kiosk_condition:
        if kiosk_state["mode"] in ("parking", "parked"):
            kiosk_state["mode"] = "reopen"
            kiosk_condition.notify_all()

            return True

    return False

def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def _find_running_kiosk(port):
    """PID of a chromium already running this app's kiosk, or None.

    Match on the URL alone, not the "--kiosk" flag: the flag list
    may carry other options between --kiosk and the address (the
    keyring/first-run flags do), and pgrep would also swallow a
    leading "--kiosk" as its own option flag.
    """

    url = f"http://127.0.0.1:{port}"

    try:
        probe = subprocess.run(
            ["pgrep", "-f", url],
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return None

    pids = probe.stdout.split()

    return int(pids[0]) if pids else None

def launch_kiosk_browser(port):
    """Open the UI in the rig's own chromium kiosk (headless builds).

    A frozen binary has no window of its own, but the rig already
    runs OpenFlight's UI in a chromium kiosk the same way. Wait for
    the server to accept connections, open chromium fullscreen, and
    shut the manager down when the browser is closed — so the rig
    is never left with a background server after the operator is
    done. Skipped entirely when there is no display or no chromium;
    the app then behaves as a plain headless server.
    """

    browser = (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("x-www-browser")
    )

    if os.environ.get("DISPLAY", "").strip() == "" or browser is None:
        return

    def run():
        deadline = monotonic() + 30

        while monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), 0.5):
                    break

            except OSError:
                sleep(0.1)
        else:
            return

        global kiosk_browser_pid

        # A leftover kiosk can still be alive across a self-update
        # restart — or hold an error page from an F5 pressed during
        # the server swap, whose dead page has no poller to recover.
        # Chromium allows one instance per profile, so the previous
        # window is replaced: terminate it, then spawn a fresh kiosk
        # so the screen never keeps a dead page and the watcher
        # always owns the browser.
        leftover = _find_running_kiosk(port)

        if leftover:
            log(f"Replacing the previous kiosk browser (PID {leftover}).")

            try:
                os.kill(leftover, signal.SIGTERM)
            except OSError:
                pass

            grace = monotonic() + 5

            while monotonic() < grace and _pid_alive(leftover):
                sleep(0.25)

        # --password-store=basic: keep chromium out of the GNOME
        # keyring, whose unlock prompt otherwise blocks the kiosk
        # (the manager stores nothing secret). --no-first-run skips
        # the welcome page on fresh rigs. --user-data-dir: a profile
        # of its own, so this is a separate chromium from
        # OpenFlight's kiosk. With a shared profile, one chromium
        # hosts both windows, and closing the manager's while
        # OpenFlight runs (parking) would take OpenFlight's down too.
        profile = ROOT / "kiosk-profile"

        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        command = [
            browser,
            "--kiosk",
            "--password-store=basic",
            "--no-first-run",
            f"--user-data-dir={profile}",
            f"http://127.0.0.1:{port}",
        ]

        while True:
            try:
                browser_proc = subprocess.Popen(
                    command,
                    env=execution.child_environment(),
                )

            except Exception as error:
                log(f"Could not open the kiosk browser: {error}")
                return

            kiosk_browser_pid = browser_proc.pid

            log(f"Kiosk browser opened (PID {browser_proc.pid}).")

            browser_proc.wait()

            with kiosk_condition:
                if kiosk_state["mode"] == "parking":
                    kiosk_state["mode"] = "parked"

                if kiosk_state["mode"] == "parked":
                    kiosk_browser_pid = None
                    log("Kiosk browser parked while OpenFlight runs.")

                    kiosk_condition.wait_for(
                        lambda: kiosk_state["mode"] == "reopen"
                    )

                reopen = kiosk_state["mode"] == "reopen"
                kiosk_state["mode"] = "open"

            if reopen:
                log("Reopening the kiosk browser.")
                continue

            break

        log("Kiosk browser closed; shutting down.")
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=run, daemon=True).start()

# Where onefile builds unpack themselves: /var/tmp since builds
# pass --runtime-tmpdir /var/tmp (disk, not RAM), /tmp before that.
# Both are swept so dirs left by older builds still get cleaned.
EXTRACTION_PARENTS = (Path("/var/tmp"), Path("/tmp"))

def cleanup_stale_extracted_bundles():
    """Delete _MEI extraction dirs orphaned by self-updates.

    Replacing the running image skips PyInstaller's normal temp-dir
    cleanup, so every update would leave its whole extracted Python
    (~130 MB, in RAM where /tmp is a tmpfs) behind. A dir is ours
    and orphaned only if it carries this app's version marker and
    no running process still has _MEIPASS2 pointed at it.
    """

    ours = str(getattr(sys, "_MEIPASS", "") or "")

    referenced = set()

    try:
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                environment = (entry / "environ").read_bytes()
            except OSError:
                continue

            for item in environment.split(b"\0"):
                if item.startswith(b"_MEIPASS2="):
                    referenced.add(
                        item[10:].decode(errors="replace")
                    )

    except Exception as error:
        log(f"Extraction cleanup skipped: {error}")
        return

    candidates = [
        directory
        for parent in EXTRACTION_PARENTS
        for directory in parent.glob("_MEI*")
    ]

    for directory in candidates:
        if str(directory) == ours or str(directory) in referenced:
            continue

        if not (directory / "build_version.txt").exists():
            continue

        try:
            shutil.rmtree(directory)
            log(f"Removed stale extraction dir {directory}.")
        except OSError:
            pass

def _ask_running_manager_to_reopen(port):
    """True if a manager on port reopened its parked window."""

    import urllib.request

    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/of-kiosk-reopen",
        data=b"",
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return bool(json.load(response).get("reopened"))

    except Exception:
        return False

def main():
    log(f"Control Center build {APP_STAMP}")

    if config.settings_recovery_note:
        log(config.settings_recovery_note)

    # A new manager build that reached this point has started:
    # finish (or roll back the bookkeeping of) a pending update.
    self_update.note_update_startup()

    try:
        port = int(settings["web_port"])

        if not 1 <= port <= 65535:
            raise ValueError(port)

    except (TypeError, ValueError):
        log(f"Invalid web port in settings: "
            f"{settings['web_port']!r}. Using 8081.")

        port = 8081

    host = "127.0.0.1"

    # ui.run() spawns the native-window child before uvicorn binds, so
    # discovering the bind failure only after that spawn would leave
    # the child looping forever on `wait for the port to open` and keep
    # running in the background. Probe the bind here and leave cleanly
    # without spawning anything.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        probe.bind((host, port))

    except OSError as error:
        # Usually a manager that is already running. If it parked
        # its window while OpenFlight runs, ask it to reopen, so
        # the launcher icon still brings the manager up.
        if _ask_running_manager_to_reopen(port):
            log(f"Port {port} is in use by a running manager; asked "
                "it to reopen its window. Closing.")
            os._exit(0)

        log(f"Port {port} is already in use; closing. ({error})")
        os._exit(1)

    finally:
        probe.close()

    # Shed extraction dirs orphaned by earlier self-update swaps.
    cleanup_stale_extracted_bundles()

    # Frozen builds: copy the binary into ~/.openflight and create a
    # launcher when either is missing.
    self_update.ensure_installed_layout()

    exit_code = 0
    gui_window = gui_backend_available()

    if not gui_window:
        # Frozen server build (no GUI stack bundled): serve the UI
        # headless on the port below and keep running — the window
        # story lives in source runs, not here. The rig's chromium
        # provides the fullscreen kiosk instead, and closing it
        # shuts the server down.
        log("No GUI backend in this build; serving headless at "
            f"http://{host}:{port}")
        launch_kiosk_browser(port)

    try:
        ui.run(
            title="OpenFlight Control Center",
            native=gui_window,
            fullscreen=gui_window,
            favicon=str(LOGO_FILE) if LOGO_FILE else None,
            root=page.build_ui,
            host=host,
            port=port,
            reload=False,
            dark=True,
        )

    except SystemExit as code:
        # uvicorn exits this way after an unrecoverable serving error
        # (a port taken in a race with the probe above, for example).
        exit_code = code.code if isinstance(code.code, int) else 1

    except KeyboardInterrupt:
        log("Interrupted; closing.")

    except Exception as error:
        log(f"Server stopped with an error: "
            f"{type(error).__name__}: {error}")
        exit_code = 1

    # Best-effort flush of a value typed within the last settle
    # window, so closing right after an edit does not lose it.
    try:
        profiles.flush_pending_settings()
    except Exception:
        pass

    kill_window_processes()

    # Exit hard: normal interpreter teardown waits on leftover
    # non-daemon threads (uvloop, process pools), which left the
    # frozen app hanging as a headless zombie after failures. Exit 1
    # when a windowed run never reached the UI — in headless server
    # builds there is no window to wait for.
    if not shared.native_window_seen and gui_window:
        log("Native window never connected; closing.")
        exit_code = 1

    os._exit(exit_code)
