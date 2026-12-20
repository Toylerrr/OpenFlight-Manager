"""Dashboard widgets, version panel and status refresh."""

import shlex
from datetime import datetime
from pathlib import Path

from nicegui import core, ui

from . import launcher, openflight, profiles, self_update, sessions_viewer
from .paths import APP_STAMP, APP_VERSION
from .config import save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import dashboard_footer, install_version_widgets
from .logs import _safe_set, log, notify


# ============================================================
# Version UI
# ============================================================

def create_version_panel():
    """Create a persistent version display."""

    widgets = {}

    ui.separator()

    ui.label("INSTALLED VERSION").classes(
        "of-section text-subtitle1 font-bold"
    )

    widgets["branch"] = ui.label("Branch: Checking...")
    widgets["commit"] = ui.label("Commit: Checking...")
    widgets["tag"] = ui.label("Tag: Checking...")
    widgets["date"] = ui.label("Commit date: Checking...")
    widgets["status"] = ui.label("Working tree: Checking...")

    # Upstream freshness: text is set by check_openflight_update()
    # and deliberately left out of update_version_panel's sweep.
    widgets["update"] = ui.label("").classes(
        "text-caption text-warning"
    )

    with ui.expansion("Full Git information").classes("w-full"):
        widgets["full_commit"] = ui.label("")
        widgets["subject"] = ui.label("")

    ui.separator()

    return widgets

def update_version_panel(widgets, info=None):
    """Update existing version labels without rebuilding UI."""

    if info is None:
        info = openflight.git_info()

    updates = {}

    if not info["installed"]:
        updates = {
            "branch": "OpenFlight is not installed.",
            "commit": "",
            "tag": "",
            "date": "",
            "status": "",
            "full_commit": "",
            "subject": "",
        }

    else:
        formatted_date = info["date"]

        try:
            formatted_date = datetime.fromisoformat(
                info["date"]
            ).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

        updates = {
            "branch": f"Branch: {info['branch']}",
            "commit": f"Commit: {info['short_commit']}",
            "tag": f"Tag: {info['tag']}",
            "date": f"Commit date: {formatted_date}",
            "status": f"Working tree: {info['status']}",
            "full_commit": f"Full commit SHA: {info['commit']}",
            "subject": f"Commit message: {info['subject']}",
        }

    for name, text in updates.items():
        label = widgets.get(name)

        if label is not None:
            _safe_set(label, text)

# ============================================================
# Dashboard
# ============================================================

def refresh_status():
    """Refresh the dashboard version footer, the Install tab's
    version panel and the configuration summary."""

    info = openflight.git_info()

    version_text = (
        f"manager {APP_VERSION} (build {APP_STAMP})"
        if APP_VERSION else f"manager build {APP_STAMP}"
    )

    if self_update.update_channel() == "beta":
        version_text += " · beta channel"

    if info["installed"]:
        line = (
            f"{info['branch']} @ {info['short_commit']}"
            f" — {version_text}"
        )
    else:
        line = f"Not installed — {version_text}"

    if install_version_widgets:
        update_version_panel(install_version_widgets, info)

    if dashboard_footer.get("line") is not None:
        _safe_set(dashboard_footer["line"], line)

    # Only refresh while the app's event loop is running; at
    # import time the UI is still being built and no labels
    # exist to update yet.
    if core.loop is not None:
        update_config_summary()

# Dashboard widgets: the profile card and the settings tiles.
dash_widgets = {}

# Filled by build_ui: lets a dashboard tile open its Settings section.
settings_nav = {}

def _fmt_num(value):
    """12.0 -> 12, 17.1 -> 17.1 for compact tile text."""

    try:
        number = float(value)

    except (TypeError, ValueError):
        return str(value)

    return str(int(number)) if number.is_integer() else f"{number:g}"

def _active_flag_count(flag_values):
    count = 0

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, _kind, _hint, _choices in entries:
            if flag_values.get(key) not in (None, "", False):
                count += 1

    return count

# (tile key, title, Settings section it opens)
DASH_TILES = (
    ("trigger", "Trigger", "OPS243"),
    ("ops", "OPS243", "OPS243"),
    ("iwr", "IWR6843", "IWR6843"),
    ("camera", "Camera", "Camera"),
    ("ballistics", "Ballistics", "Advanced"),
    ("ble", "Bluetooth LE", "OPS243"),
    ("session", "Session", "Advanced"),
    ("mock", "Mock mode", "OPS243"),
    ("flags", "Launch flags", "Advanced"),
)

def _open_settings_section(section):
    tabs = settings_nav.get("tabs")
    rail = settings_nav.get("rail")

    if tabs is None or rail is None:
        return

    if section == "Trigger-IWR":
        section = "IWR6843"

    tabs.set_value(settings_nav.get("settings_tab"))
    rail.set_value(section)

