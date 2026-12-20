"""Starting the manager at login (systemd user unit)."""

import asyncio
import subprocess
from pathlib import Path

from . import execution, self_update
from .logs import log


# ============================================================
# Manager autostart
# ============================================================

AUTOSTART_SERVICE = "openflight-manager.service"
AUTOSTART_UNIT_DIR = Path.home() / ".config/systemd/user"

# A user-session unit bound to default.target: Raspberry Pi OS's
# labwc session never activates graphical-session.target, so an
# enabled unit after it simply never runs (seen live on trixie).
# default.target of the user manager is always reached at login;
# ExecStartPre then waits for the desktop's XWayland socket before
# the manager starts, so chromium gets a real display. The manager
# itself exits when its kiosk closes, so Restart stays off. The
# rollback check (see Update rollback) runs first; "-" lets the
# start go ahead when the script is missing or fails.
MANAGER_UNIT = """\
[Unit]
Description=OpenFlight Control Center

[Service]
Environment=DISPLAY=:0
ExecStartPre=/bin/sh -c 'd=0; while [ $d -lt 120 ] && ! [ -S /tmp/.X11-unix/X0 ]; do sleep 1; d=$((d+1)); done'
ExecStartPre=-%h/.openflight/rollback-check.sh
ExecStart=%h/.openflight/openflight-manager

[Install]
WantedBy=default.target
"""

def manager_autostart_enabled():
    """Current is-enabled state, tolerant of systemd oddities."""

    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-enabled", AUTOSTART_SERVICE],
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return False

    return result.returncode == 0 \
        and result.stdout.strip() == "enabled"

async def set_manager_autostart(enabled):
    """Install/remove and enable/disable the autostart unit."""

    try:
        if enabled:
            # The unit starts ~/.openflight/openflight-manager: make
            # sure it is there, or boot would start nothing.
            if not await asyncio.to_thread(self_update.install_binary_copy):
                log(f"Autostart: {self_update.INSTALLED_BINARY} is missing; the "
                    "boot start will fail until it is installed.")

            await asyncio.to_thread(
                AUTOSTART_UNIT_DIR.mkdir, parents=True, exist_ok=True)

            await asyncio.to_thread(
                (AUTOSTART_UNIT_DIR / AUTOSTART_SERVICE).write_text,
                MANAGER_UNIT,
            )

        commands = (
            ("daemon-reload", ["systemctl", "--user", "daemon-reload"]),
            ("enable" if enabled else "disable",
             ["systemctl", "--user",
              "enable" if enabled else "disable",
              AUTOSTART_SERVICE]),
        )

        for name, command in commands:
            result = await asyncio.to_thread(
                subprocess.run,
                command,
                env=execution.child_environment(),
                capture_output=True,
                text=True,
                timeout=10,
            )

            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()
                log(f"systemctl --user {name} failed: {detail}")
                return False

        log(f"Manager autostart {'enabled' if enabled else 'disabled'}.")

        return True

    except Exception as error:
        log(f"Autostart change failed: {error}")
        return False
