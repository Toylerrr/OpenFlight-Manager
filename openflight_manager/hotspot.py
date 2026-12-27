"""The Pi's own Wi-Fi hotspot, for places without Wi-Fi.

A NetworkManager profile holds the hotspot, and a small root service
(assets/scripts/hotspot_watch.sh) starts it when no saved Wi-Fi is
around, whether or not the Manager is open. This module installs both
and switches by hand.
"""

import asyncio
import json
import re
import secrets
from pathlib import Path

from . import system_settings
from .paths import asset_text
from .logs import log


UUID = "0f1b7c1e-6f70-4e66-8a4c-6f70656e666c"
DEFAULT_SSID = "OpenFlight"
# Fixed, so other devices can rely on it.
ADDRESS = "10.42.0.1"

CONF_FILE = Path("/etc/openflight-hotspot.conf")
RUN_DIR = Path("/run/openflight-hotspot")

# How long picking a network keeps the automatic start away.
HOLD_SECONDS = 180

# pmf=1 turns protected management frames off: with them, iPhones and
# newer wpa_supplicant versions fail to join or start Pi hotspots.
KEYFILE = """\
[connection]
id=OpenFlight hotspot
uuid={uuid}
type=wifi
autoconnect=false

[wifi]
mode=ap
band=bg
powersave=2
ssid={ssid}

[wifi-security]
key-mgmt=wpa-psk
proto=rsn;
pairwise=ccmp;
group=ccmp;
pmf=1
psk={password}

[ipv4]
method=shared
address1={address}/24

[ipv6]
method=disabled
"""

UNIT = """\
[Unit]
Description=OpenFlight hotspot when there is no Wi-Fi
After=NetworkManager.service

[Service]
ExecStart=/bin/sh /usr/local/lib/openflight/hotspot-watch.sh
RuntimeDirectory=openflight-hotspot
RuntimeDirectoryPreserve=yes
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""


# ============================================================
# Name and password
# ============================================================

def new_password():
    """A random password without look-alike characters."""

    return "".join(
        secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10)
    )

def check_details(ssid, password, saved=()):
    """What is wrong with a name and password, or None."""

    if not re.fullmatch(r"[A-Za-z0-9_-]([A-Za-z0-9 _-]{0,30}[A-Za-z0-9_-])?",
                        ssid):
        return ("The name can be up to 32 letters, numbers, spaces, "
                "- and _.")

    if ssid in saved:
        return f"{ssid} is already one of your saved Wi-Fi networks."

    if not re.fullmatch(r"[!-~]{8,63}", password):
        return ("The password needs 8 to 63 letters, numbers or symbols, "
                "without spaces.")

    return None

def keyfile(ssid, password):
    return KEYFILE.format(
        uuid=UUID, ssid=ssid, address=ADDRESS,
        password=password.replace("\\", "\\\\"),
    )

def conf(auto):
    return f"AUTO={int(bool(auto))}\n"

def qr_payload(ssid, password):
    """The text phone cameras read as "join this Wi-Fi"."""

    def escape(text):
        return re.sub(r'([\\;,:"])', r"\\\1", text)

    return f"WIFI:T:WPA;S:{escape(ssid)};P:{escape(password)};;"


# ============================================================
# State
# ============================================================

def _read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""

def running():
    """Whether the hotspot is on, as last seen by the service."""

    return _read(RUN_DIR / "state") == "on"

def last_error():
    """Why the last automatic start failed, or ""."""

    return _read(RUN_DIR / "error")

def devices():
    """Connected devices: [{'mac', 'ip', 'name'}]."""

    found = []

    for line in _read(RUN_DIR / "devices").splitlines():
        mac, ip, name = (line.split("\t") + ["", ""])[:3]
        found.append({"mac": mac, "ip": ip, "name": name})

    return found

def active():
    """Whether NetworkManager has the hotspot on right now."""

    ok, out = system_settings._run_quiet(
        ["nmcli", "-t", "-f", "UUID", "connection", "show", "--active"], 10,
    )
    return ok and UUID in out.split()

def status():
    """{'ssid': name or None when not set up, 'auto', 'active'}."""

    ssid = None

    if CONF_FILE.exists() and system_settings.wifi_available():
        ok, out = system_settings._run_quiet(
            ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show",
             "uuid", UUID], 10,
        )
        ssid = out if ok else None

    return {
        "ssid": ssid,
        "auto": "AUTO=1" in _read(CONF_FILE).split(),
        "active": ssid is not None and active(),
    }

def hold():
    """Keep the automatic start away while a network is being chosen."""

    try:
        uptime = float(_read(Path("/proc/uptime")).split()[0])
        # Never creates the file: it exists once the service runs.
        with open(RUN_DIR / "hold", "r+") as handle:
            handle.write(f"{int(uptime) + HOLD_SECONDS}\n")
            handle.truncate()
    except (OSError, ValueError, IndexError):
        pass

async def password():
    """The hotspot's password, or None if it could not be read."""

    command = ["nmcli", "-s", "-e", "no", "-g",
               "802-11-wireless-security.psk", "connection", "show",
               "uuid", UUID]

    ok, out = await asyncio.to_thread(system_settings._run_quiet, command, 10)

    # Without the right to see it, nmcli answers with a blank or a
    # warning rather than an error.
    if not ok or not re.fullmatch(r"[!-~]{8,63}", out):
        ok, out = await system_settings.run_as_root(
            command, "Showing the hotspot password needs sudo.",
        )

    return out if ok and re.fullmatch(r"[!-~]{8,63}", out) else None


