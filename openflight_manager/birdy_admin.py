"""Managing a paired Birdy: Wi-Fi, updates, restart and shut down.

These go to a second address on the Birdy (HTTPS, port 8443) and need
the key it hands out when paired. Its certificate is home-made, so no
authority vouches for it: the Manager remembers the certificate seen
while pairing and sends nothing to a Birdy that shows another one.

The addresses are described in docs/API.md in the openflight-birdy
repository. Older Birdys have none of this; info() returns None then.
"""

import asyncio
import hashlib
import http.client
import json
import os
import re
import ssl

from . import birdy, hotspot, system_settings
from .logs import log
from .paths import CONFIG


# Kept out of settings.json, which can be exported and shared.
KEYS_FILE = CONFIG / "birdy-keys.json"

MANAGER_NAME = "OpenFlight Manager"

TIMEOUT = 6
SCAN_TIMEOUT = 30

# How long the Birdy looks for a network that is about to appear.
FOLLOW_SECONDS = 120


class AdminError(birdy.BirdyError):
    """A refused or failed request, worded for the screen."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ============================================================
# Keys
# ============================================================

def _load():
    try:
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))

    except (OSError, ValueError):
        return {}

    if not isinstance(data, dict):
        return {}

    return {key: value for key, value in data.items()
            if isinstance(value, dict)}

def _save(data):
    temporary = KEYS_FILE.with_name(KEYS_FILE.name + ".tmp")
    temporary.unlink(missing_ok=True)

    # Private from the first byte on.
    with os.fdopen(
        os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w", encoding="utf-8",
    ) as handle:
        json.dump(data, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())

    os.replace(temporary, KEYS_FILE)

def pairing(birdy_id):
    """{'key', 'fingerprint', 'port'} for a paired Birdy, or None."""

    entry = _load().get(birdy_id or "")

    if entry is None or not {"key", "fingerprint", "port"} <= entry.keys():
        return None

    return entry

def paired_at(target):
    """The id of the paired Birdy last seen at target, or None."""

    for birdy_id, entry in _load().items():
        if entry.get("address") == target:
            return birdy_id

    return None

def note_address(birdy_id, target):
    """Remember where a paired Birdy is, to know it when it moves.

    Without an id, the Birdy at target is asked for it.
    """

    data = _load()

    if not data:
        return

    if birdy_id is None:
        try:
            birdy_id = (info(target) or {}).get("id")

        except birdy.BirdyError:
            return

    changed = False

    for known, entry in data.items():
        address = target if known == birdy_id else entry.get("address")

        # Another Birdy may have had this address before.
        if known != birdy_id and address == target:
            address = None

        if entry.get("address") != address:
            entry["address"] = address
            changed = True

    if changed:
        _save(data)

def forget_key(birdy_id):
    data = _load()

    if data.pop(birdy_id, None) is not None:
        _save(data)

# ============================================================
# Requests
# ============================================================

def info(target):
    """Who answers at target, or None for a Birdy with old software."""

    try:
        answer = birdy._ask(target, "/api/v1/info")

    except birdy.BirdyError as error:
        if error.status == 404:
            return None

        raise

    if answer.get("device") != "birdy" or not re.fullmatch(
        r"[0-9a-f]{16}", str(answer.get("id")),
    ):
        raise birdy.BirdyError("unexpected answer")

    return answer

def _call(host, port, path, body=None, key=None, fingerprint=None,
          timeout=TIMEOUT):
    """One request; returns (answer, certificate fingerprint)."""

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # compared below instead

    link = http.client.HTTPSConnection(
        host, port, timeout=timeout, context=context,
    )

    try:
        link.connect()
        seen = hashlib.sha256(link.sock.getpeercert(True)).hexdigest()

        # Before anything is sent, so a stand-in never gets the key.
        if fingerprint is not None and seen != fingerprint:
            raise AdminError(
                "certificate",
                "This Birdy's identity has changed since it was paired. "
                "Pair it again if you reinstalled it.",
            )

        headers = {"Authorization": f"Bearer {key}"} if key else {}

        if body is not None:
            headers["Content-Type"] = "application/json"

        link.request(
            "GET" if body is None else "POST", path,
            None if body is None else json.dumps(body).encode(), headers,
        )
        reply = link.getresponse()
        text = reply.read(birdy.MAX_REPLY)

    except (OSError, http.client.HTTPException) as error:
        raise AdminError("no_answer", "Birdy did not answer.") from error

    finally:
        link.close()

    try:
        answer = json.loads(text)

    except ValueError:
        answer = None

    if not isinstance(answer, dict):
        raise AdminError("failed", "Birdy sent an answer that makes no sense.")

    if reply.status not in (200, 202):
        raise AdminError(
            str(answer.get("error") or "failed"),
            str(answer.get("message") or "Birdy refused that."),
        )

    return answer, seen

def pair(target):
    """Pair with the Birdy at target; returns its id."""

    about = info(target)

    if about is None:
        raise AdminError("old", "This Birdy's software is too old to pair.")

    host, port = target.rpartition(":")[0], int(about.get("admin_port") or 8443)
    state, fingerprint = _call(host, port, "/api/v1/pair")

    if not state.get("open"):
        raise AdminError("pairing_closed", "Pairing is closed.")

    answer, _seen = _call(
        host, port, "/api/v1/pair", {"name": MANAGER_NAME},
        fingerprint=fingerprint,
    )

    if answer.get("id") != about["id"] \
            or not re.fullmatch(r"[0-9a-f]{64}", str(answer.get("key"))):
        raise AdminError("failed", "Birdy sent an answer that makes no sense.")

    data = _load()
    data[about["id"]] = {
        "key": answer["key"], "fingerprint": fingerprint, "port": port,
        "address": target,
    }
    _save(data)
    log(f"Birdy: paired with {about['id']}.")

    return about["id"]

class Admin:
    """Requests to one paired Birdy."""

    def __init__(self, target, birdy_id):
        self.host = target.rpartition(":")[0]
        self.id = birdy_id
        self.entry = pairing(birdy_id)

        if self.entry is None:
            raise AdminError("unauthorized", "This Birdy isn't paired.")

    def ask(self, path, body=None, timeout=TIMEOUT):
        return _call(
            self.host, self.entry["port"], f"/api/v1/{path}", body,
            self.entry["key"], self.entry["fingerprint"], timeout,
        )[0]

    def unpair(self):
        """Forget each other. Works here even if it is switched off."""

        try:
            self.ask("unpair", {})

        except AdminError as error:
            log(f"Birdy: unpair not confirmed: {error}")

        forget_key(self.id)

    def scan(self):
        return self.ask("wifi/scan", timeout=SCAN_TIMEOUT)

    def save_network(self, ssid, password):
        self.ask("wifi/save", {"ssid": ssid, "password": password})

    def join(self, ssid, wait_s=0):
        self.ask("wifi/join", {"ssid": ssid, "wait_s": wait_s})

def current():
    """Admin for the Birdy in use, or None. Asks it who it is."""

    target = birdy.address()

    if not target or not _load():
        return None

    # It may have moved since the Birdy section was last open.
    target = moved(target) or target

    try:
        about = info(target)
        return Admin(target, about["id"]) if about else None

    except birdy.BirdyError:
        return None

def find_again(birdy_id):
    """The address of a paired Birdy that moved, or None."""

    for target in birdy.find():
        try:
            about = info(target)

        except birdy.BirdyError:
            continue

        if about and about["id"] == birdy_id:
            return target

    return None

def moved(target):
    """Where the paired Birdy last seen at target is now.

    None if it is still there, isn't paired or can't be found. It goes
    by the Birdy's id: after a router hands out new addresses, another
    Birdy may answer at the old one. The search asks every address, so
    it also works where the network blocks announcements.
    """

    birdy_id = paired_at(target)

    if birdy_id is None:
        return None

    try:
        if (info(target) or {}).get("id") == birdy_id:
            return None

    except birdy.BirdyError:
        pass

    found = find_again(birdy_id)

    return found if found != target else None

# ============================================================
# This Pi's own networks
# ============================================================

def _psk(text):
    return text if re.fullmatch(r"[ -~]{8,63}|[0-9a-fA-F]{64}", text) else None

async def wifi_details(ask=False):
    """(name, password) of the Wi-Fi this Pi is on, or None.

    The password is None for an open network. With ask, sudo may ask
    for the user's password when the Wi-Fi password is protected.
    """

    uuid = await asyncio.to_thread(hotspot._active_wifi_uuid)

    if not uuid:
        return None

    async def read(field, may_ask=False):
        command = ["nmcli", "-s", "-e", "no", "-g", field,
                   "connection", "show", "uuid", uuid]
        ok, out = await asyncio.to_thread(
            system_settings._run_quiet, command, 10,
        )

        if may_ask and (not ok or not _psk(out)):
            ok, out = await system_settings.run_as_root(
                command, "Sending your Wi-Fi to Birdy needs sudo.",
            )

        return out if ok else ""

    ssid = await read("802-11-wireless.ssid")
    kind = await read("802-11-wireless-security.key-mgmt")

    if not ssid:
        return None

    if not kind:
        return ssid, None

    if kind not in ("wpa-psk", "sae"):
        return None  # company Wi-Fi: no single password to pass on

    password = _psk(await read("802-11-wireless-security.psk", ask))

    return (ssid, password) if password else None

async def hotspot_details(ask=False):
    """(name, password) of this Pi's hotspot, or None if not set up."""

    ssid = (await asyncio.to_thread(hotspot.status))["ssid"]

    if ssid is None:
        return None

    if ask:
        password = await hotspot.password()
    else:
        ok, out = await asyncio.to_thread(
            system_settings._run_quiet,
            ["nmcli", "-s", "-e", "no", "-g",
             "802-11-wireless-security.psk", "connection", "show", "uuid",
             hotspot.UUID], 10,
        )
        password = _psk(out) if ok else None

    return (ssid, password) if password else None

