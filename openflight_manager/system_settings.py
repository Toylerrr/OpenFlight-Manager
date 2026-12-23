"""Settings > System: Wi-Fi, screens, system info."""

import asyncio
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from nicegui import ui

from . import camera_driver, dependencies, execution, openflight
from .paths import SOURCE
from .logs import _safe_set, log, notify


# ============================================================
# Settings > System: Wi-Fi, screen brightness, system info
# ============================================================

def _run_quiet(command, timeout=30, input_text=None):
    """Run a command without logging its arguments (they can hold a
    Wi-Fi password). Returns (ok, output)."""

    try:
        result = subprocess.run(
            [str(part) for part in command],
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            timeout=timeout,
            env=execution.child_environment(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)

    return result.returncode == 0, (result.stdout or "").strip()

async def run_as_root(command, why, timeout=60, input_text=None):
    """Run a short command with sudo, asking for the password only
    when sudo needs one. Returns (ok, output); ok is None if the
    password prompt was cancelled."""

    if not shutil.which("sudo"):
        return False, "sudo is not installed"

    if await asyncio.to_thread(camera_driver._sudo_passwordless):
        return await asyncio.to_thread(
            _run_quiet, [camera_driver._sudo_path(), "-n", *command], timeout, input_text,
        )

    password = await _ask_sudo_password(why)

    if password is None:
        return None, ""

    stdin = password + "\n" + (input_text or "")
    password = None

    return await asyncio.to_thread(
        _run_quiet, [camera_driver._sudo_path(), "-S", "-p", "", *command], timeout, stdin,
    )

def _nmcli_fields(line):
    """Split one line of `nmcli -t` output (':' separated, '\\:'
    escaped)."""

    fields, current, escaped = [], "", False

    for char in line:
        if escaped:
            current += char
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append(current)
            current = ""
        else:
            current += char

    fields.append(current)
    return fields

def wifi_available():
    return shutil.which("nmcli") is not None

def wifi_status():
    """{'radio': bool, 'device': 'wlan0'|None, 'ssid': str|None,
    'state': str} from NetworkManager."""

    status = {"radio": False, "device": None, "ssid": None, "state": ""}

    if not wifi_available():
        return status

    ok, out = _run_quiet(["nmcli", "-t", "radio", "wifi"], 10)
    status["radio"] = ok and out.strip() == "enabled"

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"], 10,
    )

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 4 and fields[1] == "wifi":
            status["device"] = fields[0]
            status["state"] = fields[2]

            if fields[2] == "connected":
                status["ssid"] = _wifi_active_ssid() or fields[3]

            break

    return status

def _wifi_active_ssid():
    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi", "list",
         "--rescan", "no"], 10,
    )

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 2 and fields[0] == "yes":
            return fields[1]

    return None

def wifi_saved():
    """Names of the saved Wi-Fi connections."""

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"], 10,
    )

    names = set()

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 2 and fields[1] == "802-11-wireless":
            names.add(fields[0])

    return names

def wifi_scan():
    """Visible networks, strongest first: [{'ssid', 'signal',
    'secure', 'active'}]."""

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
         "device", "wifi", "list", "--rescan", "yes"], 40,
    )

    networks = {}

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) < 4 or not fields[1]:
            continue

        try:
            signal = int(fields[2])
        except ValueError:
            signal = 0

        entry = {
            "ssid": fields[1],
            "signal": signal,
            "secure": fields[3] not in ("", "--"),
            "active": fields[0] == "yes",
        }

        known = networks.get(entry["ssid"])

        if known is None or entry["signal"] > known["signal"] \
                or entry["active"]:
            entry["active"] = entry["active"] or bool(
                known and known["active"]
            )
            networks[entry["ssid"]] = entry

    return sorted(
        networks.values(), key=lambda n: (not n["active"], -n["signal"]),
    )

def _nm_denied(output):
    text = output.lower()
    return "not authorized" in text or "insufficient privileges" in text

