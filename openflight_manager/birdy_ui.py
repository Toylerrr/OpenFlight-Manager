"""Settings > Birdy: find the side camera, see it and its putts."""

import asyncio

from nicegui import ui

from . import birdy
from .logs import notify


# Polls that may fail before the page says so: one lost reply is
# ordinary on Wi-Fi.
MISSES = 3

# Polls between reads of /settings (which way the ball rolls).
SETTINGS_EVERY = 10


def build(tabs, rail):
    """Fill the Birdy section (runs per client)."""

    ui.label("BIRDY").classes("of-section text-subtitle1 font-bold")

    _Section(tabs, rail)


def _overlay(state, ltr):
    """The green square, the ball and the aim line over the picture."""

    left = 64 if ltr else 448
    shapes = [
        f'<rect x="{left}" y="180" width="128" height="140" '
        'fill="rgba(95,208,138,.13)" stroke="#5fd08a" stroke-width="2"/>'
    ]

    try:
        aim = state.get("aim") or {}

        if aim.get("a") and aim.get("b"):
            (x1, y1), (x2, y2) = aim["a"], aim["b"]
            shapes.append(
                f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" '
                f'y2="{y2:.0f}" stroke="#ffd54a" stroke-width="2"/>'
            )

        ball = state.get("ball")

        if ball:
            shapes.append(
                f'<circle cx="{ball["x"]:.0f}" cy="{ball["y"]:.0f}" '
                f'r="{ball["r"]:.0f}" fill="none" stroke="#5fd08a" '
                'stroke-width="3"/>'
            )

    except (KeyError, TypeError, ValueError):
        pass  # a newer Birdy that words this differently

    return '<svg viewBox="0 0 640 400">' + "".join(shapes) + "</svg>"


