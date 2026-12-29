"""Named running profiles."""

import asyncio
import json
import subprocess
from datetime import datetime
from pathlib import Path

from nicegui import app, ui

from . import (
    camera_driver, dashboard, dependencies, execution, iwr6843, ops243,
    power, settings_ui, shared, transfer,
)
from .paths import BACKUPS, PROFILES_DIR, SETTINGS_FILE, SOURCE
from .storage import backup_path, read_json_with_backup, write_json_atomic
from .config import DEFAULT_SETTINGS, save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import flag_controls, saved_widget_values
from .logs import log, notify


# ============================================================
# Running profiles
# ============================================================
#
# Named snapshots of the shooting configuration. A profile captures
# everything that changes between rigs' use cases (radar, trigger,
# flags) but deliberately excludes machine-level keys: the web port,
# the OpenFlight branch and the dev repository URLs. Applying a
# profile switches the live configuration in one tap; the QR share
# stays tied to the configuration that is currently active.

PROFILE_EXCLUDED_KEYS = (
    "branch", "web_port", "openflight_repo", "manager_repo",
    "update_channel", "show_logs", "active_profile",
    "birdy_address",
)

def _profile_path(name):
    return PROFILES_DIR / f"{name}.json"

def list_profiles():
    """Sorted profile names found on disk."""

    try:
        return sorted(
            path.stem for path in PROFILES_DIR.glob("*.json")
        )

    except OSError:
        return []

def profile_snapshot():
    """The current settings minus the machine-level keys."""

    return {
        key: value
        for key, value in settings.items()
        if key not in PROFILE_EXCLUDED_KEYS
    }

def _profile_name_valid(name):
    import re

    return bool(name) and bool(
        re.fullmatch(r"[\w\-().][\w \-().]{0,63}", name)
    )

