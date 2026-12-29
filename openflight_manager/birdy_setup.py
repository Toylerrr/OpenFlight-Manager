"""The Birdy's ball, aim and camera controls, in a full-screen dialog."""

import asyncio

from nicegui import ui

from . import birdy, birdy_draw


# Setting the target line by hand.
AIM_OFF, AIM_FLOOR, AIM_START, AIM_LINE = range(4)

AIM_STEPS = {
    AIM_START: "Step 2 of 3. Put the ball where you putt from and tap it "
               "in the picture.",
    AIM_LINE: "Step 3 of 3. Move the ball along your target line toward "
              "the hole, as far across the view as you can. Tap it.",
}


def picture(on_tap=None, measure=False):
    """The live picture. Returns (canvas, drawing on top of it)."""

    with ui.element("div").classes("of-birdy-view") as view:
        canvas = ui.element("canvas").classes("of-birdy-picture")
        drawing = ui.html("", sanitize=False)

    if on_tap:
        view.on("click", on_tap, js_handler="""
            (event) => {
                const box = event.currentTarget.getBoundingClientRect();
                emit({
                    x: (event.clientX - box.left) / box.width * 640,
                    y: (event.clientY - box.top) / box.height * 400,
                });
            }
        """)

    return canvas, drawing


class SetupDialog:
    """Ball, aim and camera. The section feeds it each /state it reads."""

    def __init__(self, target, camera):
        self.target = target
        self.camera = camera        # the last known /settings
        self.state = {}
        self.light = None
        self.best = 0               # sharpest focus seen while open
        self.step = AIM_OFF
        self.corners = []
        self.marker = False         # floor found by the printed marker
        self.shown = {}             # what is drawn, to skip repeats

        with ui.dialog().props("maximized") as self.dialog:
            with ui.card().classes("of-birdy-setup no-wrap"):
                self._build()

        ui.on("of_birdy_light", self._on_light)

    async def run(self):
        self.dialog.open()
        await self.dialog

        # Left half-way, the Birdy would go on ignoring putts.
        if self.step != AIM_OFF:
            await self._send(birdy.aim, "cancel")

        self.dialog.delete()

    # ------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------

    def _build(self):
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            with ui.tabs().props("dense").classes("flex-grow") as tabs:
                ui.tab("Ball")
                ui.tab("Aim")
                ui.tab("Camera")

            ui.button(
                "DONE", icon="check", on_click=self.dialog.close,
            ).props("color=primary").classes("of-md-btn")

        with ui.element("div").classes("of-birdy of-birdy-tools w-full"):
            with ui.column().classes("gap-1"):
                self.canvas, self.drawing = picture(self._on_tap)
                self.message = ui.label("").classes("of-birdy-message")
                self.problem = ui.label("").classes(
                    "text-body2 text-negative"
                )

            with ui.tab_panels(tabs, value="Ball").classes("w-full"):
                with ui.tab_panel("Ball").classes("q-pa-none"):
                    self._build_ball()

                with ui.tab_panel("Aim").classes("q-pa-none"):
                    self.aim_box = ui.column().classes("w-full gap-2")

                with ui.tab_panel("Camera").classes("q-pa-none"):
                    self._build_camera()

        self._draw_checks()
        self._draw_aim()
        self._draw_camera()

    def _build_ball(self):
        with ui.column().classes("w-full gap-2"):
            self.checks = ui.column().classes("w-full gap-1")

            ui.button(
                "FIND BALL AGAIN", icon="sports_golf",
                on_click=lambda: self._send(birdy.find_ball),
            ).classes("of-md-btn w-full")

            self.direction = ui.button(
                on_click=lambda: self._change(ltr=not self.camera["ltr"]),
            ).props("outline").classes("of-md-btn w-full")

    def _build_camera(self):
        with ui.column().classes("w-full gap-1"):
            self.auto = ui.switch("Set brightness automatically")
            self.auto.on(
                "click", lambda: self._change(auto=bool(self.auto.value)),
            )

            self.exposure_label = ui.label("").classes("text-body2")
            self.exposure = ui.slider(min=100, max=3000, step=50)
            self.exposure.on("change", lambda: self._change(
                exp=int(self.exposure.value), auto=False,
            ))

            self.gain_label = ui.label("").classes("text-body2")
            self.gain = ui.slider(min=1, max=15.9, step=0.1)
            self.gain.on("change", lambda: self._change(
                gain=round(float(self.gain.value), 1), auto=False,
            ))

            with ui.row().classes("w-full no-wrap gap-2"):
                ui.button(
                    "ROTATE 180°", icon="screen_rotation",
                    on_click=lambda: self._change(
                        flip=not self.camera["flip"],
                    ),
                ).props("outline").classes("of-md-btn flex-grow")

            ui.switch(
                "Brighten this view only",
                on_change=lambda event: self.canvas.classes(
                    add="of-birdy-bright" if event.value else "",
                    remove="" if event.value else "of-birdy-bright",
                ),
            )

    # ------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------

    async def _send(self, action, *args, **details):
        """Run one request; shows and returns the problem, if any."""

        try:
            answer = await asyncio.to_thread(
                action, self.target, *args, **details,
            )
            problem = answer if isinstance(answer, str) else ""

        except birdy.BirdyError:
            problem = "Birdy did not answer. Try again."

        if not self.problem.is_deleted:
            self.problem.set_text(problem)

        return problem

    async def _change(self, **changes):
        async def refresh():
            self.camera = await asyncio.to_thread(
                birdy.change_settings, self.target, **changes,
            )

        try:
            await refresh()
            self.problem.set_text("")

        except birdy.BirdyError:
            self.problem.set_text("Birdy did not answer. Try again.")

        self._draw_camera()

    async def _on_tap(self, event):
        x, y = float(event.args["x"]), float(event.args["y"])

        if self.step == AIM_FLOOR:
            if len(self.corners) < 4:
                self.corners.append([x, y])
                self._draw_picture()
                self._draw_aim()

            return

        await self._send(birdy.mark_ball, x, y)

    # ------------------------------------------------------------
    # Aim
    # ------------------------------------------------------------

    async def _aim(self, name, then, **details):
        """One aim step; moves on to the next only if Birdy agrees."""

        problem = await self._send(birdy.aim, name, **details)

        if problem and name == "paper":
            self.corners = []

        if not problem:
            self.step = then
            self.corners = []

            if name in ("marker", "paper"):
                self.marker = name == "marker"

        self._draw_picture()
        self._draw_aim()

    def _restart_corners(self):
        self.corners = []
        self._draw_picture()
        self._draw_aim()

    async def _distances(self, feet=0.0, speed=0.0):
        aim = self.state.get("aim") or {}

        await self._send(
            birdy.aim, "ft",
            ft=min(60.0, max(1.0, float(aim.get("ft") or 8) + feet)),
            stimp=min(16.0, max(4.0, float(aim.get("stimp") or 10) + speed)),
        )

    def _draw_aim(self):
        aim = self.state.get("aim") or {}
        busy = self.state.get("phase") == "setup"
        now = (self.step, len(self.corners), busy, bool(aim),
               aim.get("auto"), aim.get("marker"), aim.get("moved"),
               aim.get("ft"), aim.get("stimp"))

        if self.shown.get("aim") == now:
            return

        self.shown["aim"] = now
        self.aim_box.clear()

        with self.aim_box:
            if self.step == AIM_OFF:
                self._draw_aim_idle(aim, busy)
            else:
                self._draw_aim_step()

    def _button(self, text, action, **props):
        look = "color=primary" if props.get("main") else "outline"

        return ui.button(text, on_click=action).props(look).classes(
            "of-md-btn w-full"
        )

    def _draw_aim_idle(self, aim, busy):
        if not aim:
            text = ("Lay the printed marker flat in view with one edge "
                    "pointing at the hole. Direction turns on by itself.")
        elif aim.get("auto"):
            text = ("On, using the marker's edge. The yellow line is your "
                    "aim. It is checked before every putt, so you can move "
                    "Birdy or the marker any time.")
        elif aim.get("marker"):
            text = ("On. The yellow line is your target line. If Birdy gets "
                    "bumped, it corrects itself from the marker.")

            if aim.get("moved"):
                text += f" Last corrected at {aim['moved']}."
        else:
            text = ("On. The yellow line is your target line. Set it again "
                    "if Birdy moves.")

        ui.label(text).classes("text-body2")

        if busy:
            # Started earlier or on another screen, and never finished.
            self._button("CANCEL UNFINISHED SETUP",
                         lambda: self._aim("cancel", AIM_OFF), main=True)

        self._button("SET LINE BY HAND",
                     lambda: self._aim("begin", AIM_FLOOR))

        if not aim:
            return

        if not aim.get("auto"):
            self._button("AIM WITH MARKER EDGE",
                         lambda: self._aim("clear", AIM_OFF))

        for name, value, unit, change in (
            ("Hole", aim.get("ft"), " ft", "feet"),
            ("Green speed", aim.get("stimp"), "", "speed"),
        ):
            with ui.row().classes("w-full items-center no-wrap gap-1"):
                ui.label(f"{name}: {value or 0:g}{unit}").classes(
                    "text-body2 flex-grow"
                )

                for icon, amount in (("remove", -0.5), ("add", 0.5)):
                    ui.button(
                        icon=icon,
                        on_click=lambda _e, key=change, by=amount:
                            self._distances(**{key: by}),
                    ).props("outline")

    def _draw_aim_step(self):
        if self.step == AIM_FLOOR and not self.corners:
            ui.label(
                "Step 1 of 3. Tape the printed marker flat, nearer Birdy "
                "than the ball's path. No marker? Lay down a sheet of paper "
                "and tap its 4 corners in the picture, starting with the two "
                "ends of a long side."
            ).classes("text-body2")
            self._button("USE PRINTED MARKER",
                         lambda: self._aim("marker", AIM_START), main=True)

        elif self.step == AIM_FLOOR:
            ui.label(
                f"{len(self.corners)} of 4 corners tapped. Go round the edge "
                "in order."
            ).classes("text-body2")

            if len(self.corners) == 4:
                for text, paper in (("IT'S US LETTER", "letter"),
                                    ("IT'S A4", "a4")):
                    self._button(
                        text,
                        lambda _e, size=paper: self._aim(
                            "paper", AIM_START, pts=self.corners, paper=size,
                        ),
                        main=True,
                    )

            self._button("START CORNERS AGAIN", self._restart_corners)

        else:
            text = AIM_STEPS[self.step]

            if self.step == AIM_START:
                text += (" Leave the marker there." if self.marker
                         else " Take the paper away first.")

            ui.label(text).classes("text-body2")

            if self.step == AIM_START:
                self._button("BALL IS ON THE START SPOT",
                             lambda: self._aim("start", AIM_LINE), main=True)
            else:
                self._button("BALL IS ON THE TARGET LINE",
                             lambda: self._aim("line", AIM_OFF), main=True)

        self._button("CANCEL", lambda: self._aim("cancel", AIM_OFF))

    # ------------------------------------------------------------
    # Showing what the Birdy says
    # ------------------------------------------------------------

    def lost(self):
        self.message.classes(remove="of-birdy-ready")
        self.message.set_text("No answer from Birdy. Still trying...")

    def show(self, state, message, ready):
        self.state = state
        self.message.set_text(message)
        self.message.classes(
            add="of-birdy-ready" if ready else "",
            remove="" if ready else "of-birdy-ready",
        )

        # Birdy sets the brightness itself while it waits.
        cam = state.get("cam")

        if isinstance(cam, list) and len(cam) == 3:
            self.camera = {
                **self.camera, "exp": cam[0], "gain": cam[1], "auto": cam[2],
            }

        self._draw_picture()
        self._draw_checks()
        self._draw_aim()
        self._draw_camera()

    def _on_light(self, event):
        try:
            self.light = {
                key: float(event.args[key]) for key in ("mean", "hot", "sharp")
            }

        except (KeyError, TypeError, ValueError):
            return

        self.best = max(self.best, self.light["sharp"])

    def _ball(self):
        ball = self.state.get("ball")

        try:
            return {key: float(ball[key]) for key in ("x", "y", "r")}

        except (KeyError, TypeError, ValueError):
            return None

    def _draw_picture(self):
        overlay = birdy_draw.picture_overlay(
            self.state, self.camera["ltr"], self.corners,
        )

        if self.shown.get("overlay") != overlay:
            self.shown["overlay"] = overlay
            self.drawing.set_content(overlay)

        ball = self._ball()
        spot = f"{ball['x']:.1f},{ball['y']:.1f},{ball['r']:.1f}" if ball else ""

        if self.shown.get("spot") != spot:
            self.shown["spot"] = spot
            self.canvas.props(f'data-ball="{spot}"')

    def _draw_checks(self):
        ball = self._ball()

        if ball is None or ball["r"] <= 0:
            self.light, self.best, checks = None, 0, []
        else:
            checks = birdy.placement(ball, self.camera["ltr"], self.light)

        focus = (f"{self.light['sharp']:.0f} (best {self.best:.0f})"
                 if self.light else "")
        now = (checks, focus)

        if self.shown.get("checks") == now:
            return

        self.shown["checks"] = now
        self.checks.clear()

        with self.checks:
            if not checks:
                ui.label(
                    "Put the ball in the green square. If Birdy doesn't find "
                    "it, tap the ball in the picture."
                ).classes("text-body2")

            for ok, name, value, advice in checks:
                self._check("check_circle" if ok else "error", ok,
                            name, value, advice)

            if focus:
                self._check(
                    "center_focus_strong", None, "Focus", focus,
                    "Turn the lens slowly for the highest number.",
                )

    def _check(self, icon, ok, name, value, advice):
        color = {True: "text-positive", False: "text-warning"}.get(ok, "")

        with ui.row().classes("w-full items-center no-wrap gap-2"):
            ui.icon(icon).classes(f"text-lg {color}")
            ui.label(name).classes("text-body2 flex-grow")
            ui.label(value).classes("text-body2")

        if advice:
            ui.label(advice).classes("text-caption opacity-60 q-pl-lg")

    def _draw_camera(self):
        camera = self.camera
        now = tuple(camera.get(key) for key in ("exp", "gain", "auto", "ltr"))

        if self.shown.get("camera") == now:
            return

        self.shown["camera"] = now
        self.auto.set_value(bool(camera.get("auto")))
        self.exposure.set_value(camera["exp"])
        self.gain.set_value(camera["gain"])
        self.exposure_label.set_text(f"Exposure: {camera['exp']} µs")
        self.gain_label.set_text(f"Gain: {float(camera['gain']):.1f}x")
        self.direction.set_text(
            "BALL ROLLS RIGHT →" if camera["ltr"] else "← BALL ROLLS LEFT"
        )
