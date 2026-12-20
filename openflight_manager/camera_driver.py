"""Camera driver check and the elevated driver install."""

import asyncio
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from nicegui import ui

from . import execution, openflight, system_settings
from .paths import SOURCE
from .logs import log, notify


# ============================================================
# Camera driver check
# ============================================================
#
# OpenFlight uses a patched ov9282 kernel module (the high-speed
# OV9281 driver, installed by scripts/setup/install_ov9281_high
# _speed_driver.sh). The stock module backup left beside it is
# the install marker; /sys/module reports what is loaded; and
# libcamera enumeration shows the sensor the kernel bound.

CAMERA_CHECK_SCRIPT = r'''
import json
import os
import platform
import subprocess
import sys

result = {"ok": True, "platform": platform.system()}

if platform.system() != "Linux":
    result["ok"] = False
    result["error"] = "only meaningful on the Raspberry Pi"
    print(json.dumps(result))
    raise SystemExit(0)

kernel = platform.release()

try:
    module_path = subprocess.run(
        ["modinfo", "-n", "ov9282"],
        capture_output=True, text=True, timeout=10,
    ).stdout.strip()
except Exception:
    module_path = ""

module_exists = bool(module_path) and os.path.isfile(module_path)

stock_backup = (
    f"{module_path}.openflight-stock-{kernel}"
    if module_exists
    else ""
)

result = {
    "ok": True,
    "kernel": kernel,
    "module": module_path,
    "module_found": module_exists,
    "stock_backup": bool(stock_backup) and os.path.isfile(stock_backup),
    "loaded": os.path.isdir("/sys/module/ov9282"),
}

# Camera enumeration: rpicam-hello --list-cameras is the
# Raspberry Pi's own listing tool (no Python bindings needed).
import re

cameras = []

try:
    hello = subprocess.run(
        ["rpicam-hello", "--list-cameras"],
        capture_output=True, text=True, timeout=20,
    )

    if hello.returncode != 0:
        hello = subprocess.run(
            ["libcamera-hello", "--list-cameras"],
            capture_output=True, text=True, timeout=20,
        )

    for line in (hello.stdout or "").splitlines():
        match = re.match(r"\s*(\d+)\s*:\s*(\w+)", line)

        if match:
            cameras.append({
                "id": match.group(1),
                "model": match.group(2),
                "location": line.strip()[:90],
            })

except Exception as error:
    result["rpicam_error"] = str(error)

result["cameras"] = cameras

# Secondary probe via picamera2, mirroring OpenFlight's
# ensure_picamera2_import_path (dist-packages append), for the
# extra detail the Python stack can add.
try:
    if "/usr/lib/python3/dist-packages" not in sys.path:
        sys.path.append("/usr/lib/python3/dist-packages")

    # picamera2's own import fix needs its package dir first.
    import picamera2

    sys.path.append(
        os.path.dirname(os.path.dirname(picamera2.__file__))
    )

    from picamera2 import Picamera2

    for camera in Picamera2.global_camera_info()[:4]:
        entry = {
            "model": str(camera.get("Model", "?")),
            "id": str(camera.get("Id", "?")),
            "location": str(camera.get("Location", "?")),
        }

        if entry not in cameras:
            cameras.append(entry)

except Exception as error:
    result["picamera_error"] = str(error)

print(json.dumps(result))
'''

# ============================================================
# Camera driver install (elevated)
# ============================================================
#
# OpenFlight's install_ov9281_high_speed_driver.sh runs as the normal
# user and calls `sudo` for each privileged step. It must not run as
# root (it builds under $HOME and adds $USER to the video group), so
# the manager asks for the user's password once, checks it, and hands
# it to those sudo calls through SUDO_ASKPASS. The password lives in a
# 0600 file inside a private temp folder for the length of the install
# only, and is never logged or saved.

def camera_driver_script():
    return SOURCE / "scripts" / "setup" / "install_ov9281_high_speed_driver.sh"