async def save_profile():
    """Snapshot the current configuration under the given name."""

    name = (shared.profile_name_input.value or "").strip()

    if not _profile_name_valid(name):
        notify(
            "Profile name: use letters, numbers, spaces, dots, "
            "dashes or parentheses.",
            type="warning",
        )
        return

    pending_error = flush_pending_settings()

    if pending_error:
        ui.notify(
            f"Blocked: {pending_error}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    existed = _profile_path(name).exists()

    try:
        write_json_atomic(_profile_path(name), profile_snapshot())

    except OSError as io_error:
        log(f"Profile save failed: {io_error}")

        notify(
            "Profile save failed. Check logs.",
            type="negative",
        )
        return

    log(f"Profile {'overwritten' if existed else 'saved'}: {name}")

    _set_active_profile(name)

    notify(
        f"Profile {name} "
        + ("overwritten" if existed else "saved")
        + ".",
        type="positive",
        timeout=4,
    )

    _refresh_profile_ui()

def _set_active_profile(name):
    """Remember which profile the rig is running and refresh."""

    settings["active_profile"] = name or ""
    save_settings()
    dashboard.update_config_summary()

_profile_state_cache = {}

def active_profile_state():
    """(name, state) for the Dashboard's profile card.

    state is "none" (no profile applied), "saved" (settings match
    the profile file), "edited" (changed since it was applied) or
    "missing" (the profile file was deleted or is unreadable).
    """

    name = str(settings.get("active_profile") or "")

    if not name:
        return "", "none"

    path = _profile_path(name)

    try:
        stat = path.stat()
        key = (name, stat.st_mtime_ns, stat.st_size)

        profile = _profile_state_cache.get(key)

        if profile is None:
            profile, _source = read_json_with_backup(path)

            if profile is None:
                return name, "missing"

            _profile_state_cache.clear()
            _profile_state_cache[key] = profile

    except (OSError, json.JSONDecodeError):
        return name, "missing"

    if not isinstance(profile, dict):
        return name, "missing"

    merged = _sanitize_imported_settings({**settings, **profile})

    if merged is None:
        return name, "missing"

    return name, ("edited" if transfer.settings_diff_lines(merged) else "saved")

def _profile_apply_merged(merged):
    """Replace the per-profile keys and refresh the whole UI."""

    for key, value in merged.items():
        # machine-level keys (branch, ports, repo URLs) survive a
        # profile switch: they belong to the rig, not the profile.
        if key in PROFILE_EXCLUDED_KEYS:
            continue

        settings[key] = value

    save_settings()
    _apply_settings_to_widgets()
    dashboard.update_config_summary()

async def apply_profile():
    """Switch the live configuration to the Settings-tab selection."""

    await apply_profile_by_name(shared.profile_select.value)

async def apply_profile_by_name(name):
    """Switch the live configuration to the named profile."""

    if not name:
        notify("Pick a profile first.", type="info", timeout=3)
        return

    pending_error = flush_pending_settings()

    if pending_error:
        ui.notify(
            f"Blocked: {pending_error}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    profile, source = read_json_with_backup(_profile_path(name))

    if source == "backup":
        log(f"Profile {name} was damaged; using its backup copy.")

    if profile is None:
        log(f"Profile read failed ({name}): {source or 'missing'}")

        notify(
            "Could not read that profile.",
            type="negative",
        )
        return

    if not isinstance(profile, dict):
        notify("That profile file is not valid.", type="negative")
        return

    merged = _sanitize_imported_settings({**settings, **profile})

    if merged is None:
        notify("That profile file is not valid.", type="negative")
        return

    changes = transfer.settings_diff_lines(merged)

    if not changes:
        _set_active_profile(name)

        notify(
            f"{name} matches the current configuration.",
            type="info",
            timeout=4,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-loc-card"):
        ui.label(
            f"Applying {name} changes "
            f"{len(changes)} setting"
            + ("" if len(changes) == 1 else "s") + ":"
        ).classes("of-section text-subtitle2 font-bold")

        with ui.scroll_area().classes("of-diff-scroll"):
            for line in changes:
                ui.label(line).classes(
                    "text-body2 font-mono of-diff-line"
                )

        with ui.row().classes("w-full"):
            ui.button(
                "DISCARD",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow").props("color=negative")

            ui.button(
                "APPLY",
                icon="download",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    approved = await confirm

    if approved is not True:
        notify("Profile switch discarded.", type="info", timeout=3)
        return

    settings["active_profile"] = name

    _profile_apply_merged(merged)

    log(f"Profile applied: {name} ({len(changes)} changes).")

    notify(f"Profile {name} applied.", type="positive", timeout=4)

async def delete_profile():
    """Remove the selected profile file from the rig."""

    name = shared.profile_select.value

    if not name:
        notify("Pick a profile first.", type="info", timeout=3)
        return

    def do_delete():
        target = _profile_path(name)

        try:
            target.unlink(missing_ok=True)
            backup_path(target).unlink(missing_ok=True)

        except OSError as io_error:
            log(f"Profile delete failed: {io_error}")

            notify("Profile delete failed. Check logs.", type="negative")
            return

        log(f"Profile deleted: {name}")

        if settings.get("active_profile") == name:
            _set_active_profile("")

        notify(f"Profile {name} deleted.", type="positive", timeout=4)
        _refresh_profile_ui()

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"Delete profile {name} from this rig?"
        ).classes("of-section text-caption")

        with ui.row().classes("w-full"):
            ui.button(
                "KEEP",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow")

            ui.button(
                "DELETE",
                icon="delete",
                on_click=lambda: confirm.submit(True),
            ).props("color=negative").classes("of-md-btn flex-grow")

    if await confirm is True:
        do_delete()

# Every profile select widget across pages, filled by build_ui.
profile_widget_selects = []

def _refresh_profile_ui():
    """Reload every profile select's options from disk."""

    for select in profile_widget_selects:
        if select is None:
            continue

        try:
            with select.client:
                select.options = list_profiles()

                if select.value not in select.options:
                    select.value = None

                select.update()

        except Exception:
            pass

def _sanitize_imported_settings(data):
    """Validate an exported settings dict.

    Returns a clean settings dict, or None when the file is not a
    recognizable export. Unknown/invalid values are ignored in
    favour of the current defaults; flag keys outside the registry
    are dropped.
    """

    if not isinstance(data, dict):
        return None

    clean = {
        **DEFAULT_SETTINGS,
        "flags": {**DEFAULT_SETTINGS.get("flags", {})},
    }

    for key, value in data.items():
        if key != "flags" and key in clean:
            clean[key] = value

    flags_in = data.get("flags")

    if isinstance(flags_in, dict):
        for _group_name, entries in ADVANCED_FLAG_GROUPS:
            for key, kind, _hint, choices in entries:

                if key not in flags_in:
                    continue

                value = flags_in[key]

                if kind == "bool":
                    clean["flags"][key] = bool(value)

                elif kind in ("int", "float"):
                    if value in (None, ""):
                        # Explicitly unset in the export; keep it
                        # unset instead of resurrecting defaults.
                        clean["flags"][key] = None
                        continue

                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        clean["flags"][key] = None
                        continue

                    clean["flags"][key] = (
                        int(number)
                        if kind == "int"
                        else number
                    )

                elif key == "ballistics_model":
                    if value is None or value in ("", "physics", "legacy"):
                        clean["flags"][key] = "" if value is None else value

                elif kind == "choice":
                    if value is None or value == "" or value in choices:
                        clean["flags"][key] = value if value is not None else ""

                else:
                    if value is None:
                        clean["flags"][key] = ""
                    elif isinstance(value, str):
                        clean["flags"][key] = value.strip()

    try:
        clean["web_port"] = int(clean["web_port"])

        if not 1 <= clean["web_port"] <= 65535:
            raise ValueError(clean["web_port"])

    except (TypeError, ValueError):
        clean["web_port"] = DEFAULT_SETTINGS["web_port"]

    if clean.get("trigger") not in ("sound", "speed", "hardware"):
        clean["trigger"] = DEFAULT_SETTINGS["trigger"]

    for key in ("ops_port", "extra_args"):
        if not isinstance(clean.get(key), str):
            clean[key] = DEFAULT_SETTINGS[key]

    for key in ("openflight_repo", "manager_repo"):
        if not isinstance(clean.get(key), str):
            clean[key] = DEFAULT_SETTINGS[key]

    clean["iwr6843"] = bool(clean.get("iwr6843"))
    clean["mock"] = bool(clean.get("mock"))
    clean["ble"] = bool(clean.get("ble"))

    return clean

def _apply_settings_to_widgets():
    """Push the current settings into the Settings-tab controls."""

    try:
        shared.branch_input.set_value(settings["branch"])
        shared.ops_port_input.set_value(settings.get("ops_port", ""))
        shared.trigger_input.set_value(settings["trigger"])
        shared.iwr_checkbox.value = settings["iwr6843"]
        shared.ble_checkbox.value = settings.get("ble", False)
        shared.mock_checkbox.value = settings["mock"]
        shared.web_port_input.value = settings["web_port"]
        shared.extra_args_input.value = settings.get("extra_args", "")
        shared.openflight_repo_input.value = settings.get("openflight_repo", "")
        shared.manager_repo_input.value = settings.get("manager_repo", "")

        flag_values = settings.get("flags") or {}

        for _group_name, entries in ADVANCED_FLAG_GROUPS:
            for key, kind, _hint, _choices in entries:
                widget = flag_controls.get(key)

                if widget is None:
                    continue

                value = flag_values.get(key)

                if kind == "bool":
                    widget.value = bool(value)

                elif kind == "choice":
                    widget.value = value if value else ""

                elif key == "iwr6843_config":
                    # A picker rejects values it does not list.
                    settings_ui.set_iwr6843_config_value(widget, value)

                elif value in (None, ""):
                    widget.value = (
                        None if kind in ("int", "float") else ""
                    )

                else:
                    widget.value = value

        saved_widget_values.clear()
        saved_widget_values.update(dependencies.save_widget_values())

        log("Settings controls refreshed.")

    except Exception as error:
        log(f"Could not refresh settings controls: {error}")

async def export_settings_file():
    """Export all settings and flags to a JSON file."""

    error = settings_ui.apply_configuration()

    if error:
        notify(
            f"Cannot export: {error}",
            type="negative",
        )
        return

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    default_name = f"settings-export-{timestamp}.json"

    target = None

    try:
        import webview

        window = app.native.main_window

        if window is not None:
            chosen = await window.create_file_dialog(
                webview.FileDialog.SAVE,
                directory=str(Path.home()),
                save_filename=default_name,
                file_types=transfer.SETTINGS_FILE_TYPES,
            )

            if chosen:
                target = Path(chosen[0])

    except Exception:
        target = None

    fallback = False

    if target is None:
        target = BACKUPS / default_name
        fallback = True

    try:
        target.write_text(
            json.dumps(settings, indent=2),
            encoding="utf-8",
        )

    except OSError as io_error:
        log(f"Export failed: {io_error}")

        notify(
            "Export failed. Check logs.",
            type="negative",
        )
        return

    log(f"Settings exported: {target}")

    notify(
        f"Exported to {target}"
        + (" (no file dialog in this session)" if fallback else ""),
        type="positive",
        timeout=0 if fallback else 4,
        close_button="Dismiss",
    )

def _import_candidate_dirs():
    """(label, folder, depth) places a settings file is likely to be."""

    home = Path.home()

    places = [
        ("Backups", BACKUPS, 1),
        ("Profiles", PROFILES_DIR, 1),
        ("Downloads", home / "Downloads", 1),
        ("Desktop", home / "Desktop", 1),
        ("Documents", home / "Documents", 1),
        ("Home", home, 1),
    ]

    # USB drives: Raspberry Pi OS mounts them under /media/<user>/.
    for media_root in (Path("/media") / home.name, Path("/media"), Path("/mnt")):
        try:
            for mount in sorted(media_root.iterdir()):
                if mount.is_dir() and not mount.name.startswith("."):
                    places.append((f"USB · {mount.name}", mount, 2))

        except OSError:
            continue

    return places

def list_importable_settings_files(limit=60):
    """JSON files a settings import can use, newest first.

    Returns [(path, place label, modified datetime)].
    """

    found = {}

    for label, folder, depth in _import_candidate_dirs():
        patterns = ["*.json"] + (["*/*.json"] if depth > 1 else [])

        for pattern in patterns:
            try:
                for path in folder.glob(pattern):
                    if path.name == SETTINGS_FILE.name:
                        continue

                    try:
                        if not path.is_file() or path.stat().st_size > 512_000:
                            continue

                        resolved = path.resolve()

                        if resolved in found:
                            continue

                        found[resolved] = (
                            path,
                            label,
                            datetime.fromtimestamp(path.stat().st_mtime),
                        )

                    except OSError:
                        continue

            except OSError:
                continue

    return sorted(
        found.values(), key=lambda item: item[2], reverse=True,
    )[:limit]

async def import_settings_file():
    """Import settings and flags from an exported JSON file.

    The kiosk has no native file dialog, so a touch list shows the
    JSON files in the backups folder, the usual home folders and
    any USB drive; UPLOAD takes a file from the browser instead
    (useful when the Control Center is opened from a laptop).
    """

    picker = ui.dialog()

    with picker, ui.card().classes("of-import-card"):
        ui.label("Import settings").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Pick an export or backup. Files are listed from "
            "~/.openflight/backups, Downloads, Desktop, Documents, "
            "your home folder and USB drives."
        ).classes("text-caption opacity-60")

        list_box = ui.scroll_area().classes("of-import-list")
        list_box.props('content-style="width: 100%"')

        def fill_list():
            list_box.clear()

            files = list_importable_settings_files()

            with list_box:
                if not files:
                    ui.label(
                        "No JSON files found. Plug in a USB drive or use "
                        "EXPORT SETTINGS first."
                    ).classes("text-caption opacity-60")

                for path, label, modified in files:
                    with ui.element("div").classes(
                        "of-import-row"
                    ).on(
                        "click",
                        lambda _e, path=path: picker.submit(("path", path)),
                    ):
                        ui.icon("description").classes("of-import-icon")

                        with ui.column().classes("gap-0 of-import-text"):
                            ui.label(path.name).classes("of-import-name")
                            ui.label(
                                f"{label} · "
                                f"{modified.strftime('%b %d, %Y %H:%M')}"
                            ).classes("of-import-meta")

        fill_list()

        async def on_upload(event):
            try:
                content = await event.file.read()

            except Exception as read_error:
                log(f"Upload read failed: {read_error}")
                content = b""

            name = getattr(event.file, "name", "") or "upload.json"

            picker.submit(("upload", name, content))

        with ui.row().classes("w-full no-wrap items-center"):
            ui.button(
                "RESCAN",
                icon="refresh",
                on_click=fill_list,
            ).props("outline").classes("of-md-btn")

            uploader = ui.upload(
                auto_upload=True,
                max_files=1,
                on_upload=on_upload,
            ).props('accept=".json,application/json"').classes("hidden")

            ui.button(
                "UPLOAD FROM THIS DEVICE",
                icon="upload_file",
                on_click=lambda: uploader.run_method("pickFiles"),
            ).props("outline").classes("of-md-btn flex-grow")

            ui.button(
                icon="close",
                on_click=lambda: picker.submit(None),
            ).props("flat round").tooltip("Cancel")

    choice = await picker

    if not choice:
        return

    if choice[0] == "path":
        source = choice[1]
        source_name = source.name

        try:
            data = json.loads(source.read_text(encoding="utf-8"))

        except (OSError, json.JSONDecodeError) as io_error:
            log(f"Import failed reading {source}: {io_error}")

            notify(f"Could not read {source.name}.", type="negative")
            return

    else:
        _kind, source_name, content = choice
        source = source_name

        try:
            data = json.loads(
                content.decode("utf-8") if isinstance(content, bytes)
                else str(content)
            )

        except (UnicodeDecodeError, json.JSONDecodeError) as parse_error:
            log(f"Import failed parsing upload {source_name}: {parse_error}")

            notify(f"Could not read {source_name}.", type="negative")
            return

    cleaned = _sanitize_imported_settings(data)

    if cleaned is None:
        notify(
            f"{source_name} is not a settings export.",
            type="negative",
        )
        return

    # The update channel belongs to the rig, not the export: an
    # imported file never moves a rig on or off beta.
    cleaned["update_channel"] = settings.get("update_channel", "stable")
    cleaned["show_logs"] = bool(settings.get("show_logs", False))
    cleaned["active_profile"] = str(settings.get("active_profile") or "")
    cleaned["birdy_address"] = str(settings.get("birdy_address") or "")

    changes = transfer.settings_diff_lines(cleaned)

    if not changes:
        notify(
            f"{source_name} matches the current configuration.",
            type="info",
            timeout=4,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"Importing {source_name} changes {len(changes)} setting"
            + ("" if len(changes) == 1 else "s") + ":"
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
                icon="file_upload",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    if await confirm is not True:
        notify("Import discarded.", type="info", timeout=3)
        return

    settings.clear()
    settings.update(cleaned)

    save_settings()

    _apply_settings_to_widgets()

    dashboard.update_config_summary()

    log(f"Settings imported: {source}")

    notify(
        f"Imported {source_name}",
        type="positive",
        timeout=4,
    )

def flush_pending_settings():
    """Persist unsaved Settings-tab changes before acting on them.

    START and the hardware tools must never act on a value you
    just typed but that the autosave settle window (1.5 s) has
    not committed yet. Returns None, or an error message.
    """

    if dependencies.save_widget_values() == saved_widget_values:
        return None

    return settings_ui.apply_configuration()

async def _run_hw_check(script, arguments, timeout):
    """Run one hardware check script; return parsed JSON or None."""

    python = await asyncio.to_thread(ops243.server_python)

    if python is None:
        return None

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-I", "-c", script, *arguments],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None

    return ops243._parse_ops_check_output(result.stdout)

async def adapt_defaults_to_hardware():
    """Probe the rig and enable/disable capability defaults.

    Battery → geekworm provider on/off; OPS243 → detected
    serial port or auto-detect; camera → capture flags on
    only when the high-speed driver and sensor both answer.
    Returns human-readable per-hardware lines for the log.
    """

    report = []

    battery = await _run_hw_check(power.BATTERY_CHECK_SCRIPT, ["geekworm"], 30)

    if battery and battery.get("ok") and battery.get("available"):
        settings["flags"]["battery"] = "geekworm"

        report.append(
            f"Battery: detected at "
            f"{battery.get('battery_percent')}% - enabled"
        )
    else:
        settings["flags"].pop("battery", None)
        report.append("Battery: not detected - disabled")

    # OPS243: try the configured/default port first, then fall
    # back to a USB auto-detect pass.
    ops = await _run_hw_check(
        ops243.OPS_CHECK_SCRIPT, [str(settings.get("ops_port") or "")], 60
    )

    if not (ops and ops.get("ok")):
        ops = await _run_hw_check(ops243.OPS_CHECK_SCRIPT, [""], 60)

    if ops and ops.get("ok"):
        if ops.get("port"):
            settings["ops_port"] = str(ops.get("port"))

        report.append(
            f"OPS243: found on {ops.get('port')} "
            f"@ {ops.get('baud')} baud - port set"
        )
    else:
        settings["ops_port"] = ""
        report.append(
            "OPS243: not found - port reset to auto-detect"
        )

    camera = await _run_hw_check(camera_driver.CAMERA_CHECK_SCRIPT, [], 60)

    camera_ok = (
        bool(camera)
        and camera.get("ok")
        and camera.get("stock_backup")
        and camera.get("loaded")
        and bool(camera.get("cameras"))
    )

    if camera_ok:
        settings["flags"].setdefault("camera_capture", True)

        report.append(
            "Camera: high-speed driver + sensor found - enabled"
        )
    else:
        settings["flags"].pop("camera_capture", None)
        settings["flags"].pop("camera_shot_analysis", None)

        report.append(
            "Camera: driver/sensor check failed - disabled"
        )

    iwr = await _run_hw_check(iwr6843.IWR_CHECK_SCRIPT, [], 30)

    if iwr and iwr.get("ok"):
        if iwr.get("detected"):
            settings["iwr6843"] = True

            report.append(
                f"IWR6843: found on {iwr.get('port')} - enabled"
            )
        else:
            settings["iwr6843"] = False

            report.append(
                "IWR6843: no CLI reply on ttyUSB* - disabled"
            )
    else:
        # Probe itself failed (no driver/venv): leave the
        # default rather than disabling a working radar.
        report.append(
            "IWR6843: probe unavailable - left enabled"
        )

    return report

async def load_default_settings():
    """Reset every setting and flag to its default value.

    The current configuration is backed up first, so a reset is
    always reversible from Settings → IMPORT SETTINGS. After the
    reset the rig is probed (battery, OPS243, camera) and the
    capability flags are adapted to what actually answers.
    """

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUPS / f"settings-backup-{timestamp}.json"

    try:
        backup.write_text(
            json.dumps(settings, indent=2),
            encoding="utf-8",
        )

    except OSError as io_error:
        log(f"Default reset aborted: backup failed: {io_error}")

        notify(
            "Could not back up current settings; reset aborted.",
            type="negative",
        )
        return

    settings.clear()
    settings.update({
        **DEFAULT_SETTINGS,
        "flags": {**DEFAULT_SETTINGS.get("flags", {})},
    })

    save_settings()

    _apply_settings_to_widgets()

    dashboard.update_config_summary()

    log(f"Settings reset to defaults. Backup: {backup}")

    notify(
        "Defaults loaded. Detecting hardware "
        "(battery, OPS243, camera; up to ~2 minutes)...",
        type="info",
        timeout=8,
    )

    report = await adapt_defaults_to_hardware()

    save_settings()

    _apply_settings_to_widgets()

    dashboard.update_config_summary()

    for line in report:
        log(f"Hardware adapt: {line}")

    notify(
        "Hardware-adapted defaults saved. "
        + " | ".join(item.split(" - ")[0] for item in report),
        type="positive",
        timeout=0,
        close_button="Dismiss",
    )
