"""The Settings tab: a section rail with one panel per section."""

import asyncio

from nicegui import ui

from . import (
    birdy_ui, tab_settings_developer, tab_settings_system, autostart, dashboard,
    dependencies, iwr6843, power, profiles, serial_ports, settings_ui,
    shared, transfer, wizard,
)
from .config import settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import AUTOSAVE_SETTLE, AUTOSAVE_TICK, saved_widget_values
from .logs import log, notify


# Sections in a left rail, one shown at a time: on the
# 7-inch screen the old single page took a long scroll to
# reach anything, and everyday settings sat among flags
# that are set once.
def flag_group(name, nested=False):
    """Inputs of one ADVANCED_FLAG_GROUPS group."""

    entries = dict(ADVANCED_FLAG_GROUPS)[name]

    if nested:
        with ui.expansion(name, icon="tune").classes("w-full"):
            for key, kind, hint, choices in entries:
                settings_ui.create_flag_input(key, kind, hint, choices)
        return

    ui.label(name).classes("of-settings-sub")

    for key, kind, hint, choices in entries:
        settings_ui.create_flag_input(key, kind, hint, choices)

HARDWARE_GROUPS = ("Trigger & capture", "OPS243 radar")
IWR_GROUPS = tuple(
    name for name, _entries in ADVANCED_FLAG_GROUPS
    if name.startswith("IWR6843")
)
CAMERA_GROUPS = ("High-speed camera",)
INCLINOMETER_GROUPS = ("Inclinometer",)
SECTIONED = (
    HARDWARE_GROUPS + IWR_GROUPS + CAMERA_GROUPS
    + INCLINOMETER_GROUPS
)


def _profiles_section():
    """Profiles: save, apply and reset named configurations."""

    ui.label("PROFILES").classes(
        "of-section text-subtitle1 font-bold"
    )

    with ui.column().classes("w-full gap-2"):

        ui.label(
            "APPLY switches the whole shooting configuration in "
            "one confirmed step; DELETE removes the profile from "
            "the rig. Save yours with the field below."
        ).classes("text-caption opacity-60")

        with ui.row().classes("w-full items-center"):
            shared.profile_select = ui.select(
                profiles.list_profiles(),
                label="Saved profile",
                value=None,
            ).classes("flex-grow")

            profiles.profile_widget_selects.append(shared.profile_select)

            ui.button(
                icon="refresh",
                on_click=profiles._refresh_profile_ui,
            ).props("flat round").tooltip("Reload the profile list")

        with ui.row().classes("w-full items-center"):
            shared.profile_name_input = ui.input(
                "New profile name",
                value="",
                placeholder="e.g. indoor net, driving range",
            ).classes("flex-grow")

            ui.button(
                "SAVE PROFILE",
                icon="save",
                on_click=profiles.save_profile,
            ).classes("of-md-btn")

        with ui.row().classes("w-full"):
            ui.button(
                "APPLY PROFILE",
                icon="download",
                on_click=profiles.apply_profile,
            ).classes("of-md-btn flex-grow")

            ui.button(
                "DELETE PROFILE",
                icon="delete",
                on_click=profiles.delete_profile,
            ).props("color=negative").classes("of-md-btn flex-grow")

    ui.label("DEFAULTS").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.button(
        "LOAD DEFAULT SETTINGS",
        icon="restart_alt",
        on_click=profiles.load_default_settings,
    ).tooltip(
        "Reset every setting and flag to defaults; "
        "the current configuration is backed up first"
    ).classes(
        "of-md-btn w-full"
    )

