"""The Control Center page (build_ui)."""

import asyncio
import json

from nicegui import app, ui

from . import (
    cast_ui, tab_dashboard, tab_install, tab_settings, dashboard, power,
    self_update, sessions_viewer, shared,
)
from .paths import APP_STAMP, APP_VERSION, asset_text
from .config import settings
from .shared import log_lines
from .logs import clear_logs, notify


# The Control Center's own stylesheet, added to every page.
MANAGER_STYLE = "<style>\n" + asset_text("css/manager.css") + "</style>\n"

def build_ui():
    """Build the whole UI for the connected client.

    NiceGUI's native kiosk mode rebuilds the UI for every client
    connection; passing this function as ui.run(root=...) keeps
    that flow working in frozen (PyInstaller) builds, where
    re-executing the script file itself is impossible
    (sys.argv[0] is the binary).
    """

    # ============================================================
    # Appearance
    # ============================================================
    #
    # Palette mirrors the OpenFlight web UI "Instrument Panel" design
    # system (ui/src/index.css and ui/src/theme in the OpenFlight
    # repository) so the manager and the kiosk read as one system.
    #
    # The light/dark switch works exactly like OpenFlight's: the choice
    # lives in localStorage under the same "openflight.theme" key, so a
    # manager opened in the same browser as the kiosk UI follows the
    # same theme switch.

    ui.colors(
        primary="#d4af37",
        secondary="#16181a",
        accent="#d4af37",
        dark="#16181a",
        positive="#4ade80",
        negative="#ef4444",
        info="#60a5fa",
        warning="#fbbf24",
    )

    ui.add_head_html("""
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link
        href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&display=swap"
        rel="stylesheet"
    >
    """)

    ui.add_head_html(MANAGER_STYLE)

    ui.add_head_html(sessions_viewer.SESSIONS_CSS)

    tabs, dashboard_tab, sessions_tab, install_tab, settings_tab, logs_tab = (
        build_header()
    )

    with ui.tab_panels(
        tabs,
        value=dashboard_tab,
    ).classes("w-full"):

        # --------------------------------------------------------
        # Dashboard
        # --------------------------------------------------------

        tab_dashboard.build(dashboard_tab)

        # --------------------------------------------------------
        # Sessions: OpenFlight session logs and camera replays
        # --------------------------------------------------------

        with ui.tab_panel(sessions_tab).classes("q-pa-none"):
            ui.element("div").props(
                'id="of-sessions-root"'
            ).classes("w-full")

        # --------------------------------------------------------
        # Installation
        # --------------------------------------------------------

        tab_install.build(install_tab)

        # --------------------------------------------------------
        # Settings
        # --------------------------------------------------------

        tab_settings.build(settings_tab, tabs, dashboard_tab, logs_tab)

        # --------------------------------------------------------
        # Logs
        # --------------------------------------------------------

        with ui.tab_panel(logs_tab):

            ui.label("System Logs").classes("text-h6")

            # Ref assigned so log() can push lines from any task.
            shared.log_textarea = ui.textarea(
                value="\n".join(log_lines[-500:]),
                label="Application output",
            ).props(
                "readonly autogrow"
            ).classes(
                "w-full font-mono"
            )

            # log() pushes lines via set_text; only clearing
            # needs a control here.
            ui.button(
                "CLEAR LOGS",
                icon="delete",
                on_click=clear_logs,
            ).props(
                "color=negative"
            ).classes("w-full")

    # ============================================================
    # Initial status
    # ============================================================

    dashboard.refresh_status()