async def wifi_connect(ssid, password=None, saved=False):
    """Join a network (a saved one by name). Returns (ok, message)."""

    if saved and not password:
        command = ["nmcli", "connection", "up", "id", ssid]
    else:
        command = ["nmcli", "device", "wifi", "connect", ssid]

        if password:
            command += ["password", password]

    log(f"Wi-Fi: connecting to {ssid}.")

    ok, out = await asyncio.to_thread(_run_quiet, command, 60)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(
            command, "Joining a Wi-Fi network needs sudo here.",
        )

    password = None
    command = None

    if ok is None:
        return False, "Cancelled."

    if ok:
        log(f"Wi-Fi: connected to {ssid}.")
        return True, f"Connected to {ssid}."

    log(f"Wi-Fi: could not connect to {ssid}: {out[-200:]}")

    if "secrets were required" in out.lower() or "password" in out.lower():
        return False, f"Wrong password for {ssid}?"

    return False, out.splitlines()[-1] if out else "Could not connect."

async def wifi_forget(ssid):
    command = ["nmcli", "connection", "delete", "id", ssid]
    ok, out = await asyncio.to_thread(_run_quiet, command, 20)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(command, "Forgetting a network needs sudo.")

    log(f"Wi-Fi: forget {ssid}: {'ok' if ok else out}")
    return bool(ok)

async def wifi_set_radio(on):
    command = ["nmcli", "radio", "wifi", "on" if on else "off"]
    ok, out = await asyncio.to_thread(_run_quiet, command, 20)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(command, "Turning Wi-Fi on or off needs sudo.")

    return bool(ok)

BACKLIGHT_ROOT = Path(
    os.environ.get("OF_BACKLIGHT_ROOT") or "/sys/class/backlight"
)

def _backlight_label(name):
    """A friendly name for a /sys/class/backlight device."""

    try:
        device = (BACKLIGHT_ROOT / name / "device").resolve().as_posix()
    except OSError:
        device = ""

    text = (name + " " + device).lower()

    if "rpi_backlight" in text or "-0045" in text or "dsi" in text:
        return "Raspberry Pi Touch Display"

    return f"Built-in display ({name})"

def list_screens():
    """Screens whose brightness can be set from here.

    Kernel backlights (the Pi Touch Displays and most DSI panels)
    first, then HDMI monitors that answer DDC/CI through ddcutil.
    [{'id', 'kind': 'backlight'|'ddc', 'label', 'value', 'max'}]
    """

    screens = []

    if BACKLIGHT_ROOT.is_dir():
        for entry in sorted(BACKLIGHT_ROOT.iterdir()):
            try:
                value = int((entry / "brightness").read_text().strip())
                top = int((entry / "max_brightness").read_text().strip())
            except (OSError, ValueError):
                continue

            if top <= 0:
                continue

            screens.append({
                "id": entry.name,
                "kind": "backlight",
                "label": _backlight_label(entry.name),
                "value": value,
                "max": top,
            })

    if shutil.which("ddcutil"):
        ok, out = _run_quiet(["ddcutil", "detect", "--brief"], 20)
        display, model = None, None

        for line in (out.splitlines() if ok else []) + ["Display end"]:
            line = line.strip()

            if line.startswith("Display ") or line.startswith("Invalid display"):
                if display:
                    screens.append(_ddc_screen(display, model))

                display, model = None, None

                if line.startswith("Display ") and line != "Display end":
                    display = line.split()[1]

            elif line.startswith("Monitor:") and display:
                parts = line.split(":", 1)[1].strip().split(":")
                model = parts[1] if len(parts) > 1 and parts[1] else None

    return [screen for screen in screens if screen]

def _ddc_screen(display, model):
    ok, out = _run_quiet(
        ["ddcutil", "--display", display, "getvcp", "10", "--brief"], 20,
    )

    # "VCP 10 C 50 100"
    parts = out.split() if ok else []

    if len(parts) < 5 or parts[0] != "VCP":
        return None

    try:
        value, top = int(parts[3]), int(parts[4])
    except ValueError:
        return None

    return {
        "id": display,
        "kind": "ddc",
        "label": f"HDMI monitor{' ' + model if model else ''}",
        "value": value,
        "max": top or 100,
    }

async def set_screen_brightness(screen, value):
    """Set one screen's brightness (0..max). Returns True on success."""

    value = max(0, min(int(value), int(screen["max"])))

    if screen["kind"] == "ddc":
        ok, out = await asyncio.to_thread(
            _run_quiet,
            ["ddcutil", "--display", screen["id"], "setvcp", "10", value],
            20,
        )
        return ok

    path = BACKLIGHT_ROOT / screen["id"] / "brightness"

    try:
        path.write_text(f"{value}\n")
        return True
    except OSError:
        pass

    ok, _ = await run_as_root(
        ["tee", str(path)],
        "Changing the screen brightness needs sudo on this Pi.",
        input_text=f"{value}\n",
    )
    return bool(ok)