async def share_networks(admin):
    """Give the Birdy this Pi's Wi-Fi and hotspot; returns their names."""

    sent = []

    for details in (await wifi_details(ask=True),
                    await hotspot_details(ask=True)):
        if details and details[0] not in sent:
            await asyncio.to_thread(admin.save_network, *details)
            sent.append(details[0])

    log(f"Birdy: sent {len(sent)} network(s).")

    return sent

# ============================================================
# Bringing the Birdy along when this Pi changes networks
# ============================================================
#
# These never raise and never stop the change: without a Birdy there is
# nothing to do, and one that stays behind can be found again. The
# hotspot ones come before the change: the Birdy stays where it is until
# the hotspot appears.

async def before_hotspot():
    """The hotspot is about to start: the Birdy should follow."""

    admin = await asyncio.to_thread(current)

    if admin is None:
        return

    try:
        details = await hotspot_details()

        if details:
            await asyncio.to_thread(admin.save_network, *details)
            ssid = details[0]
        else:
            ssid = (await asyncio.to_thread(hotspot.status))["ssid"]

        await asyncio.to_thread(admin.join, ssid, FOLLOW_SECONDS)
        log("Birdy: told to follow to the hotspot.")

    except AdminError as error:
        log(f"Birdy: could not be told about the hotspot: {error}")