def _known_session_locations():
    """Locations seen in past session logs, newest first, plus presets."""

    root = sessions_viewer.sessions_root(
        (settings.get("flags") or {}).get("log_dir")
    )

    seen = []

    try:
        logs = sorted(
            root.glob("session_*.jsonl"),
            key=lambda path: path.name,
            reverse=True,
        )

        for path in logs[:200]:
            parts = path.stem.split("_", 3)

            if len(parts) == 4 and parts[3] and parts[3] not in seen:
                seen.append(parts[3])

    except OSError:
        pass

    for preset in ("range", "course", "home"):
        if preset not in seen:
            seen.append(preset)

    return seen[:8]

def _set_session_location(value):
    flags = settings.setdefault("flags", {})
    flags["session_location"] = value
    save_settings()
    profiles._apply_settings_to_widgets()
    update_config_summary()
    log(f"Session location set to {value or 'default'} from the Dashboard.")

async def open_session_location_dialog():
    """Change --session-location without leaving the Dashboard."""

    import re

    current = str(
        (settings.get("flags") or {}).get("session_location") or ""
    )

    # Pinned to the top so the on-screen keyboard leaves it visible.
    dialog = ui.dialog().props("position=top")

    with dialog, ui.card().classes("of-loc-card"):
        ui.label("Session location").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Used for log and capture names from the next start."
        ).classes("text-caption opacity-60")

        with ui.row().classes("w-full gap-2"):
            for name in _known_session_locations():
                ui.button(
                    name,
                    icon="check" if name == current else None,
                    on_click=lambda _e, n=name: dialog.submit(n),
                ).props(
                    "no-caps " + ("" if name == current else "outline")
                ).classes("of-loc-chip")

        with ui.row().classes("w-full no-wrap items-center"):
            entry = ui.input(
                "Or type a new location", value=current,
            ).classes("flex-grow")

            def submit_typed():
                dialog.submit(("typed", (entry.value or "").strip()))

            entry.on("keydown.enter", lambda _e: submit_typed())

            ui.button(
                "SAVE",
                icon="check",
                on_click=submit_typed,
            ).classes("of-md-btn")

            ui.button(
                icon="close",
                on_click=lambda: dialog.submit(None),
            ).props("flat round").tooltip("Cancel")

    result = await dialog

    if result is None:
        return

    value = result[1] if isinstance(result, tuple) else result

    if value and not re.fullmatch(r"[\w\-]{1,40}", value):
        notify(
            "Location: letters, numbers, dashes or underscores only.",
            type="warning",
        )
        return

    if value == current:
        return

    _set_session_location(value)

    notify(
        f"Session location: {value or 'default (range)'}",
        type="positive",
        timeout=3,
    )

def create_config_summary():
    """Build the Dashboard settings tiles.

    Plain labels updated via set_text: cross-task safe, unlike
    refreshable views which depend on their creation slot.
    """

    with ui.element("div").classes("of-dash-tiles w-full"):
        for key, title, section in DASH_TILES:
            tile = ui.element("div").classes("of-dash-tile")

            with tile:
                ui.label(title).classes("of-dash-tile-title")
                value = ui.label("").classes("of-dash-tile-value")
                sub = ui.label("").classes("of-dash-tile-sub")

            if key == "session":
                tile.on("click", open_session_location_dialog)

            else:
                tile.on(
                    "click",
                    lambda _e, key=key, section=section: _open_settings_section(
                        dash_widgets.get(f"{key}_section", section)
                    ),
                )

            dash_widgets[f"{key}_tile"] = tile
            dash_widgets[f"{key}_value"] = value
            dash_widgets[f"{key}_sub"] = sub

    with ui.expansion(
        "Enabled launch flags", icon="terminal",
    ).classes("w-full of-dash-flags") as flags_expansion:
        dash_widgets["flags_list"] = ui.label("").classes(
            "of-dash-flag-list"
        )

    dash_widgets["flags_expansion"] = flags_expansion

    update_config_summary()

