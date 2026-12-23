"""First-run setup wizard."""

import asyncio
import re
import shlex
import subprocess
import time
from pathlib import Path

from nicegui import ui

from . import (
    autostart, camera_driver, cloud, dashboard, dependencies, execution,
    geekworm, installer, iwr6843, openflight, ops243, ops243_wizard, power,
    profiles, shared, system_checks, system_settings,
)
from .paths import CONFIG, SOURCE, _OPENFLIGHT_REPO_DEFAULT
from .storage import read_json_with_backup, write_json_atomic
from .config import save_settings, settings
from .shared import flag_controls
from .logs import _safe_set, log, notify


# ============================================================
# First-run setup wizard
# ============================================================
#
# Walks a fresh rig through the written install guide in order:
# system check, install, setup (deps), rolling buffer, camera,
# battery, reboot. It opens by itself on the first launch of a rig
# without OpenFlight, and any time from the Install tab. Its state
# lives in its own file so it stays per rig (exports, QR shares and
# profiles never carry it).

# Progress survives the reboots the wizard asks for: the step, and
# the step waiting on a reboot with the time it was asked for (a boot
# after that time means the reboot happened).
SETUP_WIZARD_STATE = CONFIG / "setup_wizard.json"

# Earlier betas only wrote this marker once the wizard was closed.
SETUP_WIZARD_MARKER = CONFIG / "setup_wizard_done"

SETUP_WIZARD_STEPS = (
    "System check",
    "Install OpenFlight",
    "Install dependencies",
    "Your hardware",
    "Rolling buffer",
    "Camera",
    "Battery",
    "IWR6843",
    "Inclinometer",
    "Finish",
)

# Steps that only apply to optional hardware; the "Your hardware"
# answers skip the ones a rig does not have. The OPS243 is required.
SETUP_WIZARD_HARDWARE_STEPS = {
    "Camera": "camera",
    "Battery": "battery",
    "IWR6843": "iwr",
    "Inclinometer": "inclinometer",
}

def rig_hardware_from_settings():
    flags = settings.get("flags") or {}

    return {
        "camera": bool(flags.get("camera_capture")),
        "battery": flags.get("battery") == "geekworm",
        "iwr": bool(settings.get("iwr6843")),
        "inclinometer": bool(flags.get("inclinometer")),
    }

def apply_rig_hardware(hardware):
    """Turn the matching launch settings on or off for the rig."""

    flags = settings.setdefault("flags", {})

    if hardware.get("camera"):
        flags["camera_capture"] = True
    else:
        flags.pop("camera_capture", None)
        flags.pop("camera_shot_analysis", None)

    if hardware.get("battery"):
        flags["battery"] = "geekworm"
    elif flags.get("battery") == "geekworm":
        flags.pop("battery", None)

    settings["iwr6843"] = bool(hardware.get("iwr"))

    # --inclinometer only works together with --iwr6843.
    if hardware.get("inclinometer") and hardware.get("iwr"):
        flags["inclinometer"] = True
    else:
        flags.pop("inclinometer", None)

    save_settings()

    # The widgets feed the autosave, so they must agree or the next
    # autosave would put the old values back.
    try:
        profiles._apply_settings_to_widgets()
        dashboard.update_config_summary()
    except Exception as error:
        log(f"Could not refresh Settings after the hardware step: {error}")

    log(
        "Setup wizard hardware: "
        + ", ".join(
            f"{name} {'yes' if hardware.get(key) else 'no'}"
            for name, key in (
                ("camera", "camera"), ("battery", "battery"),
                ("IWR6843", "iwr"), ("inclinometer", "inclinometer"),
            )
        )
    )

def set_rig_flag(key, value):
    """Set one launch flag and its Settings widget (autosave reads it)."""

    flags = settings.setdefault("flags", {})

    if value is None:
        flags.pop(key, None)
    else:
        flags[key] = value

    save_settings()

    widget = flag_controls.get(key)

    if widget is not None:
        try:
            widget.set_value(value)
        except Exception as error:
            log(f"Could not update the {key} field: {error}")

LIS3DH_SCRIPTS = SOURCE / "scripts" / "hardware-test"

# Shown next to CALIBRATE in the wizard and in Settings.
CALIBRATE_HELP = (
    "Calibrating teaches the sensor what level is. Set the rig on a "
    "firm spot and keep it still. Measure how much that floor tilts "
    "front to back with a level: a bubble level, or a level app on "
    "your phone laid on the floor pointing at the target (the iPhone "
    "Measure app has one). Enter that angle: positive if the floor "
    "rises toward the target, negative if it drops, 0 if it is flat. "
    "Then tap CALIBRATE."
)

async def run_lis3dh_script(name, *arguments, timeout=60):
    """Run one of OpenFlight's LIS3DH tools: (exit code, output lines).

    Exit code None when the tool or the venv is missing.
    """

    script = LIS3DH_SCRIPTS / name
    python = await asyncio.to_thread(ops243.server_python)

    if python is None or not script.exists():
        return None, [
            "OpenFlight's LIS3DH tools were not found. Update OpenFlight "
            "and run RUN SETUP (DEPS) first."
        ]

    log("$ " + shlex.join([str(python), str(script), *arguments]))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [str(python), str(script), *arguments],
            cwd=SOURCE,
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 1, ["The sensor tool timed out."]

    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]

    for line in lines:
        log(line)

    return result.returncode, lines