async def before_hotspot_change(ssid, password, active):
    """The hotspot gets a new name or password."""

    admin = await asyncio.to_thread(current)

    if admin is None:
        return

    try:
        await asyncio.to_thread(admin.save_network, ssid, password)

        if active:
            await asyncio.to_thread(admin.join, ssid, FOLLOW_SECONDS)

    except AdminError as error:
        log(f"Birdy: could not be told about the hotspot: {error}")

async def join_wifi(ssid, password, secure, saved, say=lambda _text: None):
    """Join a network with this Pi and bring a paired Birdy along.

    The Birdy hears about it only once this Pi has been on the network,
    so a wrong password or a network that doesn't work never moves it
    or replaces a password it has. Returns (ok, message) like
    system_settings.wifi_connect.
    """

    def connect():
        return system_settings.wifi_connect(ssid, password, saved=saved)

    admin = await asyncio.to_thread(current)

    if admin is None:
        return await connect()

    if await asyncio.to_thread(hotspot.active):
        return await _join_from_hotspot(admin, ssid, password, secure, connect)

    try:
        wifi = await asyncio.to_thread(admin.ask, "wifi")

    except AdminError:
        wifi = {}

    here = (await asyncio.to_thread(system_settings.wifi_status))["ssid"]
    previous = await asyncio.to_thread(hotspot._active_wifi_uuid)

    # With a cable on either side, the Birdy may be fine where it is.
    together = bool(here and previous and wifi.get("ssid") == here)

    if not together:
        return await connect()

    hotspot.hold()
    ok, message = await connect()

    if not ok:
        await _back_to(previous)
        return ok, message

    current_uuid = await asyncio.to_thread(hotspot._active_wifi_uuid)

    if current_uuid == previous:
        return ok, message

    if secure and not password:
        details = await wifi_details()
        password = details[1] if details and details[0] == ssid else None

    # The other name of the same router, or a cable: no need to go back.
    if await _tell(admin, ssid, password, secure, tries=1):
        return ok, message

    say("Going back for Birdy...")
    told = await _back_to(previous) \
        and await _tell(admin, ssid, password, secure, tries=5)
    say(f"Connecting to {ssid} again...")

    for _attempt in range(3):
        if await _back_to(current_uuid):
            return True, message if told else (
                f"{message} Birdy could not be told and is still on {here}."
            )

        await asyncio.sleep(2)

    return False, (
        f"Could not get back on {ssid}."
        + (" Birdy has moved there, so try it again." if told else "")
    )

