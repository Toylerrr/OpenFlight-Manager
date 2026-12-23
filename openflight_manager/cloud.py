"""OpenFlight cloud uploader linking and status."""

import asyncio
import json
import os
import re
import subprocess
from pathlib import Path

from nicegui import ui

from . import execution, openflight, ops243, transfer
from .paths import SOURCE
from .logs import _safe_set, log, notify


# ============================================================
# OpenFlight cloud uploader
# ============================================================
#
# OpenFlight's `openflight-cloud` uploader keeps its server and its
# device token in ~/.config/openflight/cloud.json (mode 0600). The
# manager changes only the endpoint there and pairs through the
# uploader's own `link` command, so the file stays OpenFlight's. The
# endpoint is deliberately NOT a manager setting: it never travels
# in exports, profiles or settings QRs.

CLOUD_CONFIG_PATH = Path.home() / ".config" / "openflight" / "cloud.json"

# OpenFlight's own default, used only when its source cannot be read.
_CLOUD_ENDPOINT_FALLBACK = "https://flightweb.fly.dev"

_CLOUD_LINK_LINE = re.compile(r"Go to (\S+) and enter code:\s*(\S+)")

# Settings-tab widgets, assigned by build_ui().
cloud_endpoint_input = None
cloud_status_label = None
cloud_link_button = None
cloud_raw_switch = None

def cloud_default_endpoint():
    """The upload server OpenFlight uses when none is configured."""

    config_source = SOURCE / "src" / "openflight" / "cloud" / "config.py"

    try:
        match = re.search(
            r"""^DEFAULT_ENDPOINT\s*=\s*["']([^"']+)["']""",
            config_source.read_text(encoding="utf-8"),
            re.MULTILINE,
        )

        if match:
            return match.group(1).rstrip("/")

    except OSError:
        pass

    return _CLOUD_ENDPOINT_FALLBACK

def load_cloud_config():
    """cloud.json as a dict; {} when it is absent or unreadable."""

    try:
        data = json.loads(CLOUD_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}

def cloud_endpoint_override():
    """The configured server, or "" when OpenFlight's default applies."""

    endpoint = str(load_cloud_config().get("endpoint") or "")
    endpoint = endpoint.strip().rstrip("/")

    return "" if endpoint == cloud_default_endpoint() else endpoint

def cloud_endpoint():
    """The server uploads actually go to."""

    return cloud_endpoint_override() or cloud_default_endpoint()

