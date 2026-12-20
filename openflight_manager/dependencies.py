"""OpenFlight dependency install and terminal helpers."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from nicegui import ui

from . import execution, openflight, profiles, shared
from .paths import SOURCE
from .config import settings
from .shared import flag_controls, log_lines
from .logs import _safe_set, log, notify


# ============================================================
# Dependencies
# ============================================================

def bash_executable():
    """Find a usable bash for running OpenFlight's shell scripts.

    On Windows, PATH often finds the WSL launcher in System32, which
    cannot read the Windows-path script argument. Prefer Git for
    Windows' bash, then fall back to whatever `bash` resolves to
    (which on Linux is simply bash).
    """

    bash = shutil.which("bash") or "bash"

    if os.name != "nt" or "system32" not in bash.lower():
        return bash

    for candidate in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Git" / "bin" / "bash.exe",

        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Git" / "bin" / "bash.exe",

        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs" / "Git" / "bin" / "bash.exe",
    ):
        if candidate.is_file():
            return str(candidate)

    log("Warning: only the WSL bash was found; "
        "install Git for Windows for reliable script runs.")

    return bash

def hold_open_wrapper(script_args):
    """Wrap a script run so its window survives after completion."""

    inner = (
        shlex.join(script_args)
        + ' ; echo ; read -r -p "Setup finished. Press Enter to close..."'
    )

    return [bash_executable(), "-c", inner]

def save_widget_values():
    """Current values of every Settings-tab control.

    Compared against saved_widget_values to detect unsaved
    changes for the floating save button.
    """

    values = {
        "ops_port": shared.ops_port_input.value,
        "trigger": shared.trigger_input.value,
        "iwr6843": shared.iwr_checkbox.value,
        "ble": shared.ble_checkbox.value,
        "mock": shared.mock_checkbox.value,
        # Key must not collide with the advanced flag registry's
        # "web_port" (the kiosk --web-port flag).
        "cc_port": shared.web_port_input.value,
        "extra_args": shared.extra_args_input.value,
        "openflight_repo": shared.openflight_repo_input.value,
        "manager_repo": shared.manager_repo_input.value,
    }

    for key, widget in flag_controls.items():
        values[key] = widget.value

    return values

def open_in_terminal(command, cwd=None):
    """Run a command in its own terminal window; True when one opened.

    For steps that need a real terminal: interactive prompts, or a
    sudo password the manager has no way to ask for.
    """

    if os.name == "nt":
        try:
            subprocess.Popen(
                command,
                cwd=cwd,
                env=execution.child_environment(),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )

            return True
        except Exception as error:
            log(f"Could not open a console window: {error}")
            return False

    for prefix in (
        ["x-terminal-emulator", "-e"],
        ["gnome-terminal", "--"],
        ["konsole", "--hold", "-e"],
        ["lxterminal", "-e"],
        ["xterm", "-e"],
    ):
        if not shutil.which(prefix[0]):
            continue

        try:
            subprocess.Popen(
                prefix + command,
                cwd=cwd,
                env=execution.child_environment(),
            )

            log(f"Terminal window opened via {prefix[0]}.")
            return True

        except Exception as error:
            log(f"Could not launch {prefix[0]}: {error}")

    return False

async def run_full_setup():
    """Launch the full interactive setup in a terminal window.

    The one-time hardware walkthrough (OPS243 flash config, K-LD7
    rules, battery, BLE, systemd auto-start) needs a real terminal
    for its prompts and sudo, so it runs in its own window; the
    manager stays responsive.
    """

    if not openflight.is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    script = SOURCE / "scripts" / "setup" / "setup.sh"

    if not script.exists():
        log(f"Setup script not found: {script}")

        notify(
            "Setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return

    script_args = [bash_executable(), str(script)]

    if settings["ops_port"]:
        script_args.extend([
            "--ops-port",
            str(settings["ops_port"]),
        ])

    command = hold_open_wrapper(script_args)

    log(
        "Launching full interactive setup: "
        + shlex.join(script_args)
    )

    launched = open_in_terminal(command, cwd=SOURCE)

    if launched:
        log("Answer the prompts in the setup window.")

        notify(
            "Full setup launched in a terminal window.",
            type="positive",
        )

    else:
        log("No terminal available. Run this manually:")
        log("  cd " + str(SOURCE))
        log("  " + shlex.join(script_args))

        notify(
            "Could not open a terminal; run setup manually. See logs.",
            type="warning",
        )

async def install_dependencies():
    """Run the OpenFlight setup script (dependencies only).

    Uses --deps-only so the one-time interactive hardware
    configuration is skipped; a GUI button has no way to answer
    those prompts.
    """

    if not openflight.is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    setup_script = SOURCE / "scripts" / "setup" / "setup.sh"

    if not setup_script.exists():
        log(f"Setup script not found: {setup_script}")

        notify(
            "Setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return

    log("Running OpenFlight setup (dependencies only)...")

    # Blocking modal: the deploy takes minutes and the operator
    # should not touch settings while the rig is mid-deploy.
    stage = {"text": "Starting the setup script..."}

    setup_modal = ui.dialog().props("persistent").style(
        "width: min(90vw, 480px)"
    )

    with setup_modal, ui.card().classes("of-qr-card"):
        with ui.row().classes("w-full justify-center"):
            ui.spinner("dots", size="lg")

        ui.label("Installing OpenFlight dependencies").classes(
            "of-section text-subtitle1 font-bold"
        )

        status = ui.label(stage["text"]).classes(
            "text-caption"
        )

        ui.label(
            "This takes several minutes (Python, Node, UI build, "
            "tests). Please leave this window open."
        ).classes("text-caption opacity-60")

    setup_modal.open()

    async def update_stage():
        """Mirror the currently running setup stage from the log."""

        for line in reversed(log_lines[-40:]):
            matched = setup_stage_from_log(line)

            if matched:
                if stage["text"] != matched:
                    stage["text"] = matched
                    _safe_set(status, matched)

                break

    stage_timer = ui.timer(1.0, update_stage)

    pending_error = profiles.flush_pending_settings()

    if pending_error:
        stage_timer.active = False
        setup_modal.close()

        ui.notify(f"Blocked: {pending_error}", type="negative")
        return

    success, _ = await execution.run_command(
        [
            bash_executable(),
            str(setup_script),
            "--deps-only",
        ],
        cwd=SOURCE,
        timeout=900,
    )

    stage_timer.active = False
    setup_modal.close()

    if success:
        notify(
            "Dependencies installed.",
            type="positive",
        )
    else:
        notify(
            "Setup failed. Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )

_SETUP_STAGES = (
    ("creating python virtual environment",
     "Creating the Python environment..."),
    ("installing python dependencies",
     "Installing Python dependencies (this can take a few minutes)..."),
    ("installing development dependencies",
     "Installing development tools..."),
    ("installing node.js dependencies",
     "Installing the web UI packages (npm)..."),
    ("> openflight-ui@1.0.0 build",
     "Building the web UI..."),
    ("running tests to verify installation",
     "Verifying the installation (test suite)..."),
    ("setup complete",
     "Finishing up..."),
)

def setup_stage_from_log(line):
    """Match a log line to a human setup stage, or None."""

    lowered = (line or "").lower()

    for marker, stage in _SETUP_STAGES:
        if marker in lowered:
            return stage

    return None