async def inclinometer_read():
    """Read 10 LIS3DH samples: (ok, report, needs_i2c_permission)."""

    code, lines = await run_lis3dh_script(
        "read_lis3dh.py", "--count", "10", timeout=30,
    )
    text = "\n".join(lines[-8:])

    if code == 0:
        return True, "Sensor read OK.\n" + text, False

    return False, text or "No reply.", "permission denied" in text.lower()

async def inclinometer_calibrate(reference):
    """Run the zero-offset calibration and save the offset it gives.

    Returns (offset or None, report).
    """

    code, lines = await run_lis3dh_script(
        "calibrate_lis3dh.py", "--reference-pitch", f"{reference:g}",
        timeout=90,
    )
    text = "\n".join(lines)

    match = re.search(
        r"--inclinometer-zero-offset[=\s]+([-+]?\d+(?:\.\d+)?)", text,
    ) or re.search(
        r"zero[\s_-]*offset[^\d+-]*([-+]?\d+(?:\.\d+)?)",
        text, re.IGNORECASE,
    )

    if code != 0 or not match:
        return None, ("Calibration did not give a zero offset.\n"
                      + "\n".join(lines[-8:]))

    offset = float(match.group(1))
    set_rig_flag("inclinometer_zero_offset", offset)
    log(f"Inclinometer zero offset set to {offset:+g}.")

    return offset, (f"Zero offset {offset:+g} saved to the launch "
                    "settings.\n" + "\n".join(lines[-4:]))

async def inclinometer_allow_i2c():
    """Add the user to the i2c group (applies after a reboot)."""

    code, _last, _lines = await system_settings.run_privileged_script(
        "Adding you to the i2c group",
        [dependencies.bash_executable(), "-c", 'sudo usermod -aG i2c "$USER"'],
        "Lets OpenFlight read the I2C bus without sudo.",
        "Changing group membership needs sudo.",
        cwd=Path.home(),
    )

    return code == 0

def load_setup_wizard_state():
    data, _source = read_json_with_backup(SETUP_WIZARD_STATE)

    if not isinstance(data, dict):
        data = {}

    if SETUP_WIZARD_MARKER.exists():
        data.setdefault("done", True)

    return data

def save_setup_wizard_state(**changes):
    data = load_setup_wizard_state()
    data.update(changes)

    try:
        write_json_atomic(SETUP_WIZARD_STATE, data)
    except OSError as error:
        log(f"Could not save the setup wizard state: {error}")

    return data

def mark_setup_wizard_done():
    save_setup_wizard_state(done=True, reboot_step=None)

async def maybe_open_setup_wizard():
    """Open the wizard first thing on a new install, and resume it.

    A rig without OpenFlight, or one whose wizard was started and not
    finished, gets it on every start until the wizard is finished. A wizard that asked for a reboot picks up again at
    the step that asked, on the first start after the reboot.
    """

    data = load_setup_wizard_state()

    if data.get("done"):
        return

    if data.get("reboot_step") is not None:
        log("Resuming the setup wizard after its reboot.")
    elif not openflight.is_installed():
        log("New install: opening the setup wizard.")
    elif data.get("started"):
        # Started but not finished (closed with X): keep asking until
        # the radar and camera are verified.
        log("Setup wizard not finished: opening it again.")
    else:
        return

    await open_setup_wizard(start_step=None)

async def verify_rolling_buffer():
    """(ok, report): is the OPS243 answering in rolling buffer mode?"""

    port = (settings.get("ops_port") or "").strip()
    data = await profiles._run_hw_check(ops243.OPS_CHECK_SCRIPT, [port], 60)

    if not (data and data.get("ok")) and port:
        data = await profiles._run_hw_check(ops243.OPS_CHECK_SCRIPT, [""], 60)

    if data is None:
        return False, "Could not run the radar check (dependencies missing?)."

    if not data.get("ok"):
        return False, f"OPS243 not found: {str(data.get('error'))[:120]}"

    mode = str(data.get("mode_raw", ""))
    ok = "continuous" in mode.lower()

    return ok, "\n".join([
        f"Port: {data.get('port')} @ {data.get('baud')} baud",
        "Mode: rolling buffer (GC) - ready" if ok else
        "Mode: NOT rolling buffer - run the rolling buffer wizard, "
        "power cycle the radar, then check again",
        f"Raw reply: {mode[:120]}" if mode else "",
    ]).strip()

async def verify_camera_driver():
    """(ok, report): high-speed driver installed, loaded, sensor seen?"""

    data = await profiles._run_hw_check(camera_driver.CAMERA_CHECK_SCRIPT, [], 60)

    if data is None:
        return False, "Could not run the camera check (dependencies missing?)."

    if not data.get("ok"):
        return False, f"Camera check: {str(data.get('error'))[:120]}"

    cameras = data.get("cameras") or []

    if data.get("stock_backup") and data.get("loaded"):
        driver = "high-speed driver installed and loaded"
    elif data.get("stock_backup"):
        driver = "high-speed driver installed, NOT loaded - reboot"
    elif data.get("module_found"):
        driver = "stock driver - install the high-speed driver"
    else:
        driver = "no ov9282 driver found"

    ok = bool(cameras) and bool(data.get("stock_backup")) \
        and bool(data.get("loaded"))

    return ok, "\n".join([
        f"Driver: {driver}",
        "Camera: " + (
            ", ".join(f"{c.get('model')} (id {c.get('id')})" for c in cameras)
            if cameras else "none detected"
        ),
    ])

