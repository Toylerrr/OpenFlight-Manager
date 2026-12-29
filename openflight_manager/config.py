"""Manager settings: defaults, load and save."""

import copy

from .paths import SETTINGS_FILE, _MANAGER_REPO, _OPENFLIGHT_REPO_DEFAULT
from .storage import read_json_with_backup, write_json_atomic


def openflight_repo_url():
    """The dev-configurable OpenFlight repository URL (or default)."""

    return (settings.get("openflight_repo") or "").strip() \
        or DEFAULT_SETTINGS["openflight_repo"]

def manager_repo_url():
    """The dev-configurable manager repository URL (or default)."""

    return (settings.get("manager_repo") or "").strip() \
        or DEFAULT_SETTINGS["manager_repo"]

def _manager_repo_api():
    """GitHub API base for the manager repo, or None for mirrors.

    The releases API only exists on github.com hosts; a non-GitHub
    mirror configured in the dev section simply disables the
    self-update check rather than failing every poll.
    """

    import re

    match = re.match(
        r"https://github\.com/([^/]+/[^/]+)/?$",
        manager_repo_url().rstrip("/"),
    )

    if not match:
        return None

    return f"https://api.github.com/repos/{match.group(1)}"

# ============================================================
# Configuration
# ============================================================

DEFAULT_SETTINGS = {
    "branch": "main",
    # Repository URLs for the dev section: the OpenFlight checkout
    # and the manager's own release source. Blank falls back to the
    # published defaults at read time.
    "openflight_repo": _OPENFLIGHT_REPO_DEFAULT,
    "manager_repo": _MANAGER_REPO,
    # Manager self-update channel: "stable" follows full releases
    # only; "beta" also takes GitHub prereleases (vX.Y.Z-beta.N).
    # A per-rig choice, so profiles and imports leave it alone.
    "update_channel": "stable",
    # Dev switch: the Logs tab is for troubleshooting, so it stays
    # out of the header unless turned on. Per rig, like the channel.
    "show_logs": False,
    # Name of the profile last applied or saved, shown on the
    # Dashboard. Per rig, so profiles and imports never carry it.
    "active_profile": "",
    # "host:port" of this rig's Birdy side camera, blank for none. Per
    # rig as well.
    "birdy_address": "",
    # The OpenFlight kiosk defaults its own UI to 8080; the
    # Control Center sits alongside it on 8081 to avoid the clash.
    "web_port": 8081,
    # Kiosk launch defaults for this rig (--radar-port is the
    # script's alias for the server's --port).
    "ops_port": "/dev/ttyAMA0",
    "trigger": "hardware",
    "iwr6843": True,
    "mock": False,
    "ble": True,
    "extra_args": "",
    "flags": {
        "startup_splash": True,
        # Splash must not collide with the Control Center (8081):
        # the script's own default is kiosk-port + 1, which lands
        # on 8081 whenever the kiosk runs on its default 8080.
        "startup_splash_port": 8082,
        "ballistics_model": "physics",
        "trigger_threshold": 35,
        "battery": "geekworm",
        "camera_capture": True,
        "camera_capture_width": 320,
        "camera_capture_height": 200,
        "camera_capture_fps": 450,
        # OPS S#4: ~17.1 ms before, ~119.5 ms after impact,
        # camera windows matched to the OPS buffer split.
        "sound_pre_trigger": 4,
        "camera_capture_pre_ms": 17.1,
        "camera_capture_post_ms": 119.5,
        "session_location": "home",
        # Floor to antenna center on the enclosure repo's experimental
        # radar front: 45.3 mm above the case bottom in the CAD, plus
        # 5 mm feet. Unset, OpenFlight uses 0.1524 from the old
        # enclosure.
        # Ball height has no default here: it depends on the mat.
        "iwr6843_radar_height_m": 0.05,
        # Floor to lens center on the enclosure repo's v1 camera front:
        # 87.8 mm above the case bottom, plus 5 mm feet. Unset,
        # OpenFlight uses 0.20955 from the original assembly, which
        # tilts the camera model and the attack angle with it. The lens
        # sits in line with the IWR, so the lateral offset stays unset.
        "camera_capture_mount_height_m": 0.093,
    },
}

# Set when load_settings had to recover: logged at startup and
# shown once in the UI, since a silent reset is what this guards
# against.
settings_recovery_note = None

def load_settings():
    global settings_recovery_note

    loaded, source = read_json_with_backup(SETTINGS_FILE)

    if source == "backup":
        settings_recovery_note = (
            "Settings were damaged (likely a power cut while saving). "
            "Restored the last good copy."
        )

    elif source == "damaged":
        settings_recovery_note = (
            "Settings were damaged and no backup was found, so the "
            "defaults are in use. The damaged file was kept as "
            "settings.json.corrupt."
        )

    if not isinstance(loaded, dict):
        return copy.deepcopy(DEFAULT_SETTINGS)

    merged = {
        **copy.deepcopy(DEFAULT_SETTINGS),
        **loaded,
    }

    # Deep-merge the flag dict so new defaults appear in
    # existing installs without erasing user choices.
    merged["flags"] = {
        **DEFAULT_SETTINGS.get("flags", {}),
        **(loaded.get("flags") or {}),
    }

    return merged

settings = load_settings()

def save_settings():
    write_json_atomic(SETTINGS_FILE, settings, indent=4)
