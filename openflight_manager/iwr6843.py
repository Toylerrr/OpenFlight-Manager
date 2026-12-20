"""IWR6843 radar connectivity check."""

import asyncio
import subprocess
from pathlib import Path

from nicegui import ui

from . import camera_driver, execution, openflight, ops243, profiles, shared
from .paths import SOURCE
from .logs import log, notify


# ============================================================
# IWR6843 connectivity check
# ============================================================
#
# Uses the same detection handshake as the production driver:
# open each candidate serial port DTR/RTS-safe, send `help`,
# and look for `sensorStart` (the mmWave CLI banner) in the
# reply. Read-only; every port is closed again afterwards.

IWR_CHECK_SCRIPT = r'''
import json
import sys
import time

try:
    from openflight.iwr6843.driver import IWR6843Radar, open_port
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

result = {"ok": True, "detected": False, "port": None}

try:
    port = IWR6843Radar.detect_port()

    explicit = sys.argv[1] if len(sys.argv) > 1 else ""

    if not port and explicit:
        ser = None

        try:
            ser = open_port(explicit)
            ser.reset_input_buffer()
            ser.write(b"help\n")

            reply = b""
            deadline = time.time() + 1.5

            while time.time() < deadline and b"sensorStart" not in reply:
                reply += ser.read(512)

            if b"sensorStart" in reply:
                port = explicit

        finally:
            if ser is not None:
                ser.close()

    result["port"] = port
    result["detected"] = bool(port)

except Exception as error:
    result = {"ok": False, "detected": False, "error": str(error)}

print(json.dumps(result))
'''

async def run_iwr_check():
    """Check whether an IWR6843 answers the mmWave CLI handshake."""

    if not openflight.is_installed():
        ui.notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(ops243.server_python)

    if python is None:
        ui.notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    # Passing the OPS port would send `help` into the radar's
    # CLI port only; the IWR lives on its own USB/UART. Auto
    # detection scans the ttyUSB family, matching production.
    log("Checking for IWR6843...")

    data = await profiles._run_hw_check(IWR_CHECK_SCRIPT, [], 30)

    if data is None:
        log("IWR check failed (timeout or driver missing).")

        ui.notify(
            "IWR check failed. See logs.",
            type="warning",
        )
        return

    if not data.get("ok"):
        error = str(data.get("error", "unknown"))

        log(f"IWR check error: {error}")

        ui.notify(
            f"IWR check: {error[:100]}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    if data.get("detected"):
        report = f"IWR6843 detected on {data.get('port')}"

        ui.notify(
            "IWR6843 found.",
            type="positive",
            timeout=3,
        )
    else:
        report = "IWR6843 not detected (no CLI reply on ttyUSB*)"

        ui.notify(
            "IWR6843 not detected.",
            type="info",
            timeout=3,
        )

    log(report)

    shared.iwr_result_label.set_text(report)

async def run_camera_check():
    """Check the OV9281/OV9282 kernel driver and sensor binding."""

    if not openflight.is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(ops243.server_python)

    if python is None:
        notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    log("Checking camera driver...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                camera_driver.CAMERA_CHECK_SCRIPT,
            ],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        log("Camera check timed out.")

        notify(
            "Camera check timed out.",
            type="warning",
        )
        return

    data = ops243._parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"Camera check failed: {detail}")

        notify(
            "Camera check failed.",
            type="warning",
        )
        return

    if not data.get("ok"):
        notify(
            f"Camera check: {str(data.get('error'))[:80]}",
            type="warning",
        )
        return

    if data.get("stock_backup"):
        if data.get("loaded"):
            state = (
                "OpenFlight high-speed driver installed and "
                "loaded for the running kernel"
            )
        else:
            state = (
                "High-speed driver installed but NOT loaded "
                "- reboot to switch over"
            )
    elif data.get("module_found"):
        state = "Stock OV9282 module (high-speed patch not applied)"
    else:
        state = "ov9282 module not found"

    cameras = data.get("cameras") or []

    if cameras:
        camera_text = ", ".join(
            f"{item['model']} (id {item['id']})"
            for item in cameras
        )
    else:
        camera_text = "none detected"

    report = "\n".join(filter(None, [
        f"Driver: {state}",
        f"Camera(s): {camera_text}",
        f"Kernel: {data.get('kernel')}"
        if data.get("kernel") else "",
        str(data.get("picamera_error", ""))[:120],
    ]))

    log(report.replace("\n", " | "))

    ok = bool(cameras) and data.get("stock_backup") and data.get("loaded")

    if ok:
        notify(
            "Camera driver OK.",
            type="positive",
            timeout=3,
        )
    else:
        notify(
            "Camera driver needs attention. See details.",
            type="warning",
            timeout=4,
        )

    shared.camera_result_label.set_text(report)


async def reset_camera_exposure():
    """Delete the per-camera exposure override file.

    The OpenFlight UI writes camera-exposure.json under the user's
    config directory; removing it forces the defaults to be used.
    """

    path = Path.home() / ".config" / "openflight" / "camera-exposure.json"

    try:
        path.unlink(missing_ok=True)
        log(f"Removed {path}")
        notify("Camera exposure config removed.", type="positive")
    except Exception as e:
        log(f"Failed to remove {path}: {e}")
        notify(f"Could not delete config: {e}", type="negative")
