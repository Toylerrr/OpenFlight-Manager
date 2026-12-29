"""Settings export/import as files and QR codes."""

import asyncio
import base64
import io
import json
import subprocess
import zlib
from pathlib import Path

from nicegui import ui

from . import (
    dashboard, execution, launcher, openflight, ops243, profiles,
    settings_ui,
)
from .paths import SOURCE, asset_text
from .config import DEFAULT_SETTINGS, save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .logs import _safe_set, log


# ============================================================
# Settings export / import
# ============================================================

SETTINGS_FILE_TYPES = ("JSON files (*.json)",)

# QR handoff between the manager and a phone: the whole settings
# payload is compact JSON, zlib-deflated and base64url'd. The
# current payload (OFC1) carries ALL settings with compacted key
# names, so a rig's full configuration transfers exactly as-is
# even when the receiving rig has different defaults; the legacy
# full format (OFM1) remains decode-able.
QR_PAYLOAD_PREFIX = "OFM1:"
QR_COMPACT_PREFIX = "OFC1:"

PREVIEW_PATH = Path("/tmp/of_qr_preview.jpg")
QR_RESULT_PATH = Path("/tmp/of_qr_result.json")

_QR_ALPHABET = (
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz-_"
)

def _qr_keymap():
    """Settings names -> 2-char compact codes (deterministic)."""

    keys = [
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ]

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, _kind, _hint, _choices in entries:
            keys.append(key)

    return {
        key: _QR_ALPHABET[index // 64] + _QR_ALPHABET[index % 64]
        for index, key in enumerate(keys)
    }

def _qr_code_reverse():
    return {code: name for name, code in _qr_keymap().items()}

def _flag_default(key, kind):
    """Starting value a flag has when absent from settings."""

    default_flags = DEFAULT_SETTINGS.get("flags") or {}

    if key in default_flags:
        return default_flags[key]

    return (
        False if kind == "bool"
        else None if kind in ("int", "float")
        else ""
    )

def settings_qr_payload():
    """The configuration as a MINIMIZED QR payload (OFC1).

    Space tricks, in order of impact:
      - booleans: only True-valued flags are encoded (absent
        decodes to False on the receiver)
      - unset/empty values are omitted (decode falls back to
        "not passed")
      - whole floats are written without the trailing ".0"
      - key names become 2-character codes
    Booleans and unset states therefore do not survive
    manager-version differences, but same-version managers
    decode to exactly the sending rig's effective values.
    """

    keymap = _qr_keymap()

    top = {}

    for key in (
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ):
        value = settings.get(key)

        if value in (None, "", False):
            continue

        top[keymap[key]] = value

    flags = settings.get("flags") or {}

    compact = {"s": top, "f": {}}

    for group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            value = flags.get(key, _flag_default(key, kind))
            code = keymap[key]

            if kind == "bool":
                if value:
                    compact["f"][code] = 1

                continue

            if value in (None, ""):
                continue

            if isinstance(value, float) and value.is_integer():
                value = int(value)

            compact["f"][code] = value

    blob = base64.urlsafe_b64encode(
        zlib.compress(json.dumps(compact, separators=(",", ":"))
                      .encode("utf-8"), 9)
    ).decode("ascii")

    return QR_COMPACT_PREFIX + blob

def parse_qr_payload(payload):
    """Decode a QR payload into sanitized settings, or None."""

    try:
        text = (payload or "").strip()

        if text.startswith(QR_COMPACT_PREFIX):
            blob = text[len(QR_COMPACT_PREFIX):]

            raw = zlib.decompress(
                base64.urlsafe_b64decode(blob.encode("ascii"))
            ).decode("utf-8")

            compact = json.loads(raw)
            reverse = _qr_code_reverse()

            if not isinstance(compact, dict):
                return None

            merged = {
                **DEFAULT_SETTINGS,
                "flags": {**DEFAULT_SETTINGS.get("flags", {})},
            }

            for code, value in (compact.get("s") or {}).items():
                name = reverse.get(code)

                if name in merged and name != "flags":
                    merged[name] = value

            for code, value in (compact.get("f") or {}).items():
                name = reverse.get(code)

                if name is not None:
                    merged["flags"][name] = value

            return profiles._sanitize_imported_settings(merged)

        if text.startswith(QR_PAYLOAD_PREFIX):
            # Legacy OFM1: full-JSON format from earlier builds.
            blob = text[len(QR_PAYLOAD_PREFIX):]

            raw = zlib.decompress(
                base64.urlsafe_b64decode(blob.encode("ascii"))
            ).decode("utf-8")

            return profiles._sanitize_imported_settings(json.loads(raw))

        return profiles._sanitize_imported_settings(json.loads(text))

    except Exception:
        return None

def render_settings_qr(payload):
    """Render a payload as a PNG (base64 data URI) via segno.

    Scale is generous: fewer, fatter modules decode far better
    in low-resolution camera frames.
    """

    import segno

    qr = segno.make(payload, error="l")

    buffer = io.BytesIO()
    qr.save(buffer, kind="png", scale=12, border=4, light="#f4f2ec")

    return base64.b64encode(buffer.getvalue()).decode("ascii")


CAMERA_QR_SCRIPT = asset_text("scripts/camera_qr_scan.py")

async def show_settings_qr():
    """Display the current settings as a scannable QR code."""

    error = settings_ui.apply_configuration()

    if error:
        ui.notify(
            f"Cannot export: {error}",
            type="negative",
        )
        return

    payload = settings_qr_payload()
    png = render_settings_qr(payload)

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        with ui.row().classes("items-center no-wrap gap-4"):
            ui.image(f"data:image/png;base64,{png}").classes(
                "of-qr-image"
            ).props("fit=contain")

            ui.label(
                "Photograph this to carry every setting and "
                "flag. To import on another rig: show this QR "
                "from your phone (or any QR generator) and tap "
                "SCAN QR FROM CAMERA there."
            ).classes("text-caption opacity-60 of-qr-text")

        ui.button("CLOSE", icon="close", on_click=dialog.close
                  ).classes("of-md-btn w-full")

    dialog.open()

async def scan_settings_from_camera():
    """Live camera preview; scan for a settings QR until decoded.

    Runs the capture in a subprocess of the OpenFlight venv and
    mirrors its frames into the dialog; the subprocess fully
    releases the camera on every exit path.
    """

    if not openflight.is_installed():
        ui.notify("Install OpenFlight first.", type="negative")
        return

    python = await ops243.ensure_camera_packages()

    if python is None:
        ui.notify(
            "Camera stack unavailable. "
            "Stop OpenFlight and try again.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    log("Opening camera preview; looking for a settings QR...")

    # The camera's usual owner is the OpenFlight server itself;
    # refuse early with a clear message instead of retrying into
    # a wall.
    try:
        check = await asyncio.to_thread(
            subprocess.run,
            ["pgrep", "-f", "openflight-server"],
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=5000,
        )

        if check.returncode == 0:
            pids = " ".join(check.stdout.split())

            log(f"Scan blocked: openflight-server running ({pids})")

            ui.notify(
                "OpenFlight is running and owns the camera. "
                "Stop it first, then scan.",
                type="warning",
                timeout=0,
                close_button="Dismiss",
            )
            return

    except Exception:
        pass  # pgrep unavailable: let the scan script report

    PREVIEW_PATH.unlink(missing_ok=True)
    QR_RESULT_PATH.unlink(missing_ok=True)

    proc = await asyncio.to_thread(
        subprocess.Popen,
        [str(python), "-I", "-c", CAMERA_QR_SCRIPT, "60"],
        cwd=SOURCE,
        env=execution.child_environment(),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-scan-card"):
        with ui.row().classes("items-center no-wrap gap-4"):
            with ui.element("div").classes("of-scan-wrap"):
                preview = ui.image("").classes(
                    "of-qr-image of-mirror of-preview"
                )
                with ui.element("div").classes("of-scan-guide"):
                    pass

            with ui.column().classes("of-scan-info"):
                status_message = ui.label(
                    "Starting camera..."
                ).classes("text-caption of-scan-message")

                status_resolution = ui.label("").classes(
                    "text-caption font-mono"
                )

                status_frames = ui.label("").classes(
                    "text-caption font-mono"
                )

                status_seen = ui.label("").classes(
                    "text-caption font-mono of-scan-accent"
                )

        running = {"on": True}

        stop_button = ui.button(
            "STOP PREVIEW",
            icon="close",
            on_click=lambda: (
                proc.terminate()
                if running["on"] and proc.poll() is None
                else dialog.close()
            ),
        ).classes("of-md-btn w-full")

    dialog.open()

    preview_signature = ""

    try:
        frames_checked = 0

        while True:
            await asyncio.sleep(0.5)

            if proc.poll() is not None:
                break

            # Live scan diagnostics from the capture script.
            try:
                scan_state = json.loads(
                    QR_RESULT_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                scan_state = None

            if isinstance(scan_state, dict) and (
                    scan_state.get("resolution")
                    or scan_state.get("frames") is not None):
                frames_checked = int(
                    scan_state.get("frames", 0))

                resolution = str(
                    scan_state.get("resolution", "unknown"))

                decoder = str(scan_state.get("decoder", ""))

                seen = int(scan_state.get("qr_seen", 0))

                _safe_set(
                    status_resolution,
                    f"resolution: {resolution}"
                    + (f" · {decoder}" if decoder else ""),
                )

                _safe_set(
                    status_frames,
                    f"frames scanned: {frames_checked}",
                )

                if seen:
                    _safe_set(
                        status_seen,
                        f"QR visible: {seen} (decoding)",
                    )

                else:
                    _safe_set(status_seen, "")

            try:
                bytes_read = PREVIEW_PATH.read_bytes()
            except OSError:
                continue

            signature = len(bytes_read)

            if signature == preview_signature:
                continue

            preview_signature = signature

            # Simple source swap on a live ui.image: this is the
            # revision that reliably displays on the kiosk. Throttled
            # to ~2 fps so the per-frame flash stays modest.
            encoded = base64.b64encode(bytes_read).decode("ascii")
            source = f"data:image/jpeg;base64,{encoded}"

            try:
                with preview.client:
                    preview.set_source(source)
            except RuntimeError:
                # Client deleted: the dialog was closed/rebuilt.
                break

        out, _ = await asyncio.to_thread(proc.communicate)

        outcome = ops243._parse_ops_check_output(out)

    except Exception as error:
        log(f"Preview error: {error}")

        if proc.poll() is None:
            proc.terminate()

        await asyncio.to_thread(proc.communicate)

    _safe_set(stop_button, "CLOSE")

    result = None

    try:
        text = QR_RESULT_PATH.read_text(encoding="utf-8")
        result = json.loads(text)
    except (OSError, json.JSONDecodeError):
        pass

    if not result and outcome:
        result = outcome

    payload = (result or {}).get("payload") or ""

    if result and result.get("decoder"):
        log(f"QR decoder: {result['decoder']}")

    if not result or not result.get("ok") and not payload:
        error = str((result or {}).get("error", "unknown"))

        log(f"Camera QR scan failed: {error}")

        if result and result.get("busy"):
            _safe_set(status_message, "Camera busy: Is OpenFlight running?")
        else:
            _safe_set(status_message, f"Scan failed: {error[:80]}")

        return

    payload = result.get("payload") or ""

    if not payload:
        _safe_set(status_message, "No QR decoded. Try brightness/focus.")
        return

    cleaned = parse_qr_payload(payload)

    if cleaned is None:
        log(f"QR decoded but not recognized: {payload[:60]}...")

        _safe_set(status_message, "That QR is not a settings QR.")
        return

    # Show what would change and let the operator approve it.
    changes = settings_diff_lines(cleaned)

    if not changes:
        _safe_set(status_message, "No changes: the QR matches this rig.")

        ui.notify(
            "The scanned QR matches the current settings.",
            type="info",
            timeout=4000,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"The QR would change {len(changes)} "
            + ("setting:" if len(changes) == 1 else "settings:")
        ).classes("of-section text-caption")

        with ui.scroll_area().classes("of-diff-scroll"):
            for line in changes:
                ui.label(line).classes(
                    "text-caption font-mono of-diff-line"
                )

        with ui.row().classes("w-full"):
            ui.button(
                "DISCARD",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow").props("color=negative")

            ui.button(
                "IMPORT",
                icon="download",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    approved = await confirm

    if approved is not True:
        _safe_set(status_message, "Import discarded.")

        log("Camera QR import discarded by the operator.")

        ui.notify("Import discarded.", type="info", timeout=3000)
        return

    # The update channel belongs to the rig, not the export: an
    # imported file never moves a rig on or off beta.
    cleaned["update_channel"] = settings.get("update_channel", "stable")
    cleaned["show_logs"] = bool(settings.get("show_logs", False))
    cleaned["active_profile"] = str(settings.get("active_profile") or "")
    cleaned["birdy_address"] = str(settings.get("birdy_address") or "")

    settings.clear()
    settings.update(cleaned)

    save_settings()

    profiles._apply_settings_to_widgets()

    dashboard.update_config_summary()

    _safe_set(status_message, "Settings imported from the QR.")

    log("Settings imported from camera-scanned QR "
        f"({len(changes)} changes).")

    ui.notify(
        "Settings imported from the QR.",
        type="positive",
        timeout=5000,
    )

def settings_diff_lines(incoming):
    """Human-readable old -> new lines for a QR/settings import."""

    def fmt(kind, value):
        if value in (None, ""):
            return "not set"

        if kind == "bool":
            return "on" if value else "off"

        # Imports store numbers as floats; 35 and 35.0 are the same
        # setting and must not show up as a change.
        if isinstance(value, float) and value.is_integer():
            value = int(value)

        return str(value)

    lines = []

    for key in (
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ):
        new = incoming.get(key)
        old = settings.get(key)

        if new != old:
            lines.append(f"{key}: {old!r} -> {new!r}")

    old_flags = settings.get("flags") or {}
    new_flags = incoming.get("flags") or {}

    for group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            new = new_flags.get(key, _flag_default(key, kind))
            old = old_flags.get(key, _flag_default(key, kind))

            old_text = fmt(kind, old)
            new_text = fmt(kind, new)

            # Compare formatted values: None and "" mean the same
            # thing ("not passed") and must not produce noise.
            if old_text == new_text:
                continue

            lines.append(
                f"{launcher.flag_name(key)}: "
                f"{old_text} -> {new_text}"
            )

    return lines