def camera_driver_installed():
    """True when the high-speed driver is installed for this kernel.

    The installer keeps the stock module beside the installed one as
    <module>.openflight-stock-<kernel>; that backup is its marker.
    """

    modinfo = shutil.which("modinfo") or "/sbin/modinfo"

    try:
        release = os.uname().release
        result = subprocess.run(
            [modinfo, "-n", "ov9282"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )

    except (OSError, AttributeError, subprocess.TimeoutExpired):
        return False

    module = (result.stdout or "").strip()

    if result.returncode != 0 or not module:
        return False

    return Path(f"{module}.openflight-stock-{release}").exists()

def _sudo_path():
    return shutil.which("sudo") or "/usr/bin/sudo"

def _sudo_passwordless():
    try:
        result = subprocess.run(
            [_sudo_path(), "-n", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return result.returncode == 0

    except (OSError, subprocess.TimeoutExpired):
        return False

def _sudo_password_valid(password):
    try:
        result = subprocess.run(
            [_sudo_path(), "-S", "-k", "-p", "", "true"],
            input=password + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return result.returncode == 0

    except (OSError, subprocess.TimeoutExpired):
        return False

def _make_askpass_env(password):
    """(env, temp dir) that answer every `sudo` with the password."""

    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="of-sudo-"))
    os.chmod(folder, 0o700)

    secret = folder / "secret"
    descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    with os.fdopen(descriptor, "w") as handle:
        handle.write(password + "\n")

    askpass = folder / "askpass"
    askpass.write_text(f"#!/bin/sh\nexec cat {shlex.quote(str(secret))}\n")
    os.chmod(askpass, 0o700)

    # The script calls plain `sudo`; this shim adds -A so sudo asks
    # the helper instead of a terminal that does not exist here.
    shim = folder / "sudo"
    shim.write_text(f"#!/bin/sh\nexec {shlex.quote(_sudo_path())} -A \"$@\"\n")
    os.chmod(shim, 0o700)

    env = execution.child_environment()
    env["SUDO_ASKPASS"] = str(askpass)
    env["PATH"] = f"{folder}{os.pathsep}{env.get('PATH', os.defpath)}"
    env["DEBIAN_FRONTEND"] = "noninteractive"

    return env, folder

async def offer_reboot(title, text):
    """Ask to reboot now; True if a reboot was started."""

    done = ui.dialog()

    with done, ui.card().classes("of-loc-card"):
        ui.label(title).classes("of-section text-subtitle1 font-bold")

        ui.label(text).classes("text-caption opacity-60")

        with ui.row().classes("w-full no-wrap"):
            ui.button(
                "LATER",
                on_click=lambda: done.submit(False),
            ).props("flat").classes("of-md-btn flex-grow")

            ui.button(
                "REBOOT NOW",
                icon="restart_alt",
                on_click=lambda: done.submit(True),
            ).classes("of-md-btn flex-grow")

    if await done is not True:
        return False

    log(f"Rebooting: {title}.")

    return await power_action("reboot")

async def power_action(kind):
    """Reboot or power off the Pi ("reboot" / "poweroff").

    systemctl works for the desktop user through polkit on Raspberry
    Pi OS; otherwise sudo, asking for the password when it needs one.
    """

    verb = "reboot" if kind == "reboot" else "shut down"

    if openflight.is_running():
        log(f"OpenFlight is running; it stops with the {verb}.")

    log(f"Power: {kind} requested from the Manager.")

    ok, _ = await execution.run_command(["systemctl", kind], timeout=30)

    if ok:
        return True

    if not shutil.which("sudo"):
        notify(f"Could not {verb} from here. Do it manually.", type="warning")
        return False

    if await asyncio.to_thread(_sudo_passwordless):
        ok, _ = await execution.run_command(
            [_sudo_path(), "-n", "systemctl", kind], timeout=30,
        )

    else:
        password = await system_settings._ask_sudo_password(f"To {verb} the Pi needs sudo.")

        if password is None:
            return False

        def run_with_password():
            result = subprocess.run(
                [_sudo_path(), "-S", "-p", "", "systemctl", kind],
                input=password + "\n",
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=30,
            )
            return result.returncode == 0

        try:
            ok = await asyncio.to_thread(run_with_password)
        except (OSError, subprocess.TimeoutExpired):
            ok = False

        password = None

    if not ok:
        notify(f"Could not {verb} from here. Do it manually.", type="warning")

    return ok
