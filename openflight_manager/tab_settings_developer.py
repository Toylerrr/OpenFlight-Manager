"""Settings > Developer: repositories, updates, logs and cloud."""

import asyncio

from nicegui import ui

from . import cloud, self_update, shared
from .paths import (
    APP_STAMP,
    APP_VERSION,
    _MANAGER_REPO_DEFAULT,
    _OPENFLIGHT_REPO_DEFAULT,
)
from .config import save_settings, settings
from .logs import _safe_set, log, notify


def build(tabs, dashboard_tab, logs_tab):
    """Fill the Developer section (runs per client, in its panel)."""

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
