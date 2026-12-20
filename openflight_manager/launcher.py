"""Building the launch command and running OpenFlight."""

import asyncio
import shlex
import subprocess
from time import monotonic

from nicegui import app, background_tasks, ui

from . import (
    dashboard, dependencies, execution, main, openflight, profiles, shared,
)
from .paths import SOURCE
from .config import settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .logs import (
    ERROR_NOTIFY_COOLDOWN,
    last_error_popup,
    log,
    maybe_notify_log_error,
    notify,
)


# ============================================================
# OpenFlight configuration
# ============================================================

def flag_name(key):
    """Turn a registry key into its CLI flag."""

    return f"--{key.replace('_', '-')}"

def build_command():
    """Build the start-kiosk.sh launch command with all set flags.

    The script consumes --web-port (kiosk port) and --ops-port
    (radar port mapping) itself and forwards every other flag to
    the OpenFlight server unchanged.
    """

    command = [
        dependencies.bash_executable(),
        str(SOURCE / "scripts" / "start-kiosk.sh"),
    ]

    if settings["ops_port"]:
        command.extend([
            "--ops-port",
            str(settings["ops_port"]),
        ])

    if settings.get("trigger"):
        command.extend([
            "--trigger",
            str(settings["trigger"]),
        ])

    if settings["iwr6843"]:
        command.append("--iwr6843")

    if settings["mock"]:
        command.append("--mock")

    if settings.get("ble"):
        command.append("--ble")

    flag_values = settings.get("flags") or {}

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:

            if key == "ballistics_model":
                model = flag_values.get("ballistics_model")
                if model == "physics":
                    command.append("--ballistics")
                elif model == "legacy":
                    command.append("--no-ballistics")
                continue

            value = flag_values.get(key)

            # Unset means "let OpenFlight use its default".
            if value in (None, "", False):
                continue

            if kind == "bool":
                command.append(flag_name(key))

            else:
                command.append(flag_name(key))
                command.append(str(value))

    if settings["extra_args"].strip():
        command.extend(
            shlex.split(settings["extra_args"])
        )

    return command

# ============================================================
# Process management
# ============================================================

def native_window_guarded(action):
    """Run a native-window action if the kiosk window exists.

    Browser-mode sessions (and torn-down windows) simply skip
    the window control; errors are logged, never fatal.
    """

    try:
        window = app.native.main_window

        if window is not None:
            action(window)

    except Exception as error:
        log(f"Window control failed: {error}")

def minimize_manager():
    """Minimize the manager while OpenFlight owns the screen."""

    native_window_guarded(lambda window: window.minimize())

def restore_manager():
    """Bring the manager back when OpenFlight is gone."""

    native_window_guarded(lambda window: window.restore())

async def read_process_output(proc):
    """Read OpenFlight output in the background."""


    try:
        while True:
            line = await asyncio.to_thread(
                proc.stdout.readline
            )

            if not line:
                break

            text = line.rstrip()

            log(text)
            maybe_notify_log_error(text)

        await asyncio.to_thread(proc.wait)

        if proc.returncode:
            log(f"OpenFlight exited with code {proc.returncode}.")

            now = monotonic()

            if now - last_error_popup["at"] >= ERROR_NOTIFY_COOLDOWN:
                last_error_popup["at"] = now

                notify(
                    f"OpenFlight exited with code "
                    f"{proc.returncode}.",
                    type="negative",
                    timeout=0,
                    close_button="Dismiss",
                )

        else:
            log("OpenFlight process stopped.")

    except Exception as error:
        log(f"Process reader error: {error}")

    finally:
        if shared.process is proc:
            shared.process = None

        # OpenFlight is gone; give the screen back to the manager.
        restore_manager()
        main.unpark_kiosk_browser()

        # Status updates must never take the log reader down;
        # UI errors are logged instead of fatal.
        try:
            dashboard.refresh_status()

        except Exception as error:
            log(f"Could not refresh status: {error}")

async def start_openflight():
    """Launch start-kiosk.sh; OpenFlight stops itself."""


    # Guard against touch double-taps: the script's instance
    # lock rejects a second server, but without this guard the
    # manager would lose track of the first bash process.
    if shared.launching:
        return

    if openflight.is_running():
        log("OpenFlight is already running.")
        return

    if not openflight.is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    shared.launching = True

    try:
        # Commit anything typed within the autosave settle window
        # so the launch uses exactly what the UI shows.
        pending_error = profiles.flush_pending_settings()

        if pending_error:
            ui.notify(
                f"Start blocked: {pending_error}",
                type="negative",
                timeout=0,
                close_button="Dismiss",
            )
            return

        command = build_command()

        log("Starting OpenFlight...")
        log("$ " + " ".join(command))

        # The manager's own venv must not leak into the kiosk
        # launcher: uv would warn that it does not match the
        # OpenFlight project environment. child_environment() also
        # strips the frozen build's extraction paths, without which
        # chromium inherits the bundled libgcc_s and fails to start.
        launch_env = execution.child_environment(
            PYTHONUNBUFFERED="1",
        )

        try:
            shared.process = subprocess.Popen(
                command,
                cwd=SOURCE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=launch_env,
            )

            # Run the reader inside the client's slot context so
            # the UI calls it makes (log view, notifications)
            # resolve; a bare asyncio task has no slot and every
            # UI call would fail with "slot stack is empty".
            background_tasks.create(
                read_process_output(shared.process),
                name="openflight-process-reader",
                context=ui.context.client,
            )

            log(f"OpenFlight started. PID: {shared.process.pid}")

            # Minimize only after a real spawn; the reader task
            # restores the window whenever OpenFlight exits.
            minimize_manager()

            # Headless builds: close the chromium kiosk outright
            # to free its memory; reopened when OpenFlight exits.
            main.schedule_kiosk_park(shared.process)

            notify(
                "OpenFlight launched.",
                type="positive",
                timeout=2,
            )

        except Exception as error:
            log(f"Could not start OpenFlight: {error}")

            notify(
                "Could not start OpenFlight.",
                type="negative",
            )

        dashboard.refresh_status()

    finally:
        shared.launching = False
