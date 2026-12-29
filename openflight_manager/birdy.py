"""Finding and reading an OpenFlight Birdy, the wireless side camera.

A Birdy (github.com/toylerrr/openflight-birdy) is a second Raspberry Pi
with its own web page on port 8080. It works without the Manager; this
only reads what that page reads. /settings never wakes its camera, so
that is what the search asks. /state and /frame.jpg do wake it, and it
goes back to sleep by itself some time after the last request.
"""

import ipaddress
import json
import re
import socket
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .config import save_settings, settings
from .logs import log
from .system_settings import _run_quiet


PORT = 8080

# Tried on top of the search, and kept instead of the number when it
# matches: a name still works after the router hands out a new address.
NAME = "birdy.local"

# What a Birdy's /settings always holds. Other things answer on port
# 8080 too, OpenFlight itself among them.
SETTINGS_KEYS = {"exp", "gain", "flip", "ltr"}

CONNECT_TIMEOUT = 1.0
READ_TIMEOUT = 4.0
MAX_REPLY = 200_000

# Interfaces that never have a Birdy behind them.
VIRTUAL = ("lo", "docker", "veth", "br-", "virbr")

# Straight to the Birdy, whatever proxy the environment names.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BirdyError(Exception):
    """The Birdy did not answer, or something else did."""


# ============================================================
# The saved address
# ============================================================

def address():
    """The saved "host:port", or "" when no Birdy is set up."""

    return clean_address(settings.get("birdy_address")) or ""

def save_address(value):
    settings["birdy_address"] = value
    save_settings()
    log(f"Birdy: address set to {value}." if value else "Birdy: removed.")

def clean_address(text):
    """"host:port" from whatever was typed or pasted, or None."""

    text = re.sub(r"^https?://", "", str(text or "").strip().lower())
    match = re.fullmatch(
        r"([a-z0-9]([a-z0-9.-]*[a-z0-9])?)(:(\d{1,5}))?",
        text.partition("/")[0],
    )

    if not match:
        return None

    port = int(match.group(4) or PORT)

    return f"{match.group(1)}:{port}" if 1 <= port <= 65535 else None

# ============================================================
# Talking to it
# ============================================================

def _ask(target, path, body=None):
    request = urllib.request.Request(
        f"http://{target}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={} if body is None else {"Content-Type": "application/json"},
    )

    try:
        with _opener.open(request, timeout=READ_TIMEOUT) as reply:
            answer = json.loads(reply.read(MAX_REPLY))

    except Exception as error:  # HTTP, socket and decoding errors alike
        raise BirdyError(f"{type(error).__name__}: {error}") from error

    if not isinstance(answer, dict):
        raise BirdyError("unexpected answer")

    return answer

def camera_settings(target):
    """The Birdy's settings; fails when target is not a Birdy."""

    answer = _ask(target, "/settings")

    if not SETTINGS_KEYS <= answer.keys():
        raise BirdyError("something else answered")

    return answer

def state(target):
    """What it sees and its last putts. Wakes the camera."""

    return _ask(target, "/state")

def find_ball(target):
    """Forget the marked ball and look in the green square again."""

    _ask(target, "/ball", {"x": None, "y": None})

# ============================================================
# Finding it
# ============================================================

def own_networks():
    """[(own address, network)] for each network this Pi is on."""

    ok, out = _run_quiet(["ip", "-j", "-4", "addr", "show", "up"], 10)

    try:
        links = json.loads(out) if ok else []

    except ValueError:
        links = []

    found = []

    for link in links:
        if str(link.get("ifname", "lo")).startswith(VIRTUAL):
            continue

        for info in link.get("addr_info") or []:
            try:
                own = ipaddress.ip_address(info["local"])
                # At most 254 addresses, also on a bigger network.
                prefix = max(24, int(info["prefixlen"]))
                network = ipaddress.ip_network(f"{own}/{prefix}", strict=False)

            except (KeyError, ValueError):
                continue

            found.append((own, network))

    return found

def _probe(host):
    """host if a Birdy answers there, else None."""

    try:
        socket.create_connection((host, PORT), CONNECT_TIMEOUT).close()
        camera_settings(f"{host}:{PORT}")

    except (OSError, BirdyError):
        return None

    return host

def _named_host():
    try:
        return socket.gethostbyname(NAME)

    except OSError:
        return None

def find():
    """Addresses of every Birdy on this Pi's networks (a few seconds)."""

    networks = own_networks()
    own = {str(address) for address, _network in networks}

    hosts = {
        str(host) for _own, network in networks for host in network.hosts()
    }

    named = _named_host()

    if named:
        hosts.add(named)

    hosts -= own

    if not hosts:
        return []

    with ThreadPoolExecutor(max_workers=64) as pool:
        found = [host for host in pool.map(_probe, hosts) if host]

    found.sort(key=ipaddress.ip_address)
    log(f"Birdy: searched {len(hosts)} addresses, found "
        f"{', '.join(found) or 'none'}.")

    return [f"{NAME if host == named else host}:{PORT}" for host in found]

# ============================================================
# Putts in words
# ============================================================

def _side(value):
    return "right" if value > 0 else "left"

def describe_putt(putt):
    """(speed, lines) for one putt from /state."""

    if putt.get("mph") is None:
        return "–", ["Couldn't read that putt.", str(putt.get("why") or "")]

    speed = f"{putt['mph']:.1f} mph"

    if putt.get("unsure"):
        return speed, ["Direction not certain"]

    if putt.get("deg") is None:
        return speed, []

    degrees = putt["deg"]
    lines = [
        "Started on line" if abs(degrees) < 0.1
        else f"Started {abs(degrees):.1f}° {_side(degrees)}"
    ]

    if putt.get("in"):
        lines.append(f"On line for the hole at {putt['ft']:g} ft")
    elif putt.get("miss_in") is not None and putt.get("ft"):
        lines.append(
            f"Passes {abs(putt['miss_in']):.1f} in {_side(putt['miss_in'])} "
            f"of the hole at {putt['ft']:g} ft"
        )

    if putt.get("roll_ft") is not None:
        lines.append(f"Estimated roll {putt['roll_ft']:g} ft")

    return speed, lines
