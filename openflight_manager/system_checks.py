"""First-run system prerequisite checks and fixes."""

import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from . import dependencies, geekworm, system_settings
from .config import settings
from .logs import notify


# ============================================================
# System prerequisites (first-run dependency check)
# ============================================================
#
# What a fresh Raspberry Pi OS image needs before OpenFlight's own
# setup script can succeed: Node.js 22.12+ (NodeSource), the apt
# build packages, the GPIO UART freed from the login console, I2C
# for the UPS fuel gauge, and VNC for remote help. Each check reads
# the system directly (no sudo); FIX runs the same commands as the
# written install guide.

NODE_MIN_VERSION = (22, 12, 0)

SYSTEM_APT_PACKAGES = ("swig", "liblgpio-dev", "python3-dev")

# No Chromium check: the release build shows the Control Center
# itself in Chromium, so a rig that can run this wizard has it.

NODESOURCE_SETUP_URL = "https://deb.nodesource.com/setup_22.x"

def _boot_file(name):
    """The firmware config file: /boot/firmware on Bookworm+."""

    for folder in (Path("/boot/firmware"), Path("/boot")):
        candidate = folder / name

        if candidate.is_file():
            return candidate

    return None

def _config_txt_value(key):
    """Last uncommented `key=value` in config.txt, or None."""

    path = _boot_file("config.txt")

    if path is None:
        return None

    value = None

    try:
        for raw in path.read_text(errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip()

            if line.startswith(key + "="):
                value = line.split("=", 1)[1].strip()

    except OSError:
        return None

    return value

# The GPIO header UARTs the OPS243 can sit on. A Pi 5's debug
# connector (ttyAMA10) is not one of them, so a console there is fine.
GPIO_UART_TTYS = ("ttyAMA0", "ttyS0")

def _serial_console_state(cmdline_path):
    """(ok, detail): is the radar UART free of a login console?

    The running kernel decides first: /proc/cmdline names the real
    tty behind "serial0" (on a Pi 5 that is usually the separate
    debug connector, not the GPIO pins), and a serial getty on a
    GPIO UART is a login shell there. cmdline.txt then says what
    the next boot does.
    """

    def gpio_consoles(text):
        return [
            name for name in re.findall(r"console=([^,\s]+)", text)
            if name in GPIO_UART_TTYS
        ]

    try:
        configured = re.findall(
            r"console=(serial0|ttyAMA0|ttyS0)\b",
            cmdline_path.read_text(errors="replace"),
        )
    except OSError:
        configured = None

    try:
        running = gpio_consoles(Path("/proc/cmdline").read_text())
    except OSError:
        running = None

    for tty in GPIO_UART_TTYS:
        if _unit_active(f"serial-getty@{tty}.service") and tty not in (running or []):
            running = (running or []) + [tty]

    if running is None:
        if configured is None:
            return None, "could not read cmdline.txt"

        if configured:
            return False, f"console={configured[0]} in cmdline.txt"

        return True, "radar UART is free"

    if not running:
        return True, "radar UART is free"

    if not configured:
        return True, "free after reboot"

    return False, f"login console on /dev/{running[0]}"

def _unit_active(unit):
    if not shutil.which("systemctl"):
        return False

    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        ).returncode == 0
    except Exception:
        return False

def _config_dtparams():
    """Every dtparam name=value in config.txt, later lines winning."""

    params = {}
    path = _boot_file("config.txt")

    if path is None:
        return params

    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return params

    for raw in lines:
        line = raw.split("#", 1)[0].strip()

        for prefix in ("dtparam=", "device_tree_param="):
            if line.startswith(prefix):
                for part in line[len(prefix):].split(","):
                    name, _, value = part.strip().partition("=")
                    params[name] = value.strip().lower()

    return params

def _serial_hw_state():
    """(on, detail) for the GPIO UART the OPS243 radar uses.

    The running system wins: if the radar port from Settings,
    /dev/ttyAMA0 or /dev/serial0 exists the port is on, whatever config.txt says. Otherwise the boot
    config decides: enable_uart=1 (Pi 4 and older) or
    dtparam=uart0=on (what raspi-config writes on a Pi 5).
    """

    devices = ["/dev/ttyAMA0", "/dev/serial0"]
    port = str(settings.get("ops_port") or "")

    # The radar port set in Settings, if it is a GPIO UART name.
    if re.match(r"^/dev/(ttyAMA\d+|serial\d|ttyS\d)$", port):
        devices.insert(0, port)

    for device in devices:
        if os.path.exists(device):
            return True, f"on ({device})"

    if _config_txt_value("enable_uart") == "1":
        return True, "on after reboot (enable_uart=1)"

    if _config_dtparams().get("uart0") in ("", "on", "true", "yes", "1"):
        return True, "on after reboot (dtparam=uart0)"

    return False, "off (no /dev/serial0 or ttyAMA0)"

