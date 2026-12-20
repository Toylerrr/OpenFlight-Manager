"""Header battery indicator and the battery check."""

import asyncio
import subprocess

from nicegui import ui

from . import execution, openflight, ops243, profiles, shared
from .paths import SOURCE
from .config import settings
from .logs import _safe_set, log, notify


# ============================================================
# Header battery indicator
# ============================================================

battery_ui = {"row": None, "icon": None, "label": None}

def _battery_icon_name(percent, external_power):
    """Material battery icon matching the level and power state."""

    if external_power:
        return "battery_charging_full"

    if percent >= 95:
        return "battery_full"

    tiers = (
        (85, "battery_6_bar"),
        (70, "battery_5_bar"),
        (55, "battery_4_bar"),
        (40, "battery_3_bar"),
        (25, "battery_2_bar"),
        (10, "battery_1_bar"),
    )

    for threshold, name in tiers:
        if percent >= threshold:
            return name

    return "battery_0_bar"

async def refresh_battery_icon():
    """Probe the UPS and update the header battery indicator."""

    row = battery_ui["row"]

    if row is None:
        return

    data = await profiles._run_hw_check(BATTERY_CHECK_SCRIPT, ["geekworm"], 30)

    available = bool(
        data and data.get("ok") and data.get("available")
    )

    try:
        with row.client:
            row.set_visibility(available)

    except Exception:
        pass

    if not available:
        return

    percent = float(data.get("battery_percent") or 0)
    external = bool(data.get("external_power"))
    name = _battery_icon_name(percent, external)

    icon = battery_ui["icon"]
    label = battery_ui["label"]

    try:
        with icon.client:
            icon.set_name(name)
            icon.style(
                "color: %s;" % ("#4ade80" if external else
                                ("#ef4444" if percent <= 15
                                 else "inherit"))
            )

    except Exception:
        pass

    _safe_set(label, f"{percent:.0f}%")

async def run_ops_check():
    """Check OPS243 firmware version and rolling-buffer state."""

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

    pending_error = profiles.flush_pending_settings()

    if pending_error:
        ui.notify(f"Blocked: {pending_error}", type="negative")
        return

    port = (settings.get("ops_port") or "").strip()

    log(f"Checking OPS243 on {port or 'USB auto-detect'}...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                ops243.OPS_CHECK_SCRIPT,
                port,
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
        log("OPS check timed out.")

        notify(
            "OPS check timed out.",
            type="warning",
        )
        return

    data = ops243._parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"OPS check failed: {detail}")

        notify("Could not read the OPS243.", type="negative",
                  timeout=0, close_button="Dismiss")
        return

    if not data.get("ok"):
        error = str(data.get("error", "unknown error"))

        log(f"OPS check error: {error}")

        notify(
            f"OPS243: {error[:100]}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    mode_raw = str(data.get("mode_raw", ""))

    # The board answers G? with human-readable JSON, e.g.
    # {"OperationMode":"Continuous Sampling Mode"}. "Continuous
    # Sampling" is what the GC command (rolling buffer, used by
    # OpenFlight's capture path) reports; CW/speed modes are the
    # non-rolling-buffer states.
    lowered_mode = mode_raw.lower()

    if "continuous" in lowered_mode:
        state = "Rolling buffer / continuous sampling (GC)"

    elif "cw" in lowered_mode or "speed" in lowered_mode:
        state = "CW / speed streaming (GS) - not rolling buffer"

    else:
        state = "Mode unknown"

    firmware = str(data.get("info", {}).get("Version", "unknown"))
    minimum = str(data.get("fw_minimum", ""))

    report = "\n".join([
        f"Port: {data.get('port')} @ {data.get('baud')} baud",
        f"Firmware: {firmware}",
        f"Internal trigger needs >= {minimum}"
        if minimum else "",
        f"Mode: {state}",
        f"Raw reply: {mode_raw[:120]}" if mode_raw else "",
    ])

    log(report.replace("\n", " | "))

    notify("OPS243 checked. See Hardware for details.",
              type="positive", timeout=3)

    shared.ops_result_label.set_text(report)

# ============================================================
# Battery check
# ============================================================
#
# Detects a Geekworm-style UPS (X1202/X1206: MAX17043 fuel gauge
# at I2C 0x36 + GPIO6 AC-detect) through the same OpenFlight
# power reader the --battery flag uses. Read-only probe.

BATTERY_CHECK_SCRIPT = r'''
import json
import sys

try:
    from openflight.power.factory import create_power_reader
except Exception as error:
    print(json.dumps(
        {"ok": False, "available": False,
         "error": f"power module unavailable: {error}"}))
    raise SystemExit(0)

provider = sys.argv[1] if len(sys.argv) > 1 else "geekworm"

result = {"ok": False, "provider": provider,
          "available": False}

reader = None

try:
    reader = create_power_reader(provider)
    sample = reader.read()

    result = {
        "ok": True,
        "available": True,
        "provider": provider,
        "battery_percent": round(sample.battery_percent, 1),
        "battery_voltage_v": round(sample.battery_voltage_v, 3),
        "external_power": sample.external_power,
    }

except Exception as error:
    result["error"] = str(error)

finally:
    try:
        if reader is not None:
            reader.close()

    except Exception:
        pass

print(json.dumps(result))
'''

async def run_battery_check():
    """Probe for a Geekworm UPS via OpenFlight's power reader."""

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

    provider = "geekworm"

    log(f"Checking for battery ({provider} provider)...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                BATTERY_CHECK_SCRIPT,
                provider,
            ],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        log("Battery check timed out.")

        notify(
            "Battery check timed out.",
            type="warning",
        )
        return

    data = ops243._parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"Battery check failed: {detail}")

        notify("Battery check failed.", type="warning")
        return

    if data.get("ok"):
        percent = data.get("battery_percent")
        voltage = data.get("battery_voltage_v")

        if data.get("external_power"):
            power_text = "external power: plugged in"
        else:
            power_text = "external power: on battery"

        report = (
            f"Battery detected: {percent}% @ {voltage}V "
            f"({power_text})"
        )

        notify(
            f"Battery: {percent}% @ {voltage}V",
            type="positive",
            timeout=3,
        )

    else:
        error = str(data.get("error", "no response"))

        report = f"Battery not detected: {error}"

        log(f"Battery check: {report}")

        notify(
            "No battery detected.",
            type="info",
            timeout=3,
        )

    log(report)

    shared.battery_result_label.set_text(report)
