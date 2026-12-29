"""Settings > System: the Hotspot section."""

import asyncio

from nicegui import ui

from . import birdy_admin, cloud, hotspot, system_settings, transfer
from .logs import _safe_set, log, notify


def build(refresh_wifi):
    """Fill the Hotspot section; returns its async refresh function.

    refresh_wifi(scan=...) redraws the Wi-Fi section above, which
    shares the radio with the hotspot.
    """

    widgets = {}
    state = {"ssid": None, "auto": False, "active": False, "busy": False}

    def show_devices():
        box = widgets["devices"]
        box.clear()

        if not state["active"]:
            return

        found = hotspot.devices()

        with box:
            if not found:
                ui.label("No devices connected yet.").classes(
                    "text-caption opacity-60"
                )

            for device in found:
                with ui.element("div").classes("of-swap-item"):
                    ui.icon("devices").classes("of-swap-icon")
                    ui.label(device["name"] or device["mac"]).classes(
                        "of-swap-name"
                    )

                    if device["ip"]:
                        ui.label(device["ip"]).classes("of-badge")

    async def refresh():
        available = await asyncio.to_thread(system_settings.wifi_available)
        widgets["section"].set_visibility(available)

        if not available:
            return

        state.update(await asyncio.to_thread(hotspot.status))
        ready = state["ssid"] is not None
        error = hotspot.last_error()

        if not ready:
            text = ("Lets a phone or another Pi connect to this one "
                    "where there is no Wi-Fi.")
        elif state["active"]:
            text = (f"On as {state['ssid']}. This Pi is at "
                    f"{hotspot.ADDRESS}. Devices on it have no internet "
                    "unless a network cable is plugged in.")
        elif error:
            text = f"Off. The last automatic start failed: {error}"
        elif state["auto"]:
            text = (f"Off. {state['ssid']} starts by itself after about "
                    "30 seconds without Wi-Fi.")
        else:
            text = "Off. Turn it on here when you need it."

        _safe_set(widgets["label"], text)
        widgets["setup"].set_visibility(not ready)
        widgets["controls"].set_visibility(ready)
        widgets["auto"].set_visibility(ready)
        widgets["auto"].set_value(state["auto"])
        widgets["toggle"].set_text(
            "BACK TO WI-FI" if state["active"] else "TURN ON"
        )
        widgets["toggle"].props(
            f"icon={'wifi' if state['active'] else 'wifi_tethering'}"
        )
        show_devices()

    async def run(text, change):
        """Run one change with the buttons locked; its (ok, message)."""

        if state["busy"]:
            change.close()
            return None, ""

        state["busy"] = True
        _safe_set(widgets["label"], text)

        for name in ("setup", "controls", "auto"):
            widgets[name].props("inert")

        try:
            ok, message = await change
        except Exception as error:
            log(f"Hotspot error: {error}")
            ok, message = False, "Something went wrong. Check logs."
        finally:
            state["busy"] = False

            for name in ("setup", "controls", "auto"):
                widgets[name].props(remove="inert")

        if ok is False:
            notify(message, type="warning")

        return ok, message

    async def toggle():
        if state["active"]:
            ok, _ = await run("Going back to Wi-Fi...", hotspot.stop())

            if ok:
                # Give the saved networks a moment to be found.
                for _attempt in range(10):
                    await asyncio.sleep(2)
                    wifi = await asyncio.to_thread(system_settings.wifi_status)

                    if wifi["ssid"]:
                        break
                else:
                    notify("Hotspot is off. No saved Wi-Fi found.",
                           type="info")
        else:
            wifi = await asyncio.to_thread(system_settings.wifi_status)

            if wifi["ssid"] and not await cloud.confirm_action(
                f"Leave {wifi['ssid']} and turn on the hotspot? This Pi "
                "loses its internet, and remote sessions over Wi-Fi drop. "
                "BACK TO WI-FI or a restart undoes it.", "TURN ON",
            ):
                return

            async def start():
                await birdy_admin.before_hotspot()
                return await hotspot.start()

            await run("Starting the hotspot...", start())

        await refresh()
        await refresh_wifi(scan=not state["active"])

    async def on_auto(event):
        auto = bool(event.value)

        if auto == state["auto"] or state["ssid"] is None:
            return

        ok, _ = await run("Saving...", hotspot.set_auto(auto))

        if ok:
            state["auto"] = auto

        await refresh()

    async def show_password():
        secret = await hotspot.password()

        if secret is None:
            notify("Could not read the hotspot's password.", type="warning")
            return

        png = transfer.render_settings_qr(
            hotspot.qr_payload(state["ssid"], secret)
        )
        dialog = ui.dialog()

        with dialog, ui.card().classes("of-qr-card"):
            with ui.row().classes("items-center no-wrap gap-4"):
                ui.image(f"data:image/png;base64,{png}").classes(
                    "of-qr-image"
                ).props("fit=contain")

                with ui.column().classes("gap-1"):
                    # The card is light in both themes.
                    for title, value in (
                        ("Name", state["ssid"]), ("Password", secret),
                    ):
                        ui.label(title).classes("text-caption opacity-60")
                        ui.label(value).classes("text-body1 font-bold").style(
                            "overflow-wrap: anywhere"
                        )

                    ui.label(
                        "Point a phone camera at the code to join."
                    ).classes("text-caption opacity-60")

            ui.button("CLOSE", icon="close", on_click=dialog.close
                      ).classes("of-md-btn w-full")

        dialog.open()

    async def edit():
        """Set the hotspot up, or change or remove it."""

        ready = state["ssid"] is not None
        current = await hotspot.password() if ready else hotspot.new_password()

        if current is None:
            notify("Could not read the hotspot's password.", type="warning")
            return

        saved = await asyncio.to_thread(system_settings.wifi_saved)
        dialog = ui.dialog().props("persistent position=top")

        def submit():
            problem = hotspot.check_details(
                name.value.strip(), secret.value, saved,
            )

            if problem:
                _safe_set(warning, problem)
            else:
                dialog.submit("save")

        with dialog, ui.card().classes("of-loc-card"):
            ui.label("Hotspot").classes("of-section text-subtitle1 font-bold")

            # Side by side, so the buttons stay above the on-screen
            # keyboard on a 480 px high display.
            with ui.row().classes("w-full no-wrap"):
                name = ui.input(
                    "Name", value=state["ssid"] or hotspot.DEFAULT_SSID,
                ).props("outlined dense").classes("flex-grow")

                secret = ui.input("Password", value=current).props(
                    "outlined dense"
                ).classes("flex-grow")

            warning = ui.label("").classes("text-caption text-negative")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL", icon="close",
                    on_click=lambda: dialog.submit(None),
                ).props("flat").classes("of-md-btn flex-grow")

                if ready:
                    ui.button(
                        "REMOVE", icon="delete",
                        on_click=lambda: dialog.submit("remove"),
                    ).props("color=negative").classes("of-md-btn flex-grow")

                ui.button("SAVE", icon="check", on_click=submit).props(
                    "color=primary"
                ).classes("of-md-btn flex-grow")

        choice = await dialog

        if choice == "save":
            async def save():
                await birdy_admin.before_hotspot_change(
                    name.value.strip(), secret.value, state["active"],
                )
                ok, message = await hotspot.save(
                    name.value.strip(), secret.value,
                    state["auto"] if ready else True,
                )

                # Nothing changed after all: the Birdy needs the old one.
                if not ok and ready:
                    await birdy_admin.before_hotspot_change(
                        state["ssid"], current, state["active"],
                    )

                return ok, message

            await run("Setting up the hotspot...", save())

        elif choice == "remove":
            if not await cloud.confirm_action("Remove the hotspot?", "REMOVE"):
                return

            await run("Removing the hotspot...", hotspot.remove())

        if choice:
            await refresh()
            await refresh_wifi()

    async def watch():
        """Follow the service, which also switches on its own."""

        if state["busy"] or state["ssid"] is None:
            return

        if hotspot.running() != state["active"]:
            await refresh()
            await refresh_wifi(scan=not state["active"])
        elif state["active"]:
            found = hotspot.devices()

            if found != widgets.get("shown"):
                widgets["shown"] = found
                show_devices()

    with ui.column().classes("w-full gap-2") as widgets["section"]:
        with ui.row().classes("w-full items-center no-wrap of-sys-headrow"):
            ui.label("Hotspot").classes("of-sys-head")
            ui.space()
            widgets["auto"] = ui.switch(
                "Start when there's no Wi-Fi", on_change=on_auto,
            )

        widgets["label"] = ui.label("Checking the hotspot...").classes(
            "text-body2"
        )
        widgets["devices"] = ui.column().classes("w-full gap-0")

        widgets["setup"] = ui.button(
            "SET UP HOTSPOT", icon="wifi_tethering", on_click=edit,
        ).classes("of-md-btn")

        with ui.element("div").classes("of-sys-power") as widgets["controls"]:
            widgets["toggle"] = ui.button(
                "TURN ON", icon="wifi_tethering", on_click=toggle,
            ).classes("of-md-btn")
            ui.button(
                "PASSWORD", icon="qr_code", on_click=show_password,
            ).classes("of-md-btn")
            ui.button("CHANGE", icon="edit", on_click=edit).classes(
                "of-md-btn"
            )

    for name in ("setup", "controls", "auto"):
        widgets[name].set_visibility(False)

    ui.timer(3, watch)
    return refresh
