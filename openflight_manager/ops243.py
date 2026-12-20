"""OPS243 radar checks run through OpenFlight's own driver."""

import asyncio
import json
import subprocess

from . import dependencies, execution
from .paths import SOURCE
from .logs import log


# ============================================================
# OPS243 tools
# ============================================================
#
# Firmware and rolling-buffer checks run through the OpenFlight
# repo's own venv so they use the same battle-tested driver the
# server uses (including UART baud negotiation).

OPS_CHECK_SCRIPT = r'''
import json
import sys

try:
    from openflight.ops243 import OPS243Radar
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

port = sys.argv[1] if len(sys.argv) > 1 else ""

result = {}

radar = None

try:
    radar = OPS243Radar(port=port or None)
    radar.connect()

    info = radar.get_info()

    try:
        mode = radar._send_command("G?")
    except Exception:
        mode = ""

    result = {
        "ok": True,
        "port": radar.port,
        "baud": radar.baud,
        "info": {
            key: value
            for key, value in info.items()
            if isinstance(value, (str, int, float, bool))
        },
        "mode_raw": (mode or "").strip()[:400],
        "fw_minimum": ".".join(
            str(part)
            for part in getattr(
                OPS243Radar,
                "INTERNAL_TRIGGER_FIRMWARE_MINIMUM",
                (),
            )
        ),
    }

except Exception as error:
    result = {"ok": False, "error": str(error)}

finally:
    # Always hand the serial port back, even on failure, so the
    # next OpenFlight launch can grab it immediately.
    try:
        if radar is not None:
            radar.disconnect()

    except Exception:
        pass

print(json.dumps(result))
'''

def server_python():
    """The OpenFlight repo venv's Python interpreter, if present."""

    for parts in (
        (".venv", "bin", "python"),
        (".venv", "bin", "python3"),
        (".venv", "Scripts", "python.exe"),
    ):
        candidate = SOURCE.joinpath(*parts)

        if candidate.is_file():
            return candidate

    return None

def _parse_ops_check_output(output):
    """Return the last JSON line of the check script's output."""

    for line in reversed((output or "").splitlines()):
        line = line.strip()

        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                pass

    return None


def _uv_sync_camera_extra_command():
    """The exact install the kiosk runs for camera support."""

    return [
        dependencies.bash_executable(), "-c",
        'export PATH="$HOME/.local/bin:$PATH"; '
        'export UV_PYTHON=/usr/bin/python3; '
        'uv sync --extra camera --quiet',
    ]


def _uv_pip_install_zxing_command(python):
    """Add the ZXing-C++ QR decoder to the OpenFlight venv."""

    return [
        dependencies.bash_executable(), "-c",
        'export PATH="$HOME/.local/bin:$PATH"; '
        'uv pip install --quiet --python "$1" zxing-cpp',
        "_", str(python),
    ]


async def _venv_can_import(python, modules):
    """True when the venv imports every module, the scan script's way."""

    # Probe exactly the way the scan script imports: the system
    # dist-packages path must be exposed, or picamera2 (an OS
    # package, not a pip one) is invisible even when installed.
    probe_code = (
        "import sys\n"
        'dist = "/usr/lib/python3/dist-packages"\n'
        "if dist not in sys.path:\n"
        "    sys.path.append(dist)\n"
        f"import {', '.join(modules)}\n"
    )

    # env=child_environment(): the frozen app sets LD_LIBRARY_PATH
    # to its extraction dir, and -I ignores PYTHON* variables but
    # NOT the loader path - the venv's cv2 would try to load the
    # bundle's libraries and fail, sending the installer into an
    # endless "packages missing" loop while every import actually
    # works. Scrubbing the inherited env is what the QR capture
    # subprocess already does.
    try:
        probe = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-I", "-c", probe_code],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )

    except (OSError, subprocess.TimeoutExpired):
        return False

    return probe.returncode == 0


async def ensure_camera_packages():
    """Make cv2 + picamera2 (+ ZXing-C++) work: probe, install if missing."""

    python = await asyncio.to_thread(server_python)

    if python is None:
        return None

    if not await _venv_can_import(python, ("cv2", "picamera2")):
        log("Camera packages missing - installing automatically...")

        await execution.run_command(
            _uv_sync_camera_extra_command(),
            cwd=SOURCE,
            timeout=600,
        )

        if not await _venv_can_import(python, ("cv2", "picamera2")):
            return None

    # ZXing-C++ decodes the settings QR. OpenFlight does not declare
    # it, so every `uv sync` (installs, updates, the camera extra
    # above) prunes it again: probe and re-add it on each scan. A
    # failed install is not fatal - the scan script falls back to
    # OpenCV's detector.
    if not await _venv_can_import(python, ("zxingcpp",)):
        log("Installing the ZXing-C++ QR decoder...")

        installed, _ = await execution.run_command(
            _uv_pip_install_zxing_command(python),
            cwd=SOURCE,
            timeout=300,
        )

        if not installed:
            log("ZXing-C++ unavailable; QR scanning falls back "
                "to OpenCV's detector.")

    return python
