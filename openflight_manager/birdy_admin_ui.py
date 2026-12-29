"""The Birdy's Wi-Fi & device dialog: pairing, Wi-Fi, updates, power."""

import asyncio

from nicegui import ui

from . import birdy, birdy_admin, cloud
from .logs import log, notify


JOB_TEXT = {
    "waiting": "Looking for {}...",
    "joining": "Joining {}...",
    "failed": "Could not join {}.",
}

PAIR_AGAIN = ("unauthorized", "certificate")


class DeviceDialog:
    """One open dialog for the Birdy at target."""

    def __init__(self, target, on_remove):
        self.target = target
        self.on_remove = on_remove
        self.admin = None
        self.about = None
        self.shown = None       # what the page shows, to skip repeats
        self.busy = False

        # For dialogs on top of this one: the body below is redrawn
        # while they are open, and would take them along.
        self.extra = ui.element("div")

        with ui.dialog().props("position=top") as self.dialog:
            with ui.card().classes("of-loc-card of-birdy-device no-wrap"):
                with ui.row().classes("w-full items-center no-wrap"):
                    ui.label("Birdy Wi-Fi & device").classes(
                        "of-section text-subtitle1 font-bold flex-grow"
                    )
                    ui.button(
                        "CLOSE", icon="close", on_click=self.dialog.close,
                    ).props("flat").classes("of-md-btn")

                self.status = ui.label("").classes("text-body2")
                self.note = ui.label("").classes("text-body2")
                self.body = ui.column().classes("w-full gap-2 no-wrap")

    async def run(self):
        self.dialog.open()
        self._wait("Asking Birdy...")
        await self.refresh()

        with self.extra:
            timer = ui.timer(4, self._tick)

        if self.dialog.value:
            await self.dialog

        timer.cancel()
        self.dialog.delete()
        self.extra.delete()

    # ------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------

    def _wait(self, text):
        self.shown = None
        self.body.clear()

        with self.body, ui.row().classes("items-center gap-2 q-py-sm"):
            ui.spinner("dots", size="lg")
            ui.label(text).classes("text-body2")

    async def _tick(self):
        if not self.busy and self.dialog.value:
            await self.refresh()

    async def refresh(self):
        # The section moves a paired Birdy's address when it changes.
        self.target = birdy.address() or self.target

        def read():
            self.about = birdy_admin.info(self.target)

            if self.about is None:
                return "old", None

            if birdy_admin.pairing(self.about["id"]) is None:
                return "unpaired", None

            self.admin = birdy_admin.Admin(self.target, self.about["id"])

            return "paired", {
                name: self.admin.ask(name)
                for name in ("system", "wifi", "update")
            }

        try:
            kind, data = await asyncio.to_thread(read)
            problem = ""

        except birdy_admin.AdminError as error:
            if error.code in PAIR_AGAIN:
                kind, data, problem = "unpaired", None, str(error)
            else:
                kind, data, problem = "lost", None, str(error)

        except birdy.BirdyError:
            kind, data, problem = "lost", None, "Birdy did not answer."

        if self.body.is_deleted or self.busy:
            return

        if kind == "lost":
            # Keep the page: it is usually back within seconds.
            self.status.set_text(f"{problem} Still trying...")
            return

        self.status.set_text(self._summary(data) if data else problem)

        # Only what is drawn below: temperature and signal always move.
        now = (kind, data and (
            data["wifi"].get("networks"), data["wifi"].get("ssid"),
            data["wifi"].get("mode"), data["update"],
        ))

        if now == self.shown:
            return

        self.shown = now
        self.body.clear()

        with self.body:
            if kind == "old":
                self._draw_old()
            elif kind == "unpaired":
                self._draw_unpaired()
            else:
                self._draw_paired(data)

    def _summary(self, data):
        system, wifi = data["system"], data["wifi"]
        job = wifi.get("job") or {}
        name = str(job.get("ssid") or "")

        if job.get("state") in JOB_TEXT:
            text = JOB_TEXT[job["state"]].format(name)

            return " ".join(filter(None, [text, str(job.get("message") or "")]))

        if wifi.get("mode") == "hotspot":
            where = "On its own Wi-Fi"
        elif wifi.get("ssid"):
            where = f"On {wifi['ssid']}"

            if wifi.get("signal") is not None:
                where += f" ({wifi['signal']}%)"
        elif wifi.get("wired"):
            where = "On a network cable"
        else:
            where = "Not on Wi-Fi"

        if system.get("temp_c") is not None:
            where += f" · {system['temp_c']:.0f} °C"

        return where

    # ------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------

    def _button(self, text, icon, action, look="outline"):
        return ui.button(text, icon=icon, on_click=action).props(
            look
        ).classes("of-md-btn w-full")

    def _grid(self):
        return ui.element("div").classes("w-full").style(
            "display: grid; grid-template-columns: 1fr 1fr; gap: 8px"
        )

    def _draw_old(self):
        ui.label(
            "This Birdy's software is older and can't do Wi-Fi, updates, "
            "restart or shut down from here. Update it by hand once, then "
            "it can be paired. The ball, aim and camera controls work as "
            "they are."
        ).classes("text-body2")
        self._button("REMOVE FROM THIS MANAGER", "link_off", self.remove)

    def _draw_unpaired(self):
        ui.label(
            "Pair Birdy to manage its Wi-Fi, updates and power from here. "
            "If it was paired before, switch it off and on first, then pair "
            "within 2 minutes."
        ).classes("text-body2")
        self._button("PAIR BIRDY", "link", self.pair, "color=primary")
        self._button("REMOVE FROM THIS MANAGER", "link_off", self.remove)

    def _draw_paired(self, data):
        wifi, update = data["wifi"], data["update"]

        ui.label("Wi-Fi").classes("of-sys-head")

        for network in wifi.get("networks") or []:
            ssid = str(network.get("ssid"))
            used = ssid == wifi.get("ssid")

            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.icon("wifi").classes("of-swap-icon")
                ui.label(ssid).classes("text-body2 flex-grow")

                if used:
                    ui.label("CONNECTED").classes("of-badge of-badge-ok")
                else:
                    ui.button("JOIN", on_click=lambda _e, name=ssid:
                              self.join(name)).props("flat")
                    ui.button("FORGET", on_click=lambda _e, name=ssid:
                              self.forget(name)).props("flat")

        with self._grid():
            self._button("SEND THIS PI'S NETWORKS", "send", self.share,
                         "color=primary")
            self._button("OTHER NETWORK", "add", self.add_network)

        ui.label("Software").classes("of-sys-head")
        state = update.get("state")
        working = state in ("checking", "updating")
        text = f"Version {update.get('version')}"

        if state == "checking":
            text += ". Checking for updates..."
        elif state == "updating":
            text += ". Updating. Leave Birdy switched on."
        elif update.get("available"):
            text += f". {update.get('latest') or 'An update'} is available."
        elif update.get("latest"):
            text += ". Up to date."

        ui.label(" ".join(filter(None, [
            text, str(update.get("message") or ""),
        ]))).classes("text-body2")

        if update.get("available") and not working:
            self._button("UPDATE BIRDY", "system_update", self.update,
                         "color=primary")
        elif not working:
            self._button("CHECK FOR UPDATES", "refresh", self.check_update)

        ui.label("Power").classes("of-sys-head")

        with self._grid():
            self._button("RESTART", "restart_alt", self.restart)
            self._button("SHUT DOWN", "power_settings_new", self.shutdown,
                         "color=negative")

        self._button("UNPAIR AND REMOVE", "link_off", self.remove)

    # ------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------

    def _say(self, text, good=True):
        """The result of an action, in the dialog: a toast would cover
        the buttons at the bottom of a small screen."""

        if not self.note.is_deleted:
            self.note.set_text(text)
            self.note.classes(
                add="text-positive" if good else "text-warning",
                remove="text-warning" if good else "text-positive",
            )

    async def _confirm(self, question, label):
        with self.extra:
            return await cloud.confirm_action(question, label)

    async def _do(self, text, work, done=None):
        """Run one coroutine with the page locked; True if it worked."""

        if self.busy:
            work.close()
            return False

        self.busy = True
        self._say("")
        self._wait(text)

        with self.extra:
            ok = await self._attempt(work)

            if ok and done:
                self._say(done)

        self.busy = False

        if not self.body.is_deleted:
            await self.refresh()

        return ok

    async def _attempt(self, work):
        """Await work and show what went wrong, if anything did."""

        try:
            await work
            return True

        except birdy_admin.AdminError as error:
            if error.code == "pairing_closed":
                message = ("Pairing is closed. Switch Birdy off and on, then "
                           "press PAIR BIRDY within 2 minutes.")
            else:
                message = str(error)

            self._say(message, good=False)

        except birdy.BirdyError:
            self._say("Birdy did not answer.", good=False)

        except Exception as error:
            log(f"Birdy: {type(error).__name__}: {error}")
            self._say("Something went wrong. Check logs.", good=False)

        return False

    def _ask(self, path, body):
        return asyncio.to_thread(self.admin.ask, path, body)

    async def pair(self):
        async def work():
            birdy_id = await asyncio.to_thread(birdy_admin.pair, self.target)
            self.admin = birdy_admin.Admin(self.target, birdy_id)
            await birdy_admin.share_networks(self.admin)

        await self._do("Pairing...", work(), "Paired with Birdy.")

    async def share(self):
        sent = []

        async def work():
            sent.extend(await birdy_admin.share_networks(self.admin))

        if await self._do("Sending...", work()):
            self._say(
                f"Birdy now knows {' and '.join(sent)}." if sent
                else "This Pi has no Wi-Fi or hotspot to send.",
                good=bool(sent),
            )

    async def join(self, ssid):
        if await self._confirm(
            f"Move Birdy to {ssid}? You can only reach it if this Pi is on "
            "the same network.", "MOVE BIRDY",
        ):
            await self._do(
                f"Telling Birdy to join {ssid}...",
                asyncio.to_thread(self.admin.join, ssid),
            )

    async def forget(self, ssid):
        if await self._confirm(
            f"Make Birdy forget {ssid}?", "FORGET",
        ):
            await self._do("Forgetting...",
                           self._ask("wifi/forget", {"ssid": ssid}))

    async def add_network(self):
        """Pick a network the Birdy sees and type its password."""

        with self.extra:
            await self._add_network()

    async def _add_network(self):
        found = {}

        async def look():
            found.update(await asyncio.to_thread(self.admin.scan))

        if not await self._do("Birdy is looking for networks...", look()):
            return

        networks = {
            str(entry.get("ssid")): bool(entry.get("secure"))
            for entry in found.get("networks") or []
        }

        if not networks:
            self._say("Birdy sees no networks.", good=False)
            return

        dialog = ui.dialog().props("persistent position=top")

        with dialog, ui.card().classes("of-loc-card"):
            ui.label("Add a network to Birdy").classes(
                "of-section text-subtitle1 font-bold"
            )

            with ui.row().classes("w-full no-wrap"):
                name = ui.select(
                    list(networks), value=next(iter(networks)),
                    label="Network",
                ).classes("flex-grow")
                secret = ui.input(
                    "Password", password=True, password_toggle_button=True,
                ).props("outlined dense").classes("flex-grow")

            with ui.row().classes("w-full no-wrap"):
                for text, value, look in (
                    ("CANCEL", None, "flat"), ("SAVE", "save", "outline"),
                    ("SAVE AND JOIN", "join", "color=primary"),
                ):
                    ui.button(
                        text, on_click=lambda _e, v=value: dialog.submit(v),
                    ).props(look).classes("of-md-btn flex-grow")

        choice = await dialog
        ssid, password = name.value, secret.value
        dialog.delete()

        if not choice:
            return

        if networks[ssid] and len(password or "") < 8:
            self._say("The password has at least 8 characters.", good=False)
            return

        async def work():
            await asyncio.to_thread(
                self.admin.save_network, ssid,
                password if networks[ssid] else None,
            )

            if choice == "join":
                await asyncio.to_thread(self.admin.join, ssid)

        await self._do("Sending...", work())

    async def check_update(self):
        await self._do("Checking...", self._ask("update/check", {}))

    async def update(self):
        if await self._confirm(
            "Update Birdy now? It can't read putts for a few minutes.",
            "UPDATE",
        ):
            await self._do("Starting the update...",
                           self._ask("update/start", {}))

    async def restart(self):
        if await self._confirm("Restart Birdy?", "RESTART"):
            await self._do(
                "Restarting...", self._ask("system/restart", {}),
                "Birdy is restarting. It is back in about a minute.",
            )

    async def shutdown(self):
        if await self._confirm(
            "Shut Birdy down? To start it again, unplug it and plug it back "
            "in.", "SHUT DOWN",
        ):
            await self._do(
                "Shutting down...", self._ask("system/shutdown", {}),
                "Birdy is shutting down. Wait for its green light to stop "
                "before you unplug it.",
            )

    async def remove(self):
        paired = self.about and birdy_admin.pairing(self.about["id"])

        if not await self._confirm(
            "Remove Birdy from this Manager?"
            + (" It has to be paired again to come back." if paired else ""),
            "REMOVE",
        ):
            return

        if paired:
            admin = birdy_admin.Admin(self.target, self.about["id"])
            await asyncio.to_thread(admin.unpair)

        self.dialog.close()

        with self.extra:
            self.on_remove()


