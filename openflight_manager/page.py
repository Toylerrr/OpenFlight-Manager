"""The Control Center page (build_ui)."""

import asyncio
import json

from nicegui import app, ui

from . import (
    autostart, camera_driver, cloud, dashboard, dependencies, geekworm,
    installer, iwr6843, launcher, openflight, ops243_wizard, power,
    profiles, self_update, serial_ports, sessions_viewer, settings_ui,
    shared, system_settings, transfer, wizard,
)
from .paths import (
    APP_STAMP,
    APP_VERSION,
    SOURCE,
    _MANAGER_REPO_DEFAULT,
    _OPENFLIGHT_REPO_DEFAULT,
    asset_text,
)
from .config import openflight_repo_url, save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import (
    AUTOSAVE_SETTLE,
    AUTOSAVE_TICK,
    dashboard_footer,
    install_version_widgets,
    log_lines,
    saved_widget_values,
)
from .logs import _safe_set, clear_logs, log, notify


# The Control Center's own stylesheet, added to every page.
MANAGER_STYLE = "<style>\n" + asset_text("css/manager.css") + "</style>\n"

def build_ui():
    """Build the whole UI for the connected client.

    NiceGUI's native kiosk mode rebuilds the UI for every client
    connection; passing this function as ui.run(root=...) keeps
    that flow working in frozen (PyInstaller) builds, where
    re-executing the script file itself is impossible
    (sys.argv[0] is the binary).
    """

    # ============================================================
    # Appearance
    # ============================================================
    #
    # Palette mirrors the OpenFlight web UI "Instrument Panel" design
    # system (ui/src/index.css and ui/src/theme in the OpenFlight
    # repository) so the manager and the kiosk read as one system.
    #
    # The light/dark switch works exactly like OpenFlight's: the choice
    # lives in localStorage under the same "openflight.theme" key, so a
    # manager opened in the same browser as the kiosk UI follows the
    # same theme switch.

    ui.colors(
        primary="#d4af37",
        secondary="#16181a",
        accent="#d4af37",
        dark="#16181a",
        positive="#4ade80",
        negative="#ef4444",
        info="#60a5fa",
        warning="#fbbf24",
    )

    ui.add_head_html("""
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link
        href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&display=swap"
        rel="stylesheet"
    >
    """)

    ui.add_head_html(MANAGER_STYLE)

    ui.add_head_html(sessions_viewer.SESSIONS_CSS)

    # ============================================================
    # Exit control
    # ============================================================
    #
    # The window launches fullscreen with no title bar, so it needs an
    # on-screen close. Two taps within three seconds open a choice
    # (close / reboot / shut down / cancel), so a stray tap on the
    # touch screen does nothing.

    def close_control_center():
        window = app.native.main_window

        log("Control Center closed.")

        if window is not None:
            window.destroy()
        else:
            # Browser-kiosk session (headless frozen build): close
            # the tab and stop the server, so the rig is left with
            # no background processes.
            ui.run_javascript(
                "fetch('/of-shutdown', {method: 'POST'});"
                "window.close();"
            )

    async def power_choice(kind):
        """Close / reboot / shut down from Settings > System, confirmed."""

        question, label = {
            "close": ("Close the Control Center?", "CLOSE"),
            "reboot": ("Reboot the Raspberry Pi?", "REBOOT"),
            "poweroff": ("Shut down the Raspberry Pi?", "SHUT DOWN"),
        }[kind]

        if not await cloud.confirm_action(question, label):
            return

        if kind == "close":
            close_control_center()
        else:
            await camera_driver.power_action(kind)

    # ------------------------------------------------------------
    # Settings > System helpers (Wi-Fi, brightness, About this Pi)
    # ------------------------------------------------------------

    system_ui = {}

    def _wifi_icon(signal):
        if signal >= 70:
            return "signal_wifi_4_bar"
        if signal >= 45:
            return "network_wifi_3_bar"
        if signal >= 20:
            return "network_wifi_2_bar"
        return "network_wifi_1_bar"

    async def refresh_wifi(scan=False):
        label = system_ui.get("wifi_label")
        box = system_ui.get("wifi_list")
        switch = system_ui.get("wifi_switch")

        if label is None:
            return

        if not system_settings.wifi_available():
            _safe_set(
                label,
                "Wi-Fi settings need NetworkManager (Raspberry Pi OS "
                "Bookworm or newer).",
            )
            switch.visible = False
            system_ui["scan_btn"].visible = False
            return

        status = await asyncio.to_thread(system_settings.wifi_status)

        # Remember the state first, so the switch's change handler can
        # tell this refresh apart from a tap.
        system_ui["radio"] = status["radio"]
        switch.set_value(status["radio"])

        if status["device"] is None:
            text = "No Wi-Fi adapter found."
        elif not status["radio"]:
            text = "Wi-Fi is off."
        elif status["ssid"]:
            text = f"Connected to {status['ssid']}"
        else:
            text = "Not connected."

        _safe_set(label, text)

        if not scan or not status["radio"] or status["device"] is None:
            if not status["radio"]:
                box.clear()
            return

        box.clear()

        with box:
            with ui.row().classes("items-center gap-2"):
                ui.spinner("dots")
                ui.label("Looking for networks...").classes(
                    "text-caption opacity-60"
                )

        networks, saved = await asyncio.gather(
            asyncio.to_thread(system_settings.wifi_scan),
            asyncio.to_thread(system_settings.wifi_saved),
        )

        box.clear()

        with box:
            if not networks:
                ui.label("No networks found. Try SCAN again.").classes(
                    "text-caption opacity-60"
                )

            for network in networks[:15]:
                known = network["ssid"] in saved

                with ui.element("div").classes(
                    "of-swap-item"
                    + (" of-swap-active" if network["active"] else "")
                ).on(
                    "click",
                    lambda _e, n=network, k=known: open_wifi_join(n, k),
                ):
                    ui.icon(_wifi_icon(network["signal"])).classes(
                        "of-swap-icon"
                    )

                    ui.label(network["ssid"]).classes("of-swap-name")

                    if network["active"]:
                        ui.label("CONNECTED").classes("of-badge")
                    elif known:
                        ui.label("SAVED").classes("of-badge")

                    if network["secure"]:
                        ui.icon("lock").classes("of-swap-icon")

    async def open_wifi_join(network, known):
        ssid = network["ssid"]
        dialog = ui.dialog()

        with dialog, ui.card().classes("of-loc-card of-swap-card"):
            ui.label(ssid).classes("of-section text-subtitle1 font-bold")

            password = None

            if network["active"]:
                ui.label("This Pi is connected to this network.").classes(
                    "text-body2"
                )
            elif network["secure"] and not known:
                password = ui.input(
                    "Password", password=True, password_toggle_button=True,
                ).props("outlined autofocus").classes("w-full")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL", icon="close",
                    on_click=lambda: dialog.submit(None),
                ).props("flat").classes("of-md-btn flex-grow")

                if known:
                    ui.button(
                        "FORGET", icon="delete",
                        on_click=lambda: dialog.submit("forget"),
                    ).props("color=negative").classes("of-md-btn flex-grow")

                if not network["active"]:
                    ui.button(
                        "CONNECT", icon="wifi",
                        on_click=lambda: dialog.submit("connect"),
                    ).props("color=primary").classes("of-md-btn flex-grow")

        choice = await dialog
        secret = password.value if password is not None else None

        if choice == "forget":
            if await system_settings.wifi_forget(ssid):
                notify(f"Forgot {ssid}.", type="positive")
            else:
                notify(f"Could not forget {ssid}.", type="warning")

        elif choice == "connect":
            if network["secure"] and not known and not secret:
                notify("Enter the network's password.", type="warning")
                return

            _safe_set(system_ui["wifi_label"], f"Connecting to {ssid}...")
            ok, message = await system_settings.wifi_connect(ssid, secret, saved=known)
            notify(message, type="positive" if ok else "warning")

        secret = None

        if choice:
            await refresh_wifi(scan=True)

    async def on_wifi_switch(event):
        if bool(event.value) == system_ui.get("radio"):
            return

        system_ui["radio"] = bool(event.value)

        if not await system_settings.wifi_set_radio(bool(event.value)):
            notify("Could not change Wi-Fi.", type="warning")

        await asyncio.sleep(1)
        await refresh_wifi(scan=bool(event.value))

    async def refresh_screens():
        box = system_ui.get("screen_box")

        if box is None:
            return

        screens = await asyncio.to_thread(system_settings.list_screens)
        box.clear()

        with box:
            if not screens:
                ui.label(
                    "No screen here lets software set its brightness. Use "
                    "the screen's own buttons. HDMI monitors that support "
                    "DDC/CI show up here once ddcutil is installed "
                    "(sudo apt install ddcutil)."
                ).classes("text-caption opacity-60")
                return

            for screen in screens:
                top = screen["max"]
                # Never all the way down: a black touch screen can't be
                # turned back up.
                floor = max(1, round(top * 0.1))

                with ui.element("div").classes("of-sys-screen"):
                    with ui.row().classes("w-full items-center no-wrap"):
                        ui.icon(
                            "tablet" if screen["kind"] == "backlight"
                            else "desktop_windows"
                        ).classes("of-swap-icon")

                        ui.label(screen["label"]).classes(
                            "of-swap-name"
                        )

                        percent = ui.label(
                            f"{round(screen['value'] * 100 / top)}%"
                        ).classes("of-badge")

                    slider = ui.slider(
                        min=floor, max=top, step=1,
                        value=max(floor, screen["value"]),
                    ).classes("w-full")

                    async def on_release(event, s=screen, sl=slider,
                                         pct=percent):
                        value = event.args if isinstance(
                            event.args, (int, float)
                        ) else sl.value

                        _safe_set(pct, f"{round(value * 100 / s['max'])}%")

                        if not await system_settings.set_screen_brightness(s, value):
                            notify(
                                f"Could not set {s['label']} brightness.",
                                type="warning",
                            )

                    slider.on("change", on_release)

    async def refresh_info():
        box = system_ui.get("info_box")

        if box is None:
            return

        rows = await asyncio.to_thread(system_settings.system_info)
        box.clear()

        with box:
            for label, value, warn in rows:
                ui.label(label).classes("of-sys-key")
                ui.label(value).classes(
                    "of-sys-val" + (" of-sys-warn" if warn else "")
                )

    async def refresh_system():
        await asyncio.gather(
            refresh_wifi(scan=True), refresh_screens(), refresh_info(),
        )

    # ============================================================
    # Header
    # ============================================================

    with ui.header().classes("items-center gap-2"):
        ui.html(
            '<span class="of-wm-a">OPEN</span>'
            '<span class="of-wm-b">FLIGHT</span>',
            sanitize=False,
        ).classes("of-logo")

        # Tabs live in the fixed header, so switching is possible from
        # anywhere on the page, even when scrolled to the bottom.
        with ui.tabs().props("inline-label").classes("flex-grow") as tabs:
            dashboard_tab = ui.tab(
                "Dashboard",
                icon="dashboard",
            )

            sessions_tab = ui.tab(
                "Sessions",
                icon="video_library",
            )

            install_tab = ui.tab(
                "Install",
                icon="download",
            )

            settings_tab = ui.tab(
                "Settings",
                icon="settings",
            )

            logs_tab = ui.tab(
                "Logs",
                icon="terminal",
            )

            logs_tab.set_visibility(
                bool(settings.get("show_logs", False))
            )

        ui.space()

        with ui.row().classes(
            "items-center gap-1 no-wrap"
        ).set_visibility(False) as battery_row:
            battery_icon = ui.icon("battery_full").classes("text-xl")
            battery_label = ui.label("").classes("text-caption")

            power.battery_ui["row"] = battery_row
            power.battery_ui["icon"] = battery_icon
            power.battery_ui["label"] = battery_label

        # Client-side toggle, mirroring OpenFlight's theme switch;
        # js_handler without emit() keeps the server out of it.
        ui.button(
            icon="light_mode",
        ).props(
            "flat round"
        ).tooltip(
            "Toggle light / dark theme"
        ).classes(
            "of-theme-toggle"
        ).on(
            "click",
            js_handler="""
                () => window.OFtoggleTheme();
            """,
        )

        ui.button(
            icon="keyboard",
        ).props(
            "flat round"
        ).tooltip(
            "Show / hide the on-screen keyboard"
        ).classes(
            "of-header-keyboard"
        ).on(
            "click",
            js_handler="""
                () => window.OFtoggleKeyboard();
            """,
        )

    # The Sessions tab is plain HTML driven by its own script; tell it
    # when it is shown (load / refresh) and hidden (pause playback).
    def on_tab_change(event):
        shown = event.value in (sessions_tab, "Sessions")

        name = event.value

        if not isinstance(name, str):
            name = getattr(name, "_props", {}).get("name", "")

        # The page scrolls as a whole, so without this a tab opened
        # at the scroll position the previous tab was left at. Each
        # tab now keeps its own position (top the first time); the
        # position is saved on the tap itself by TAB_SCROLL_JS, before
        # the browser clamps it to the new, shorter page.
        ui.run_javascript(
            "(function (name) {"
            "  var s = window.OFtabScroll = window.OFtabScroll || {};"
            "  window.OFcurrentTab = name;"
            "  var go = function () { window.scrollTo(0, s[name] || 0); };"
            "  requestAnimationFrame(go);"
            "  setTimeout(go, 150);"
            "})(" + json.dumps(str(name)) + ");"
        )

        ui.run_javascript(
            "window.OFSessions && window.OFSessions."
            + ("show()" if shown else "hide()")
        )

    tabs.on_value_change(on_tab_change)

    with ui.tab_panels(
        tabs,
        value=dashboard_tab,
    ).classes("w-full"):

        # --------------------------------------------------------
        # Dashboard
        # --------------------------------------------------------

        with ui.tab_panel(dashboard_tab).classes("of-dash-page"):

            # Self-update banner: stays hidden for source runs and
            # when the release is current; frozen builds check a
            # little after the first paint and every 15 minutes.
            with ui.row().classes(
                "w-full items-center"
            ).set_visibility(False) as update_banner:
                self_update.update_ui["row"] = update_banner

                self_update.update_ui["label"] = ui.label(
                    "Update available"
                ).classes("text-caption flex-grow")

                self_update.update_ui["button"] = ui.button(
                    "UPDATE MANAGER",
                    icon="cloud_download",
                    on_click=self_update.run_manager_update,
                ).classes("of-md-btn")

                self_update.update_ui["restart"] = ui.button(
                    "CLOSE NOW",
                    icon="close",
                    on_click=self_update.run_manager_close,
                ).classes("of-md-btn").set_visibility(False)

            async def open_profile_swap():
                names = profiles.list_profiles()

                if not names:
                    notify(
                        "No profiles yet. Save one under "
                        "Settings → Profiles.",
                        type="info",
                        timeout=4,
                    )
                    return

                picker = ui.dialog()
                current = settings.get("active_profile") or ""

                # Themed card (not the cream QR card): gold text on
                # cream was hard to read on the rig screen.
                with picker, ui.card().classes("of-loc-card of-swap-card"):
                    ui.label("Switch profile").classes(
                        "of-section text-subtitle1 font-bold"
                    )

                    with ui.column().classes("of-swap-list gap-0"):
                        for profile_name in names:
                            active = profile_name == current

                            with ui.element("div").classes(
                                "of-swap-item"
                                + (" of-swap-active" if active else "")
                            ).on(
                                "click",
                                lambda _e, n=profile_name: picker.submit(n),
                            ):
                                ui.icon(
                                    "check_circle" if active else "style"
                                ).classes("of-swap-icon")

                                ui.label(profile_name).classes(
                                    "of-swap-name"
                                )

                                if active:
                                    ui.label("ACTIVE").classes("of-badge")

                    ui.button(
                        "CANCEL",
                        icon="close",
                        on_click=lambda: picker.submit(None),
                    ).props("flat").classes("of-md-btn w-full")

                chosen = await picker

                if chosen:
                    await profiles.apply_profile_by_name(chosen)

            with ui.element("div").classes("of-dash-card w-full"):
                with ui.column().classes("of-dash-id gap-0"):
                    ui.label("Active profile").classes("of-dash-kicker")

                    with ui.row().classes("items-center no-wrap gap-2"):
                        dashboard.dash_widgets["profile_name"] = ui.label(
                            ""
                        ).classes("of-dash-name")

                        dashboard.dash_widgets["profile_badge"] = ui.label(
                            ""
                        ).classes("of-badge")

                    with ui.row().classes("items-center no-wrap gap-0"):
                        dashboard.dash_widgets["status_dot"] = ui.element(
                            "span"
                        ).classes("of-dot")

                        dashboard.dash_widgets["status"] = ui.label("").classes(
                            "of-dash-status"
                        )

                with ui.row().classes("of-dash-actions no-wrap"):
                    ui.button(
                        "SWAP",
                        icon="swap_horiz",
                        on_click=open_profile_swap,
                    ).props("outline").classes("of-md-btn of-dash-swap")

                    ui.button(
                        "START",
                        icon="play_arrow",
                        on_click=launcher.start_openflight,
                    ).props(
                        "color=positive"
                    ).classes(
                        "of-md-btn of-dash-start"
                    )

            dashboard.create_config_summary()

            # Keeps the footer version line and the Install tab's
            # version panel current (also runs after each action).
            ui.timer(10.0, dashboard.refresh_status)
            ui.timer(5.0, self_update.check_update, once=True)
            ui.timer(900.0, self_update.check_update)
            ui.timer(3.0, power.refresh_battery_icon, once=True)
            ui.timer(6.0, geekworm.run_pending_verify, once=True)
            ui.timer(1.5, wizard.maybe_open_setup_wizard, once=True)
            ui.timer(120.0, power.refresh_battery_icon)


            # Faint provenance line at the bottom of the dashboard.
            dashboard_footer["line"] = ui.label("").classes(
                "of-footer text-caption"
            )

            dashboard.refresh_status()

        # --------------------------------------------------------
        # Sessions: OpenFlight session logs and camera replays
        # --------------------------------------------------------

        with ui.tab_panel(sessions_tab).classes("q-pa-none"):
            ui.element("div").props(
                'id="of-sessions-root"'
            ).classes("w-full")

        # --------------------------------------------------------
        # Installation
        # --------------------------------------------------------

        with ui.tab_panel(install_tab):

            ui.label("OpenFlight Installation").classes("text-h6")

            # Repository and folder as one tight block instead of three
            # loosely spaced lines.
            with ui.column().classes("w-full gap-1"):
                with ui.row().classes("items-baseline gap-2 no-wrap"):
                    ui.label("Repository:").classes("text-caption opacity-60")

                    ui.link(
                        openflight_repo_url(),
                        openflight_repo_url(),
                        new_tab=True,
                    ).classes("text-body2")

                ui.label(
                    f"Installed in {SOURCE} · change the repository "
                    "in Settings → Developer"
                ).classes("text-caption opacity-60")

            async def fetch_branches():
                """List remote branches and let the user pick one."""

                log("Checking remote branches...")

                branches = await openflight.get_git_branches()

                shared.branch_select.options = branches
                shared.branch_select.value = None
                shared.branch_select.update()
                shared.branch_select.set_visibility(True)

                log(f"Found branches: {', '.join(branches)}")

                notify(
                    f"Found {len(branches)} branch(es). "
                    "Pick one to fill the branch field.",
                    type="info",
                )

            with ui.row().classes("w-full items-end no-wrap gap-2"):
                shared.branch_input = ui.input(
                    "Git branch",
                    value=settings["branch"],
                    placeholder="main",
                ).classes("flex-grow")

                ui.button(
                    icon="cloud",
                    on_click=fetch_branches,
                ).props(
                    "flat round outline"
                ).tooltip(
                    "Find branches on GitHub"
                )

            shared.branch_select = ui.select(
                [],
                label="Available branches",
                on_change=lambda event: (
                    shared.branch_input.set_value(event.value)
                    if event.value
                    else None
                ),
            ).classes("w-full").set_visibility(False)

            # One 2x2 grid so both rows share column widths and gaps.
            with ui.element("div").classes("w-full").style(
                "display: grid; grid-template-columns: 1fr 1fr; gap: 12px"
            ):
                ui.button(
                    "INSTALL",
                    icon="download",
                    on_click=installer.install_openflight,
                ).props(
                    "color=positive"
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "UPDATE",
                    icon="system_update",
                    on_click=installer.update_openflight,
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "RUN SETUP (DEPS)",
                    icon="inventory",
                    on_click=dependencies.install_dependencies,
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "FULL SETUP (INTERACTIVE)",
                    icon="construction",
                    on_click=dependencies.run_full_setup,
                ).classes(
                    "of-md-btn w-full"
                )

            install_version_widgets.update(
                dashboard.create_version_panel()
            )

            # Set-once steps, folded away below the installed
            # version so the everyday controls stay in view.
            with ui.expansion(
                "First-time setup order", icon="checklist", value=False,
            ).classes("w-full"):

                ui.button(
                    "SETUP WIZARD",
                    icon="rocket_launch",
                    on_click=lambda: wizard.open_setup_wizard(),
                ).props("color=primary").classes("of-md-btn w-full")

                ui.label(
                    "Walks a new rig through every step below in order, "
                    "starting with a check of the system dependencies "
                    "(Node.js, apt packages, serial, I2C) and ending "
                    "with a reboot."
                ).classes("text-caption opacity-60")

                ui.label(
                    "1) INSTALL the repo and 2) RUN SETUP (DEPS) above, "
                    "then finish with the steps below."
                ).classes("text-caption opacity-60")

                ui.button(
                    "3. OPS ROLLING BUFFER WIZARD",
                    icon="auto_fix_high",
                    on_click=ops243_wizard.start_ops_wizard,
                ).classes("of-md-btn w-full")

                ui.label(
                    "Saves rolling buffer mode to the radar's persistent "
                    "memory (power cycle the board when prompted), then "
                    "verifies hardware triggers with live I/Q checks. "
                    "Talks to the radar directly over serial - stop "
                    "OpenFlight first, it owns the radar."
                ).classes("text-caption opacity-60")

                ui.button(
                    "4. INSTALL CAMERA DRIVER",
                    icon="memory",
                    on_click=system_settings.install_camera_driver,
                ).classes("of-md-btn w-full")

                ui.label(
                    "Builds and installs OpenFlight's high-speed OV9281 "
                    "driver for the running kernel. Asks for your password "
                    "(sudo) and needs a reboot afterwards."
                ).classes("text-caption opacity-60")

                ui.button(
                    "5. CHECK CAMERA DRIVER",
                    icon="camera",
                    on_click=iwr6843.run_camera_check,
                ).classes("of-md-btn w-full")

                ui.label(
                    "Confirms the high-speed camera driver and sensor are "
                    "ready for capture."
                ).classes("text-caption opacity-60")

                with ui.row().classes("w-full no-wrap"):
                    ui.button(
                        "6. SET UP GEEKWORM BATTERY",
                        icon="battery_charging_full",
                        on_click=geekworm.setup_geekworm_battery,
                    ).classes("of-md-btn flex-grow")

                    ui.button(
                        "VERIFY",
                        icon="fact_check",
                        on_click=geekworm.verify_geekworm_battery,
                    ).props("outline").classes("of-md-btn")

                ui.label(
                    "Only for a Geekworm X1202/X1206 UPS. Configures I2C, the "
                    "battery overlay and the Pi 5 power settings (asks for "
                    "your password if sudo needs one), then checks the setup "
                    "automatically after the reboot."
                ).classes("text-caption opacity-60")

            # Upstream freshness check shortly after the tab first
            # paints, then every 15 minutes.
            ui.timer(2.0, installer.check_openflight_update, once=True)
            ui.timer(900.0, installer.check_openflight_update)

            ui.label(
                "Updates use Git fast-forward only. "
                "Local changes are not forcibly overwritten."
            ).classes("text-caption")

        # --------------------------------------------------------
        # Settings
        # --------------------------------------------------------

        with ui.tab_panel(settings_tab).classes("of-settings-page"):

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
                        ui.label("SYSTEM").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label("Power").classes("of-sys-head")

                        with ui.element("div").classes("of-sys-power"):
                            ui.button(
                                "CLOSE",
                                icon="close",
                                on_click=lambda: power_choice("close"),
                            ).classes("of-md-btn")

                            ui.button(
                                "REBOOT",
                                icon="restart_alt",
                                on_click=lambda: power_choice("reboot"),
                            ).classes("of-md-btn")

                            ui.button(
                                "SHUT DOWN",
                                icon="power_settings_new",
                                on_click=lambda: power_choice("poweroff"),
                            ).props("color=negative").classes("of-md-btn")

                        ui.label(
                            "CLOSE shuts this window (start it again from "
                            "the desktop launcher). REBOOT and SHUT DOWN "
                            "stop OpenFlight too. After a shut down, wait "
                            "for the green light to stop before unplugging."
                        ).classes("text-caption opacity-60")

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("Wi-Fi").classes("of-sys-head")
                            ui.space()

                            system_ui["wifi_switch"] = ui.switch(
                                "On", on_change=on_wifi_switch,
                            )

                            system_ui["scan_btn"] = ui.button(
                                "SCAN", icon="wifi_find",
                                on_click=lambda: refresh_wifi(scan=True),
                            ).props("flat").classes("of-md-btn")

                        system_ui["wifi_label"] = ui.label(
                            "Checking Wi-Fi..."
                        ).classes("text-body2")

                        system_ui["wifi_list"] = ui.column().classes(
                            "w-full gap-0"
                        )

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("Screen brightness").classes(
                                "of-sys-head"
                            )
                            ui.space()

                            ui.button(
                                "RESCAN", icon="refresh",
                                on_click=refresh_screens,
                            ).props("flat").classes("of-md-btn")

                        system_ui["screen_box"] = ui.column().classes(
                            "w-full gap-2"
                        )

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("About this Pi").classes("of-sys-head")
                            ui.space()

                            ui.button(
                                "REFRESH", icon="refresh",
                                on_click=refresh_info,
                            ).props("flat").classes("of-md-btn")

                        system_ui["info_box"] = ui.element("div").classes(
                            "of-sys-info"
                        )

                        ui.label(
                            f"Control Center {APP_VERSION or 'from source'} "
                            f"· build {APP_STAMP}"
                        ).classes("text-caption of-footer")

                        ui.timer(0.3, refresh_system, once=True)

                    with ui.tab_panel(st_profiles):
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

                    with ui.tab_panel(st_hardware):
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

                    with ui.tab_panel(st_iwr):
                        ui.label("IWR6843").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        for name in IWR_GROUPS:
                            flag_group(name)

                    with ui.tab_panel(st_camera):
                        ui.label("CAMERA").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        for name in CAMERA_GROUPS:
                            flag_group(name)

                    with ui.tab_panel(st_incl):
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

                    with ui.tab_panel(st_checks):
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

                    with ui.tab_panel(st_advanced):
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

                    with ui.tab_panel(st_backup):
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

                    with ui.tab_panel(st_startup):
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

                    with ui.tab_panel(st_dev):
                        ui.label("DEVELOPER").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label("Repositories").classes("of-settings-sub")

                        with ui.column().classes("w-full gap-2"):
                            ui.label(
                                "Repository URLs for the OpenFlight install and the "
                                "manager's own update source. Blank falls back to "
                                "the published defaults. Updates to an existing "
                                "OpenFlight checkout still fetch from its Git "
                                "origin."
                            ).classes("text-caption opacity-60")

                            beta_switch = ui.switch(
                                "Get beta updates",
                                value=self_update.update_channel() == "beta",
                            )

                            ui.label(
                                "Beta builds reach only rigs with this on, and may be "
                                "less tested. Turning it off offers the latest stable "
                                "release again, even if that is older than the beta "
                                "you are running."
                            ).classes("text-caption opacity-60")

                            async def on_beta_change(event):
                                channel = "beta" if event.value else "stable"

                                if settings.get("update_channel") == channel:
                                    return

                                settings["update_channel"] = channel
                                save_settings()

                                log(f"Manager update channel set to {channel}.")

                                # Re-check now so the Dashboard banner follows the
                                # new channel without waiting for the next poll.
                                self_update.update_ui["tag"] = None
                                await self_update.check_update()

                                notify(
                                    "Beta updates on. New beta builds will be offered "
                                    "on the Dashboard."
                                    if event.value
                                    else "Beta updates off. Only stable releases will "
                                    "be offered.",
                                    type="positive",
                                    timeout=4,
                                )

                            beta_switch.on_value_change(on_beta_change)

                            async def on_check_update():
                                """Ask GitHub now instead of waiting for the poll."""

                                if not APP_VERSION:
                                    notify(
                                        "This copy runs from source; only "
                                        "release builds update themselves.",
                                        type="info",
                                    )
                                    return

                                if self_update.update_ui.get("downloaded"):
                                    notify(
                                        "An update is already downloaded. "
                                        "Close the Control Center to finish it.",
                                        type="info",
                                    )
                                    return

                                self_update.update_ui["tag"] = None
                                await self_update.check_update()

                                channel = self_update.update_channel()
                                tag = self_update.update_ui.get("tag")

                                if tag:
                                    log(f"Manual update check: {tag} available.")
                                    notify(
                                        f"{tag} is available. Install it from "
                                        "the banner on the Dashboard.",
                                        type="positive",
                                    )
                                elif self_update._update_check_failed:
                                    notify(
                                        "Could not reach GitHub to check for "
                                        "updates. Check the network.",
                                        type="warning",
                                    )
                                else:
                                    log("Manual update check: up to date.")
                                    notify(
                                        f"Up to date: {APP_VERSION} is the "
                                        f"newest {channel} build.",
                                        type="positive",
                                    )

                            ui.button(
                                "CHECK FOR UPDATE",
                                icon="update",
                                on_click=on_check_update,
                            ).props("outline").classes("of-md-btn w-full")

                            ui.label(
                                f"Running {APP_VERSION or 'from source (' + APP_STAMP + ')'}. "
                                "The Control Center also checks by itself "
                                "every 15 minutes."
                            ).classes("text-caption opacity-60")

                            logs_switch = ui.switch(
                                "Show Logs tab",
                                value=bool(settings.get("show_logs", False)),
                            )

                            ui.label(
                                "Adds the Logs tab to the header for troubleshooting. "
                                "Logging continues either way, in "
                                "~/.openflight/logs/manager.log."
                            ).classes("text-caption opacity-60")

                            def on_logs_change(event):
                                show = bool(event.value)

                                if bool(settings.get("show_logs", False)) == show:
                                    return

                                settings["show_logs"] = show
                                save_settings()

                                logs_tab.set_visibility(show)

                                if not show and tabs.value in (logs_tab, "Logs"):
                                    tabs.set_value(dashboard_tab)

                                log(
                                    "Logs tab "
                                    + ("shown." if show else "hidden.")
                                )

                            logs_switch.on_value_change(on_logs_change)

                            shared.openflight_repo_input = ui.input(
                                "OpenFlight repository",
                                value=settings.get("openflight_repo") or "",
                                placeholder=_OPENFLIGHT_REPO_DEFAULT,
                            ).classes("w-full")

                            shared.manager_repo_input = ui.input(
                                "Manager repository",
                                value=settings.get("manager_repo") or "",
                                placeholder=_MANAGER_REPO_DEFAULT,
                            ).classes("w-full")

                            ui.label(
                                "Changes auto-save like every other setting. Blank "
                                "fields fall back to the published defaults; a "
                                "manager repository that is not github.com-based "
                                "disables the self-update check."
                            ).classes("text-caption opacity-60")

                        ui.label("Cloud uploads").classes("of-settings-sub")

                        with ui.column().classes("w-full gap-2"):
                            ui.label(
                                "The server OpenFlight's cloud uploader sends "
                                "sessions to, such as a self-hosted openflight-cloud. "
                                "Blank uses OpenFlight's default. A new server is "
                                "saved only when you link to it, since a rig's link "
                                "belongs to one server."
                            ).classes("text-caption opacity-60")

                            cloud.cloud_endpoint_input = ui.input(
                                "Cloud upload server",
                                value=cloud.cloud_endpoint_override(),
                                placeholder=cloud.cloud_default_endpoint(),
                            ).classes("w-full")

                            cloud.cloud_status_label = ui.label(
                                cloud.cloud_status_text()
                            ).classes("text-caption font-mono")

                            async def on_link_cloud():
                                try:
                                    endpoint = cloud.normalize_cloud_endpoint(
                                        cloud.cloud_endpoint_input.value)
                                except ValueError as error:
                                    notify(str(error), type="negative")
                                    return

                                target = endpoint or cloud.cloud_default_endpoint()
                                changing = endpoint != cloud.cloud_endpoint_override()

                                if cloud.cloud_is_linked():
                                    if changing:
                                        question = (
                                            f"Send uploads to {target}? This rig "
                                            f"is unlinked from {cloud.cloud_endpoint()} "
                                            "and must be linked to the new server.")
                                    else:
                                        question = (
                                            f"Link this rig to {target} again? "
                                            "The server will list it as a new "
                                            "device.")

                                    if not await cloud.confirm_action(question, "LINK"):
                                        return

                                if changing:
                                    # A typo must not cost the current link.
                                    _safe_set(cloud.cloud_status_label,
                                              f"Checking {target}...")

                                    healthy = await asyncio.to_thread(
                                        cloud.cloud_server_healthy, target)

                                    if not healthy:
                                        cloud.refresh_cloud_status()
                                        notify(
                                            f"{target} did not answer. Check the "
                                            "address; nothing was changed.",
                                            type="negative",
                                            timeout=0,
                                            close_button="Dismiss",
                                        )
                                        return

                                    try:
                                        cloud.set_cloud_endpoint(endpoint)
                                    except ValueError as error:
                                        cloud.refresh_cloud_status()
                                        notify(str(error), type="negative")
                                        return

                                    cloud.refresh_cloud_status()

                                await cloud.link_cloud(on_finish=cloud.refresh_cloud_status)

                            cloud.cloud_link_button = ui.button(
                                "RELINK CLOUD" if cloud.cloud_is_linked() else "LINK CLOUD",
                                icon="link",
                                on_click=on_link_cloud,
                            ).tooltip(
                                "Pair this rig with the upload server"
                            ).classes("of-md-btn w-full")

                            ui.label("UPLOADS").classes(
                                "of-section text-subtitle2 font-bold")

                            cloud.cloud_raw_switch = ui.switch(
                                "Upload raw radar data and IWR6843 dumps (testing)",
                                value=cloud.load_cloud_config().get("upload_raw") is True,
                            ).classes("w-full")

                            async def on_raw_change(event):
                                wanted = bool(event.value)

                                # refresh_cloud_status() also sets this switch;
                                # only a real change runs the uploader.
                                if (cloud.load_cloud_config().get("upload_raw") is True) \
                                        == wanted:
                                    return

                                ok, lines = await cloud.run_cloud_cli(
                                    "raw", "on" if wanted else "off", timeout=60)

                                if not ok:
                                    notify("Could not change raw uploads: "
                                           + (lines[-1] if lines else "see Logs"),
                                           type="negative")

                                else:
                                    notify(
                                        "Raw uploads on. Restart OpenFlight to "
                                        "start saving IWR6843 dumps."
                                        if wanted else "Raw uploads off.",
                                        type="positive",
                                        timeout=5,
                                    )

                                cloud.refresh_cloud_status()

                            cloud.cloud_raw_switch.on_value_change(on_raw_change)

                            cloud_report = ui.label("").classes(
                                "text-caption font-mono of-cloud-report w-full")
                            cloud_report.set_visibility(False)

                            def show_cloud_report(lines):
                                cloud_report.set_text(
                                    "\n".join(lines) or "(no output)")
                                cloud_report.set_visibility(True)

                            async def on_cloud_status():
                                _safe_set(cloud_report, "Checking...")
                                cloud_report.set_visibility(True)

                                _ok, lines = await cloud.run_cloud_cli("status", timeout=60)

                                show_cloud_report(lines)
                                cloud.refresh_cloud_status()

                            async def on_cloud_push():
                                if not cloud.cloud_is_linked():
                                    notify("Link this rig first.", type="warning")
                                    return

                                _safe_set(cloud_report, "Uploading...")
                                cloud_report.set_visibility(True)

                                ok, lines = await cloud.run_cloud_cli("push", timeout=900)

                                show_cloud_report(lines)
                                cloud.refresh_cloud_status()

                                if not ok:
                                    notify("Upload stopped: "
                                           + (lines[-1] if lines else "see Logs"),
                                           type="negative",
                                           timeout=0,
                                           close_button="Dismiss")

                            with ui.row().classes("w-full"):
                                ui.button(
                                    "UPLOAD STATUS",
                                    icon="fact_check",
                                    on_click=on_cloud_status,
                                ).tooltip(
                                    "Sessions pending, parked or failed"
                                ).classes("of-md-btn flex-grow")

                                ui.button(
                                    "UPLOAD NOW",
                                    icon="cloud_upload",
                                    on_click=on_cloud_push,
                                ).tooltip(
                                    "Send unpushed sessions without waiting for "
                                    "the timer"
                                ).classes("of-md-btn flex-grow")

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

        # --------------------------------------------------------
        # Logs
        # --------------------------------------------------------

        with ui.tab_panel(logs_tab):

            ui.label("System Logs").classes("text-h6")

            # Ref assigned so log() can push lines from any task.
            shared.log_textarea = ui.textarea(
                value="\n".join(log_lines[-500:]),
                label="Application output",
            ).props(
                "readonly autogrow"
            ).classes(
                "w-full font-mono"
            )

            # log() pushes lines via set_text; only clearing
            # needs a control here.
            ui.button(
                "CLEAR LOGS",
                icon="delete",
                on_click=clear_logs,
            ).props(
                "color=negative"
            ).classes("w-full")

    # ============================================================
    # Initial status
    # ============================================================

    dashboard.refresh_status()