def _ops243_section():
    """OPS243: radar port, trigger and capture flags."""

    ui.label("OPS243").classes(
        "of-section text-subtitle1 font-bold"
    )

    async def scan_serial_ports():
        """List available serial ports and let the user pick."""

        log("Scanning for serial ports...")

        found = await asyncio.to_thread(serial_ports.list_serial_ports)

        if not found:
            log("No serial ports found.")

            notify(
                "No serial ports found.",
                type="warning",
            )
            return

        shared.ops_port_select.options = found
        shared.ops_port_select.value = None
        shared.ops_port_select.update()
        shared.ops_port_select.set_visibility(True)

        log(f"Found ports: {', '.join(found)}")

        notify(
            f"Found {len(found)} serial port(s). "
            "Pick one to fill the port field.",
            type="info",
        )

    with ui.row().classes("w-full items-end no-wrap gap-2"):
        shared.ops_port_input = ui.input(
            "OPS243 serial port",
            value=settings["ops_port"],
            placeholder="Leave blank for auto detection",
        ).classes("flex-grow")

        ui.button(
            icon="search",
            on_click=scan_serial_ports,
        ).props(
            "flat round outline"
        ).tooltip(
            "Scan for serial ports"
        )

    shared.ops_port_select = ui.select(
        [],
        label="Detected ports",
        on_change=lambda event: (
            shared.ops_port_input.set_value(event.value)
            if event.value
            else None
        ),
    ).classes("w-full").set_visibility(False)

    shared.trigger_input = ui.select(
        ["sound", "speed", "hardware"],
        label="Trigger mode",
        value=settings["trigger"],
    ).classes("w-full")

    shared.iwr_checkbox = ui.checkbox(
        "Enable IWR6843 angle radar",
        value=settings["iwr6843"],
    )
    shared.ble_checkbox = ui.checkbox(
        "Advertise shots over Bluetooth LE (OpenFlight mobile app)",
        value=settings.get("ble", False),
    )
    shared.mock_checkbox = ui.checkbox(
        "Mock mode (no radar hardware)",
        value=settings["mock"],
    )

    for name in HARDWARE_GROUPS:
        flag_group(name)

def _iwr6843_section():
    """IWR6843 radar flags."""

    ui.label("IWR6843").classes(
        "of-section text-subtitle1 font-bold"
    )

    for name in IWR_GROUPS:
        flag_group(name)

def _camera_section():
    """High-speed camera flags."""

    ui.label("CAMERA").classes(
        "of-section text-subtitle1 font-bold"
    )

    for name in CAMERA_GROUPS:
        flag_group(name)

def _inclinometer_section():
    """Inclinometer flags and calibration."""

    ui.label("INCLINOMETER").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.label(
        "Adafruit LIS3DH on the Pi header (I2C 0x18) that "
        "measures the enclosure's pitch so the IWR6843 "
        "tilt follows the floor. Needs the IWR6843 on. "
        "Wiring: red 3.3V pin 17, black GND pin 20, blue "
        "SDA pin 3, yellow SCL pin 5; Y arrow toward the ball."
    ).classes("text-caption opacity-60")

    for name in INCLINOMETER_GROUPS:
        flag_group(name)

    ui.label("Check and calibrate").classes(
        "of-settings-sub"
    )

    incl_result = ui.label("").classes(
        "text-caption of-footer"
    ).style("white-space: pre-wrap; width: 100%;")

    async def on_incl_read():
        ok, report, permission = await wizard.inclinometer_read()
        incl_result.set_text(report)
        incl_i2c_button.set_visibility(permission)
        notify(
            "Inclinometer read OK." if ok
            else "Inclinometer did not answer. See details.",
            type="positive" if ok else "warning",
            timeout=4,
        )

    async def on_incl_calibrate():
        try:
            reference = float(incl_reference.value or 0)
        except (TypeError, ValueError):
            notify("Enter the phone level reading in degrees.",
                   type="warning")
            return

        offset, report = await wizard.inclinometer_calibrate(reference)
        incl_result.set_text(report)
        notify(
            f"Zero offset {offset:+g} saved." if offset is not None
            else "Calibration failed. See details.",
            type="positive" if offset is not None else "warning",
            timeout=4,
        )

    async def on_incl_i2c():
        if await wizard.inclinometer_allow_i2c():
            incl_i2c_button.set_visibility(False)
            incl_result.set_text(
                "Added to the i2c group. Reboot to apply it."
            )

    ui.button(
        "READ SENSOR", icon="screen_rotation",
        on_click=on_incl_read,
    ).classes("of-md-btn w-full")

    incl_i2c_button = ui.button(
        "ALLOW I2C ACCESS", icon="lock_open",
        on_click=on_incl_i2c,
    ).props("color=warning").classes("of-md-btn w-full")
    incl_i2c_button.set_visibility(False)

    with ui.row().classes("w-full items-end no-wrap gap-2"):
        incl_reference = ui.number(
            "Floor tilt under the rig (°)",
            value=0.0, step=0.1, format="%.1f",
        ).classes("flex-grow")

        ui.button(
            "CALIBRATE", icon="straighten",
            on_click=on_incl_calibrate,
        ).props("outline").classes("of-md-btn")

    ui.label(
        wizard.CALIBRATE_HELP + " The zero offset it finds is saved "
        "above. The IWR6843 antenna tilt is set in the "
        "IWR6843 section."
    ).classes("text-caption opacity-60")

