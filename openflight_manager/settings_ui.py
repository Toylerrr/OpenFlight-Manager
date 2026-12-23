"""Settings autosave and the advanced flag inputs."""

import re
from pathlib import Path

from nicegui import ui

from . import dashboard, dependencies, launcher, shared
from .paths import SOURCE
from .config import save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import flag_controls, saved_widget_values
from .logs import log, notify


# ============================================================
# Settings
# ============================================================

def apply_configuration():
    """Validate and persist the Settings-tab controls.

    Returns None on success, or an error message that the
    autosave indicator can show.
    """

    try:
        if shared.web_port_input.value is None:
            raise ValueError("Control Center port is empty")

        web_port = int(shared.web_port_input.value)

        if not 1 <= web_port <= 65535:
            raise ValueError("Invalid Control Center port")

        ops_port = (shared.ops_port_input.value or "").strip()

        # The OPS "port" is a serial device (e.g. /dev/ttyAMA0,
        # /dev/serial/by-id/..., COM3), not a TCP port number.
        # Only reject emptiness quirks and characters that could
        # not appear in any real device path.
        if ops_port:
            bad_chars = [
                char
                for char in ops_port
                if not (
                    char.isalnum()
                    or char in "/:\\._-"
                )
            ]

            if bad_chars:
                raise ValueError(
                    "Invalid OPS243 serial port "
                    f"({''.join(sorted(set(bad_chars)))[:10]!r})"
                )

        old_port = settings["web_port"]

        # Dev repository URLs: blank is allowed and means "use the
        # built-in default at read time".
        openflight_repo = (shared.openflight_repo_input.value or "").strip()
        manager_repo = (shared.manager_repo_input.value or "").strip()

        for repo_value, repo_label in (
            (openflight_repo, "OpenFlight repository"),
            (manager_repo, "Manager repository"),
        ):
            if repo_value and not repo_value.startswith(
                ("http://", "https://", "git@")
            ):
                raise ValueError(
                    f"Invalid {repo_label} URL: {repo_value!r}"
                )

        settings["openflight_repo"] = openflight_repo
        settings["manager_repo"] = manager_repo

        settings["branch"] = shared.branch_input.value or "main"
        settings["web_port"] = web_port
        settings["ops_port"] = ops_port
        settings["trigger"] = shared.trigger_input.value
        settings["iwr6843"] = shared.iwr_checkbox.value
        settings["mock"] = shared.mock_checkbox.value
        settings["ble"] = shared.ble_checkbox.value
        settings["extra_args"] = shared.extra_args_input.value

        settings["flags"] = save_flag_values()

        save_settings()

        dashboard.update_config_summary()

        saved_widget_values.clear()
        saved_widget_values.update(dependencies.save_widget_values())

        log("Configuration autosaved.")

        if settings["web_port"] != old_port:
            notify(
                "Port change applies after the Control Center restarts.",
                type="warning",
                timeout=4,
            )

        return None

    except (ValueError, TypeError) as error:
        return str(error)

# ============================================================
# Advanced flag UI
# ============================================================

def iwr6843_config_default():
    """OpenFlight's default --iwr6843-config, or "" if unreadable."""

    try:
        match = re.search(
            r"""^DEFAULT_IWR6843_CONFIG\s*=\s*["']([^"']+)["']""",
            (SOURCE / "src" / "openflight" / "iwr6843" / "monitor.py")
            .read_text(encoding="utf-8"),
            re.MULTILINE,
        )

    except OSError:
        return ""

    return match.group(1) if match else ""

def iwr6843_config_options(current=""):
    """Picker options: Default, every config/iwr6843_*.cfg, `current`.

    Values are the repo-relative paths the flag takes (start-kiosk.sh
    runs the server from the OpenFlight checkout), the same list
    OpenFlight's own firmware checks offer. A custom path that is not
    in the folder stays selectable.
    """

    default = iwr6843_config_default()

    options = {
        "": f"Default ({Path(default).name})" if default else "Default",
    }

    try:
        for path in sorted((SOURCE / "config").glob("iwr6843_*.cfg")):
            options[f"config/{path.name}"] = path.name
    except OSError:
        pass

    if current and current not in options:
        options[current] = f"{current} (custom)"

    return options

def set_iwr6843_config_value(widget, value):
    """Select `value` in the picker, adding it first if it is new."""

    value = value or ""

    if value not in widget.options:
        widget.set_options(iwr6843_config_options(value))

    widget.value = value

def create_flag_input(key, kind, hint, choices=None):
    """Create one advanced-flag control in the Settings tab."""

    saved = (settings.get("flags") or {}).get(key)

    if key == "ballistics_model":
        label = "--ballistics / --no-ballistics"
    else:
        label = launcher.flag_name(key)

    with ui.column().classes("w-full gap-0 mb-2"):
        if kind == "bool":
            widget = ui.checkbox(label, value=bool(saved))

        elif kind == "choice":
            if key == "ballistics_model":
                options = {"": "Default", **choices}
            else:
                options = {"": "Default"}
                for item in choices:
                    options[item] = item

            widget = ui.select(
                options,
                label=label,
                value=saved if saved else "",
            ).classes("w-full")

        elif kind in ("int", "float"):
            widget = ui.number(
                label,
                value=saved,
            ).classes("w-full")

        elif key == "iwr6843_config":
            # A text flag shown as a picker of the checkout's cfgs.
            # Typing still adds a custom path; the stored value stays
            # the plain path, so QRs and the command are unchanged.
            widget = ui.select(
                iwr6843_config_options(saved or ""),
                label=label,
                value=saved or "",
                with_input=True,
                new_value_mode="add-unique",
            ).classes("w-full")

            def refresh_config_options(_event=None, picker=widget):
                # Re-list on open: an OpenFlight update can add cfgs.
                picker.set_options(
                    iwr6843_config_options(picker.value or ""),
                    value=picker.value or "",
                )

            widget.on("popup-show", refresh_config_options)

        else:
            widget = ui.input(
                label,
                value=saved if saved else "",
            ).classes("w-full")

        ui.label(hint).classes("text-caption opacity-60")

    flag_controls[key] = widget

    return widget

def save_flag_values():
    """Collect and validate advanced flag values from the UI.

    Returns the dict to store, or raises ValueError on bad input.
    """

    values = {}

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            raw = flag_controls[key].value

            if kind == "bool":
                # Store booleans explicitly, even when False. If
                # unset flags were omitted instead, DEFAULT_
                # SETTINGS flags would silently re-enable them
                # (absent == "use default") on the next start.
                values[key] = bool(raw)
                continue

            if kind in ("int", "float"):
                if raw is None or raw == "":
                    # Explicitly unset: stored as null so it stays
                    # unset after the defaults merge on reload.
                    values[key] = None
                    continue

                try:
                    number = float(raw)
                except (TypeError, ValueError):
                    raise ValueError(
                        f"{launcher.flag_name(key)} needs a number"
                    )

                values[key] = (
                    int(number)
                    if kind == "int"
                    else number
                )

                continue

            # Any flag with a value (text/choice): an empty entry
            # is stored as "" so switching back to "Default" is a
            # persisted choice, not an invitation for the default
            # to resurrect on the next load.
            values[key] = (
                str(raw) if raw is not None else ""
            ).strip()

    return values
