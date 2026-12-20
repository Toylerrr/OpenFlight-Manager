"""The Dashboard tab: profile card, settings tiles and status."""

from nicegui import ui

from . import (
    dashboard, geekworm, launcher, power, profiles, self_update, wizard,
)
from .config import settings
from .shared import dashboard_footer
from .logs import notify


def build(dashboard_tab):
    """Fill the Dashboard tab panel (runs per client)."""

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