# Light/dark is managed on the client, like OpenFlight's theme.ts:
# dark first paint via ui.run(dark=True), then the stored choice is
# applied on connect. setDark() is NiceGUI's Quasar dark setter.
THEME_JS = asset_text("js/theme.js")

# Saves the page's scroll position for the tab being left, at the
# moment a header tab is tapped (see on_tab_change in build_ui).
TAB_SCROLL_JS = asset_text("js/tab-scroll.js")

# Touch scrolling: webview touch panning is unreliable across
# pywebview backends, so on touch devices the scroll is handled
# directly: drag anywhere that is not a control, with inertia.
# Mouse users keep wheel and the wide scrollbar.
# Touch scrolling: webview touch panning is unreliable across
# pywebview backends, so on touch devices the scroll is handled
# directly, phone-style: drag anywhere that is not a control,
# fling with velocity from a trailing sample window, and
# rubber-band at the scroll edges. Mouse users keep wheel and
# the wide scrollbar.
TOUCH_SCROLL_JS = asset_text("js/touch-scroll.js")

KEYBOARD_JS = asset_text("js/keyboard.js")

startup_notes_shown = False

@app.on_connect
async def inject_client_scripts():
    """Apply the stored theme and scroll shim on browser connect."""

    ui.run_javascript(THEME_JS)
    ui.run_javascript(TOUCH_SCROLL_JS)
    ui.run_javascript(KEYBOARD_JS)
    ui.run_javascript(TAB_SCROLL_JS)
    ui.run_javascript(sessions_viewer.SESSIONS_JS)

    # Recovery notes (damaged settings restored from the backup, an
    # update that was rolled back) are shown once, on the first page.
    global startup_notes_shown

    if not startup_notes_shown:
        startup_notes_shown = True

        await asyncio.to_thread(self_update.confirm_update_started, "page served")

        for note in self_update.startup_notes():
            notify(note, type="warning", timeout=0,
                   close_button="Dismiss")

    # Always-on identity guard: every page carries the build it was
    # served by and reloads itself the moment a DIFFERENT build
    # answers /of-version - covering self-update restarts whether or
    # not the operator taps refresh, plus any restart where the
    # old page survived. While the server is down the probe fails
    # quietly and the page just keeps its reconnect banner.
    identity = json.dumps(APP_VERSION or APP_STAMP)

    ui.run_javascript(
        "(function (old) {"
        "  setInterval(function () {"
        "    fetch('/of-version')"
        "      .then(function (r) { return r.json(); })"
        "      .then(function (v) {"
        "        if (v.version && v.version !== old) {"
        "          location.reload();"
        "        }"
        "      })"
        "      .catch(function () {});"
        "  }, 2000);"
        "})(" + identity + ");"
    )
