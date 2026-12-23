"""The Install tab: OpenFlight checkout, branch and setup steps."""

from nicegui import ui

from . import (
    dashboard, dependencies, geekworm, installer, iwr6843, openflight,
    ops243_wizard, shared, system_settings, wizard,
)
from .paths import SOURCE
from .config import openflight_repo_url, settings
from .shared import install_version_widgets
from .logs import log, notify


def build(install_tab):
    """Fill the Install tab panel (runs per client)."""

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