def _write_cloud_config(data):
    """Atomically write cloud.json, never world-readable (bearer token)."""

    CLOUD_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)

    temporary = CLOUD_CONFIG_PATH.with_name(CLOUD_CONFIG_PATH.name + ".tmp")

    descriptor = os.open(
        str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")

    os.chmod(temporary, 0o600)
    os.replace(temporary, CLOUD_CONFIG_PATH)

def normalize_cloud_endpoint(value):
    """A typed server as stored: "" for OpenFlight's default.

    Raises ValueError for anything that is not an http(s) URL.
    """

    endpoint = (value or "").strip().rstrip("/")

    if endpoint and not endpoint.startswith(("http://", "https://")):
        raise ValueError(f"Invalid cloud upload server: {endpoint!r}")

    return "" if endpoint == cloud_default_endpoint() else endpoint

def cloud_is_linked():
    """True when cloud.json holds a device token and id."""

    data = load_cloud_config()

    return bool(data.get("device_token") and data.get("device_id"))

def cloud_server_healthy(endpoint, timeout=6):
    """True when `endpoint` answers the uploader's health check."""

    import urllib.request

    try:
        with urllib.request.urlopen(
                f"{endpoint.rstrip('/')}/v1/health",
                timeout=timeout) as response:
            return 200 <= response.status < 300

    except Exception:
        return False

def set_cloud_endpoint(value):
    """Point the uploader at `value`; blank means OpenFlight's default.

    A device token belongs to the server that issued it, so a real
    server change clears the link: uploads stop until the rig is
    linked to the new server. Returns True when the rig was unlinked
    by the change. Raises ValueError for a URL that is not http(s).
    """

    endpoint = normalize_cloud_endpoint(value)

    if endpoint == cloud_endpoint_override():
        return False

    data = load_cloud_config()
    unlinked = bool(data.get("device_token") or data.get("device_id"))

    if endpoint:
        data["endpoint"] = endpoint
    else:
        data.pop("endpoint", None)   # OpenFlight falls back to its default

    if "device_token" in data or "device_id" in data:
        data["device_token"] = ""
        data["device_id"] = ""

    try:
        _write_cloud_config(data)
    except OSError as error:
        raise ValueError(f"Could not save the cloud server: {error}")

    log(f"Cloud upload server set to {endpoint or cloud_default_endpoint()}"
        + (" (default)" if not endpoint else "")
        + ("; this rig was unlinked from the previous server."
           if unlinked else "."))

    return unlinked

def cloud_status_text():
    """One line on where uploads go and whether this rig is linked."""

    data = load_cloud_config()
    endpoint = cloud_endpoint()

    if data.get("device_token") and data.get("device_id"):
        state = "linked"

        if data.get("enabled") is False:
            state += ", uploads paused"

        return (f"{state.capitalize()} to {endpoint} "
                f"(device {str(data['device_id'])[:8]})")

    return f"Not linked to {endpoint}. Uploads are off until you link."

def refresh_cloud_status():
    """Re-read cloud.json into the Settings-tab cloud controls."""

    if cloud_status_label is not None:
        _safe_set(cloud_status_label, cloud_status_text())

    if cloud_link_button is not None:
        _safe_set(cloud_link_button,
                  "RELINK CLOUD" if cloud_is_linked() else "LINK CLOUD")

    if cloud_raw_switch is not None:
        cloud_raw_switch.set_value(
            load_cloud_config().get("upload_raw") is True)

async def run_cloud_cli(*arguments, timeout=180):
    """Run `openflight-cloud <arguments>` in OpenFlight's venv.

    Returns (succeeded, output lines). The uploader never prints the
    device token, so its output is safe to log and show.
    """

    python = await asyncio.to_thread(ops243.server_python)

    if python is None or not openflight.is_installed():
        return False, ["OpenFlight is not installed."]

    command = [str(python), "-m", "openflight.cloud.cli", *arguments]

    log("$ openflight-cloud " + " ".join(arguments))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            command,
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    except subprocess.TimeoutExpired:
        return False, [f"Timed out after {timeout} s."]

    except OSError as error:
        return False, [f"Could not run the uploader: {error}"]

    lines = (result.stdout or "").strip().splitlines()

    for line in lines:
        log(f"[cloud] {line}")

    return result.returncode == 0, lines

async def confirm_action(question, action_label):
    """A yes/no dialog; True only when the action is confirmed."""

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        ui.label(question).classes("text-body1")

        with ui.row().classes("w-full"):
            ui.button(
                "CANCEL", icon="close",
                on_click=lambda: dialog.submit(False),
            ).classes("of-md-btn flex-grow")

            ui.button(
                action_label, icon="check",
                on_click=lambda: dialog.submit(True),
            ).classes("of-md-btn flex-grow").props("color=primary")

    return await dialog is True

async def link_cloud(on_finish=None):
    """Pair this rig with the upload server via `openflight-cloud link`.

    The uploader prints a code and polls the server until the code is
    approved on its /link page (or expires), then stores the device
    token itself. The dialog mirrors the code, plus a QR of the /link
    page so a phone can open it.
    """

    if not openflight.is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(ops243.server_python)

    if python is None:
        notify("OpenFlight's Python environment is missing. "
               "Run the setup first.", type="negative")
        return

    endpoint = cloud_endpoint()

    log(f"Linking this rig to the cloud at {endpoint}...")

    try:
        proc = await asyncio.to_thread(
            subprocess.Popen,
            [str(python), "-u", "-m", "openflight.cloud.cli", "link"],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )

    except OSError as error:
        log(f"Cloud link could not start: {error}")
        notify("Could not start the cloud link. Check logs.",
               type="negative")
        return

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        ui.label("LINK CLOUD").classes(
            "of-section text-subtitle1 font-bold")

        with ui.row().classes("items-center no-wrap gap-4"):
            link_qr = ui.image("").classes("of-qr-image").props(
                "fit=contain")
            link_qr.set_visibility(False)

            with ui.column().classes("of-qr-text"):
                code_label = ui.label("").classes(
                    "text-h4 font-mono font-bold")

                message = ui.label(
                    f"Contacting {endpoint}..."
                ).classes("text-caption")

        cancelled = {"on": False}

        def cancel():
            if proc.poll() is None:
                cancelled["on"] = True
                proc.terminate()
            else:
                dialog.close()

        close_button = ui.button(
            "CANCEL", icon="close", on_click=cancel,
        ).classes("of-md-btn w-full")

    dialog.open()

    last_line = ""

    try:
        while True:
            line = await asyncio.to_thread(proc.stdout.readline)

            if not line:
                break

            text = line.strip()

            if not text:
                continue

            last_line = text
            log(f"[cloud] {text}")

            match = _CLOUD_LINK_LINE.search(text)

            if match:
                link_url, code = match.groups()

                _safe_set(code_label, code)
                _safe_set(message,
                          f"Open {link_url} (or scan the QR), sign in "
                          "and approve this code.")

                try:
                    link_qr.set_source(
                        "data:image/png;base64,"
                        + transfer.render_settings_qr(link_url))
                    link_qr.set_visibility(True)
                except Exception:
                    pass   # the code and URL still show

        await asyncio.to_thread(proc.wait)

    except Exception as error:
        log(f"Cloud link error: {error}")

        if proc.poll() is None:
            proc.terminate()

    if cancelled["on"]:
        log("Cloud link cancelled.")
        dialog.close()

    elif proc.returncode == 0:
        log("Cloud link complete.")

        _safe_set(message, f"Linked to {endpoint}. Uploads are on.")
        _safe_set(close_button, "CLOSE")

        notify("This rig is linked to the cloud.", type="positive",
               timeout=5)

    else:
        _safe_set(message, f"Not linked: {last_line or 'see Logs'}")
        _safe_set(close_button, "CLOSE")

    if on_finish is not None:
        on_finish()