def _dash_tile_values():
    """{tile key: (value, sub, on)} from the current settings."""

    f = settings.get("flags") or {}

    def flag(key):
        value = f.get(key)
        return None if value in (None, "") else value

    tiles = {}

    if f.get("iwr6843_self_trigger"):
        parts = []

        if flag("iwr6843_ball_detector"):
            parts.append(str(f["iwr6843_ball_detector"]))

        if flag("iwr6843_setup_poll_s") is not None:
            parts.append(f"poll {_fmt_num(f['iwr6843_setup_poll_s'])} s")

        tiles["trigger"] = (
            "IWR self-trigger", " · ".join(parts) or "IWR6843", True
        )
        dash_widgets["trigger_section"] = "IWR6843"

    else:
        parts = []

        if flag("trigger_threshold") is not None:
            parts.append(f"threshold {_fmt_num(f['trigger_threshold'])}")

        if flag("sound_pre_trigger") is not None:
            parts.append(f"pre {_fmt_num(f['sound_pre_trigger'])}")

        tiles["trigger"] = (
            str(settings.get("trigger") or "hardware").capitalize(),
            " · ".join(parts) or "OPS243",
            True,
        )
        dash_widgets["trigger_section"] = "OPS243"

    ops_parts = []

    if flag("ops_baud") is not None:
        ops_parts.append(f"{_fmt_num(f['ops_baud'])} baud")

    if flag("sample_rate") is not None:
        ops_parts.append(f"{_fmt_num(f['sample_rate'])} Hz")

    tiles["ops"] = (
        settings.get("ops_port") or "Auto detect",
        " · ".join(ops_parts) or "serial port",
        True,
    )

    if settings.get("iwr6843"):
        iwr_parts = [flag("iwr6843_port") or "auto port"]

        if flag("iwr6843_config"):
            iwr_parts.append(Path(str(f["iwr6843_config"])).stem)

        tiles["iwr"] = ("Enabled", " · ".join(iwr_parts), True)

    else:
        tiles["iwr"] = ("Off", "angle radar not used", False)

    if f.get("camera_capture"):
        size = ""

        if flag("camera_capture_width") and flag("camera_capture_height"):
            size = (
                f"{_fmt_num(f['camera_capture_width'])}×"
                f"{_fmt_num(f['camera_capture_height'])}"
            )

        fps = flag("camera_capture_fps")

        tiles["camera"] = (
            f"{_fmt_num(fps)} fps" if fps is not None else "On",
            size or "capture on",
            True,
        )

    else:
        tiles["camera"] = ("Off", "no shot capture", False)

    model = f.get("ballistics_model")

    if model == "legacy":
        tiles["ballistics"] = ("Legacy", "carry table", True)

    else:
        tiles["ballistics"] = (
            "Physics",
            "calculated spin" if f.get("calculated_spin") else "carry model",
            True,
        )

    tiles["ble"] = (
        ("On", "mobile app", True)
        if settings.get("ble")
        else ("Off", "no app link", False)
    )

    if f.get("no_logging"):
        tiles["session"] = ("Not logged", "--no-logging", False)

    else:
        tiles["session"] = (
            str(flag("session_location") or "range"),
            str(flag("log_dir") or "~/openflight_sessions"),
            True,
        )

    tiles["mock"] = (
        ("On", "no radar hardware", True)
        if settings.get("mock")
        else ("Off", "real hardware", False)
    )

    count = _active_flag_count(f)
    extra = (settings.get("extra_args") or "").strip()

    tiles["flags"] = (
        f"{count} set",
        f"+ {extra}" if extra else "no extra args",
        True,
    )

    return tiles

def launch_flag_lines():
    """The launch arguments, one flag (with its value) per line."""

    try:
        args = launcher.build_command()[2:]

    except ValueError as error:
        return [f"(extra args could not be parsed: {error})"]

    lines = []

    for arg in args:
        if arg.startswith("-") or not lines:
            lines.append(arg)

        else:
            lines[-1] += f" {shlex.quote(arg)}"

    return lines

def update_config_summary():
    """Refresh the Dashboard profile card and settings tiles."""

    if not dash_widgets:
        return

    flag_lines = launch_flag_lines()

    _safe_set(dash_widgets.get("flags_list"), "\n".join(flag_lines) or "None")

    expansion = dash_widgets.get("flags_expansion")

    if expansion is not None:
        try:
            expansion.props(
                f'caption="{len(flag_lines)} passed to start-kiosk.sh"'
            )

        except Exception:
            pass

    for key, (value, sub, on) in _dash_tile_values().items():
        _safe_set(dash_widgets.get(f"{key}_value"), value)
        _safe_set(dash_widgets.get(f"{key}_sub"), sub)

        tile = dash_widgets.get(f"{key}_tile")

        if tile is not None:
            try:
                if on:
                    tile.classes(remove="of-dash-off")
                else:
                    tile.classes(add="of-dash-off")

            except Exception:
                pass

    name, state = profiles.active_profile_state()

    _safe_set(dash_widgets.get("profile_name"), name or "No profile")

    badge = dash_widgets.get("profile_badge")

    if badge is not None:
        text, css = {
            "none": ("Custom", "of-badge-off"),
            "saved": ("Saved", "of-badge-ok"),
            "edited": ("Edited", "of-badge-mod"),
            "missing": ("Deleted", "of-badge-off"),
        }[state]

        _safe_set(badge, text)

        try:
            badge.classes(
                replace=f"of-badge {css}"
            )

        except Exception:
            pass

    running = openflight.is_running()

    status = "OpenFlight running" if running else "OpenFlight stopped"

    if settings.get("branch"):
        status += f" · {settings['branch']}"

    _safe_set(dash_widgets.get("status"), status)

    dot = dash_widgets.get("status_dot")

    if dot is not None:
        try:
            dot.classes(
                replace="of-dot " + ("of-dot-on" if running else "of-dot-off")
            )

        except Exception:
            pass