async def set_up_new(on_found):
    """Fetch a new Birdy over its own Wi-Fi, with progress shown."""

    dialog = ui.dialog().props("persistent position=top")

    with dialog, ui.card().classes("of-loc-card"):
        ui.label("Set up a new Birdy").classes(
            "of-section text-subtitle1 font-bold"
        )
        text = ui.label(
            "For a Birdy that isn't on your Wi-Fi yet. This Pi joins Birdy's "
            "own Wi-Fi for about a minute, gives it your networks and comes "
            "back. Switch Birdy on and wait 2 to 3 minutes first."
        ).classes("text-body2")
        secret = ui.input(
            "Password of Birdy's own Wi-Fi", value=birdy_admin.OWN_PASSWORD,
        ).classes("w-full")

        with ui.row().classes("w-full no-wrap") as buttons:
            ui.button("CANCEL", on_click=lambda: dialog.submit(None)).props(
                "flat"
            ).classes("of-md-btn flex-grow")
            ui.button("START", on_click=lambda: dialog.submit("go")).props(
                "color=primary"
            ).classes("of-md-btn flex-grow")

    if await dialog != "go":
        dialog.delete()
        return

    secret.set_visibility(False)
    buttons.set_visibility(False)
    dialog.open()
    found, problem = None, ""

    try:
        found = await birdy_admin.set_up_over_own_wifi(
            secret.value, text.set_text,
        )

    except birdy.BirdyError as error:
        problem = str(error)

    except Exception as error:
        log(f"Birdy: setup failed: {type(error).__name__}: {error}")
        problem = "Something went wrong. Check logs."

    dialog.close()
    dialog.delete()

    if found:
        notify("Birdy is set up.", type="positive", timeout=4)
        on_found(found)
    else:
        notify(problem, type="warning")
