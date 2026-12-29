"""Finding and reading an OpenFlight Birdy, the wireless side camera.

A Birdy (github.com/toylerrr/openflight-birdy) is a second Raspberry Pi
with its own web page on port 8080. It works without the Manager; this
uses the same addresses as that page, so the Manager can offer the same
controls. /settings never wakes its camera, so that is what the search
asks. /state and /frame.jpg do wake it, and it goes back to sleep by
itself some time after the last request.
"""

import ipaddress
import json
import re
import socket
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from time import sleep

from . import execution
from .config import save_settings, settings
from .logs import log


PORT = 8080

# Guesses for a Birdy too old to announce its name. Any name works: the
# search finds a Birdy by its answer, never by what it is called.
NAMES = ("openflight-birdy.local", "birdy.local")

# What a Birdy's /settings always holds. Other things answer on port
# 8080 too, OpenFlight itself among them.
SETTINGS_KEYS = {"exp", "gain", "flip", "ltr"}

CONNECT_TIMEOUT = 1.0
READ_TIMEOUT = 4.0
MAX_REPLY = 200_000
MAX_PICTURE = 2_000_000

# Interfaces that never have a Birdy behind them.
VIRTUAL = ("lo", "docker", "veth", "br-", "virbr")

# Straight to the Birdy, whatever proxy the environment names.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BirdyError(Exception):
    """The Birdy did not answer, or something else did."""

    status = None   # the HTTP status, when there was one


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
        problem = BirdyError(f"{type(error).__name__}: {error}")
        problem.status = getattr(error, "code", None)
        raise problem from error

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

def change_settings(target, **changes):
    """Change some camera settings; returns all of them as now set."""

    # The Birdy wants the whole set, and may have changed the brightness
    # itself since it was last read.
    return _ask(target, "/settings", {**camera_settings(target), **changes})

def mark_ball(target, x, y):
    """Mark the ball at a spot in the picture."""

    _ask(target, "/ball", {"x": x, "y": y})

def find_ball(target):
    """Forget the marked ball and look in the green square again."""

    mark_ball(target, None, None)

def aim(target, step, **details):
    """One step of the aim setup. Returns None, or why it was refused."""

    answer = _ask(target, "/aim", {"step": step, **details})

    if answer.get("ok"):
        return None

    return str(answer.get("why") or "Birdy refused that.")

def picture(target, path):
    """A JPEG from the Birdy: /frame.jpg or /strobe.jpg?<putt>."""

    try:
        # The first frame waits for the camera to start.
        with _opener.open(f"http://{target}{path}", timeout=9) as reply:
            body = reply.read(MAX_PICTURE)

    except Exception as error:
        raise BirdyError(f"{type(error).__name__}: {error}") from error

    if not body.startswith(b"\xff\xd8"):
        raise BirdyError("not a picture")

    return body

# ============================================================
# Finding it
# ============================================================

def _ip_addresses():
    """What `ip` says about this Pi's addresses, as JSON text."""

    try:
        return subprocess.run(
            ["ip", "-j", "-4", "addr", "show", "up"], text=True,
            capture_output=True, timeout=10,
            env=execution.child_environment(),
        ).stdout

    except (OSError, subprocess.TimeoutExpired):
        return ""

def own_networks():
    """[(own address, network)] for each network this Pi is on."""

    try:
        links = json.loads(_ip_addresses())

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

def _named_hosts(names):
    """{address: name} for those names that this Pi can look up."""

    found = {}

    for name in names:
        try:
            found.setdefault(socket.gethostbyname(name), name)

        except OSError:
            continue

    return found

def _announced():
    """{address: name} of what calls itself a Birdy here (mDNS)."""

    try:
        from zeroconf import ServiceBrowser, Zeroconf

    except ImportError:  # not there on Python before 3.11
        return {}

    found = {}

    class Listener:
        def add_service(self, network, kind, name):
            service = network.get_service_info(kind, name, 1000)

            if service is None:
                return

            host = str(service.server or "").rstrip(".").lower()

            for address in service.parsed_addresses():
                if ":" not in address:
                    found[address] = host

        def update_service(self, *_args):
            pass

        def remove_service(self, *_args):
            pass

    try:
        network = Zeroconf()

    except OSError:  # no network at all
        return {}

    try:
        ServiceBrowser(network, "_birdy._tcp.local.", Listener())
        sleep(1.5)

    finally:
        network.close()

    return dict(found)

def find():
    """Addresses of every Birdy on this Pi's networks (a few seconds)."""

    networks = own_networks()
    own = {str(address) for address, _network in networks}

    hosts = {
        str(host) for _own, network in networks for host in network.hosts()
    }

    announced = _announced()

    # A name is kept instead of the number when it leads to the same
    # place: it still works after the router hands out a new address.
    named = _named_hosts([
        name for name in announced.values() if clean_address(name)
    ] + list(NAMES))
    hosts = (hosts | named.keys() | announced.keys()) - own

    if not hosts:
        return []

    with ThreadPoolExecutor(max_workers=64) as pool:
        found = [host for host in pool.map(_probe, hosts) if host]

    found.sort(key=ipaddress.ip_address)
    log(f"Birdy: searched {len(hosts)} addresses, found "
        f"{', '.join(found) or 'none'}.")

    return [f"{named.get(host, host)}:{PORT}" for host in found]

# ============================================================
# Placement checks
# ============================================================

BALL_MM = 42.67
WIDTH, HEIGHT = 640, 400

def placement(ball, ltr, light=None):
    """[(ok, name, value, advice)] like the checks on Birdy's own page.

    light is what the browser measured on the picture: the ball's mean
    brightness and the share of it that is blown out.
    """

    wide = WIDTH / (2 * ball["r"] / BALL_MM) / 10
    across = ball["x"] / WIDTH * 100
    start = across if ltr else 100 - across
    down = ball["y"] / HEIGHT * 100

    checks = [
        (60 <= wide <= 100, "Distance", f"{wide:.0f} cm wide",
         "Move Birdy back." if wide < 60
         else "Move Birdy closer." if wide > 100 else ""),
        (10 <= start <= 30, "Ball position", f"{start:.0f}% in",
         "" if 10 <= start <= 30
         else f"Put the ball in the square on the "
              f"{'left' if ltr else 'right'}."),
        (45 <= down <= 80, "Height", f"{down:.0f}% down",
         "Aim the camera up a little." if down < 45
         else "Aim the camera down a little." if down > 80 else ""),
    ]

    if light:
        mean, hot = light["mean"], light["hot"]
        bright = mean > 225 or hot >= 0.05
        checks.append((
            mean >= 90 and not bright, "Light", f"{mean:.0f} of 255",
            "Too bright. Lower gain or exposure." if bright
            else "Too dark. Add light first, then raise gain."
            if mean < 90 else "",
        ))

    return checks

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