class _Section:
    """One client's view of the Birdy."""

    def __init__(self, tabs, rail):
        self.tabs = tabs
        self.rail = rail
        self.shown = None       # address the widgets were built for
        self.misses = 0
        self.polls = 0
        self.ltr = True
        self.putts = None
        self.overlay = None

        self.body = ui.column().classes("w-full gap-2")
        # Outside the body: rebuilding it must not take an open dialog
        # along.
        self.dialogs = ui.element("div")
        self.rebuild()
        ui.timer(0.5, self.poll)

    def visible(self):
        def name(tab):
            return tab if isinstance(tab, str) else tab.props.get("name")

        return (name(self.tabs.value) == "Settings"
                and name(self.rail.value) == "Birdy")

    # ------------------------------------------------------------
    # Widgets
    # ------------------------------------------------------------

    def rebuild(self):
        self.shown = birdy.address()
        self.misses = self.polls = 0
        self.putts = self.overlay = None
        self.body.clear()

        with self.body:
            if self.shown:
                self._build_live()
            else:
                self._build_intro()

    def _build_intro(self):
        ui.label(
            "Birdy is a small wireless camera that sits beside the ball "
            "and reads putts. Power it on, wait about a minute, and make "
            "sure it is on the same Wi-Fi as this Pi."
        ).classes("text-body2")

        ui.button(
            "FIND BIRDY", icon="search", on_click=self.open_finder,
        ).props("color=primary").classes("of-md-btn w-full")

        ui.label(
            "Without a Wi-Fi it knows, a Birdy makes its own network called "
            "Birdy, if that was set up on it. Join it under Settings → "
            "System, then search again."
        ).classes("text-caption opacity-60")

    def _build_live(self):
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            self.dot = ui.element("span").classes("of-dot")
            self.status = ui.label("Connecting...").classes("text-body2")

        with ui.element("div").classes("of-birdy w-full"):
            with ui.element("div").classes("of-birdy-view"):
                ui.element("canvas").props(
                    f'id=of-birdy-picture data-address="{self.shown}"'
                )
                self.drawing = ui.html("", sanitize=False)

            with ui.column().classes("gap-1"):
                self.message = ui.label("").classes("of-birdy-message")
                self.speed = ui.label("–").classes("of-birdy-speed")
                self.details = ui.column().classes("gap-0")
                self.earlier = ui.column().classes("gap-0 q-mt-xs")

        with ui.element("div").classes("w-full").style(
            "display: grid; grid-template-columns: 1fr 1fr; gap: 8px"
        ):
            ui.button(
                "SET UP CAMERA & AIM", icon="tune", on_click=self.open_page,
            ).props("color=primary").classes("of-md-btn w-full")

            ui.button(
                "FIND BALL AGAIN", icon="sports_golf",
                on_click=self.find_ball,
            ).classes("of-md-btn w-full")

            ui.button(
                "FIND ANOTHER BIRDY", icon="search",
                on_click=self.open_finder,
            ).props("outline").classes("of-md-btn w-full")

            ui.button(
                "REMOVE", icon="link_off", on_click=self.remove,
            ).props("outline").classes("of-md-btn w-full")

        ui.label(
            "Birdy works on its own. Its putts are not sent to OpenFlight "
            "yet."
        ).classes("text-caption opacity-60")

    # ------------------------------------------------------------
    # Live data
    # ------------------------------------------------------------

    async def poll(self):
        # Another window, an import or a reset may have changed it.
        if self.shown != birdy.address():
            self.rebuild()

        target = self.shown

        # Asking wakes the Birdy's camera, so only while it is looked at.
        if not target or not self.visible():
            return

        try:
            if self.polls % SETTINGS_EVERY == 0:
                answer = await asyncio.to_thread(birdy.camera_settings, target)
                self.ltr = bool(answer["ltr"])

            state = await asyncio.to_thread(birdy.state, target)

        except birdy.BirdyError:
            state = None

        if self.body.is_deleted or target != self.shown:
            return

        if state is None:
            self.misses += 1
            self.polls = 0

            if self.misses >= MISSES:
                self._show_lost()

            return

        self.misses = 0
        self.polls += 1
        self._show(state)

    def _show_lost(self):
        self.dot.classes(remove="of-dot-on")
        self.status.set_text(f"No answer from {self.shown}")
        self.message.classes(remove="of-birdy-ready")
        self.message.set_text(
            "Check that Birdy is on and on the same Wi-Fi. If its address "
            "changed, search for it again."
        )

    def _show(self, state):
        self.dot.classes(add="of-dot-on")
        self.status.set_text(f"Connected to {self.shown}")

        ready = state.get("phase") == "ready"
        text = str(state.get("msg") or "Starting the camera...")

        if state.get("dark"):
            text += " It is too dark here. Add a lamp."

        self.message.set_text(text)
        self.message.classes(
            add="of-birdy-ready" if ready else "",
            remove="" if ready else "of-birdy-ready",
        )

        overlay = _overlay(state, self.ltr)

        if overlay != self.overlay:
            self.overlay = overlay
            self.drawing.set_content(overlay)

        putts = [p for p in state.get("putts") or [] if isinstance(p, dict)]

        if putts != self.putts:
            self.putts = putts
            self._show_putts(putts)

    def _show_putts(self, putts):
        self.details.clear()
        self.earlier.clear()

        if not putts:
            self.speed.set_text("–")

            with self.details:
                ui.label("No putts yet").classes("text-caption opacity-60")

            return

        speed, lines = birdy.describe_putt(putts[0])
        self.speed.set_text(speed)

        with self.details:
            for line in filter(None, lines):
                ui.label(line).classes("text-body2")

        with self.earlier:
            for putt in putts[1:4]:
                speed, lines = birdy.describe_putt(putt)
                ui.label(
                    " · ".join([str(putt.get("at") or ""), speed, *lines[:1]])
                ).classes("text-caption opacity-60")

    # ------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------

    async def find_ball(self):
        try:
            await asyncio.to_thread(birdy.find_ball, self.shown)

        except birdy.BirdyError:
            notify("Birdy did not answer.", type="negative")

    def remove(self):
        birdy.save_address("")
        self.rebuild()

    async def open_page(self):
        """The Birdy's own page, which has every setting it knows."""

        with self.dialogs:
            dialog = ui.dialog().props("maximized")

        with dialog, ui.card().classes("of-birdy-page no-wrap"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.label("Birdy's own page").classes(
                    "of-section text-subtitle1 font-bold flex-grow q-pl-sm"
                )
                ui.button(
                    "CLOSE", icon="close", on_click=dialog.close,
                ).props("flat").classes("of-md-btn")

            ui.element("iframe").props(
                f'src="http://{self.shown}/" title="Birdy"'
            )

        await dialog
        dialog.delete()

    async def open_finder(self):
        """Search the network, or take a typed address."""

        with self.dialogs:
            # At the top, with the field first: the on-screen keyboard
            # covers the lower half.
            dialog = ui.dialog().props("position=top")

        def use(target):
            birdy.save_address(target)
            dialog.close()
            self.rebuild()

        async def search():
            results.clear()
            again.disable()

            with results, ui.row().classes("items-center gap-2 q-py-sm"):
                ui.spinner("dots", size="lg")
                ui.label("Looking on this network...").classes("text-body2")

            found = await asyncio.to_thread(birdy.find)

            if results.is_deleted:
                return

            again.enable()
            results.clear()

            with results:
                if not found:
                    ui.label(
                        "No Birdy found. It must be on and on the same "
                        "Wi-Fi as this Pi, and guest networks often keep "
                        "devices apart."
                    ).classes("text-body2")

                for target in found:
                    with ui.element("div").classes("of-swap-item").on(
                        "click", lambda _e, chosen=target: use(chosen),
                    ):
                        ui.icon("linked_camera").classes("of-swap-icon")
                        ui.label(target.removesuffix(f":{birdy.PORT}")).classes(
                            "of-swap-name"
                        )

        async def connect():
            target = birdy.clean_address(typed.value)

            if target is None:
                problem.set_text("Type an address such as 192.168.1.50.")
                return

            problem.set_text("Checking...")

            try:
                await asyncio.to_thread(birdy.camera_settings, target)

            except birdy.BirdyError:
                if not problem.is_deleted:
                    problem.set_text(f"No Birdy answered at {target}.")

                return

            if not problem.is_deleted:
                use(target)

        with dialog, ui.card().classes("of-loc-card of-swap-card"):
            ui.label("Find Birdy").classes(
                "of-section text-subtitle1 font-bold"
            )

            with ui.row().classes("w-full items-end no-wrap gap-2"):
                typed = ui.input(
                    "Address, if you know it", placeholder="192.168.1.50",
                ).classes("flex-grow")
                typed.on("keydown.enter", connect)
                ui.button("CONNECT", on_click=connect).props(
                    "outline"
                ).classes("of-md-btn")

            problem = ui.label("").classes("text-caption")
            results = ui.column().classes("of-swap-list gap-0")

            with ui.row().classes("w-full no-wrap"):
                again = ui.button(
                    "SEARCH AGAIN", icon="refresh", on_click=search,
                ).props("flat").classes("of-md-btn flex-grow")
                ui.button(
                    "CLOSE", icon="close", on_click=dialog.close,
                ).props("flat").classes("of-md-btn flex-grow")

        dialog.open()
        await search()

        if dialog.value:
            await dialog

        dialog.delete()