def _read_first(path, default=""):
    try:
        return Path(path).read_text(errors="replace").strip("\x00\n ")
    except OSError:
        return default

def _human_bytes(count):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024

def system_info():
    """[(label, value, warning)] for the About this Pi panel."""

    rows = []

    model = _read_first("/proc/device-tree/model") or platform.machine()
    rows.append(("Model", model, False))

    pretty = ""
    for line in _read_first("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            pretty = line.split("=", 1)[1].strip('"')
    rows.append(("OS", pretty or platform.platform(), False))

    rows.append(("Hostname", socket.gethostname(), False))

    ok, out = _run_quiet(["hostname", "-I"], 5)
    addresses = [a for a in out.split() if ok and ":" not in a]
    rows.append(("IP address", ", ".join(addresses) or "not connected",
                 not addresses))

    temp = _read_first("/sys/class/thermal/thermal_zone0/temp")
    if temp.isdigit():
        celsius = int(temp) / 1000
        rows.append(("CPU temperature", f"{celsius:.1f} °C", celsius >= 80))

    if shutil.which("vcgencmd"):
        ok, out = _run_quiet(["vcgencmd", "get_throttled"], 5)
        if ok and "=" in out:
            try:
                flags = int(out.split("=", 1)[1], 16)
            except ValueError:
                flags = None

            if flags is not None:
                if flags & 0x1:
                    text, warn = "Under-voltage now: check the power supply", True
                elif flags & 0x4:
                    text, warn = "Throttled now (heat or power)", True
                elif flags & 0x50000:
                    text, warn = "Under-voltage or throttling since boot", True
                else:
                    text, warn = "OK", False
                rows.append(("Power supply", text, warn))

    try:
        usage = shutil.disk_usage(str(Path.home()))
        free_pct = usage.free / usage.total * 100 if usage.total else 0
        rows.append((
            "Storage free",
            f"{_human_bytes(usage.free)} of {_human_bytes(usage.total)}",
            free_pct < 10,
        ))
    except OSError:
        pass

    meminfo = {}
    for line in _read_first("/proc/meminfo").splitlines():
        key, _, rest = line.partition(":")
        if rest.strip().split():
            meminfo[key] = int(rest.strip().split()[0]) * 1024
    if "MemTotal" in meminfo and "MemAvailable" in meminfo:
        rows.append((
            "Memory free",
            f"{_human_bytes(meminfo['MemAvailable'])} of "
            f"{_human_bytes(meminfo['MemTotal'])}",
            False,
        ))

    uptime = _read_first("/proc/uptime").split()
    if uptime:
        seconds = int(float(uptime[0]))
        days, rest = divmod(seconds, 86400)
        hours, rest = divmod(rest, 3600)
        minutes = rest // 60
        text = (f"{days}d " if days else "") + f"{hours}h {minutes}m"
        rows.append(("Up for", text, False))

    return rows

async def run_privileged_script(title, command, note, why, sudo=True,
                                cwd=None):
    """Run an OpenFlight setup script that calls sudo itself.

    Asks for the password when sudo needs one (None if cancelled),
    streams the output to the log and a progress dialog, and returns
    (exit code or None, last output line, all output lines).
    """

    password = None

    if sudo and not await asyncio.to_thread(camera_driver._sudo_passwordless):
        password = await _ask_sudo_password(why)

        if password is None:
            return None, "", []

    env, secret_dir = (
        camera_driver._make_askpass_env(password) if password is not None
        else (execution.child_environment(), None)
    )
    password = None

    progress = ui.dialog().props("persistent")

    with progress, ui.card().classes("of-loc-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.spinner("dots", size="lg")

            ui.label(title).classes("of-section text-subtitle1 font-bold")

        progress_line = ui.label("Starting...").classes(
            "text-caption of-footer"
        ).style("white-space: pre-wrap; width: 100%;")

        ui.label(note).classes("text-caption opacity-60")

    progress.open()

    log("$ " + shlex.join(str(part) for part in command))

    lines = []

    def run_script():
        proc = subprocess.Popen(
            [str(part) for part in command],
            cwd=cwd or SOURCE,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            bufsize=1,
        )

        for line in proc.stdout:
            line = line.rstrip()

            if line:
                log(line)
                lines.append(line)

        return proc.wait()

    shown = {"count": 0}

    def show_progress():
        if lines and len(lines) != shown["count"]:
            shown["count"] = len(lines)
            _safe_set(progress_line, lines[-1][:200])

    ticker = ui.timer(0.5, show_progress)

    try:
        code = await asyncio.to_thread(run_script)

    except Exception as error:
        log(f"{title} error: {error}")
        code = -1

    finally:
        if secret_dir is not None:
            shutil.rmtree(secret_dir, ignore_errors=True)

        ticker.active = False
        progress.close()

    return code, (lines[-1] if lines else ""), lines

async def _ask_sudo_password(why="This step needs sudo."):
    """Ask for the password until sudo accepts it; None if cancelled."""

    error = {"text": ""}

    while True:
        dialog = ui.dialog().props("persistent position=top")

        with dialog, ui.card().classes("of-loc-card"):
            ui.label("Administrator password").classes(
                "of-section text-subtitle1 font-bold"
            )

            ui.label(
                f"{why} Your password is used only for this step "
                "and is never saved."
            ).classes("text-caption opacity-60")

            with ui.row().classes("w-full no-wrap items-center"):
                field = ui.input(
                    "Password for " + (os.environ.get("USER") or "this user"),
                    password=True,
                    password_toggle_button=True,
                ).classes("flex-grow")

                ui.button(
                    "CONTINUE",
                    icon="lock_open",
                    on_click=lambda: dialog.submit(field.value or ""),
                ).classes("of-md-btn")

                ui.button(
                    icon="close",
                    on_click=lambda: dialog.submit(None),
                ).props("flat round").tooltip("Cancel")

            field.on("keydown.enter", lambda _e: dialog.submit(field.value or ""))

            if error["text"]:
                ui.label(error["text"]).classes("text-caption text-negative")

        password = await dialog

        if password is None:
            return None

        if password and await asyncio.to_thread(camera_driver._sudo_password_valid, password):
            return password

        error["text"] = "That password was not accepted. Try again."

async def install_camera_driver(offer=True):
    """Build and install the high-speed OV9281 driver with sudo.

    True once installed. offer=False leaves the reboot to the caller
    (the setup wizard gates its next step on it).
    """

    if os.name == "nt" or not sys.platform.startswith("linux"):
        notify("The camera driver installs on the Raspberry Pi only.",
               type="warning")
        return

    if not openflight.is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    script = camera_driver.camera_driver_script()

    if not script.exists():
        notify(
            "Driver installer not found. Update OpenFlight first.",
            type="negative",
        )
        return

    if not shutil.which("sudo"):
        notify("sudo is not available on this system.", type="negative")
        return

    if await asyncio.to_thread(camera_driver.camera_driver_installed):
        again = ui.dialog()

        with again, ui.card().classes("of-loc-card"):
            ui.label("Camera driver already installed").classes(
                "of-section text-subtitle1 font-bold"
            )

            ui.label(
                "The high-speed driver is already installed for the "
                f"running kernel ({os.uname().release}). Reinstalling "
                "rebuilds it from the current OpenFlight checkout and "
                "takes 5-15 minutes."
            ).classes("text-caption opacity-60")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL",
                    on_click=lambda: again.submit(False),
                ).props("flat").classes("of-md-btn flex-grow")

                ui.button(
                    "REINSTALL",
                    icon="refresh",
                    on_click=lambda: again.submit(True),
                ).classes("of-md-btn flex-grow")

        if await again is not True:
            return

    code, last_line, _lines = await run_privileged_script(
        "Installing the camera driver",
        [dependencies.bash_executable(), str(script)],
        "Downloads the kernel source and builds the driver. This "
        "can take 5-15 minutes. Leave the rig on.",
        "Installing the camera driver needs sudo.",
    )

    if code is None:
        return

    if code != 0:
        log(f"Camera driver install failed: exit code {code}")

        notify(
            "Camera driver install failed: "
            + (last_line[:120] or f"exit code {code}")
            + ". Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    log("Camera driver installed. A reboot is needed.")

    if not offer:
        return True

    await camera_driver.offer_reboot(
        "Camera driver installed",
        "Reboot the Pi to load the new driver, then run "
        "CHECK CAMERA DRIVER.",
    )

    return True
