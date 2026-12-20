"""The Control Center page (build_ui)."""

import asyncio
import json

from nicegui import app, ui

from . import (
    autostart, camera_driver, cloud, dashboard, dependencies, geekworm,
    installer, iwr6843, launcher, openflight, ops243_wizard, power,
    profiles, self_update, serial_ports, sessions_viewer, settings_ui,
    shared, system_settings, transfer, wizard,
)
from .paths import (
    APP_STAMP,
    APP_VERSION,
    SOURCE,
    _MANAGER_REPO_DEFAULT,
    _OPENFLIGHT_REPO_DEFAULT,
)
from .config import openflight_repo_url, save_settings, settings
from .flag_registry import ADVANCED_FLAG_GROUPS
from .shared import (
    AUTOSAVE_SETTLE,
    AUTOSAVE_TICK,
    dashboard_footer,
    install_version_widgets,
    log_lines,
    saved_widget_values,
)
from .logs import _safe_set, clear_logs, log, notify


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

    ui.add_head_html("""
    <style>
    :root {
        --of-bg: #0e0f10;
        --of-surface: #16181a;
        --of-accent: #d4af37;
        --of-accent-fg: #0b0b0c;
        --of-text: #ffffff;
        --of-text-muted: rgba(242, 241, 236, 0.78);
        --of-text-faint: rgba(242, 241, 236, 0.45);
        --of-border: rgba(242, 241, 236, 0.32);
        --of-border-soft: rgba(242, 241, 236, 0.2);
        --of-radius: 4px;
    }

    /* Light theme values from OpenFlight's index.css
     * [data-theme='light'] block. dark values above are the default.
     * NiceGUI toggles Quasar's body--dark / body--light classes. */
    body.body--light {
        --of-bg: #f4f2ec;
        --of-surface: #f4f2ec;
        --of-accent: #d4af37;
        --of-accent-fg: #14140f;
        --of-text: #14140f;
        --of-text-muted: rgba(20, 20, 15, 0.72);
        --of-text-faint: rgba(20, 20, 15, 0.45);
        --of-border: rgba(20, 20, 15, 0.28);
        --of-border-soft: rgba(20, 20, 15, 0.16);
    }

    .of-footer {
        color: var(--of-text-faint);
    }

    body {
        background: var(--of-bg) !important;
        color: var(--of-text);
        font-family: 'Outfit', system-ui, -apple-system, sans-serif;
        touch-action: manipulation;
        -webkit-tap-highlight-color: transparent;
        /* A control panel: scroll drags must not sweep text into
         * selection; editable fields keep their own selection. */
        -webkit-user-select: none;
        user-select: none;
        -webkit-touch-callout: none;
    }

    input, textarea {
        -webkit-user-select: text;
        user-select: text;
    }

    .q-header {
        background: var(--of-surface) !important;
        border-bottom: 1px solid var(--of-border-soft);
        padding-left: 10px;
        padding-right: 6px;
        flex-wrap: nowrap;
    }

    /* Compact header for the 7-inch kiosk: single row, logo instead
     * of icon+text, inline tabs without a second bar look. */
    .of-logo {
        flex-shrink: 0;
        padding: 0 10px 0 4px;
        font-size: 20px;
        font-weight: 700;
        letter-spacing: 0.02em;
        line-height: 1;
        white-space: nowrap;
        user-select: none;
    }

    .of-logo .of-wm-a {
        color: var(--of-text);
    }

    .of-logo .of-wm-b {
        color: var(--of-accent);
    }

    .q-header .q-icon {
        font-size: 22px;
    }

    .q-header .q-btn .q-icon {
        font-size: 22px;
    }

    .q-header .q-tabs {
        flex-grow: 1;
        background: transparent;
        border-bottom: none;
        min-height: 44px;
        max-width: none;
        margin-left: 2px;
        margin-right: 2px;
    }

    /* Slim header: icon beside its label (inline-label), so the
     * bar is one 44px row and the 7-inch screen keeps its height
     * for content. Narrow screens drop the tab icons to fit. */
    .q-header {
        min-height: 48px;
        padding-top: 2px !important;
        padding-bottom: 2px !important;
    }

    .q-header .q-tab {
        min-height: 44px;
        font-size: 0.78rem;
        padding: 0 8px;
    }

    .q-header .q-tab__icon {
        font-size: 18px;
        margin-bottom: 0;
    }

    .q-header .q-tab__label {
        line-height: 1.2;
    }

    @media (max-width: 1000px) {
        .q-header .q-tab__icon {
            display: none;
        }

        .q-header .q-tab__label {
            padding-left: 0 !important;
        }
    }

    .q-header .q-btn--round {
        width: 44px;
        min-height: 44px;
        min-width: 44px;
        padding: 0;
    }

    /* Day mode: the page boots dark and theme switching happens
     * client-side, so the header keeps boot-time white text unless
     * pinned here — white on the cream surface is unreadable. */
    body.body--light .q-header .q-tab,
    body.body--light .q-header .q-btn,
    body.body--light .q-header .q-icon,
    body.body--light .q-header .q-tabs {
        color: var(--of-text) !important;
    }

    body.body--light .q-header .q-tab.q-tab--active {
        color: var(--of-accent) !important;
    }

    /* Touch targets: kiosk-scaled, finger-sized like the OpenFlight
     * kiosk (44px+ minimums, 56px tabs). */
    .q-tab {
        min-height: 60px;
        font-size: 16px;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        font-weight: 600;
    }

    .q-tab__indicator {
        background: var(--of-accent) !important;
    }

    .q-btn {
        border-radius: var(--of-radius);
        text-transform: uppercase;
        letter-spacing: 0.08em;
        font-weight: 600;
        min-height: 44px;
        font-size: 14px;
        user-select: none;
    }

    .of-big-btn {
        min-height: 56px !important;
        font-size: 15px !important;
        letter-spacing: 0.1em !important;
    }

    .of-md-btn {
        min-height: 48px !important;
        font-size: 13px !important;
    }

    .of-qr-card {
        background: #f4f2ec !important;
        color: #14140f;
        max-width: min(94vw, 720px);
        width: max-content;
    }

    .of-qr-image {
        /* Small kiosk: the QR must fit inside the viewport
         * height, not just the width, or the dialog clips it. */
        width: min(78vw, 64vh, 520px) !important;
        height: min(78vw, 64vh, 520px) !important;
        border-radius: 4px;
    }

    .of-qr-text {
        max-width: min(42vw, 260px);
    }

    /* openflight-cloud status/push output: keep its line layout. */
    .of-cloud-report {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
    }

    /* Scanner card: locked size so it never jumps as the
     * resolution, frame count and status lines update. */
    .of-scan-card {
        background: #f4f2ec !important;
        color: #14140f;
        width: min(94vw, 700px);
        height: min(88vh, 440px);
        max-width: 94vw;
        max-height: 88vh;
    }

    .of-scan-info {
        max-width: min(40vw, 240px);
        min-width: 180px;
    }

    .of-scan-accent {
        color: var(--of-accent);
        font-weight: 700;
    }

    .of-scan-message {
        min-height: 44px;
        font-weight: 700;
    }

    /* Preview only: mirror like a selfie view so aiming the
     * camera feels natural. Decoded frames are unaffected. */
    .of-mirror {
        transform: scaleX(-1);
    }

    /* Alignment guide: line the QR up with the gold brackets
     * so it lands inside the detector's sweet spot. */
    .of-scan-wrap {
        position: relative;
        width: max-content;
        margin: 0 auto;
    }

    .of-scan-guide {
        position: absolute;
        inset: 9%;
        pointer-events: none;
        border: 1px dashed rgba(228, 58, 58, 0.6);
        border-radius: 4px;
    }

    .of-diff-scroll {
        max-height: 40vh;
        border: 1px solid var(--of-border-soft);
        border-radius: 4px;
        padding: 4px 8px;
    }

    .of-diff-line {
        font-family: ui-monospace, SFMono-Regular,
            Menlo, Consolas, monospace;
        font-size: 0.88rem;
        line-height: 1.35;
        white-space: normal;
        overflow-wrap: anywhere;
    }

    .of-diff-scroll .q-scrollarea__content {
        width: 100%;
        display: flex;
        flex-direction: column;
        gap: 4px;
    }

    .of-preview-wrap {
        position: relative;
        width: min(64vw, 330px);
        height: min(48vw, 250px);
        margin: 0 auto;
        overflow: hidden;
    }

    .of-preview-wrap img {
        position: absolute;
        inset: 0;
        width: 100% !important;
        height: 100% !important;
        object-fit: contain;
        transition: opacity 60ms ease;
    }

    .q-expansion-item .q-item {
        min-height: 46px;
    }

    .q-field__control {
        border-radius: var(--of-radius);
        min-height: 46px;
        font-size: 0.9rem;
    }

    .q-field__label {
        font-size: 0.85rem;
    }

    .q-checkbox {
        padding: 8px 6px;
    }

    .q-select__dropdown-icon {
        padding: 4px;
    }

    /* Tighter page gutters for the 7-inch kiosk. */
    .nicegui-content {
        padding: 14px 12px 28px !important;
        max-width: none;
    }

    .q-field--filled .q-field__control {
        background-color: var(--of-surface) !important;
    }

    .q-field__label {
        opacity: 0.6;
    }

    .q-expansion-item {
        background: var(--of-surface);
        border: 1px solid var(--of-border-soft);
        border-radius: var(--of-radius);
    }

    .q-card {
        background: var(--of-surface);
    }

    .q-tab-panels {
        background: transparent;
    }

    .q-notification {
        border-radius: var(--of-radius);
    }

    /* Toast buttons (DISMISS) take the toast's own text colour, with
     * an outline: Quasar paints toast actions in the primary colour,
     * and our gold primary vanished on the yellow warning toast. */
    .q-notification .q-notification__actions {
        color: inherit !important;
    }

    .q-notification .q-notification__actions .q-btn {
        color: inherit !important;
        border: 1px solid currentColor;
        margin-left: 8px;
    }

    .of-section {
        text-transform: uppercase;
        letter-spacing: 0.14em;
    }

    .font-mono {
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }

    .q-tab.q-tab--active {
        color: var(--of-accent) !important;
    }

    /* Dashboard: profile card and settings tiles. */
    .of-dash-card {
        display: flex;
        align-items: center;
        gap: 10px;
        background: var(--of-surface);
        border: 1px solid var(--of-border-soft);
        border-left: 3px solid var(--of-accent);
        border-radius: var(--of-radius);
        padding: 8px 12px;
    }

    .of-dash-id {
        flex: 1 1 auto;
        min-width: 0;
    }

    .of-dash-kicker {
        font-size: 10.5px;
        letter-spacing: 0.14em;
        text-transform: uppercase;
        color: var(--of-text-faint);
    }

    .of-dash-name {
        font-size: 22px;
        font-weight: 700;
        line-height: 1.15;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    .of-dash-status {
        font-size: 12.5px;
        color: var(--of-text-muted);
    }

    .of-dot {
        display: inline-block;
        width: 9px;
        height: 9px;
        border-radius: 50%;
        margin-right: 6px;
        background: var(--of-text-faint);
    }

    .of-dot.of-dot-on {
        background: #4ade80;
    }

    .of-badge {
        display: inline-flex;
        align-items: center;
        padding: 2px 8px;
        border-radius: var(--of-radius);
        font-size: 10.5px;
        font-weight: 700;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        white-space: nowrap;
    }

    .of-badge.of-badge-ok {
        background: rgba(74, 222, 128, 0.16);
        color: #16a34a;
    }

    body.body--dark .of-badge.of-badge-ok {
        color: #4ade80;
    }

    .of-badge.of-badge-mod {
        background: rgba(212, 175, 55, 0.18);
        color: #a07f12;
    }

    body.body--dark .of-badge.of-badge-mod {
        color: var(--of-accent);
    }

    .of-badge.of-badge-off {
        background: rgba(128, 128, 128, 0.18);
        color: var(--of-text-muted);
    }

    .of-dash-actions {
        flex: 0 0 auto;
        gap: 8px;
    }

    .of-dash-actions .q-btn {
        min-height: 44px;
    }

    .of-dash-start {
        min-width: 120px;
    }

    .of-dash-tiles {
        display: grid;
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 8px;
        margin-top: 8px;
    }

    .of-dash-tile {
        background: var(--of-surface);
        border: 1px solid var(--of-border-soft);
        border-radius: var(--of-radius);
        padding: 7px 10px;
        cursor: pointer;
        min-width: 0;
        transition: border-color 0.15s;
    }

    .of-dash-tile:active,
    .of-dash-tile:hover {
        border-color: var(--of-accent);
    }

    .of-dash-tile > * {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    .of-dash-tile-title {
        font-size: 10.5px;
        letter-spacing: 0.1em;
        text-transform: uppercase;
        color: var(--of-text-faint);
    }

    .of-dash-tile-value {
        font-size: 16px;
        font-weight: 600;
        line-height: 1.25;
    }

    .of-dash-tile-sub {
        font-size: 11.5px;
        color: var(--of-text-muted);
    }

    .of-dash-tile.of-dash-off .of-dash-tile-value {
        color: var(--of-text-faint);
    }

    .of-dash-flags {
        margin-top: 8px;
        background: var(--of-surface);
        border: 1px solid var(--of-border-soft);
        border-radius: var(--of-radius);
    }

    .of-dash-flag-list {
        white-space: pre-wrap;
        word-break: break-all;
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
        font-size: 12.5px;
        line-height: 1.6;
        color: var(--of-text-muted);
        padding: 0 12px 10px;
    }

    .of-import-card {
        width: min(640px, 96vw);
        background: var(--of-surface);
        color: var(--of-text);
        gap: 8px;
    }

    .of-import-list {
        width: 100%;
        height: min(300px, 52vh);
        border: 1px solid var(--of-border-soft);
        border-radius: var(--of-radius);
    }

    .of-import-row {
        display: flex;
        width: 100%;
        align-items: center;
        gap: 10px;
        min-height: 48px;
        padding: 4px 10px;
        border-bottom: 1px solid var(--of-border-soft);
        cursor: pointer;
    }

    .of-import-row:hover,
    .of-import-row:active {
        background: rgba(212, 175, 55, 0.14);
    }

    .of-import-icon {
        color: var(--of-accent);
        font-size: 22px;
    }

    .of-import-text {
        min-width: 0;
    }

    .of-import-name {
        font-size: 14px;
        font-weight: 600;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    .of-import-meta {
        font-size: 11.5px;
        color: var(--of-text-muted);
    }

    .of-loc-card {
        width: min(560px, 96vw);
        background: var(--of-surface);
        color: var(--of-text);
        margin-top: 6px;
        gap: 6px;
    }

    .of-loc-chip {
        min-height: 40px;
    }

    .of-sys-head {
        font-size: 15px;
        font-weight: 700;
        letter-spacing: 0.06em;
        text-transform: uppercase;
        color: var(--of-accent);
        margin-top: 14px;
    }

    .of-sys-headrow .of-sys-head {
        margin-top: 0;
    }

    .of-sys-headrow {
        margin-top: 14px;
    }

    .of-sys-power {
        display: grid;
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 8px;
        width: 100%;
    }

    .of-sys-screen {
        width: 100%;
        padding: 8px 14px;
        border: 1px solid var(--of-border);
        border-radius: var(--of-radius);
        background: var(--of-bg);
    }

    .of-sys-info {
        display: grid;
        grid-template-columns: max-content 1fr;
        column-gap: 18px;
        row-gap: 6px;
        width: 100%;
        padding: 10px 14px;
        border: 1px solid var(--of-border);
        border-radius: var(--of-radius);
        background: var(--of-bg);
    }

    .of-sys-key {
        color: var(--of-text-muted);
        font-size: 14px;
    }

    .of-sys-val {
        color: var(--of-text);
        font-size: 14px;
        font-weight: 600;
        overflow-wrap: anywhere;
    }

    .of-sys-warn {
        color: var(--q-negative, #e43a3a);
    }

    .of-swap-card {
        width: min(560px, 86vw);
    }

    .of-swap-list {
        width: 100%;
        max-height: min(300px, 50vh);
        overflow-y: auto;
        flex-wrap: nowrap;
    }

    .of-swap-item {
        display: flex;
        align-items: center;
        gap: 12px;
        width: 100%;
        box-sizing: border-box;
        min-height: 52px;
        padding: 8px 14px;
        margin-bottom: 8px;
        border: 1px solid var(--of-border);
        border-radius: var(--of-radius);
        background: var(--of-bg);
        color: var(--of-text);
        cursor: pointer;
    }

    .of-swap-item:active {
        border-color: var(--of-accent);
    }

    .of-swap-active {
        border-color: var(--of-accent);
    }

    .of-swap-icon {
        font-size: 22px;
        color: var(--of-text-muted);
    }

    .of-swap-active .of-swap-icon {
        color: var(--of-accent);
    }

    .of-swap-name {
        flex: 1 1 auto;
        font-size: 17px;
        font-weight: 600;
        color: var(--of-text);
        overflow-wrap: anywhere;
    }

    @media (max-width: 600px) {
        .of-dash-card {
            flex-wrap: wrap;
        }

        .of-dash-tiles {
            grid-template-columns: repeat(2, minmax(0, 1fr));
        }
    }

    /* Settings: section rail on the left, one section on the right. */
    .of-settings {
        display: grid;
        grid-template-columns: 142px minmax(0, 1fr);
        gap: 10px;
        align-items: start;
    }

    .of-settings-rail {
        position: sticky;
        top: 60px;
        background: var(--of-surface);
        border: 1px solid var(--of-border-soft);
        border-radius: var(--of-radius);
        padding: 2px 0;
    }

    .of-settings-rail .q-tab {
        min-height: 40px;
        justify-content: flex-start;
        padding: 0 6px 0 8px;
        font-size: 13px;
        letter-spacing: 0.01em;
        text-transform: none;
        color: var(--of-text-muted);
    }

    .of-settings-rail .q-tab__content {
        justify-content: flex-start;
    }

    .of-settings-rail .q-tab__icon {
        font-size: 18px;
    }

    .of-settings-rail .q-tab__label {
        padding-left: 6px !important;
        white-space: nowrap;
    }

    /* Small screens: less padding around the whole Settings page. */
    @media (max-height: 720px) {
        .q-tab-panel.of-settings-page,
        .q-tab-panel.of-dash-page {
            padding: 8px 10px !important;
        }

        .of-settings-rail {
            top: 52px;
        }
    }

    .of-settings-rail .q-tab--active {
        background: rgba(212, 175, 55, 0.14);
    }

    .of-settings-rail .q-tab__indicator {
        width: 3px !important;
    }

    .of-settings-pane,
    .of-settings-pane .q-tab-panel {
        padding: 0 !important;
        background: transparent;
    }

    .of-settings-pane .q-tab-panel > .nicegui-tab-panel,
    .of-settings-pane .q-tab-panel {
        display: flex;
        flex-direction: column;
        gap: 8px;
    }

    .of-settings-status {
        padding-left: 152px;
    }

    .of-settings-sub {
        margin-top: 10px;
        color: var(--of-accent);
        font-size: 0.72rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.14em;
    }

    @media (max-width: 600px) {
        .of-settings {
            grid-template-columns: minmax(0, 1fr);
        }

        .of-settings-rail {
            position: static;
        }

        .of-settings-status {
            padding-left: 0;
        }
    }

    :focus-visible {
        outline: 2px solid var(--of-accent);
        outline-offset: 2px;
    }

    /* Scrollbars: thin per the kiosk look, but wide enough to grab
     * with a finger. Always visible. Scroll-dragging is handled by
     * the touch script below, so this is mainly for mouse use. */
    ::-webkit-scrollbar {
        width: 14px;
    }

    ::-webkit-scrollbar-track {
        background: var(--of-surface);
    }

    ::-webkit-scrollbar-thumb {
        background: var(--of-border);
        border-radius: 0;
        min-height: 48px;
    }

    ::-webkit-scrollbar-thumb:hover {
        background: var(--of-text-muted);
    }
    </style>
    """)

    ui.add_head_html(sessions_viewer.SESSIONS_CSS)

    # ============================================================
    # Exit control
    # ============================================================
    #
    # The window launches fullscreen with no title bar, so it needs an
    # on-screen close. Two taps within three seconds open a choice
    # (close / reboot / shut down / cancel), so a stray tap on the
    # touch screen does nothing.

    def close_control_center():
        window = app.native.main_window

        log("Control Center closed.")

        if window is not None:
            window.destroy()
        else:
            # Browser-kiosk session (headless frozen build): close
            # the tab and stop the server, so the rig is left with
            # no background processes.
            ui.run_javascript(
                "fetch('/of-shutdown', {method: 'POST'});"
                "window.close();"
            )

    async def power_choice(kind):
        """Close / reboot / shut down from Settings > System, confirmed."""

        question, label = {
            "close": ("Close the Control Center?", "CLOSE"),
            "reboot": ("Reboot the Raspberry Pi?", "REBOOT"),
            "poweroff": ("Shut down the Raspberry Pi?", "SHUT DOWN"),
        }[kind]

        if not await cloud.confirm_action(question, label):
            return

        if kind == "close":
            close_control_center()
        else:
            await camera_driver.power_action(kind)

    # ------------------------------------------------------------
    # Settings > System helpers (Wi-Fi, brightness, About this Pi)
    # ------------------------------------------------------------

    system_ui = {}

    def _wifi_icon(signal):
        if signal >= 70:
            return "signal_wifi_4_bar"
        if signal >= 45:
            return "network_wifi_3_bar"
        if signal >= 20:
            return "network_wifi_2_bar"
        return "network_wifi_1_bar"

    async def refresh_wifi(scan=False):
        label = system_ui.get("wifi_label")
        box = system_ui.get("wifi_list")
        switch = system_ui.get("wifi_switch")

        if label is None:
            return

        if not system_settings.wifi_available():
            _safe_set(
                label,
                "Wi-Fi settings need NetworkManager (Raspberry Pi OS "
                "Bookworm or newer).",
            )
            switch.visible = False
            system_ui["scan_btn"].visible = False
            return

        status = await asyncio.to_thread(system_settings.wifi_status)

        # Remember the state first, so the switch's change handler can
        # tell this refresh apart from a tap.
        system_ui["radio"] = status["radio"]
        switch.set_value(status["radio"])

        if status["device"] is None:
            text = "No Wi-Fi adapter found."
        elif not status["radio"]:
            text = "Wi-Fi is off."
        elif status["ssid"]:
            text = f"Connected to {status['ssid']}"
        else:
            text = "Not connected."

        _safe_set(label, text)

        if not scan or not status["radio"] or status["device"] is None:
            if not status["radio"]:
                box.clear()
            return

        box.clear()

        with box:
            with ui.row().classes("items-center gap-2"):
                ui.spinner("dots")
                ui.label("Looking for networks...").classes(
                    "text-caption opacity-60"
                )

        networks, saved = await asyncio.gather(
            asyncio.to_thread(system_settings.wifi_scan),
            asyncio.to_thread(system_settings.wifi_saved),
        )

        box.clear()

        with box:
            if not networks:
                ui.label("No networks found. Try SCAN again.").classes(
                    "text-caption opacity-60"
                )

            for network in networks[:15]:
                known = network["ssid"] in saved

                with ui.element("div").classes(
                    "of-swap-item"
                    + (" of-swap-active" if network["active"] else "")
                ).on(
                    "click",
                    lambda _e, n=network, k=known: open_wifi_join(n, k),
                ):
                    ui.icon(_wifi_icon(network["signal"])).classes(
                        "of-swap-icon"
                    )

                    ui.label(network["ssid"]).classes("of-swap-name")

                    if network["active"]:
                        ui.label("CONNECTED").classes("of-badge")
                    elif known:
                        ui.label("SAVED").classes("of-badge")

                    if network["secure"]:
                        ui.icon("lock").classes("of-swap-icon")

    async def open_wifi_join(network, known):
        ssid = network["ssid"]
        dialog = ui.dialog()

        with dialog, ui.card().classes("of-loc-card of-swap-card"):
            ui.label(ssid).classes("of-section text-subtitle1 font-bold")

            password = None

            if network["active"]:
                ui.label("This Pi is connected to this network.").classes(
                    "text-body2"
                )
            elif network["secure"] and not known:
                password = ui.input(
                    "Password", password=True, password_toggle_button=True,
                ).props("outlined autofocus").classes("w-full")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL", icon="close",
                    on_click=lambda: dialog.submit(None),
                ).props("flat").classes("of-md-btn flex-grow")

                if known:
                    ui.button(
                        "FORGET", icon="delete",
                        on_click=lambda: dialog.submit("forget"),
                    ).props("color=negative").classes("of-md-btn flex-grow")

                if not network["active"]:
                    ui.button(
                        "CONNECT", icon="wifi",
                        on_click=lambda: dialog.submit("connect"),
                    ).props("color=primary").classes("of-md-btn flex-grow")

        choice = await dialog
        secret = password.value if password is not None else None

        if choice == "forget":
            if await system_settings.wifi_forget(ssid):
                notify(f"Forgot {ssid}.", type="positive")
            else:
                notify(f"Could not forget {ssid}.", type="warning")

        elif choice == "connect":
            if network["secure"] and not known and not secret:
                notify("Enter the network's password.", type="warning")
                return

            _safe_set(system_ui["wifi_label"], f"Connecting to {ssid}...")
            ok, message = await system_settings.wifi_connect(ssid, secret, saved=known)
            notify(message, type="positive" if ok else "warning")

        secret = None

        if choice:
            await refresh_wifi(scan=True)

    async def on_wifi_switch(event):
        if bool(event.value) == system_ui.get("radio"):
            return

        system_ui["radio"] = bool(event.value)

        if not await system_settings.wifi_set_radio(bool(event.value)):
            notify("Could not change Wi-Fi.", type="warning")

        await asyncio.sleep(1)
        await refresh_wifi(scan=bool(event.value))

    async def refresh_screens():
        box = system_ui.get("screen_box")

        if box is None:
            return

        screens = await asyncio.to_thread(system_settings.list_screens)
        box.clear()

        with box:
            if not screens:
                ui.label(
                    "No screen here lets software set its brightness. Use "
                    "the screen's own buttons. HDMI monitors that support "
                    "DDC/CI show up here once ddcutil is installed "
                    "(sudo apt install ddcutil)."
                ).classes("text-caption opacity-60")
                return

            for screen in screens:
                top = screen["max"]
                # Never all the way down: a black touch screen can't be
                # turned back up.
                floor = max(1, round(top * 0.1))

                with ui.element("div").classes("of-sys-screen"):
                    with ui.row().classes("w-full items-center no-wrap"):
                        ui.icon(
                            "tablet" if screen["kind"] == "backlight"
                            else "desktop_windows"
                        ).classes("of-swap-icon")

                        ui.label(screen["label"]).classes(
                            "of-swap-name"
                        )

                        percent = ui.label(
                            f"{round(screen['value'] * 100 / top)}%"
                        ).classes("of-badge")

                    slider = ui.slider(
                        min=floor, max=top, step=1,
                        value=max(floor, screen["value"]),
                    ).classes("w-full")

                    async def on_release(event, s=screen, sl=slider,
                                         pct=percent):
                        value = event.args if isinstance(
                            event.args, (int, float)
                        ) else sl.value

                        _safe_set(pct, f"{round(value * 100 / s['max'])}%")

                        if not await system_settings.set_screen_brightness(s, value):
                            notify(
                                f"Could not set {s['label']} brightness.",
                                type="warning",
                            )

                    slider.on("change", on_release)

    async def refresh_info():
        box = system_ui.get("info_box")

        if box is None:
            return

        rows = await asyncio.to_thread(system_settings.system_info)
        box.clear()

        with box:
            for label, value, warn in rows:
                ui.label(label).classes("of-sys-key")
                ui.label(value).classes(
                    "of-sys-val" + (" of-sys-warn" if warn else "")
                )

    async def refresh_system():
        await asyncio.gather(
            refresh_wifi(scan=True), refresh_screens(), refresh_info(),
        )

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

    with ui.tab_panels(
        tabs,
        value=dashboard_tab,
    ).classes("w-full"):

        # --------------------------------------------------------
        # Dashboard
        # --------------------------------------------------------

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

        # --------------------------------------------------------
        # Settings
        # --------------------------------------------------------

        with ui.tab_panel(settings_tab).classes("of-settings-page"):

            # Sections in a left rail, one shown at a time: on the
            # 7-inch screen the old single page took a long scroll to
            # reach anything, and everyday settings sat among flags
            # that are set once.
            def flag_group(name, nested=False):
                """Inputs of one ADVANCED_FLAG_GROUPS group."""

                entries = dict(ADVANCED_FLAG_GROUPS)[name]

                if nested:
                    with ui.expansion(name, icon="tune").classes("w-full"):
                        for key, kind, hint, choices in entries:
                            settings_ui.create_flag_input(key, kind, hint, choices)
                    return

                ui.label(name).classes("of-settings-sub")

                for key, kind, hint, choices in entries:
                    settings_ui.create_flag_input(key, kind, hint, choices)

            HARDWARE_GROUPS = ("Trigger & capture", "OPS243 radar")
            IWR_GROUPS = tuple(
                name for name, _entries in ADVANCED_FLAG_GROUPS
                if name.startswith("IWR6843")
            )
            CAMERA_GROUPS = ("High-speed camera",)
            INCLINOMETER_GROUPS = ("Inclinometer",)
            SECTIONED = (
                HARDWARE_GROUPS + IWR_GROUPS + CAMERA_GROUPS
                + INCLINOMETER_GROUPS
            )

            with ui.element("div").classes("of-settings w-full"):
                with ui.tabs(value="System").props(
                    "vertical inline-label switch-indicator"
                ).classes("of-settings-rail") as settings_rail:
                    st_system = ui.tab("System", icon="settings_suggest")
                    st_profiles = ui.tab("Profiles", icon="style")
                    st_hardware = ui.tab("OPS243", icon="sensors")
                    st_iwr = ui.tab("IWR6843", icon="radar")
                    st_camera = ui.tab("Camera", icon="videocam")
                    st_incl = ui.tab("Inclinometer", icon="screen_rotation")
                    st_checks = ui.tab("Hardware", icon="build")
                    st_advanced = ui.tab("Advanced", icon="tune")
                    st_backup = ui.tab("Backup & share", icon="swap_horiz")
                    st_startup = ui.tab("Startup", icon="power_settings_new")
                    st_dev = ui.tab("Developer", icon="code")

                dashboard.settings_nav.update(
                    tabs=tabs, settings_tab=settings_tab, rail=settings_rail,
                )

                # A new section starts at its top.
                settings_rail.on_value_change(
                    lambda _event: ui.run_javascript("window.scrollTo(0, 0)")
                )

                with ui.tab_panels(
                    settings_rail, value=st_system,
                ).props("vertical").classes("of-settings-pane"):

                    # Landing page: power (what used to sit behind
                    # the header's X), Wi-Fi, screens, About this Pi.
                    with ui.tab_panel(st_system):
                        ui.label("SYSTEM").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label("Power").classes("of-sys-head")

                        with ui.element("div").classes("of-sys-power"):
                            ui.button(
                                "CLOSE",
                                icon="close",
                                on_click=lambda: power_choice("close"),
                            ).classes("of-md-btn")

                            ui.button(
                                "REBOOT",
                                icon="restart_alt",
                                on_click=lambda: power_choice("reboot"),
                            ).classes("of-md-btn")

                            ui.button(
                                "SHUT DOWN",
                                icon="power_settings_new",
                                on_click=lambda: power_choice("poweroff"),
                            ).props("color=negative").classes("of-md-btn")

                        ui.label(
                            "CLOSE shuts this window (start it again from "
                            "the desktop launcher). REBOOT and SHUT DOWN "
                            "stop OpenFlight too. After a shut down, wait "
                            "for the green light to stop before unplugging."
                        ).classes("text-caption opacity-60")

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("Wi-Fi").classes("of-sys-head")
                            ui.space()

                            system_ui["wifi_switch"] = ui.switch(
                                "On", on_change=on_wifi_switch,
                            )

                            system_ui["scan_btn"] = ui.button(
                                "SCAN", icon="wifi_find",
                                on_click=lambda: refresh_wifi(scan=True),
                            ).props("flat").classes("of-md-btn")

                        system_ui["wifi_label"] = ui.label(
                            "Checking Wi-Fi..."
                        ).classes("text-body2")

                        system_ui["wifi_list"] = ui.column().classes(
                            "w-full gap-0"
                        )

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("Screen brightness").classes(
                                "of-sys-head"
                            )
                            ui.space()

                            ui.button(
                                "RESCAN", icon="refresh",
                                on_click=refresh_screens,
                            ).props("flat").classes("of-md-btn")

                        system_ui["screen_box"] = ui.column().classes(
                            "w-full gap-2"
                        )

                        with ui.row().classes(
                            "w-full items-center no-wrap of-sys-headrow"
                        ):
                            ui.label("About this Pi").classes("of-sys-head")
                            ui.space()

                            ui.button(
                                "REFRESH", icon="refresh",
                                on_click=refresh_info,
                            ).props("flat").classes("of-md-btn")

                        system_ui["info_box"] = ui.element("div").classes(
                            "of-sys-info"
                        )

                        ui.label(
                            f"Control Center {APP_VERSION or 'from source'} "
                            f"· build {APP_STAMP}"
                        ).classes("text-caption of-footer")

                        ui.timer(0.3, refresh_system, once=True)

                    with ui.tab_panel(st_profiles):
                        ui.label("PROFILES").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        with ui.column().classes("w-full gap-2"):

                            ui.label(
                                "APPLY switches the whole shooting configuration in "
                                "one confirmed step; DELETE removes the profile from "
                                "the rig. Save yours with the field below."
                            ).classes("text-caption opacity-60")

                            with ui.row().classes("w-full items-center"):
                                shared.profile_select = ui.select(
                                    profiles.list_profiles(),
                                    label="Saved profile",
                                    value=None,
                                ).classes("flex-grow")

                                profiles.profile_widget_selects.append(shared.profile_select)

                                ui.button(
                                    icon="refresh",
                                    on_click=profiles._refresh_profile_ui,
                                ).props("flat round").tooltip("Reload the profile list")

                            with ui.row().classes("w-full items-center"):
                                shared.profile_name_input = ui.input(
                                    "New profile name",
                                    value="",
                                    placeholder="e.g. indoor net, driving range",
                                ).classes("flex-grow")

                                ui.button(
                                    "SAVE PROFILE",
                                    icon="save",
                                    on_click=profiles.save_profile,
                                ).classes("of-md-btn")

                            with ui.row().classes("w-full"):
                                ui.button(
                                    "APPLY PROFILE",
                                    icon="download",
                                    on_click=profiles.apply_profile,
                                ).classes("of-md-btn flex-grow")

                                ui.button(
                                    "DELETE PROFILE",
                                    icon="delete",
                                    on_click=profiles.delete_profile,
                                ).props("color=negative").classes("of-md-btn flex-grow")

                        ui.label("DEFAULTS").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "LOAD DEFAULT SETTINGS",
                            icon="restart_alt",
                            on_click=profiles.load_default_settings,
                        ).tooltip(
                            "Reset every setting and flag to defaults; "
                            "the current configuration is backed up first"
                        ).classes(
                            "of-md-btn w-full"
                        )

                    with ui.tab_panel(st_hardware):
                        ui.label("OPS243").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        async def scan_serial_ports():
                            """List available serial ports and let the user pick."""

                            log("Scanning for serial ports...")

                            found = await asyncio.to_thread(serial_ports.list_serial_ports)

                            if not found:
                                log("No serial ports found.")

                                notify(
                                    "No serial ports found.",
                                    type="warning",
                                )
                                return

                            shared.ops_port_select.options = found
                            shared.ops_port_select.value = None
                            shared.ops_port_select.update()
                            shared.ops_port_select.set_visibility(True)

                            log(f"Found ports: {', '.join(found)}")

                            notify(
                                f"Found {len(found)} serial port(s). "
                                "Pick one to fill the port field.",
                                type="info",
                            )

                        with ui.row().classes("w-full items-end no-wrap gap-2"):
                            shared.ops_port_input = ui.input(
                                "OPS243 serial port",
                                value=settings["ops_port"],
                                placeholder="Leave blank for auto detection",
                            ).classes("flex-grow")

                            ui.button(
                                icon="search",
                                on_click=scan_serial_ports,
                            ).props(
                                "flat round outline"
                            ).tooltip(
                                "Scan for serial ports"
                            )

                        shared.ops_port_select = ui.select(
                            [],
                            label="Detected ports",
                            on_change=lambda event: (
                                shared.ops_port_input.set_value(event.value)
                                if event.value
                                else None
                            ),
                        ).classes("w-full").set_visibility(False)

                        shared.trigger_input = ui.select(
                            ["sound", "speed", "hardware"],
                            label="Trigger mode",
                            value=settings["trigger"],
                        ).classes("w-full")

                        shared.iwr_checkbox = ui.checkbox(
                            "Enable IWR6843 angle radar",
                            value=settings["iwr6843"],
                        )
                        shared.ble_checkbox = ui.checkbox(
                            "Advertise shots over Bluetooth LE (OpenFlight mobile app)",
                            value=settings.get("ble", False),
                        )
                        shared.mock_checkbox = ui.checkbox(
                            "Mock mode (no radar hardware)",
                            value=settings["mock"],
                        )

                        for name in HARDWARE_GROUPS:
                            flag_group(name)

                    with ui.tab_panel(st_iwr):
                        ui.label("IWR6843").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        for name in IWR_GROUPS:
                            flag_group(name)

                    with ui.tab_panel(st_camera):
                        ui.label("CAMERA").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        for name in CAMERA_GROUPS:
                            flag_group(name)

                    with ui.tab_panel(st_incl):
                        ui.label("INCLINOMETER").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label(
                            "Adafruit LIS3DH on the Pi header (I2C 0x18) that "
                            "measures the enclosure's pitch so the IWR6843 "
                            "tilt follows the floor. Needs the IWR6843 on. "
                            "Wiring: red 3.3V pin 17, black GND pin 20, blue "
                            "SDA pin 3, yellow SCL pin 5; Y arrow toward the ball."
                        ).classes("text-caption opacity-60")

                        for name in INCLINOMETER_GROUPS:
                            flag_group(name)

                        ui.label("Check and calibrate").classes(
                            "of-settings-sub"
                        )

                        incl_result = ui.label("").classes(
                            "text-caption of-footer"
                        ).style("white-space: pre-wrap; width: 100%;")

                        async def on_incl_read():
                            ok, report, permission = await wizard.inclinometer_read()
                            incl_result.set_text(report)
                            incl_i2c_button.set_visibility(permission)
                            notify(
                                "Inclinometer read OK." if ok
                                else "Inclinometer did not answer. See details.",
                                type="positive" if ok else "warning",
                                timeout=4,
                            )

                        async def on_incl_calibrate():
                            try:
                                reference = float(incl_reference.value or 0)
                            except (TypeError, ValueError):
                                notify("Enter the phone level reading in degrees.",
                                       type="warning")
                                return

                            offset, report = await wizard.inclinometer_calibrate(reference)
                            incl_result.set_text(report)
                            notify(
                                f"Zero offset {offset:+g} saved." if offset is not None
                                else "Calibration failed. See details.",
                                type="positive" if offset is not None else "warning",
                                timeout=4,
                            )

                        async def on_incl_i2c():
                            if await wizard.inclinometer_allow_i2c():
                                incl_i2c_button.set_visibility(False)
                                incl_result.set_text(
                                    "Added to the i2c group. Reboot to apply it."
                                )

                        ui.button(
                            "READ SENSOR", icon="screen_rotation",
                            on_click=on_incl_read,
                        ).classes("of-md-btn w-full")

                        incl_i2c_button = ui.button(
                            "ALLOW I2C ACCESS", icon="lock_open",
                            on_click=on_incl_i2c,
                        ).props("color=warning").classes("of-md-btn w-full")
                        incl_i2c_button.set_visibility(False)

                        with ui.row().classes("w-full items-end no-wrap gap-2"):
                            incl_reference = ui.number(
                                "Floor tilt under the rig (°)",
                                value=0.0, step=0.1, format="%.1f",
                            ).classes("flex-grow")

                            ui.button(
                                "CALIBRATE", icon="straighten",
                                on_click=on_incl_calibrate,
                            ).props("outline").classes("of-md-btn")

                        ui.label(
                            wizard.CALIBRATE_HELP + " The zero offset it finds is saved "
                            "above. The IWR6843 antenna tilt is set in the "
                            "IWR6843 section."
                        ).classes("text-caption opacity-60")

                    with ui.tab_panel(st_checks):
                        ui.label("HARDWARE CHECKS").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label(
                            "Read-only checks running through OpenFlight's own "
                            "drivers. Stop OpenFlight first so it has released "
                            "the serial port and camera."
                        ).classes("text-caption opacity-60")

                        ui.separator()

                        ui.label("OPS243 radar").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "CHECK FIRMWARE & MODE",
                            icon="memory",
                            on_click=power.run_ops_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        shared.ops_result_label = ui.label("").classes(
                            "text-caption of-footer"
                        ).style(
                            "white-space: pre-wrap; width: 100%;"
                        )


                        ui.separator()

                        ui.label("Battery (UPS)").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "CHECK BATTERY",
                            icon="battery_charging_full",
                            on_click=power.run_battery_check,
                        ).classes(
                            "of-md-btn w-full"
                        )


                        shared.battery_result_label = ui.label("").classes(
                            "text-caption of-footer"
                        ).style(
                            "white-space: pre-wrap; width: 100%;"
                        )

                        ui.separator()

                        ui.label("Camera").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "CHECK CAMERA DRIVER",
                            icon="camera",
                            on_click=iwr6843.run_camera_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        shared.camera_result_label = ui.label("").classes(
                            "text-caption of-footer"
                        ).style(
                            "white-space: pre-wrap; width: 100%;"
                        )

                        ui.button(
                            "RESET CAMERA EXPOSURE",
                            icon="refresh",
                            on_click=iwr6843.reset_camera_exposure,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        ui.separator()

                        ui.label("IWR6843").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "CHECK CONNECTION",
                            icon="radar",
                            on_click=iwr6843.run_iwr_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        shared.iwr_result_label = ui.label("").classes(
                            "text-caption of-footer"
                        ).style(
                            "white-space: pre-wrap; width: 100%;"
                        )

                        ui.separator()

                        ui.label(
                            "Radar: firmware + rolling-buffer (GC) state. "
                            "Battery: Geekworm X1202/X1206 fuel gauge (I2C 0x36) "
                            "and AC-detect. Camera: patched ov9282 kernel module "
                            "and libcamera sensor binding. IWR6843: mmWave CLI "
                            "handshake on ttyUSB*."
                        ).classes("text-caption of-footer")

                        ui.timer(0.1, dashboard.refresh_status, once=True)

                    with ui.tab_panel(st_advanced):
                        ui.label("ADVANCED").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.label(
                            "Leave a field blank or unchecked to use the OpenFlight "
                            "default. Only explicitly set flags are passed to the "
                            "start-kiosk.sh launcher."
                        ).classes("text-caption opacity-60")

                        for name, _entries in ADVANCED_FLAG_GROUPS:
                            if name not in SECTIONED:
                                flag_group(name, nested=True)

                        ui.label("Additional CLI arguments").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        shared.extra_args_input = ui.textarea(
                            value=settings["extra_args"],
                            placeholder="Example: --debug --radar-log",
                        ).classes("w-full")

                        ui.label("Control Center port").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        shared.web_port_input = ui.number(
                            "Control Center port",
                            value=settings["web_port"],
                            min=1,
                            max=65535,
                        ).classes("w-full")

                        ui.label(
                            "This is the manager window's own port; it applies after a "
                            "restart. The OpenFlight kiosk web port is set in the "
                            "Advanced section (Kiosk wrapper)."
                        ).classes("text-caption opacity-60")

                    with ui.tab_panel(st_backup):
                        ui.label("TRANSFER VIA QR").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        with ui.row().classes("w-full items-start"):
                            ui.button(
                                "SHOW SETTINGS QR",
                                icon="qr_code_2",
                                on_click=transfer.show_settings_qr,
                            ).tooltip(
                                "Display a QR of every current setting; "
                                "photograph or scan it with a phone"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                            ui.button(
                                "SCAN QR FROM CAMERA",
                                icon="document_scanner",
                                on_click=transfer.scan_settings_from_camera,
                            ).tooltip(
                                "Read a settings QR from a phone screen "
                                "with the radar camera"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                        ui.label(
                            "Show a QR on any rig's screen, photograph it, then "
                            "display it from the phone and run SCAN QR FROM "
                            "CAMERA on the receiving rig. Requires OpenFlight "
                            "to be stopped (the camera and radar port are in "
                            "use while it runs)."
                        ).classes("text-caption opacity-60")

                        ui.label("EXPORT / IMPORT").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        with ui.row().classes("w-full items-start"):
                            ui.button(
                                "EXPORT SETTINGS",
                                icon="file_download",
                                on_click=profiles.export_settings_file,
                            ).tooltip(
                                "Save every setting and flag to a JSON file"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                            ui.button(
                                "IMPORT SETTINGS",
                                icon="file_upload",
                                on_click=profiles.import_settings_file,
                            ).tooltip(
                                "Load settings from an exported JSON file"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                    with ui.tab_panel(st_startup):
                        ui.label("STARTUP").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        autostart_switch = ui.switch(
                            "Start the Control Center on boot",
                            value=autostart.manager_autostart_enabled(),
                        ).classes("w-full")

                        ui.label(
                            "Installs a systemd user unit that starts the "
                            "installed manager (~/.openflight/openflight-manager) "
                            "when the rig boots to its desktop. Turning this off "
                            "removes it again."
                        ).classes("text-caption opacity-60")

                        async def on_autostart_change(event):
                            ok = await autostart.set_manager_autostart(bool(event.value))

                            if not ok:
                                notify(
                                    "Could not change the startup setting. Check logs.",
                                    type="negative",
                                    timeout=0,
                                    close_button="Dismiss",
                                )

                                autostart_switch.value = autostart.manager_autostart_enabled()
                                return

                            notify(
                                "The manager will start with the desktop."
                                if event.value
                                else "The manager will not start with the desktop.",
                                type="positive",
                                timeout=3,
                            )

                        autostart_switch.on_value_change(on_autostart_change)

                    with ui.tab_panel(st_dev):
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

            with ui.row().classes("of-settings-status items-center gap-3"):
                ui.label("Changes are saved automatically").classes(
                    "text-caption opacity-60"
                )

                autosave_label = ui.label("").classes(
                    "text-caption text-warning"
                )

            autosave = {
                "values": None,     # last intermediate widget state
                "stable": 0.0,      # seconds the state has been stable
                "errored_for": None,  # state last reported as invalid
            }

            def autosave_tick():
                current = dependencies.save_widget_values()

                if current == saved_widget_values:
                    autosave["values"] = None
                    autosave["stable"] = 0.0
                    autosave["errored_for"] = None
                    autosave_label.set_text("")
                    return

                if current != autosave["values"]:
                    autosave["values"] = current
                    autosave["stable"] = 0.0

                    autosave_label.set_text(
                        "Saving automatically..."
                    )

                    return

                autosave["stable"] += AUTOSAVE_TICK

                if autosave["stable"] < AUTOSAVE_SETTLE:
                    return

                if current == autosave["errored_for"]:
                    return  # invalid values; already reported

                error = settings_ui.apply_configuration()

                if error is None:
                    autosave["values"] = None
                    autosave["stable"] = 0.0
                    autosave["errored_for"] = None
                    autosave_label.set_text("")

                else:
                    autosave["errored_for"] = current
                    autosave_label.set_text(f"Not saved: {error}")
                    log(f"Autosave error: {error}")

            ui.timer(AUTOSAVE_TICK, autosave_tick)

            # Autosave baseline: must run AFTER every Settings
            # control exists (moved here from the advanced flags
            # block, where the DEV sections' inputs did not exist
            # yet and every page load died with a NameError).
            saved_widget_values.clear()
            saved_widget_values.update(dependencies.save_widget_values())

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

# Light/dark is managed on the client, like OpenFlight's theme.ts:
# dark first paint via ui.run(dark=True), then the stored choice is
# applied on connect. setDark() is NiceGUI's Quasar dark setter.
THEME_JS = """
(function () {
    const KEY = 'openflight.theme';

    window.OFapplyTheme = function () {
        const theme = localStorage.getItem(KEY) === 'light'
            ? 'light'
            : 'dark';

        setDark(theme === 'light' ? false : true);

        const icon = document.querySelector(
            '.of-theme-toggle .q-icon');

        if (icon) {
            icon.textContent = theme === 'light'
                ? 'dark_mode'
                : 'light_mode';
        }
    };

    window.OFtoggleTheme = function () {
        const toLight =
            document.body.classList
                .contains('body--dark');

        localStorage.setItem(
            KEY,
            toLight ? 'light' : 'dark');

        setDark(toLight ? false : true);

        window.OFapplyTheme();
    };

    window.OFapplyTheme();
})();
"""

# Saves the page's scroll position for the tab being left, at the
# moment a header tab is tapped (see on_tab_change in build_ui).
TAB_SCROLL_JS = """
(function () {
    if (window.OFtabScrollInstalled) {
        return;
    }

    window.OFtabScrollInstalled = true;
    window.OFtabScroll = window.OFtabScroll || {};
    window.OFcurrentTab = window.OFcurrentTab || 'Dashboard';

    document.addEventListener('click', function (event) {
        if (event.target.closest('.q-header .q-tab')) {
            window.OFtabScroll[window.OFcurrentTab] = window.scrollY;
        }
    }, true);
})();
"""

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
TOUCH_SCROLL_JS = """
(function () {
    // Input note: the rig's FT5x06 touch overlay enumerates as a
    // MOUSE (kernel binds it to mouse0), so touches arrive as
    // mouse-type pointer events. The shim therefore drives on
    // ANY pointer type; interactive elements are excluded from
    // drag starts and drags suppress their trailing click.

    const INTERACTIVE = 'button, a, input, textarea, select, ' +
        'label, .q-toggle, .q-checkbox, [role="button"]';

    function scroller(node) {
        while (node && node !== document.documentElement) {
            if (node.nodeType === 1) {
                const style = getComputedStyle(node);

                if (/(auto|scroll|overlay)/.test(style.overflowY)
                        && node.scrollHeight > node.clientHeight + 4) {
                    return node === document.body
                        ? document.scrollingElement
                        : node;
                }
            }

            node = node.parentElement;
        }

        return document.scrollingElement;
    }

    function bounds(el) {
        return Math.max(0, el.scrollHeight - el.clientHeight);
    }

    // Visual rubber-band: the scroll position itself cannot leave
    // its range, so the overscroll is shown as a transform on the
    // scroller's first child and springs back on release.
    function rubber(el, offset) {
        const child = el.firstElementChild || el;

        if (offset > 1) {
            child.dataset.ofhRubber = '1';
            child.style.transform =
                'translateY(' + Math.round(offset * 0.4) + 'px)';
        } else if (child.dataset.ofhRubber) {
            delete child.dataset.ofhRubber;
            child.style.transform = '';
        }
    }

    let drag = null;
    let raf = null;
    let suppressClickUntil = 0;

    function stopRaf() {
        if (raf) {
            cancelAnimationFrame(raf);
            raf = null;
        }
    }

    // Diagnostics: one report per page about the display's
    // pointer setup, fetched to /of-diag straight from JS so it
    // reaches manager.log even when scroll never works.
    let reported = false;

    function report(firstPointerType) {
        if (reported) {
            return;
        }

        reported = true;

        fetch('/of-diag?coarse='
            + window.matchMedia('(pointer: coarse)').matches
            + '&type=' + encodeURIComponent(firstPointerType || 'none')
            + '&native=' + ('ontouchstart' in window)
            + '&ua=' + encodeURIComponent(
                navigator.userAgent.slice(0, 80)))
            .catch(function () {});
    }

    report('');
    window.setTimeout(function () {
        report('timeout-no-pointer');
    }, 4000);

    document.addEventListener('pointerdown', function (event) {
        report(event.pointerType);

        if (drag) {
            return;
        }

        if (event.target.closest(INTERACTIVE)) {
            return;
        }

        stopRaf();

        const el = scroller(event.target);

        drag = {
            id: event.pointerId,
            el: el,
            startY: event.clientY,
            startScroll: el.scrollTop,
            samples: [[performance.now(), event.clientY]],
            moved: false,
        };

        rubber(el, 0);
    }, true);

    document.addEventListener('pointermove', function (event) {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }

        const delta = drag.startY - event.clientY;
        const now = performance.now();

        drag.samples.push([now, event.clientY]);

        // Phone-style velocity: keep a trailing 90 ms sample
        // window so a quick flick at finger-lift is captured
        // accurately.
        while (drag.samples.length > 2
                && now - drag.samples[0][0] > 90) {
            drag.samples.shift();
        }

        if (Math.abs(delta) > 4) {
            drag.moved = true;
        }

        if (drag.moved) {
            const el = drag.el;
            const max = bounds(el);
            const next = drag.startScroll + delta;
            let visual = 0;

            if (next < 0) {
                visual = next;
                el.scrollTop = 0;
            } else if (next > max) {
                visual = next - max;
                el.scrollTop = max;
            } else {
                el.scrollTop = next;
            }

            rubber(el, visual);
            event.preventDefault();
        }
    }, {passive: false});

    // Fling runs frame-time based, so the glide feels identical
    // whatever refresh rate; it ends when the scroll edge is
    // reached or the velocity decays below perception.
    function inertia(el, pxPerMs) {
        let v = pxPerMs;
        let last = performance.now();

        step();

        function step() {
            raf = requestAnimationFrame(function (now) {
                const dt = Math.min(64, now - last) || 16;
                last = now;

                const stepPx = v * dt;
                const max = bounds(el);
                const next = el.scrollTop + stepPx;

                if ((stepPx < 0 && next <= 0)
                        || (stepPx > 0 && next >= max)) {
                    el.scrollTop = Math.max(0, Math.min(max, next));
                    rubber(el, 0);
                    raf = null;
                    return;
                }

                el.scrollTop = next;

                v *= Math.pow(0.996, dt);

                if (Math.abs(v) < 0.02) {
                    raf = null;
                    return;
                }

                step();
            });
        }
    }

    document.addEventListener('pointerup', function (event) {
        if (!drag || event.pointerId !== drag.id) {
            return;
        }

        const finished = drag;
        drag = null;

        if (!finished.moved) {
            return;
        }

        suppressClickUntil = performance.now() + 250;

        const samples = finished.samples;
        const span = samples[samples.length - 1][0] - samples[0][0];

        if (span > 0) {
            const pxPerMs = (samples[0][1]
                - samples[samples.length - 1][1]) / span;

            if (Math.abs(pxPerMs) > 0.15) {
                inertia(finished.el, pxPerMs);
                return;
            }
        }

        rubber(finished.el, 0);
    });

    document.addEventListener('pointercancel', function (event) {
        if (drag && event.pointerId === drag.id) {
            rubber(drag.el, 0);
            drag = null;
        }
    });

    // A scroll-drag that ends over a control must not click it.
    document.addEventListener('click', function (event) {
        if (performance.now() < suppressClickUntil) {
            event.preventDefault();
            event.stopPropagation();
        }
    }, true);

    // Take over native panning only once the shim is active, so a
    // failed script leaves the browser's default scrolling intact.
    document.body.style.touchAction = 'none';
})();
"""

KEYBOARD_JS = """
(function () {
    if (window.OFtoggleKeyboard) {
        return;
    }

    var ENABLED_KEY = 'openflight.keyboard';
    var enabled = localStorage.getItem(ENABLED_KEY) !== 'off';
    var target = null;
    var shifted = false;
    var root = null;

    var LAYOUT = [
        ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0', '-', '_'],
        ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p', '@', '.'],
        ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', '/', ':'],
        ['SHIFT', 'z', 'x', 'c', 'v', 'b', 'n', 'm', ',', '?', 'DEL'],
        ['SPACE', 'ENTER', 'HIDE'],
    ];

    var WIDE = ['SHIFT', 'SPACE', 'ENTER', 'DEL', 'HIDE'];

    // SHIFT turns the number and punctuation keys into symbols, for
    // things like Wi-Fi passwords.
    var SHIFTED = {
        '1': '!', '2': '@', '3': '#', '4': '$', '5': '%', '6': '^',
        '7': '&', '8': '*', '9': '(', '0': ')', '-': '=', '_': '+',
        '@': '~', '.': '"', '/': '\\\\', ':': ';', ',': "'", '?': '|',
    };

    function isEditable(el) {
        if (!el || !el.tagName) {
            return false;
        }

        var tag = el.tagName.toLowerCase();

        if (tag !== 'input' && tag !== 'textarea') {
            return false;
        }

        if (el.readOnly || el.disabled) {
            return false;
        }

        if (tag === 'input') {
            var type = (el.type || 'text').toLowerCase();

            if (['checkbox', 'radio', 'file', 'range', 'color', 'date',
                 'datetime-local', 'month', 'time', 'week'].indexOf(type)
                >= 0) {
                return false;
            }
        }

        return true;
    }

    function injectStyle() {
        if (document.getElementById('of-kb-style')) {
            return;
        }

        var style = document.createElement('style');
        style.id = 'of-kb-style';
        style.textContent = [
            '.of-keys { position: fixed; left: 0; right: 0; bottom: 0;',
            '  z-index: 9999; display: none;',
            '  background: var(--of-surface, #16181a);',
            '  border-top: 1px solid var(--of-border-soft, #333);',
            '  padding: 6px 8px calc(10px + env(safe-area-inset-bottom));',
            '  touch-action: manipulation; }',
            '.of-keys.of-show { display: block; }',
            '.of-krow { display: flex; gap: 4px; margin: 4px 0;',
            '  justify-content: center; }',
            '.of-key { flex: 1 1 0; min-width: 28px; height: 44px;',
            '  border-radius: 4px;',
            '  border: 1px solid var(--of-border-soft, #333);',
            '  background: var(--of-bg, #0e0f10);',
            '  color: var(--of-text, #fff);',
            '  font-size: 16px; font-weight: 600; cursor: pointer;',
            '  user-select: none; -webkit-user-select: none; }',
            '.of-key.of-wide { flex: 3 1 0; font-size: 13px; }',
            '.of-key.of-shift { border-color: var(--of-accent, #d4af37); }',
            '.of-key:active { background: var(--of-accent, #d4af37);',
            '  color: var(--of-accent-fg, #0b0b0c); }',
            '.of-keys { user-select: none; -webkit-user-select: none; }',
            'body.of-kb-open .nicegui-content {',
            '  padding-bottom: 300px !important; }',
        ].join('\\n');

        document.head.appendChild(style);
    }

    function build() {
        injectStyle();

        root = document.createElement('div');
        root.className = 'of-keys';
        root.setAttribute('role', 'group');
        root.setAttribute('aria-label', 'On-screen keyboard');

        // Keep the focused field focused when tapping a key.
        root.addEventListener('mousedown', function (event) {
            event.preventDefault();
        }, true);
        root.addEventListener('pointerdown', function (event) {
            event.preventDefault();
        }, true);

        LAYOUT.forEach(function (row) {
            var rowEl = document.createElement('div');
            rowEl.className = 'of-krow';

            row.forEach(function (key) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'of-key';

                if (WIDE.indexOf(key) >= 0) {
                    btn.classList.add('of-wide');
                }

                if (key === 'SHIFT') {
                    btn.classList.add('of-shift');
                }

                btn.textContent = label(key);

                btn.addEventListener('click', function () {
                    press(key, btn);
                });

                rowEl.appendChild(btn);
            });

            root.appendChild(rowEl);
        });

        document.body.appendChild(root);
    }

    function label(key) {
        switch (key) {
            case 'DEL': return '⌫';
            case 'ENTER': return 'ENTER';
            case 'SPACE': return 'SPACE';
            case 'HIDE': return 'HIDE';
            case 'SHIFT': return shifted ? 'SHIFT ▲' : 'SHIFT';
            default:
                if (shifted && SHIFTED[key]) {
                    return SHIFTED[key];
                }
                return shifted && /^[a-z]$/.test(key)
                    ? key.toUpperCase() : key;
        }
    }

    function relabel() {
        if (!root) {
            return;
        }

        var buttons = root.querySelectorAll('.of-key');
        var index = 0;

        LAYOUT.forEach(function (row) {
            row.forEach(function (key) {
                var btn = buttons[index++];

                if (btn) {
                    btn.textContent = label(key);
                }
            });
        });
    }

    function bringToTop(el) {
        // Park the field just below the fixed header: on the small
        // kiosk display, centering hides it behind the keyboard.
        try {
            var header = document.querySelector('.q-header');
            var headerBottom = header
                ? header.getBoundingClientRect().bottom : 0;

            var node = el.parentElement;
            var scroller = document.scrollingElement;

            while (node && node !== document.documentElement) {
                var style = getComputedStyle(node);

                if (/(auto|scroll|overlay)/.test(style.overflowY)
                        && node.scrollHeight > node.clientHeight + 4) {
                    scroller = node;
                    break;
                }

                node = node.parentElement;
            }

            var delta = el.getBoundingClientRect().top
                - (headerBottom + 16);

            if (Math.abs(delta) > 4) {
                if (scroller === document.scrollingElement) {
                    window.scrollBy(0, delta);
                } else {
                    scroller.scrollTop += delta;
                }
            }

        } catch (e) {}
    }

    function show() {
        if (!root) {
            build();
        }

        // Rebuild keeps the theme classes fresh and code simple;
        // only rebuild when hidden to avoid churn while typing.
        root.classList.add('of-show');
        document.body.classList.add('of-kb-open');

        if (target) {
            setTimeout(function () {
                bringToTop(target);
            }, 300);
        }
    }

    function hide() {
        if (root) {
            root.classList.remove('of-show');
        }

        document.body.classList.remove('of-kb-open');
    }

    // Number (and email) inputs have no caret API: selectionStart is
    // null and setRangeText throws, which used to swallow every key.
    // Those fields are edited at the end of their value instead.
    function hasCaret(el) {
        try {
            return el.selectionStart !== null
                && el.selectionStart !== undefined
                && typeof el.setRangeText === 'function';
        } catch (e) {
            return false;
        }
    }

    function insert(text) {
        if (!target) {
            return;
        }

        target.focus();

        if (shifted && /^[a-z]$/.test(text)) {
            text = text.toUpperCase();
        }

        if (!hasCaret(target)) {
            target.value = target.value + text;
            target.dispatchEvent(new Event('input', { bubbles: true }));
            return;
        }

        var start = target.selectionStart;
        var end = target.selectionEnd;

        if (start === null || start === undefined) {
            start = target.value.length;
            end = start;
        }

        if (typeof target.setRangeText === 'function') {
            target.setRangeText(text, start, end, 'end');
        } else {
            target.value += text;
        }

        target.dispatchEvent(new Event('input', { bubbles: true }));
    }

    function press(key, btn) {
        if (!target) {
            return;
        }

        var start;
        var end;

        switch (key) {
            case 'SHIFT':
                shifted = !shifted;
                relabel();
                return;

            case 'HIDE':
                if (target) {
                    target.blur();
                }

                hide();
                return;

            case 'DEL':
                target.focus();

                if (!hasCaret(target)) {
                    target.value = String(target.value).slice(0, -1);
                    target.dispatchEvent(
                        new Event('input', { bubbles: true })
                    );
                    return;
                }

                start = target.selectionStart;
                end = target.selectionEnd;

                if (start === null || start === undefined) {
                    return;
                }

                if (start === end && start > 0) {
                    target.setRangeText('', start - 1, start, 'end');
                } else {
                    target.setRangeText('', start, end, 'end');
                }

                target.dispatchEvent(
                    new Event('input', { bubbles: true })
                );
                return;

            case 'ENTER':
                target.blur();
                hide();
                return;

            case 'SPACE':
                insert(' ');
                return;

            default:
                insert(shifted && SHIFTED[key] ? SHIFTED[key] : key);
        }

        if (shifted && (/^[a-z]$/.test(key) || SHIFTED[key])) {
            shifted = false;
            relabel();
        }
    }

    document.addEventListener('focusin', function (event) {
        if (!enabled) {
            return;
        }

        if (isEditable(event.target)) {
            target = event.target;
            show();
        }
    });

    // Tapping a field that ALREADY has focus fires no focusin (the
    // HIDE key leaves it focused), so a plain click also opens the
    // keyboard. The scroll shim suppresses clicks that end drags,
    // so scrolling never pops the keyboard by accident.
    document.addEventListener('click', function (event) {
        if (!enabled) {
            return;
        }

        if (isEditable(event.target)) {
            target = event.target;
            show();
        }
    });

    document.addEventListener('focusout', function (event) {
        if (!isEditable(event.target)) {
            return;
        }

        // Focus may be moving to ANOTHER editable field (tap a
        // different input): keep the keyboard up and follow it.
        // Only hide when nothing editable holds focus.
        setTimeout(function () {
            var active = document.activeElement;

            if (isEditable(active)) {
                target = active;
                show();
                return;
            }

            hide();
        }, 250);
    });

    window.OFtoggleKeyboard = function () {
        enabled = !enabled;
        localStorage.setItem(ENABLED_KEY, enabled ? 'on' : 'off');

        if (enabled) {
            if (!target || !isEditable(target)) {
                target = document.querySelector(
                    'input.q-field__native, input:not([type]), '
                    + 'input[type=text], textarea'
                );
            }

            if (target && isEditable(target)) {
                show();
            }
        } else {
            hide();
        }
    };

    if (enabled && 'ontouchstart' in window) {
        // Touch kiosks: nothing to do until a field is focused.
    }
})();
"""

startup_notes_shown = False

@app.on_connect
async def inject_client_scripts():
    """Apply the stored theme and scroll shim on browser connect."""

    ui.run_javascript(THEME_JS)
    ui.run_javascript(TOUCH_SCROLL_JS)
    ui.run_javascript(KEYBOARD_JS)
    ui.run_javascript(TAB_SCROLL_JS)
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