def _hardware_checks_section():
    """Hardware: read-only driver checks and setup actions."""

    ui.label("HARDWARE CHECKS").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.label(
        "Read-only checks running through OpenFlight's own "
        "drivers. Stop OpenFlight first so it has released "
        "the serial port and camera."
    ).classes("text-caption opacity-60")

    ui.separator()

    ui.label("OPS243 radar").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.button(
        "CHECK FIRMWARE & MODE",
        icon="memory",
        on_click=power.run_ops_check,
    ).classes(
        "of-md-btn w-full"
    )

    shared.ops_result_label = ui.label("").classes(
        "text-caption of-footer"
    ).style(
        "white-space: pre-wrap; width: 100%;"
    )

    ui.separator()

    ui.label("Battery (UPS)").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.button(
        "CHECK BATTERY",
        icon="battery_charging_full",
        on_click=power.run_battery_check,
    ).classes(
        "of-md-btn w-full"
    )

    shared.battery_result_label = ui.label("").classes(
        "text-caption of-footer"
    ).style(
        "white-space: pre-wrap; width: 100%;"
    )

    ui.separator()

    ui.label("Camera").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.button(
        "CHECK CAMERA DRIVER",
        icon="camera",
        on_click=iwr6843.run_camera_check,
    ).classes(
        "of-md-btn w-full"
    )

    shared.camera_result_label = ui.label("").classes(
        "text-caption of-footer"
    ).style(
        "white-space: pre-wrap; width: 100%;"
    )

    ui.button(
        "RESET CAMERA EXPOSURE",
        icon="refresh",
        on_click=iwr6843.reset_camera_exposure,
    ).classes(
        "of-md-btn w-full"
    )

    ui.separator()

    ui.label("IWR6843").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.button(
        "CHECK CONNECTION",
        icon="radar",
        on_click=iwr6843.run_iwr_check,
    ).classes(
        "of-md-btn w-full"
    )

    shared.iwr_result_label = ui.label("").classes(
        "text-caption of-footer"
    ).style(
        "white-space: pre-wrap; width: 100%;"
    )

    ui.separator()

    ui.label(
        "Radar: firmware + rolling-buffer (GC) state. "
        "Battery: Geekworm X1202/X1206 fuel gauge (I2C 0x36) "
        "and AC-detect. Camera: patched ov9282 kernel module "
        "and libcamera sensor binding. IWR6843: mmWave CLI "
        "handshake on ttyUSB*."
    ).classes("text-caption of-footer")

    ui.timer(0.1, dashboard.refresh_status, once=True)

