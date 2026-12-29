"""Settings > System: power, Wi-Fi, screens and About this Pi."""

import asyncio

from nicegui import app, ui

from . import birdy_admin, camera_driver, cloud, hotspot, hotspot_ui, system_settings
from .paths import APP_STAMP, APP_VERSION
from .logs import _safe_set, log, notify


def build():
    """Fill the System section (runs per client, in its panel).

    The helpers are closures over this client's widgets, as they
    were inside build_ui.
    """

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

        sharing = await asyncio.to_thread(hotspot.active)

        # Remember the state first, so the switch's change handler can
        # tell this refresh apart from a tap.
        system_ui["radio"] = status["radio"]
        switch.set_value(status["radio"])

        if status["device"] is None:
            text = "No Wi-Fi adapter found."
        elif not status["radio"]:
            text = "Wi-Fi is off."
        elif sharing:
            text = "Off while the hotspot is on. Tap BACK TO WI-FI to join a network."
        elif status["ssid"]:
            text = f"Connected to {status['ssid']}"
        else:
            text = "Not connected."

        _safe_set(label, text)

        if sharing or not scan or not status["radio"] \
                or status["device"] is None:
            if sharing or not status["radio"]:
                box.clear()
            return

        hotspot.hold()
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
        hotspot.hold()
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
            ok, message = await birdy_admin.join_wifi(
                ssid, secret, network["secure"], known,
                lambda text: _safe_set(system_ui["wifi_label"], text),
            )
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
            refresh_wifi(scan=True), refresh_hotspot(), refresh_screens(),
            refresh_info(),
        )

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

    refresh_hotspot = hotspot_ui.build(refresh_wifi)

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