async def _tell(admin, ssid, password, secure, tries):
    """Send the Birdy to a network known to work. True if it is going."""

    for attempt in range(tries):
        if attempt:
            await asyncio.sleep(2)

        try:
            await asyncio.to_thread(admin.ask, "wifi", None, 3)

        except AdminError:
            continue

        try:
            if password or not secure:
                await asyncio.to_thread(
                    admin.save_network, ssid, password or None,
                )

            await asyncio.to_thread(admin.join, ssid)
            log(f"Birdy: told to follow to {ssid}.")
            return True

        except AdminError as error:
            log(f"Birdy: could not be told about {ssid}: {error}")
            return False

    return False

async def _back_to(uuid):
    """Be on a saved connection, switching only if needed."""

    ok, active = await asyncio.to_thread(
        system_settings._run_quiet,
        ["nmcli", "-t", "-f", "UUID", "connection", "show", "--active"], 10,
    )

    if ok and uuid in active.split():
        return True

    ok, _out = await hotspot._nmcli(
        ["nmcli", "-w", "45", "connection", "up", "uuid", uuid],
        "Switching Wi-Fi needs sudo.",
    )

    return bool(ok)

async def _join_from_hotspot(admin, ssid, password, secure, connect):
    """Leave the hotspot for a Wi-Fi network.

    The Birdy loses the hotspot then and looks for a network it knows
    by itself, so it only has to know this one. A password it already
    has stays; one added for this is taken back if this Pi fails.
    """

    added = False

    try:
        wifi = await asyncio.to_thread(admin.ask, "wifi")
        known = {entry.get("ssid") for entry in wifi.get("networks") or []}

        if ssid not in known and (password or not secure):
            await asyncio.to_thread(
                admin.save_network, ssid, password or None,
            )
            added = True

    except AdminError as error:
        log(f"Birdy: could not be told about {ssid}: {error}")

    ok, message = await connect()

    if ok:
        return ok, message

    # The Birdy is waiting for the hotspot too.
    if await _back_to(hotspot.UUID) and added:
        for _attempt in range(10):
            try:
                await asyncio.to_thread(
                    admin.ask, "wifi/forget", {"ssid": ssid}, 3,
                )
                break

            except AdminError:
                await asyncio.sleep(2)

        else:
            log(f"Birdy: may still have {ssid} saved.")

    return ok, message