def _advanced_section():
    """Advanced: every remaining OpenFlight flag."""

    ui.label("ADVANCED").classes(
        "of-section text-subtitle1 font-bold"
    )

    ui.label(
        "Leave a field blank or unchecked to use the OpenFlight "
        "default. Only explicitly set flags are passed to the "
        "start-kiosk.sh launcher."
    ).classes("text-caption opacity-60")

    for name, _entries in ADVANCED_FLAG_GROUPS:
        if name not in SECTIONED:
            flag_group(name, nested=True)

    ui.label("Additional CLI arguments").classes(
        "of-section text-subtitle1 font-bold"
    )

    shared.extra_args_input = ui.textarea(
        value=settings["extra_args"],
        placeholder="Example: --debug --radar-log",
    ).classes("w-full")

    ui.label("Control Center port").classes(
        "of-section text-subtitle1 font-bold"
    )

    shared.web_port_input = ui.number(
        "Control Center port",
        value=settings["web_port"],
        min=1,
        max=65535,
    ).classes("w-full")

    ui.label(
        "This is the manager window's own port; it applies after a "
        "restart. The OpenFlight kiosk web port is set in the "
        "Advanced section (Kiosk wrapper)."
    ).classes("text-caption opacity-60")

def _backup_section():
    """Backup & share: settings files and QR codes."""

    ui.label("TRANSFER VIA QR").classes(
        "of-section text-subtitle1 font-bold"
    )

    with ui.row().classes("w-full items-start"):
        ui.button(
            "SHOW SETTINGS QR",
            icon="qr_code_2",
            on_click=transfer.show_settings_qr,
        ).tooltip(
            "Display a QR of every current setting; "
            "photograph or scan it with a phone"
        ).classes(
            "of-md-btn flex-grow"
        )

        ui.button(
            "SCAN QR FROM CAMERA",
            icon="document_scanner",
            on_click=transfer.scan_settings_from_camera,
        ).tooltip(
            "Read a settings QR from a phone screen "
            "with the radar camera"
        ).classes(
            "of-md-btn flex-grow"
        )

    ui.label(
        "Show a QR on any rig's screen, photograph it, then "
        "display it from the phone and run SCAN QR FROM "
        "CAMERA on the receiving rig. Requires OpenFlight "
        "to be stopped (the camera and radar port are in "
        "use while it runs)."
    ).classes("text-caption opacity-60")

    ui.label("EXPORT / IMPORT").classes(
        "of-section text-subtitle1 font-bold"
    )

    with ui.row().classes("w-full items-start"):
        ui.button(
            "EXPORT SETTINGS",
            icon="file_download",
            on_click=profiles.export_settings_file,
        ).tooltip(
            "Save every setting and flag to a JSON file"
        ).classes(
            "of-md-btn flex-grow"
        )

        ui.button(
            "IMPORT SETTINGS",
            icon="file_upload",
            on_click=profiles.import_settings_file,
        ).tooltip(
            "Load settings from an exported JSON file"
        ).classes(
            "of-md-btn flex-grow"
        )

def _startup_section():
    """Startup: manager autostart and launch options."""

    ui.label("STARTUP").classes(
        "of-section text-subtitle1 font-bold"
    )

    autostart_switch = ui.switch(
        "Start the Control Center on boot",
        value=autostart.manager_autostart_enabled(),
    ).classes("w-full")

    ui.label(
        "Installs a systemd user unit that starts the "
        "installed manager (~/.openflight/openflight-manager) "
        "when the rig boots to its desktop. Turning this off "
        "removes it again."
    ).classes("text-caption opacity-60")

    async def on_autostart_change(event):
        ok = await autostart.set_manager_autostart(bool(event.value))

        if not ok:
            notify(
                "Could not change the startup setting. Check logs.",
                type="negative",
                timeout=0,
                close_button="Dismiss",
            )

            autostart_switch.value = autostart.manager_autostart_enabled()
            return

        notify(
            "The manager will start with the desktop."
            if event.value
            else "The manager will not start with the desktop.",
            type="positive",
            timeout=3,
        )

    autostart_switch.on_value_change(on_autostart_change)