# ============================================================
# Changes (each returns (ok, message); ok is None if cancelled)
# ============================================================

async def _setup(payload, why):
    ok, out = await system_settings.run_as_root(
        ["/usr/bin/python3", "-I", "-c",
         asset_text("scripts/hotspot_setup.py")],
        why, timeout=300, input_text=json.dumps(payload),
    )

    if ok is None:
        return None, "Cancelled."

    if not ok:
        log(f"Hotspot: {payload['action']} failed: {out[-300:]}")
        return False, out.splitlines()[-1] if out else "Setup failed."

    log(f"Hotspot: {payload['action']} done.")
    return True, ""

def _unsupported():
    """True when the adapter says it can't run a hotspot."""

    device = system_settings.wifi_status()["device"]

    if device is None:
        return True

    ok, out = system_settings._run_quiet(
        ["nmcli", "-g", "WIFI-PROPERTIES.AP", "device", "show", device], 10,
    )
    return ok and out == "no"

async def save(ssid, secret, auto):
    """Install the hotspot, or change its name and password."""

    if await asyncio.to_thread(_unsupported):
        return False, "This Pi's Wi-Fi can't run a hotspot."

    return await _setup(
        {
            "action": "apply",
            "keyfile": keyfile(ssid, secret),
            "conf": conf(auto),
            "watch": asset_text("scripts/hotspot_watch.sh"),
            "unit": UNIT,
        },
        "Setting up the hotspot needs sudo.",
    )

async def set_auto(auto):
    return await _setup(
        {"action": "auto", "conf": conf(auto)},
        "Changing when the hotspot starts needs sudo.",
    )

async def remove():
    return await _setup(
        {"action": "remove"}, "Removing the hotspot needs sudo.",
    )

async def _nmcli(command, why):
    ok, out = await asyncio.to_thread(system_settings._run_quiet, command, 60)

    if not ok and system_settings._nm_denied(out):
        ok, out = await system_settings.run_as_root(command, why)

    return ok, out

def _active_wifi_uuid():
    ok, out = system_settings._run_quiet(
        ["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show", "--active"],
        10,
    )

    for line in out.splitlines() if ok else []:
        uuid, _, kind = line.partition(":")

        if kind == "802-11-wireless" and uuid != UUID:
            return uuid

    return None

async def start():
    """Switch from Wi-Fi to the hotspot; back again if that fails."""

    previous = await asyncio.to_thread(_active_wifi_uuid)

    ok, out = await _nmcli(
        ["nmcli", "-w", "45", "connection", "up", "uuid", UUID],
        "Starting the hotspot needs sudo.",
    )

    if ok:
        log("Hotspot: started by hand.")
        return True, "Hotspot is on."

    if ok is None:
        return None, "Cancelled."

    log(f"Hotspot: did not start: {out[-200:]}")

    if previous:
        await _nmcli(
            ["nmcli", "-w", "45", "connection", "up", "uuid", previous],
            "Going back to Wi-Fi needs sudo.",
        )

    return False, out.splitlines()[-1] if out else "The hotspot did not start."

async def stop():
    """Turn the hotspot off; NetworkManager then joins saved Wi-Fi."""

    hold()

    ok, out = await _nmcli(
        ["nmcli", "connection", "down", "uuid", UUID],
        "Stopping the hotspot needs sudo.",
    )

    if ok:
        log("Hotspot: stopped by hand.")
        return True, "Hotspot is off."

    if ok is None:
        return None, "Cancelled."

    return False, out.splitlines()[-1] if out else "The hotspot did not stop."
