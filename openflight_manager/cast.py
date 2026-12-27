"""Casting OpenFlight's /display page to a Chromecast or Google TV.

A Chromecast only opens web pages through a receiver app registered
with Google. DashCast is a public one, also used by Home Assistant and
catt: it loads from the internet and then opens the address it is
given. That address is a small page served here (assets/cast.html). It
frames OpenFlight's /display page, waits when OpenFlight is not
running, and stops the TV's idle timeout. The TV asks this server for
the state every two seconds, which is how the Manager knows that the
picture is really up.

The Manager itself listens on 127.0.0.1 only. The page gets its own
server, with nothing else on it, for as long as the cast lasts.
"""

import json
import socket
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic, sleep

from . import launcher
from .logs import log
from .paths import asset_text


OPENFLIGHT_PORT = 8080

# Seconds to wait for the TV to answer, then to open the page. An older
# Chromecast needs a while to download the receiver app.
CONNECT_TIMEOUT = 10
PAGE_TIMEOUT = 40

# The page checks in every 2 s; after this long it counts as gone.
SEEN_TIMEOUT = 15


class CastError(Exception):
    """A cast problem, worded for the screen."""


# ============================================================
# OpenFlight's display page
# ============================================================

def openflight_port():
    """The port OpenFlight's own web server uses."""

    try:
        args = launcher.build_command()

    except ValueError:  # unbalanced quotes in the extra arguments
        args = []

    port = OPENFLIGHT_PORT

    for index, arg in enumerate(args):
        name, _, value = arg.partition("=")

        if name not in ("--web-port", "-p"):
            continue

        if not value and index + 1 < len(args):
            value = args[index + 1]

        if value.isdigit():
            port = int(value)

    return port

def display_running(port):
    """Whether OpenFlight is serving its display page.

    Asks the page rather than the process, so an OpenFlight that was
    started outside the Manager counts too.
    """

    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/display", timeout=1.5,
        ) as reply:
            return reply.status == 200

    except (OSError, ValueError):
        return False

# ============================================================
# The page server
# ============================================================