def _config_i2c_enabled():
    """True when config.txt turns on the header I2C (i2c_arm).

    Same rule as raspi-config's get_i2c: a dtparam line may list
    several parameters (dtparam=i2c_arm=on,spi=on), and a bare
    `i2c_arm` means on.
    """

    path = _boot_file("config.txt")

    if path is None:
        return False

    enabled = False

    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return False

    for raw in lines:
        line = raw.split("#", 1)[0].strip()

        for prefix in ("dtparam=", "device_tree_param="):
            if not line.startswith(prefix):
                continue

            for part in line[len(prefix):].split(","):
                name, _, value = part.strip().partition("=")

                if name in ("i2c_arm", "i2c"):
                    enabled = value.strip().lower() in (
                        "", "on", "true", "yes", "1",
                    )

    return enabled

def _dpkg_installed(package):
    """True/False when dpkg can tell, None without dpkg."""

    if not shutil.which("dpkg-query"):
        return None

    try:
        result = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}", package],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception:
        return None

    return result.returncode == 0 and "install ok installed" in result.stdout

def _node_version():
    """(version tuple, text) of `node -v`, or (None, reason)."""

    node = shutil.which("node")

    if not node:
        return None, "not installed"

    try:
        result = subprocess.run(
            [node, "-v"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception as error:
        return None, f"could not run node: {error}"

    text = (result.stdout or "").strip()
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", text)

    if not match:
        return None, text or "no version reported"

    return tuple(int(part) for part in match.groups()), text

def _service_enabled(*units):
    """True when any of the systemd units is enabled."""

    if not shutil.which("systemctl"):
        return None

    for unit in units:
        try:
            result = subprocess.run(
                ["systemctl", "is-enabled", unit],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            continue

        if result.stdout.strip() in ("enabled", "enabled-runtime", "static"):
            return True

    return False

VNC_UNITS = (
    "wayvnc.service",                 # Bookworm+ Wayland desktops
    "wayvnc-control.service",
    "vncserver-x11-serviced.service",  # RealVNC on X11
    "vncserver-virtuald.service",
)

VNC_PROCESSES = ("wayvnc", "vncserver-x11-core", "vncserver-x11", "Xvnc",
                 "x11vnc")

def _vnc_listening(port=5900):
    """True when something accepts connections on the VNC port."""

    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue

    return False

def _vnc_process_running():
    """True when a known VNC server process runs (reads /proc)."""

    try:
        entries = os.listdir("/proc")
    except OSError:
        return False

    for entry in entries:
        if not entry.isdigit():
            continue

        try:
            with open(f"/proc/{entry}/comm") as handle:
                name = handle.read().strip()
        except OSError:
            continue

        if name in VNC_PROCESSES:
            return True

    return False

def _vnc_state():
    """(on, detail) for remote desktop access.

    Running beats configured: a VNC server listening on 5900 or a
    VNC process means on, whichever desktop or VNC flavour put it
    there. Otherwise an enabled systemd unit (system or user) means
    it comes up after the reboot.
    """

    if _vnc_listening():
        return True, "on (port 5900)"

    if _vnc_process_running():
        return True, "on (server running)"

    enabled = _service_enabled(*VNC_UNITS)

    if not enabled and shutil.which("systemctl"):
        for unit in VNC_UNITS:
            try:
                result = subprocess.run(
                    ["systemctl", "--user", "is-enabled", unit],
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                )
            except Exception:
                continue

            if result.stdout.strip() in ("enabled", "static"):
                enabled = True
                break

    if enabled:
        return True, "on after reboot (service enabled)"

    if enabled is None:
        return None, "not checked (no systemd)"

    return False, "off"

def system_checks():
    """Check every system prerequisite. Blocking; run in a thread.

    Returns a list of dicts: key, label, ok (True, False, or None
    when the check does not apply on this machine), detail.
    """

    checks = []

    def add(key, label, ok, detail, optional=False):
        checks.append({
            "key": key, "label": label, "ok": ok, "detail": detail,
            "optional": optional,
        })

    on_linux = sys.platform.startswith("linux")

    # Node.js
    version, text = _node_version()
    minimum = ".".join(str(part) for part in NODE_MIN_VERSION)

    if version is None:
        add("node", "Node.js", False, f"{text} (needs v{minimum} or later)")
    elif version < NODE_MIN_VERSION:
        add("node", "Node.js", False, f"{text} is too old (needs v{minimum}+)")
    else:
        add("node", "Node.js", True, text)

    # apt packages
    for package in SYSTEM_APT_PACKAGES:
        state = _dpkg_installed(package) if on_linux else None

        add(
            f"apt:{package}", package, state,
            {True: "installed", False: "missing",
             None: "not checked (no dpkg)"}[state],
        )


    # Raspberry Pi interfaces (read straight from the boot files)
    cmdline = _boot_file("cmdline.txt")

    if cmdline is None:
        add("serial_cons", "Serial login console off", None,
            "not a Raspberry Pi (no cmdline.txt)")
    else:
        console_ok, console_how = _serial_console_state(cmdline)
        add("serial_cons", "Serial login console off", console_ok, console_how)

    if _boot_file("config.txt") is None:
        add("serial_hw", "Serial port hardware on", None,
            "not a Raspberry Pi (no config.txt)")
        add("i2c", "I2C interface on", None,
            "not a Raspberry Pi (no config.txt)")
    else:
        uart_on, uart_how = _serial_hw_state()
        add(
            "serial_hw", "Serial port hardware on", uart_on, uart_how,
        )

        i2c = _config_i2c_enabled()
        add(
            "i2c", "I2C interface on", i2c,
            "on" if i2c else "off (needed for the UPS battery)",
        )

    if shutil.which("raspi-config") or cmdline is not None:
        vnc, vnc_how = _vnc_state()
        add("vnc", "VNC on (optional)", vnc, vnc_how, optional=True)
    else:
        add("vnc", "VNC on (optional)", None, "not a Raspberry Pi",
            optional=True)

    return checks

def system_checks_failing(checks):
    """Failing required checks. Optional ones (VNC) never count."""

    return [
        check for check in checks
        if check["ok"] is False and not check.get("optional")
    ]

# Interface changes only apply after a reboot.
REBOOT_CHECK_KEYS = ("serial_cons", "serial_hw", "i2c")

def system_fix_script(checks, keys=None):
    """Bash that fixes the failing checks, the install guide's way.

    keys limits the fix to those checks (e.g. just the optional VNC).
    """

    failing = {
        check["key"] for check in checks
        if check["ok"] is False
        and (check["key"] in keys if keys else not check.get("optional"))
    }

    lines = ["set -e"]

    if "node" in failing:
        lines.append(
            f"curl -fsSL {NODESOURCE_SETUP_URL} | sudo -E bash -"
        )

    packages = [
        package for package in SYSTEM_APT_PACKAGES
        if f"apt:{package}" in failing
    ]

    if "node" in failing:
        packages.append("nodejs")

    if packages:
        lines.append("sudo apt-get update")
        lines.append(
            "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "
            + " ".join(packages)
        )

    if "node" in failing:
        lines.append("node -v")

    raspi = {
        "serial_cons": "do_serial_cons 1",
        "serial_hw": "do_serial_hw 0",
        "vnc": "do_vnc 0",
        "i2c": "do_i2c 0",
    }

    for key, command in raspi.items():
        if key in failing:
            lines.append(f"sudo raspi-config nonint {command}")

    lines.append('echo "System prerequisites done."')

    return "\n".join(lines)

async def fix_system_prerequisites(checks, keys=None):
    """Fix the failing checks. Returns "done", "failed" or "cancelled".

    Runs in-app like the camera and battery setups: passwordless
    sudo goes straight through, otherwise the password prompt asks.
    """

    script = system_fix_script(checks, keys)

    code, _last, lines = await system_settings.run_privileged_script(
        "Installing system prerequisites",
        [dependencies.bash_executable(), "-c", script],
        "apt downloads can take several minutes. Please leave this "
        "window open.",
        "Installing system packages needs sudo.",
        cwd=Path.home(),
    )

    if code is None:
        return "cancelled"

    if code == 0:
        notify("System prerequisites installed.", type="positive")
        return "done"

    geekworm._report_dialog("Fixing the system failed", lines, False)
    return "failed"