class SetupWizard:
    """The first-run setup wizard dialog and its steps.

    One instance per opening. Steps and helpers are methods; the
    dialog's widgets and the wizard's progress (self.state) are
    attributes, where they used to be closure variables.
    """

    def __init__(self, start_step=0):
        saved = load_setup_wizard_state()
        self.resumed = False

        self.state = {
            "step": start_step if start_step is not None
            else int(saved.get("step") or 0),
            "checks": None,
            "busy": False,
            "reboot_needed": bool(saved.get("reboot_needed")),
            # The step that changed something needing a reboot; NEXT on it
            # becomes REBOOT TO CONTINUE until the Pi has rebooted.
            "reboot_step": saved.get("reboot_step"),
            "results": {},
            "hardware": saved.get("hardware") or rig_hardware_from_settings(),
            # Checks the wizard can't finish without: rolling buffer on
            # the OPS243 and, with a camera, the loaded high-speed driver.
            "verified": dict(saved.get("verified") or {}),
        }

        save_setup_wizard_state(started=True)

        if self.state["reboot_step"] is not None:
            booted = geekworm._boot_time()
            asked = float(saved.get("reboot_at") or 0)

            if booted is not None and booted > asked:
                # Rebooted since: pick up at the step that asked for it.
                self.state["step"] = int(self.state["reboot_step"])
                self.state["reboot_step"] = None
                self.resumed = True
                save_setup_wizard_state(
                    reboot_step=None, step=self.state["step"],
                )
                log(f"Setup wizard: rebooted, resuming at "
                    f"{SETUP_WIZARD_STEPS[self.state['step']]}.")

        # One builder per entry of SETUP_WIZARD_STEPS, in order.
        self.STEP_BUILDERS = (
            self.step_system, self.step_install, self.step_deps,
            self.step_hardware, self.step_rolling_buffer, self.step_camera,
            self.step_battery, self.step_iwr, self.step_inclinometer,
            self.step_finish,
        )

    def close(self):
        # Closing never finishes the wizard: it opens again on the next
        # start until the radar and camera are verified and Finish is
        # tapped (or the operator bypasses it).
        save_setup_wizard_state(step=self.state["step"])
        self.dialog.close()

    def step_applies(self, step):
        needs = SETUP_WIZARD_HARDWARE_STEPS.get(SETUP_WIZARD_STEPS[step])
        return needs is None or bool(self.state["hardware"].get(needs))

    def go(self, step, direction=1):
        if self.state["busy"]:
            return

        last = len(SETUP_WIZARD_STEPS) - 1
        step = max(0, min(step, last))

        # Skip steps for hardware this rig does not have.
        while 0 < step < last and not self.step_applies(step):
            step += direction

        self.state["step"] = max(0, min(step, last))
        save_setup_wizard_state(step=self.state["step"], done=False)
        self.render()

    def verify_needed(self, step):
        """What this step still has to verify before NEXT, or None."""

        name = SETUP_WIZARD_STEPS[step]

        if name == "Rolling buffer" and not self.state["verified"].get("ops"):
            return "Check the radar: it has to be in rolling buffer mode."

        if name == "Camera" and self.state["hardware"].get("camera") \
                and not self.state["verified"].get("camera"):
            return "Check the camera: the high-speed driver has to be loaded."

        return None

    async def run_verify(self, key, check):
        ok, report = await check()
        self.state["verified"][key] = ok
        self.state["results"][self.state["step"]] = report
        save_setup_wizard_state(verified=self.state["verified"])

        notify(
            report.splitlines()[0] if not ok else
            ("Rolling buffer confirmed." if key == "ops"
             else "Camera driver confirmed."),
            type="positive" if ok else "warning",
        )

    def reboot_gated(self):
        return self.state["reboot_step"] is not None \
            and self.state["step"] >= int(self.state["reboot_step"])

    def on_next(self):
        if self.reboot_gated():
            return self.run_action(self.reboot_and_resume)

        self.go(self.state["step"] + 1)

    def require_reboot(self):
        """This step changed something that only applies after a reboot."""

        self.state["reboot_step"] = self.state["step"]
        self.state["reboot_needed"] = True

        save_setup_wizard_state(
            step=self.state["step"],
            reboot_step=self.state["step"],
            reboot_at=time.time(),
            reboot_needed=True,
            done=False,
        )

    async def ensure_start_on_boot(self):
        """Start the Manager on boot so the wizard can resume."""

        if await asyncio.to_thread(autostart.manager_autostart_enabled):
            return True

        if await autostart.set_manager_autostart(True):
            notify("The Control Center now starts on boot.", type="info")
            return True

        notify(
            "Could not turn on start on boot. After the reboot, open "
            "the Control Center from the desktop to continue.",
            type="warning",
        )
        return False

    async def reboot_and_resume(self):
        if not await cloud.confirm_action(
            "Reboot the Raspberry Pi now? The Control Center starts "
            "again after the reboot and the setup wizard continues "
            "from this step.",
            "REBOOT",
        ):
            return

        await self.ensure_start_on_boot()

        save_setup_wizard_state(step=self.state["step"], done=False)
        log("Setup wizard: rebooting to continue.")

        await camera_driver.power_action("reboot")

    async def run_action(self, action):
        """Run a step action without letting the operator move on."""

        if self.state["busy"]:
            return None

        self.state["busy"] = True
        self.back_button.disable()
        self.next_button.disable()

        try:
            with self.action_host:
                return await action()
        finally:
            self.state["busy"] = False
            self.back_button.enable()
            self.next_button.enable()
            self.render()

    def status_row(self, ok, text, detail=""):
        icon, color = {
            True: ("check_circle", "text-positive"),
            False: ("error", "text-negative"),
            None: ("remove_circle_outline", "opacity-50"),
            "optional": ("radio_button_unchecked", "opacity-50"),
        }[ok]

        with ui.row().classes("w-full items-center no-wrap gap-2"):
            ui.icon(icon, size="sm").classes(color)
            ui.label(text).classes("text-body2")

            if detail:
                ui.label(detail).classes(
                    "text-caption opacity-60 flex-grow text-right"
                )

    def caption(self, text):
        ui.label(text).classes("text-caption opacity-60")

    def result_text(self, text):
        if text:
            ui.label(text).classes("text-caption of-footer").style(
                "white-space: pre-wrap; width: 100%;"
            )

    async def recheck(self):
        self.state["checks"] = await asyncio.to_thread(system_checks.system_checks)

        failing = system_checks.system_checks_failing(self.state["checks"])

        log(
            "System check: "
            + (", ".join(c["label"] for c in failing) + " need attention"
               if failing else "all prerequisites found")
        )

    async def fix_all(self):
        checks = self.state["checks"] or []

        needs_reboot = any(
            check["key"] in system_checks.REBOOT_CHECK_KEYS
            for check in system_checks.system_checks_failing(checks)
        )

        outcome = await system_checks.fix_system_prerequisites(checks)

        if outcome == "done" and needs_reboot:
            self.require_reboot()

        await self.recheck()

    async def enable_vnc(self):
        """Optional: remote desktop for help from someone else."""

        await system_checks.fix_system_prerequisites(self.state["checks"] or [], keys={"vnc"})
        await self.recheck()

    async def run_check(self, action, label):
        """Run one hardware check and keep its report for the step."""

        label.set_text("")
        await action()
        self.state["results"][self.state["step"]] = (
            label.text or "No report. See the notification or Logs."
        )

    # --------------------------------------------------------
    # Steps
    # --------------------------------------------------------

    def step_system(self):
        self.caption(
            "These are what the OpenFlight install needs from the "
            "Raspberry Pi itself. FIX ALL runs the same commands as "
            "the install guide (apt, NodeSource, raspi-config)."
        )

        checks = self.state["checks"]

        if checks is None:
            with ui.row().classes("w-full justify-center"):
                ui.spinner("dots", size="lg")

            return

        with ui.element("div").classes("w-full").style(
            "display: grid; grid-template-columns: 1fr 1fr; "
            "column-gap: 24px; row-gap: 2px"
        ):
            for check in checks:
                self.status_row(
                    "optional"
                    if check.get("optional") and check["ok"] is False
                    else check["ok"],
                    check["label"], check["detail"],
                )

        failing = system_checks.system_checks_failing(checks)

        with self.footer_host:
            ui.button(
                "RECHECK", icon="refresh",
                on_click=lambda: self.run_action(self.recheck),
            ).props("outline").classes("of-md-btn")

            if failing:
                ui.button(
                    f"FIX ALL ({len(failing)})", icon="build",
                    on_click=lambda: self.run_action(self.fix_all),
                ).props("color=warning").classes("of-md-btn")

            if any(
                c["key"] == "vnc" and c["ok"] is False for c in checks
            ):
                ui.button(
                    "TURN ON VNC", icon="cast",
                    on_click=lambda: self.run_action(self.enable_vnc),
                ).props("outline").classes("of-md-btn")

        if failing:
            self.caption(
                "FIX ALL changes to serial or I2C need a reboot "
                "before the wizard can go on."
            )
        else:
            self.status_row(True, "Everything the install needs is here.")

        ui.button(
            "BYPASS INITIAL INSTALL", icon="fast_forward",
            on_click=lambda: self.run_action(self.bypass),
        ).props("flat").classes("of-md-btn")

    async def bypass(self):
        """Skip the wizard for good on a rig someone sets up by hand."""

        confirm = ui.dialog().props("persistent")

        with confirm, ui.card().classes("of-loc-card"):
            ui.label("Bypass the initial install?").classes(
                "of-section text-subtitle1 font-bold"
            )

            ui.label(
                "The setup wizard closes and won't open by itself "
                "again. Install OpenFlight, its dependencies and the "
                "hardware setup yourself from the Install tab. You can "
                "still reopen the wizard from there."
            ).classes("text-caption opacity-60")

            sure = ui.checkbox("I know what I'm doing")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL",
                    on_click=lambda: confirm.submit(False),
                ).props("flat").classes("of-md-btn flex-grow")

                go_button = ui.button(
                    "BYPASS", icon="fast_forward",
                    on_click=lambda: confirm.submit(True),
                ).props("color=warning").classes("of-md-btn flex-grow")

            go_button.bind_enabled_from(sure, "value")

        if await confirm is not True:
            return

        log("Setup wizard bypassed by the operator.")
        mark_setup_wizard_done()
        self.dialog.close()

    def step_install(self):
        if openflight.is_installed():
            info = openflight.git_info()
            branch = info.get("branch") if isinstance(info, dict) else None

            self.status_row(
                True, "OpenFlight is installed",
                f"branch {branch}" if branch else str(SOURCE),
            )
            self.caption(
                "To switch branches or update, use the Install tab "
                "after the wizard."
            )
            return

        repo_now = (settings.get("openflight_repo") or "").strip()

        if "repo_choice" not in self.state:
            custom = repo_now and repo_now.rstrip("/") \
                != _OPENFLIGHT_REPO_DEFAULT.rstrip("/")
            self.state["repo_choice"] = "custom" if custom else "main"
            self.state["custom_repo"] = repo_now if custom else ""
            self.state["branches"] = None
            self.state["branch"] = settings.get("branch") or "main"
            self.state["branch_error"] = ""

        def chosen_repo():
            if self.state["repo_choice"] == "main":
                return _OPENFLIGHT_REPO_DEFAULT
            return (self.state["custom_repo"] or "").strip()

        async def load_branches():
            url = chosen_repo()

            if not url.startswith(("http://", "https://", "git@")):
                self.state["branches"] = None
                self.state["branch_error"] = "Enter the repository URL first."
                return

            self.state["branch_error"] = ""
            branches = await openflight.list_remote_branches(url)

            if branches is None:
                self.state["branches"] = None
                self.state["branch_error"] = (
                    "Could not reach that repository. Check the URL "
                    "and the network, then tap FIND BRANCHES."
                )
                return

            self.state["branches"] = branches
            self.state["branch_url"] = url

            if self.state["branch"] not in branches:
                self.state["branch"] = "main" if "main" in branches \
                    else branches[0]

        def set_choice(value):
            self.state["repo_choice"] = value
            self.state["branches"] = None
            self.render()

        ui.label("Use the main OpenFlight repository?").classes(
            "text-body2"
        )

        ui.toggle(
            {"main": "YES, MAIN REPO", "custom": "NO, ANOTHER REPO"},
            value=self.state["repo_choice"],
            on_change=lambda event: set_choice(event.value),
        ).props("spread").classes("w-full")

        if self.state["repo_choice"] == "main":
            self.caption(_OPENFLIGHT_REPO_DEFAULT)
        else:
            with ui.row().classes("w-full items-end no-wrap gap-2"):
                repo_field = ui.input(
                    "Repository URL",
                    value=self.state["custom_repo"],
                    placeholder="https://github.com/you/openflight",
                ).classes("flex-grow")

                def remember(event):
                    self.state["custom_repo"] = event.value or ""

                repo_field.on_value_change(remember)

                ui.button(
                    "FIND BRANCHES", icon="cloud",
                    on_click=lambda: self.run_action(load_branches),
                ).props("outline").classes("of-md-btn")

        if self.state["branch_error"]:
            self.status_row(False, self.state["branch_error"])

        branches = self.state["branches"]

        if branches is None:
            if self.state["repo_choice"] == "main" and not self.state["branch_error"]:
                with ui.row().classes("w-full items-center gap-2"):
                    ui.spinner("dots")
                    self.caption("Finding branches...")

                if not self.state.get("branch_loading"):
                    self.state["branch_loading"] = True

                    async def first_load():
                        try:
                            await load_branches()
                        finally:
                            self.state["branch_loading"] = False

                    with self.action_host:
                        ui.timer(0.1, lambda: self.run_action(first_load),
                                 once=True)
            return

        ui.select(
            branches,
            label=f"Branch ({len(branches)} found)",
            value=self.state["branch"],
            on_change=lambda event: self.state.update(branch=event.value),
        ).classes("w-full")

        self.caption(
            f"Downloads OpenFlight into {SOURCE}. Use main unless you "
            "were told otherwise."
        )

        async def install():
            url = self.state.get("branch_url") or chosen_repo()
            stored = "" if url == _OPENFLIGHT_REPO_DEFAULT else url

            # Same place as Settings > Developer, so updates and the
            # Install tab follow the repository picked here.
            settings["openflight_repo"] = stored
            shared.openflight_repo_input.set_value(stored)
            settings["branch"] = self.state["branch"] or "main"
            save_settings()

            shared.branch_input.set_value(self.state["branch"] or "main")
            await installer.install_openflight()

        ui.button(
            "INSTALL", icon="download",
            on_click=lambda: self.run_action(install),
        ).props("color=positive").classes("of-md-btn w-full")

    def step_deps(self):
        if not openflight.is_installed():
            self.status_row(False, "Install OpenFlight first (previous step).")
            return

        has_venv = ops243.server_python() is not None

        self.status_row(
            has_venv,
            "Python environment found" if has_venv
            else "Dependencies not installed yet",
        )

        node_check = next(
            (c for c in self.state["checks"] or [] if c["key"] == "node"),
            None,
        )

        if node_check and node_check["ok"] is False:
            self.status_row(
                False, "Node.js is missing or too old",
                "fix it on the System check step first",
            )

        self.caption(
            "Runs OpenFlight's setup script (dependencies only): "
            "Python packages, the web UI build and a test run. It "
            "takes several minutes."
        )

        ui.button(
            "RUN SETUP (DEPS)" if not has_venv else "RUN SETUP AGAIN",
            icon="inventory",
            on_click=lambda: self.run_action(dependencies.install_dependencies),
        ).props(
            "color=positive" if not has_venv else "outline"
        ).classes("of-md-btn w-full")

    def step_hardware(self):
        self.caption(
            "Which hardware does this rig have? The wizard skips the "
            "steps for anything you don't have, and OpenFlight's "
            "launch settings follow your answers (you can change them "
            "later in Settings)."
        )

        self.status_row(True, "OPS243 radar", "required")

        def toggle(key, value):
            hardware = self.state["hardware"]
            hardware[key] = bool(value)

            # The inclinometer corrects the IWR6843's tilt, so one
            # can't be on without the other.
            relinked = False

            if key == "inclinometer" and value and not hardware.get("iwr"):
                hardware["iwr"] = True
                relinked = True
            elif key == "iwr" and not value and hardware.get("inclinometer"):
                hardware["inclinometer"] = False
                relinked = True

            save_setup_wizard_state(hardware=hardware)
            apply_rig_hardware(hardware)

            if relinked:
                self.render()

        for key, label, hint in (
            ("camera", "High-speed camera",
             "OV9281 global-shutter camera for shot replays"),
            ("battery", "Geekworm UPS battery",
             "X1202 / X1206 battery board"),
            ("iwr", "IWR6843 radar",
             "TI mmWave radar for launch angle"),
            ("inclinometer", "Inclinometer (LIS3DH)",
             "levels the IWR6843 tilt; needs the IWR6843"),
        ):
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.switch(
                    label,
                    value=bool(self.state["hardware"].get(key)),
                    on_change=lambda event, key=key: toggle(key, event.value),
                ).classes("text-body2")

                ui.label(hint).classes(
                    "text-caption opacity-60 flex-grow text-right"
                )

    def step_iwr(self):
        self.caption(
            "Checks that the IWR6843 answers on its USB serial port "
            "(ttyUSB*). Stop OpenFlight first, it owns the radar "
            "while it runs."
        )

        ui.button(
            "CHECK IWR6843", icon="radar",
            on_click=lambda: self.run_action(
                lambda: self.run_check(iwr6843.run_iwr_check, shared.iwr_result_label)
            ),
        ).props("color=primary").classes("of-md-btn w-full")

        self.result_text(self.state["results"].get(self.state["step"]))

    def step_inclinometer(self):
        self.caption(
            "Adafruit LIS3DH on the Pi header: red 3.3V pin 17, black "
            "GND pin 20, blue SDA pin 3, yellow SCL pin 5 (never 5 V). "
            "Mount it flat with the Y arrow pointing at the ball. It "
            "answers on I2C 0x18."
        )

        async def read_sensor():
            ok, report, permission = await inclinometer_read()
            self.state["results"][self.state["step"]] = report
            self.state["i2c_permission"] = permission

        async def fix_i2c_permission():
            if await inclinometer_allow_i2c():
                self.state["i2c_permission"] = False
                self.state["results"][self.state["step"]] = (
                    "Added to the i2c group. It applies after a reboot."
                )
                self.require_reboot()

        async def calibrate():
            try:
                reference = float(reference_field.value or 0)
            except (TypeError, ValueError):
                notify("Enter the phone level reading in degrees.",
                       type="warning")
                return

            _offset, report = await inclinometer_calibrate(reference)
            self.state["results"][self.state["step"]] = report

        ui.button(
            "READ SENSOR", icon="screen_rotation",
            on_click=lambda: self.run_action(read_sensor),
        ).props("color=primary").classes("of-md-btn w-full")

        if self.state.get("i2c_permission"):
            ui.button(
                "ALLOW I2C ACCESS", icon="lock_open",
                on_click=lambda: self.run_action(fix_i2c_permission),
            ).props("color=warning").classes("of-md-btn w-full")

        flags = settings.get("flags") or {}

        with ui.row().classes("w-full items-end no-wrap gap-2"):
            reference_field = ui.number(
                "Floor tilt under the rig (°)",
                value=0.0, step=0.1, format="%.1f",
            ).classes("flex-grow")

            ui.button(
                "CALIBRATE", icon="straighten",
                on_click=lambda: self.run_action(calibrate),
            ).props("outline").classes("of-md-btn")

        with ui.row().classes("w-full items-end no-wrap gap-2"):
            tilt_field = ui.number(
                "IWR6843 antenna tilt vs enclosure base (°)",
                value=flags.get("iwr6843_tilt_deg"), step=0.1,
                format="%.1f",
            ).classes("flex-grow")

            def save_tilt():
                value = tilt_field.value
                set_rig_flag(
                    "iwr6843_tilt_deg",
                    None if value in (None, "") else float(value),
                )
                notify("IWR6843 tilt saved.", type="positive", timeout=3)

            ui.button(
                "SAVE", icon="save", on_click=save_tilt,
            ).props("outline").classes("of-md-btn")

        self.caption(
            CALIBRATE_HELP + " Antenna tilt: the angle of the TI "
            "antenna face against the enclosure base, not the floor."
        )

        self.result_text(self.state["results"].get(self.state["step"]))

    def step_rolling_buffer(self):
        self.caption(
            "Saves rolling buffer mode to the OPS243 radar's memory "
            "and verifies hardware triggers. Power cycle the radar "
            "board when the wizard asks."
        )

        ui.button(
            "OPEN ROLLING BUFFER WIZARD", icon="auto_fix_high",
            on_click=lambda: self.run_action(ops243_wizard.start_ops_wizard),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK RADAR", icon="sensors",
            on_click=lambda: self.run_action(
                lambda: self.run_verify("ops", verify_rolling_buffer)
            ),
        ).props("outline").classes("of-md-btn w-full")

        self.status_row(
            bool(self.state["verified"].get("ops")),
            "Rolling buffer confirmed" if self.state["verified"].get("ops")
            else "Rolling buffer not confirmed yet",
        )

        self.result_text(self.state["results"].get(self.state["step"]))

    def step_camera(self):
        self.caption(
            "Installs OpenFlight's high-speed OV9281 driver for the "
            "running kernel (asks for your password if sudo needs "
            "one), then checks the driver and sensor. A new driver "
            "needs a reboot before the wizard can go on."
        )

        async def install_driver():
            if await system_settings.install_camera_driver(offer=False):
                self.state["verified"]["camera"] = False
                save_setup_wizard_state(verified=self.state["verified"])
                self.state["results"][self.state["step"]] = (
                    "Driver installed. Reboot to load it; the wizard "
                    "checks it again right after."
                )
                self.require_reboot()

        ui.button(
            "INSTALL CAMERA DRIVER", icon="memory",
            on_click=lambda: self.run_action(install_driver),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK CAMERA DRIVER", icon="camera",
            on_click=lambda: self.run_action(
                lambda: self.run_verify("camera", verify_camera_driver)
            ),
        ).props("outline").classes("of-md-btn w-full")

        self.status_row(
            bool(self.state["verified"].get("camera")),
            "Camera driver confirmed" if self.state["verified"].get("camera")
            else "Camera driver not confirmed yet",
        )

        self.result_text(self.state["results"].get(self.state["step"]))

    def step_battery(self):
        self.caption(
            "Only for a Geekworm X1202/X1206 UPS: configures I2C, the "
            "battery overlay and the Pi 5 power settings. Skip this "
            "step if your rig has no UPS. If the setup needs a reboot "
            "the wizard asks for it and is verified after."
        )

        async def setup_battery():
            outcome = await geekworm.setup_geekworm_battery(offer=False)

            if outcome == "reboot":
                self.state["results"][self.state["step"]] = (
                    "Battery set up. Reboot to apply it; the setup is "
                    "verified automatically after the reboot."
                )
                self.require_reboot()
            elif outcome:
                self.state["results"][self.state["step"]] = "Battery set up and verified."

        ui.button(
            "SET UP GEEKWORM BATTERY", icon="battery_charging_full",
            on_click=lambda: self.run_action(setup_battery),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK BATTERY", icon="fact_check",
            on_click=lambda: self.run_action(
                lambda: self.run_check(power.run_battery_check, shared.battery_result_label)
            ),
        ).props("outline").classes("of-md-btn w-full")

        self.result_text(self.state["results"].get(self.state["step"]))

    def step_finish(self):
        checks = self.state["checks"] or []
        failing = system_checks.system_checks_failing(checks)

        self.status_row(
            not failing if checks else None,
            "System prerequisites",
            f"{len(failing)} need attention" if failing
            else ("ready" if checks else "not checked"),
        )
        self.status_row(openflight.is_installed(), "OpenFlight installed")
        self.status_row(
            ops243.server_python() is not None if openflight.is_installed() else False,
            "Dependencies installed",
        )

        self.status_row(
            bool(self.state["verified"].get("ops")),
            "OPS243 in rolling buffer mode",
        )

        if self.state["hardware"].get("camera"):
            self.status_row(
                bool(self.state["verified"].get("camera")),
                "Camera driver loaded",
            )

        missing = [
            name for name, ok in (
                ("Rolling buffer", self.state["verified"].get("ops")),
                ("Camera", not self.state["hardware"].get("camera")
                 or self.state["verified"].get("camera")),
            ) if not ok
        ]

        if missing:
            self.caption(
                "Finish unlocks once these are confirmed: "
                + ", ".join(missing)
                + ". Go back to those steps and run their checks."
            )

        hardware = self.state["hardware"]
        self.status_row(
            True, "Hardware",
            ", ".join(["OPS243"] + [
                name for name, key in (
                    ("camera", "camera"), ("battery", "battery"),
                    ("IWR6843", "iwr"), ("inclinometer", "inclinometer"),
                ) if hardware.get(key)
            ]),
        )

        self.caption(
            "Reboot so the serial, I2C and driver changes "
            "take effect. After the reboot, start OpenFlight from the "
            "Dashboard."
            if self.state["reboot_needed"] else
            "A reboot is recommended after a first install so every "
            "driver and interface change takes effect."
        )

        async def reboot():
            if not await cloud.confirm_action(
                "Reboot the Raspberry Pi now?", "REBOOT",
            ):
                return

            await self.ensure_start_on_boot()
            mark_setup_wizard_done()
            log("Rebooting after the setup wizard.")

            await camera_driver.power_action("reboot")

        with self.footer_host:
            def done():
                mark_setup_wizard_done()
                self.dialog.close()

            done_button = ui.button(
                "DONE", icon="check",
                on_click=done,
            ).props("outline").classes("of-md-btn")

            reboot_button = ui.button(
                "REBOOT NOW", icon="restart_alt",
                on_click=lambda: self.run_action(reboot),
            ).props("color=warning").classes("of-md-btn")

            if missing:
                done_button.disable()
                reboot_button.disable()

    def render(self):
        step = self.state["step"]
        total = len(SETUP_WIZARD_STEPS)

        _safe_set(
            self.title,
            f"Setup wizard · {step + 1} of {total}: "
            f"{SETUP_WIZARD_STEPS[step]}",
        )
        self.progress.set_value((step + 1) / total)

        self.back_button.set_visibility(step > 0)
        self.next_button.set_visibility(step < total - 1)

        pending_check = None if self.reboot_gated() else self.verify_needed(step)

        if pending_check:
            self.next_button.disable()
        elif not self.state["busy"]:
            self.next_button.enable()

        if self.reboot_gated():
            self.next_button.set_text("REBOOT TO CONTINUE")
            self.next_button.props("color=warning icon-right=restart_alt")
        else:
            self.next_button.props("color=primary icon-right=chevron_right")

            if SETUP_WIZARD_STEPS[step] in (
                "Battery", "IWR6843", "Inclinometer",
            ):
                self.next_button.set_text(
                    "NEXT" if self.state["results"].get(step) else "SKIP"
                )
            else:
                self.next_button.set_text("NEXT")

        self.body_host.clear()
        self.footer_host.clear()

        with self.body_host:
            if self.reboot_gated():
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.icon("restart_alt", size="sm").classes("text-warning")
                    ui.label(
                        "Reboot to continue. The changes on this step "
                        "only apply after a reboot; the Control Center "
                        "starts again on boot and the wizard picks up here."
                    ).classes("text-body2")

            self.STEP_BUILDERS[step]()

            if pending_check:
                self.caption(pending_check + " NEXT unlocks once it passes.")

    async def open(self):
        """Build the dialog, show the current step and start checks."""

        self.dialog = ui.dialog().props("persistent maximized")

        with self.dialog, ui.card().classes("of-wizard w-full h-full column no-wrap"):
            with ui.row().classes("w-full items-center no-wrap"):
                ui.icon("rocket_launch").classes("text-primary text-h5")

                self.title = ui.label("").classes(
                    "of-section text-subtitle1 font-bold flex-grow"
                )

                ui.button(
                    icon="close",
                    on_click=lambda: self.close(),
                ).props("flat round").tooltip(
                    "Close for now. On a new install it opens again at the "
                    "next start; reopen it any time from the Install tab."
                )

            self.progress = ui.linear_progress(
                value=0, show_value=False,
            ).props("rounded color=primary")

            self.body_host = ui.column().classes("w-full gap-2 no-wrap").style(
                "overflow-y: auto; flex: 1 1 0; min-height: 0"
            )

            # Nested dialogs (install progress, rolling buffer wizard)
            # are created here, outside the body that is rebuilt on
            # every step, so a rebuild never deletes an open one.
            self.action_host = ui.element("div").classes("hidden")

            with ui.row().classes("w-full no-wrap"):
                self.back_button = ui.button(
                    "BACK", icon="chevron_left",
                    on_click=lambda: self.go(self.state["step"] - 1, -1),
                ).props("outline").classes("of-md-btn")

                # Step-specific actions sit in the footer so they never
                # scroll out of reach on the 7-inch screen.
                self.footer_host = ui.row().classes(
                    "flex-grow justify-center no-wrap gap-2"
                )

                self.next_button = ui.button(
                    "NEXT",
                    on_click=lambda: self.on_next(),
                ).props("color=primary icon-right=chevron_right").classes(
                    "of-md-btn"
                )

        self.render()

        self.dialog.open()

        # First check runs once the dialog is up; the timer lives in
        # action_host so a body rebuild cannot delete it mid-check.
        if self.state["checks"] is None:
            with self.action_host:
                ui.timer(0.1, lambda: self.run_action(self.recheck), once=True)

        # Back from the camera driver's reboot: check it straight away.
        if self.resumed and SETUP_WIZARD_STEPS[self.state["step"]] == "Camera":
            with self.action_host:
                ui.timer(
                    1.0,
                    lambda: self.run_action(
                        lambda: self.run_verify("camera", verify_camera_driver)
                    ),
                    once=True,
                )


async def open_setup_wizard(start_step=0):
    """The first-run setup wizard dialog.

    start_step=None resumes where the saved progress left off.
    """

    await SetupWizard(start_step).open()