def build_header():
    """The fixed header: wordmark, tab bar, battery and toggles.

    Returns the tab bar and its tabs, in header order.
    """

    # ============================================================
    # Header
    # ============================================================

    with ui.header().classes("items-center gap-2"):
        ui.html(
            '<span class="of-wm-a">OPEN</span>'
            '<span class="of-wm-b">FLIGHT</span>',
            sanitize=False,
        ).classes("of-logo")

        # Tabs live in the fixed header, so switching is possible from
        # anywhere on the page, even when scrolled to the bottom.
        with ui.tabs().props("inline-label").classes("flex-grow") as tabs:
            dashboard_tab = ui.tab(
                "Dashboard",
                icon="dashboard",
            )

            sessions_tab = ui.tab(
                "Sessions",
                icon="video_library",
            )

            install_tab = ui.tab(
                "Install",
                icon="download",
            )

            settings_tab = ui.tab(
                "Settings",
                icon="settings",
            )

            logs_tab = ui.tab(
                "Logs",
                icon="terminal",
            )

            logs_tab.set_visibility(
                bool(settings.get("show_logs", False))
            )

        ui.space()

        with ui.row().classes(
            "items-center gap-1 no-wrap"
        ).set_visibility(False) as battery_row:
            battery_icon = ui.icon("battery_full").classes("text-xl")
            battery_label = ui.label("").classes("text-caption")

            power.battery_ui["row"] = battery_row
            power.battery_ui["icon"] = battery_icon
            power.battery_ui["label"] = battery_label

        cast_ui.build_button()

        # Client-side toggle, mirroring OpenFlight's theme switch;
        # js_handler without emit() keeps the server out of it.
        ui.button(
            icon="light_mode",
        ).props(
            "flat round"
        ).tooltip(
            "Toggle light / dark theme"
        ).classes(
            "of-theme-toggle"
        ).on(
            "click",
            js_handler="""
                () => window.OFtoggleTheme();
            """,
        )

        ui.button(
            icon="keyboard",
        ).props(
            "flat round"
        ).tooltip(
            "Show / hide the on-screen keyboard"
        ).classes(
            "of-header-keyboard"
        ).on(
            "click",
            js_handler="""
                () => window.OFtoggleKeyboard();
            """,
        )

    # The Sessions tab is plain HTML driven by its own script; tell it
    # when it is shown (load / refresh) and hidden (pause playback).
    def on_tab_change(event):
        shown = event.value in (sessions_tab, "Sessions")

        name = event.value

        if not isinstance(name, str):
            name = getattr(name, "_props", {}).get("name", "")

        # The page scrolls as a whole, so without this a tab opened
        # at the scroll position the previous tab was left at. Each
        # tab now keeps its own position (top the first time); the
        # position is saved on the tap itself by TAB_SCROLL_JS, before
        # the browser clamps it to the new, shorter page.
        ui.run_javascript(
            "(function (name) {"
            "  var s = window.OFtabScroll = window.OFtabScroll || {};"
            "  window.OFcurrentTab = name;"
            "  var go = function () { window.scrollTo(0, s[name] || 0); };"
            "  requestAnimationFrame(go);"
            "  setTimeout(go, 150);"
            "})(" + json.dumps(str(name)) + ");"
        )

        ui.run_javascript(
            "window.OFSessions && window.OFSessions."
            + ("show()" if shown else "hide()")
        )

    tabs.on_value_change(on_tab_change)

    return tabs, dashboard_tab, sessions_tab, install_tab, settings_tab, logs_tab

# Light/dark is managed on the client, like OpenFlight's theme.ts:
# dark first paint via ui.run(dark=True), then the stored choice is
# applied on connect. setDark() is NiceGUI's Quasar dark setter.
THEME_JS = asset_text("js/theme.js")

# Saves the page's scroll position for the tab being left, at the
# moment a header tab is tapped (see on_tab_change in build_ui).
TAB_SCROLL_JS = asset_text("js/tab-scroll.js")

# Touch scrolling: webview touch panning is unreliable across
# pywebview backends, so on touch devices the scroll is handled
# directly: drag anywhere that is not a control, with inertia.
# Mouse users keep wheel and the wide scrollbar.
# Touch scrolling: webview touch panning is unreliable across
# pywebview backends, so on touch devices the scroll is handled
# directly, phone-style: drag anywhere that is not a control,
# fling with velocity from a trailing sample window, and
# rubber-band at the scroll edges. Mouse users keep wheel and
# the wide scrollbar.
TOUCH_SCROLL_JS = asset_text("js/touch-scroll.js")

# The live picture under Settings > Birdy.
BIRDY_JS = asset_text("js/birdy.js")

KEYBOARD_JS = asset_text("js/keyboard.js")

startup_notes_shown = False

@app.on_connect
async def inject_client_scripts():
    """Apply the stored theme and scroll shim on browser connect."""

    ui.run_javascript(THEME_JS)
    ui.run_javascript(TOUCH_SCROLL_JS)
    ui.run_javascript(KEYBOARD_JS)
    ui.run_javascript(TAB_SCROLL_JS)
    ui.run_javascript(BIRDY_JS)
    ui.run_javascript(sessions_viewer.SESSIONS_JS)

    # Recovery notes (damaged settings restored from the backup, an
    # update that was rolled back) are shown once, on the first page.
    global startup_notes_shown

    if not startup_notes_shown:
        startup_notes_shown = True

        await asyncio.to_thread(self_update.confirm_update_started, "page served")

        for note in self_update.startup_notes():
            notify(note, type="warning", timeout=0,
                   close_button="Dismiss")

    # Always-on identity guard: every page carries the build it was
    # served by and reloads itself the moment a DIFFERENT build
    # answers /of-version - covering self-update restarts whether or
    # not the operator taps refresh, plus any restart where the
    # old page survived. While the server is down the probe fails
    # quietly and the page just keeps its reconnect banner.
    identity = json.dumps(APP_VERSION or APP_STAMP)

    ui.run_javascript(
        "(function (old) {"
        "  setInterval(function () {"
        "    fetch('/of-version')"
        "      .then(function (r) { return r.json(); })"
        "      .then(function (v) {"
        "        if (v.version && v.version !== old) {"
        "          location.reload();"
        "        }"
        "      })"
        "      .catch(function () {});"
        "  }, 2000);"
        "})(" + identity + ");"
    )
