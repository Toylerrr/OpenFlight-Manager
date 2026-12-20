"""Geekworm X1202/X1206 battery setup and verify."""

import json
import sys
import time
from pathlib import Path

from nicegui import ui

from . import camera_driver, dependencies, openflight, system_settings
from .paths import ROOT, SOURCE
from .storage import write_json_atomic
from .logs import log, notify


# ============================================================
# Geekworm X1202/X1206 battery setup (elevated) + verify
# ============================================================
#
# Runs OpenFlight's scripts/battery/geekworm/setup.sh from the
# checkout as the normal user (it calls sudo itself), offers the
# reboot it asks for, then runs `setup.sh --verify` (no sudo) on the
# first Manager start after that reboot and shows the result.

PENDING_VERIFY_FILE = ROOT / "pending-verify.json"

def geekworm_script():
    return SOURCE / "scripts" / "battery" / "geekworm" / "setup.sh"

def _boot_time():
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass

    return None

def _report_dialog(title, lines, ok):
    report = ui.dialog()

    with report, ui.card().classes("of-import-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.icon(
                "check_circle" if ok else "error"
            ).classes("text-positive" if ok else "text-negative").style(
                "font-size: 28px"
            )

            ui.label(title).classes("of-section text-subtitle1 font-bold")

        with ui.scroll_area().classes("of-import-list"):
            ui.label("\n".join(lines[-200:]) or "No output.").classes(
                "of-dash-flag-list"
            )

        ui.button("OK", on_click=report.close).classes("of-md-btn w-full")

    report.open()

def _geekworm_ready():
    if not sys.platform.startswith("linux"):
        notify("The battery setup runs on the Raspberry Pi only.",
               type="warning")
        return False

    if not openflight.is_installed():
        notify("Install OpenFlight first.", type="negative")
        return False

    if not geekworm_script().exists():
        notify(
            "Battery setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return False

    return True

async def verify_geekworm_battery():
    """Run setup.sh --verify (read-only, no sudo) and show the result."""

    if not _geekworm_ready():
        return

    code, _last, lines = await system_settings.run_privileged_script(
        "Verifying the battery setup",
        [dependencies.bash_executable(), str(geekworm_script()), "--verify"],
        "Read-only checks of the boot settings, EEPROM, kernel modules "
        "and battery readings.",
        "",
        sudo=False,
    )

    if code is None:
        return

    ok = code == 0

    log("Battery setup verify: " + ("passed" if ok else f"failed ({code})"))

    _report_dialog(
        "Battery setup verified" if ok else "Battery verify found problems",
        lines,
        ok,
    )

async def setup_geekworm_battery(offer=True):
    """Run the Geekworm battery setup with sudo, then offer a reboot.

    Returns "reboot" when the setup needs one, True when it already
    verified, None otherwise. offer=False leaves the reboot to the
    caller.
    """

    if not _geekworm_ready():
        return

    code, last_line, lines = await system_settings.run_privileged_script(
        "Setting up the Geekworm battery",
        [dependencies.bash_executable(), str(geekworm_script())],
        "Configures I2C, the X120x overlay and the Pi 5 EEPROM power "
        "settings. Takes a minute or two.",
        "The battery setup needs sudo.",
    )

    if code is None:
        return

    if code != 0:
        log(f"Battery setup failed: exit code {code}")

        _report_dialog("Battery setup failed", lines, False)
        return

    if any("reboot required" in line.lower() for line in lines):
        try:
            write_json_atomic(
                PENDING_VERIFY_FILE,
                {"verify": "geekworm", "at": time.time()},
                indent=None, backup=False,
            )
        except OSError as error:
            log(f"Could not remember the post-reboot verify: {error}")

        if not offer:
            return "reboot"

        await camera_driver.offer_reboot(
            "Battery setup done",
            "Reboot the Pi to apply the boot and EEPROM settings. The "
            "Manager checks the setup automatically after the reboot "
            "(or tap VERIFY next to the battery setup on the Install tab).",
        )
        return "reboot"

    # Nothing needed a reboot, so the script already verified.
    _report_dialog("Battery setup verified", lines, True)
    return True

async def run_pending_verify():
    """After the reboot a setup asked for, run its verify once."""

    try:
        pending = json.loads(PENDING_VERIFY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    booted = _boot_time()

    # Still the same boot as the setup: wait for the reboot.
    if booted is not None and booted < float(pending.get("at") or 0):
        return

    PENDING_VERIFY_FILE.unlink(missing_ok=True)

    if pending.get("verify") == "geekworm":
        log("Running the battery verify after the reboot.")
        await verify_geekworm_battery()