class PageServer:
    """Serves the TV page on one address and notes when it is seen."""

    def __init__(self, address):
        self.last_seen = None
        self._page = asset_text("cast.html").encode()

        outer = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def do_GET(self):
                path = self.path.partition("?")[0]

                if path == "/":
                    self._reply("text/html; charset=utf-8", outer._page)

                elif path == "/state":
                    outer.last_seen = monotonic()
                    port = openflight_port()

                    self._reply("application/json", json.dumps({
                        "running": display_running(port),
                        "port": port,
                    }).encode())

                else:
                    self.send_error(404)

            def _reply(self, kind, body):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer((address, 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://{address}:{self._server.server_port}/"

        threading.Thread(
            target=self._server.serve_forever, daemon=True,
        ).start()

    def seen_recently(self):
        return (self.last_seen is not None
                and monotonic() - self.last_seen < SEEN_TIMEOUT)

    def close(self):
        self._server.shutdown()
        self._server.server_close()

def address_towards(host):
    """This Pi's own address on the network that host is on."""

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        # Connecting a UDP socket sends nothing; it picks the route.
        probe.connect((host, 9))

        return probe.getsockname()[0]

# ============================================================
# Finding TVs
# ============================================================

class Finder:
    """Looks for cast devices from creation until close()."""

    def __init__(self):
        # Imported here: only casting needs it, and it adds to the
        # start time and memory of every run.
        from pychromecast import discovery

        self._zeroconf = discovery.create_zeroconf()
        self._browser = discovery.CastBrowser(
            discovery.SimpleCastListener(), self._zeroconf,
        )
        self._browser.start_discovery()

    def devices(self):
        """Devices with a screen, by name."""

        found = [
            info for info in list(self._browser.devices.values())
            # Speakers ("audio") and speaker groups have no screen.
            if info.cast_type in (None, "cast")
        ]

        return sorted(
            found, key=lambda info: (info.friendly_name or "").lower(),
        )

    def close(self):
        # Also closes the zeroconf instance.
        self._browser.stop_discovery()

# ============================================================
# Casting
# ============================================================

class Session:
    """One TV that the display page was sent to."""

    def __init__(self, device, server):
        self.device = device
        self.name = device.friendly_name or "TV"
        self.server = server

    def showing(self):
        return self.server.seen_recently()

# The running cast, if any. The lock keeps a second tap (or a second
# open page) from starting or stopping at the same time.
session = None
_lock = threading.Lock()

def _connect(device):
    import pychromecast
    from pychromecast.models import CastInfo, HostServiceInfo

    cast = pychromecast.Chromecast(
        # By address, so the connection does not need the Finder's mDNS.
        CastInfo(
            {HostServiceInfo(device.host, device.port)}, device.uuid,
            device.model_name, device.friendly_name, device.host,
            device.port, device.cast_type, device.manufacturer,
        ),
        tries=2, retry_wait=1, timeout=CONNECT_TIMEOUT,
    )

    try:
        cast.wait(timeout=CONNECT_TIMEOUT)

    except Exception:
        _disconnect(cast)
        raise

    return cast

def _disconnect(cast):
    try:
        cast.disconnect(timeout=5)

    except Exception as error:
        log(f"Cast: disconnect failed: {error}")

def _open_page(cast, server):
    from pychromecast.controllers.dashcast import DashCastController

    controller = DashCastController()
    cast.register_handler(controller)

    # A DashCast that already opened a page no longer listens for
    # addresses, so it is closed and started afresh.
    if cast.app_id == controller.supporting_app_id:
        cast.quit_app()
        sleep(1)

    failed = threading.Event()

    def on_answer(sent, _response):
        if not sent:
            failed.set()

    # force opens the page in place of the receiver. In a frame, its
    # http address would be blocked: the receiver itself is https.
    # DashCast never confirms a forced address, so the page showing up
    # at our own server is the only proof that it worked.
    controller.load_url(server.url, force=True, callback_function=on_answer)

    deadline = monotonic() + PAGE_TIMEOUT

    while server.last_seen is None:
        if failed.is_set() or monotonic() > deadline:
            if cast.app_id != controller.supporting_app_id:
                raise CastError(
                    f"{cast.name} could not open its cast app. It needs "
                    "an internet connection for that."
                )

            raise CastError(
                f"{cast.name} could not reach this Pi. Check that both are "
                "on the same network, and that it is not a guest network."
            )

        sleep(0.2)

def start(device):
    """Show the display page on device; returns once it is up."""

    global session

    from pychromecast.error import PyChromecastError

    name = device.friendly_name or "the TV"

    with _lock:
        _stop_locked()

        log(f"Cast: connecting to {name} ({device.host}).")

        cast = None
        server = None

        try:
            cast = _connect(device)
            server = PageServer(address_towards(device.host))
            _open_page(cast, server)

        except (CastError, PyChromecastError, OSError) as error:
            log(f"Cast: {name} failed: {type(error).__name__}: {error}")

            if server is not None:
                _quit_receiver(cast)
                server.close()

            if isinstance(error, CastError):
                raise

            raise CastError(
                f"Could not connect to {name}. Check that it is on."
            ) from error

        finally:
            if cast is not None:
                _disconnect(cast)

        session = Session(device, server)
        log(f"Cast: showing on {name} from {server.url}")

def _quit_receiver(cast):
    """Close our page on the TV, but never somebody else's app."""

    from pychromecast.config import APP_DASHCAST

    try:
        if cast.app_id == APP_DASHCAST:
            cast.quit_app()

    except Exception as error:
        log(f"Cast: could not close the TV's app: {error}")

def _stop_locked():
    global session

    if session is None:
        return

    ending, session = session, None

    try:
        cast = _connect(ending.device)

    except Exception as error:
        # Switched off, most likely. If it is only unreachable, the
        # page gives up by itself once its server is gone.
        log(f"Cast: {ending.name} did not answer the stop: {error}")

    else:
        _quit_receiver(cast)
        _disconnect(cast)

    ending.server.close()
    log(f"Cast: stopped on {ending.name}.")

def stop():
    """End the cast and give the TV back."""

    with _lock:
        _stop_locked()