def build(settings_tab, tabs, dashboard_tab, logs_tab):
    """Fill the Settings tab panel (runs per client)."""

    with ui.tab_panel(settings_tab).classes("of-settings-page"):

        with ui.element("div").classes("of-settings w-full"):
            with ui.tabs(value="System").props(
                "vertical inline-label switch-indicator"
            ).classes("of-settings-rail") as settings_rail:
                st_system = ui.tab("System", icon="settings_suggest")
                st_profiles = ui.tab("Profiles", icon="style")
                st_hardware = ui.tab("OPS243", icon="sensors")
                st_iwr = ui.tab("IWR6843", icon="radar")
                st_camera = ui.tab("Camera", icon="videocam")
                st_incl = ui.tab("Inclinometer", icon="screen_rotation")
                st_birdy = ui.tab("Birdy", icon="linked_camera")
                st_checks = ui.tab("Hardware", icon="build")
                st_advanced = ui.tab("Advanced", icon="tune")
                st_backup = ui.tab("Backup & share", icon="swap_horiz")
                st_startup = ui.tab("Startup", icon="power_settings_new")
                st_dev = ui.tab("Developer", icon="code")

            dashboard.settings_nav.update(
                tabs=tabs, settings_tab=settings_tab, rail=settings_rail,
            )

            # A new section starts at its top.
            settings_rail.on_value_change(
                lambda _event: ui.run_javascript("window.scrollTo(0, 0)")
            )

            with ui.tab_panels(
                settings_rail, value=st_system,
            ).props("vertical").classes("of-settings-pane"):

                # Landing page: power (what used to sit behind
                # the header's X), Wi-Fi, screens, About this Pi.
                with ui.tab_panel(st_system):
                    tab_settings_system.build()

                with ui.tab_panel(st_profiles):
                    _profiles_section()

                with ui.tab_panel(st_hardware):
                    _ops243_section()

                with ui.tab_panel(st_iwr):
                    _iwr6843_section()

                with ui.tab_panel(st_camera):
                    _camera_section()

                with ui.tab_panel(st_incl):
                    _inclinometer_section()

                with ui.tab_panel(st_birdy):
                    birdy_ui.build(tabs, settings_rail)

                with ui.tab_panel(st_checks):
                    _hardware_checks_section()

                with ui.tab_panel(st_advanced):
                    _advanced_section()

                with ui.tab_panel(st_backup):
                    _backup_section()

                with ui.tab_panel(st_startup):
                    _startup_section()

                with ui.tab_panel(st_dev):
                    tab_settings_developer.build(tabs, dashboard_tab, logs_tab)

        with ui.row().classes("of-settings-status items-center gap-3"):
            ui.label("Changes are saved automatically").classes(
                "text-caption opacity-60"
            )

            autosave_label = ui.label("").classes(
                "text-caption text-warning"
            )

        autosave = {
            "values": None,     # last intermediate widget state
            "stable": 0.0,      # seconds the state has been stable
            "errored_for": None,  # state last reported as invalid
        }

        def autosave_tick():
            current = dependencies.save_widget_values()

            if current == saved_widget_values:
                autosave["values"] = None
                autosave["stable"] = 0.0
                autosave["errored_for"] = None
                autosave_label.set_text("")
                return

            if current != autosave["values"]:
                autosave["values"] = current
                autosave["stable"] = 0.0

                autosave_label.set_text(
                    "Saving automatically..."
                )

                return

            autosave["stable"] += AUTOSAVE_TICK

            if autosave["stable"] < AUTOSAVE_SETTLE:
                return

            if current == autosave["errored_for"]:
                return  # invalid values; already reported

            error = settings_ui.apply_configuration()

            if error is None:
                autosave["values"] = None
                autosave["stable"] = 0.0
                autosave["errored_for"] = None
                autosave_label.set_text("")

            else:
                autosave["errored_for"] = current
                autosave_label.set_text(f"Not saved: {error}")
                log(f"Autosave error: {error}")

        ui.timer(AUTOSAVE_TICK, autosave_tick)

        # Autosave baseline: must run AFTER every Settings
        # control exists (moved here from the advanced flags
        # block, where the DEV sections' inputs did not exist
        # yet and every page load died with a NameError).
        saved_widget_values.clear()
        saved_widget_values.update(dependencies.save_widget_values())