# ============================================================
# A new Birdy, over its own Wi-Fi
# ============================================================

OWN_SSID = "Birdy"
OWN_PASSWORD = "openflight"

async def set_up_over_own_wifi(password, say):
    """Fetch a Birdy that isn't on any network this Pi is on.

    Joins the Birdy's own Wi-Fi, pairs, hands over this Pi's networks
    and goes back. say(text) shows progress. Returns the Birdy's
    address, or raises AdminError.
    """

    if await asyncio.to_thread(hotspot.active):
        raise AdminError(
            "hotspot", "Turn this Pi's hotspot off first (Settings → System).",
        )

    say("Reading this Pi's networks...")
    home = await wifi_details(ask=True)
    shared = await hotspot_details(ask=True)

    if home is None and shared is None:
        raise AdminError(
            "no_network",
            "Connect this Pi to your Wi-Fi or set up its hotspot first, so "
            "there is a network to give to Birdy.",
        )

    previous = await asyncio.to_thread(hotspot._active_wifi_uuid)
    saved = await asyncio.to_thread(system_settings.wifi_saved)
    hotspot.hold()
    birdy_id = None

    try:
        say("Joining Birdy's own Wi-Fi...")
        ok, message = await system_settings.wifi_connect(OWN_SSID, password)

        if not ok:
            raise AdminError("no_answer", message)

        say("Pairing...")
        target = f"{hotspot.ADDRESS}:{birdy.PORT}"
        birdy_id = await _pair_soon(target)
        admin = Admin(target, birdy_id)

        say("Sending your networks to Birdy...")

        for details in filter(None, (home, shared)):
            await asyncio.to_thread(admin.save_network, *details)

        if home:
            await asyncio.to_thread(admin.join, home[0], 30)

    finally:
        say("Going back to your Wi-Fi...")
        hotspot.hold()

        # Or this Pi might pick the Birdy's Wi-Fi by itself one day.
        if OWN_SSID not in saved:
            await system_settings.wifi_forget(OWN_SSID)

        if previous:
            await hotspot._nmcli(
                ["nmcli", "-w", "45", "connection", "up", "uuid", previous],
                "Going back to Wi-Fi needs sudo.",
            )

    if not home:
        raise AdminError(
            "later",
            "Birdy is paired and knows this Pi's hotspot. Turn the hotspot "
            "on, then search for Birdy.",
        )

    say(f"Waiting for Birdy on {home[0]}...")

    for _attempt in range(12):
        found = await asyncio.to_thread(find_again, birdy_id)

        if found:
            return found

        await asyncio.sleep(3)

    raise AdminError(
        "later",
        f"Birdy is paired, but hasn't shown up on {home[0]}. Wait a minute, "
        "then search again.",
    )

async def _pair_soon(target):
    """Pair once the Birdy answers; the Wi-Fi may need a moment."""

    for _attempt in range(10):
        try:
            return await asyncio.to_thread(pair, target)

        except AdminError as error:
            if error.code != "no_answer":
                raise

        except birdy.BirdyError:
            pass

        await asyncio.sleep(2)

    raise AdminError("no_answer", "Birdy did not answer on its own Wi-Fi.")
