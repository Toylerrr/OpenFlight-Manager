"""The Cast button in the header and its dialog."""

import asyncio

from nicegui import ui

from . import cast
from .logs import log


def build_button():
    """Add the Cast button (runs per client, inside the header)."""

    button = ui.button(icon="cast", on_click=open_dialog).props(
        "flat round"
    ).tooltip("Show shots on a TV").classes("of-cast-button")

    def refresh():
        session = cast.session
        showing = session is not None and session.showing()

        button.props(f'icon={"cast_connected" if showing else "cast"}')

        if showing:
            button.classes(add="of-cast-on")
        else:
            button.classes(remove="of-cast-on")

    refresh()
    ui.timer(2.0, refresh)


async def open_dialog():
    """Pick a TV, or stop the running cast."""

    dialog = ui.dialog()

    with dialog, ui.card().classes("of-loc-card of-swap-card"):
        ui.label("Show shots on a TV").classes(
            "of-section text-subtitle1 font-bold"
        )
        body = ui.column().classes("w-full gap-2 no-wrap")

        ui.button(
            "CLOSE", icon="close", on_click=dialog.close,
        ).props("flat").classes("of-md-btn w-full")

    view = _View(dialog, body)
    dialog.open()

    try:
        if cast.session is not None:
            view.show_session()
        else:
            await view.show_devices()

        await dialog

    finally:
        await view.stop_search()
        dialog.delete()


class _View:
    """What the open dialog shows: TVs, progress or the running cast."""

    def __init__(self, dialog, body):
        self.dialog = dialog
        self.body = body
        self.finder = None
        self.timer = None

    async def stop_search(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

        finder, self.finder = self.finder, None

        if finder is not None:
            await asyncio.to_thread(finder.close)

    def _busy(self, text):
        self.body.clear()

        with self.body, ui.row().classes("items-center gap-2 q-py-md"):
            ui.spinner("dots", size="lg")
            ui.label(text).classes("text-body2")

    # ------------------------------------------------------------
    # TV list
    # ------------------------------------------------------------

    async def show_devices(self, error=None):
        self.body.clear()

        with self.body:
            if error:
                ui.label(error).classes("text-body2 text-negative")

            devices = ui.column().classes("of-swap-list gap-0")

            with ui.row().classes("items-center gap-2"):
                ui.spinner("dots")
                hint = ui.label("Looking for TVs...").classes(
                    "text-caption opacity-60"
                )

        try:
            finder = await asyncio.to_thread(cast.Finder)

        except Exception as problem:
            log(f"Cast: search failed: {type(problem).__name__}: {problem}")
            self.body.clear()

            with self.body:
                ui.label(
                    "Could not search for TVs. Check that this Pi is "
                    "connected to a network."
                ).classes("text-body2 text-negative")

            return

        self.finder = finder

        # Closed while the search was starting.
        if not self.dialog.value:
            await self.stop_search()
            return

        shown = None
        ticks = 0

        def update():
            nonlocal shown, ticks

            if self.finder is None:
                return

            ticks += 1
            found = self.finder.devices()
            names = [(info.uuid, info.friendly_name) for info in found]

            if not found and ticks == 10:
                hint.set_text(
                    "No TVs found yet. The TV must be on and on the same "
                    "Wi-Fi as this Pi."
                )
            elif found:
                hint.set_text("Looking for more TVs...")

            if names == shown:
                return

            shown = names
            devices.clear()

            with devices:
                for info in found:
                    with ui.element("div").classes("of-swap-item").on(
                        "click", lambda _e, tv=info: self.start(tv),
                    ):
                        ui.icon("tv").classes("of-swap-icon")

                        with ui.column().classes("of-swap-name gap-0"):
                            ui.label(info.friendly_name or "Unnamed TV")
                            ui.label(info.model_name or "").classes(
                                "text-caption opacity-60"
                            )

        with self.body:
            self.timer = ui.timer(1.0, update)

    # ------------------------------------------------------------
    # Start and stop
    # ------------------------------------------------------------

    async def start(self, device):
        # A second tap while the first one is being handled.
        if self.finder is None:
            return

        self._busy(f"Connecting to {device.friendly_name}...")
        await self.stop_search()

        error = None

        try:
            await asyncio.to_thread(cast.start, device)

        except cast.CastError as problem:
            error = str(problem)

        # Closed meanwhile; the header icon tells how it went.
        if self.body.is_deleted:
            return

        if error:
            await self.show_devices(error)
        else:
            self.show_session()

    def show_session(self):
        session = cast.session
        self.body.clear()

        with self.body:
            if session.showing():
                ui.label(f"Showing on {session.name}").classes(
                    "of-swap-name"
                )
                ui.label(
                    "Shots appear on the TV while OpenFlight runs. If it "
                    "isn't running yet, close this and press START."
                ).classes("text-body2")
            else:
                ui.label(f"{session.name} stopped showing OpenFlight").classes(
                    "of-swap-name"
                )
                ui.label(
                    "It was switched off, lost its network or is showing "
                    "something else."
                ).classes("text-body2")

            ui.button(
                "STOP CASTING" if session.showing() else "CAST AGAIN",
                icon="cancel_presentation" if session.showing() else "cast",
                on_click=self.stop,
            ).props("color=primary").classes("of-md-btn w-full")

    async def stop(self):
        showing = cast.session is not None and cast.session.showing()

        self._busy("Stopping..." if showing else "One moment...")
        await asyncio.to_thread(cast.stop)

        if self.body.is_deleted:
            return

        if showing:
            self.dialog.close()
        else:
            await self.show_devices()
