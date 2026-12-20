
"""
OpenFlight Control Center
Native NiceGUI management interface.

Installation:
    ~/.openflight/
        source/
        config/
        logs/
        backups/
"""

import asyncio
import time
import base64
import copy
import io
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import zlib

from datetime import datetime
from time import monotonic, sleep
from pathlib import Path

if sys.platform.startswith("linux") and "DISPLAY" in os.environ:
    # RPi 5: the native (pywebview/WebKitGTK) window is unstable on
    # the Pi's video stack unless X11 is forced and the DMABUF
    # renderer / compositor are disabled. Must be set before GTK
    # loads, i.e. before the nicegui import below.
    os.environ["GDK_BACKEND"] = "x11"
    os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
    os.environ["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    # Same for the Qt (frozen-build) backend: on Wayland-only Pi
    # desktops EGL is unavailable there and the QtWebEngine window
    # renders nothing (QRhi/QQuickWidget errors). xcb reaches the
    # desktop through XWayland.
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from nicegui import app, background_tasks, core, ui
from fastapi import Request

import sessions_viewer

# ============================================================
# Paths
# ============================================================

ROOT = Path.home() / ".openflight"
SOURCE = ROOT / "source"
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
BACKUPS = ROOT / "backups"
PROFILES_DIR = ROOT / "profiles"

SETTINGS_FILE = CONFIG / "settings.json"
LOG_FILE = LOGS / "manager.log"

# Build stamp: the source file's own modification time. It is
# logged at every startup and shown on the dashboard footer, so
# the log always reveals which app.py revision a machine runs.
# Frozen (PyInstaller) builds have no source file: the running
# binary's own mtime is used instead.
try:
    APP_STAMP = datetime.fromtimestamp(
        Path(__file__).stat().st_mtime,
    ).strftime("%Y-%m-%d %H:%M")
except OSError:
    try:
        APP_STAMP = datetime.fromtimestamp(
            Path(sys.argv[0]).stat().st_mtime,
        ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        APP_STAMP = datetime.now().strftime("%Y-%m-%d %H:%M")

# Release tag: CI injects build_version.txt (GITHUB_REF_NAME) only
# into frozen builds, so a release binary knows what it is. Source
# runs have no file and keep the build stamp as their identity;
# they are also ineligible for the self-update path, which replaces
# the running frozen binary at its own path.
try:
    APP_VERSION = (
        Path(getattr(sys, "_MEIPASS", ".")) / "build_version.txt"
    ).read_text().strip() or None
except OSError:
    APP_VERSION = None

_MANAGER_REPO = "https://github.com/Toylerrr/OpenFlight-Manager"
_OPENFLIGHT_REPO_DEFAULT = "https://github.com/open-flight/openflight"
_MANAGER_REPO_DEFAULT = _MANAGER_REPO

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

for directory in (ROOT, CONFIG, LOGS, BACKUPS, PROFILES_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# ============================================================
# Logo (photos/manager-logo.png; bundled next to the frozen build)
# ============================================================

def _find_logo():
    """The logo PNG: bundled with PyInstaller, or in the checkout."""

    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))

    for candidate in (
        here / "manager-logo.png",
        Path(__file__).resolve().parent / "photos" / "manager-logo.png",
    ):
        if candidate.is_file():
            return candidate

    return None

LOGO_FILE = _find_logo()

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
    },
}

# Crash-safe file writes
#
# The rig runs on an SD card and often on a battery, so a power
# cut can land in the middle of a save. A plain write_text then
# leaves a truncated file, and the next start silently fell back
# to defaults. Writes now go to a temporary file in the same
# folder, are flushed to disk, and replace the target in one
# rename; the previous version is kept as <name>.bak and reads
# fall back to it when the main file is missing or unreadable.

_atomic_write_lock = threading.Lock()

def _fsync_directory(folder):
    """Persist a rename in folder (best effort; not all FS allow it)."""

    try:
        descriptor = os.open(str(folder), os.O_RDONLY)
    except OSError:
        return

    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)

def backup_path(path):
    """Where write_text_atomic keeps the previous version of path."""

    path = Path(path)
    return path.with_name(path.name + ".bak")

def write_text_atomic(path, text, backup=True):
    """Replace path with text so a power cut never leaves it torn.

    The new content is written to a unique temporary file next to
    path, fsynced, and renamed over path. With backup, the current
    file is first renamed to path.bak, so a crash between the two
    renames still leaves the last good version for
    read_json_with_backup. Raises OSError like write_text.
    """

    import tempfile

    path = Path(path)
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)

    descriptor, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".tmp", dir=str(folder),
    )

    try:
        with os.fdopen(descriptor, "w", encoding="utf-8",
                       newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary, 0o644)

        with _atomic_write_lock:
            if backup and path.is_file():
                os.replace(path, backup_path(path))

            os.replace(temporary, path)

        _fsync_directory(folder)

    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

def write_json_atomic(path, data, indent=2, backup=True):
    """write_text_atomic for a JSON document."""

    write_text_atomic(path, json.dumps(data, indent=indent), backup=backup)

def read_json_with_backup(path):
    """(data, source) for a JSON file written by write_json_atomic.

    source is "main" when path itself parsed, "backup" when path was
    missing or unreadable and path.bak was used instead, "damaged"
    when path was unreadable and no backup could be read, and None
    when neither exists (data is None for the last two). A damaged
    main file is kept as path.corrupt for troubleshooting, and the
    main file is rewritten from the backup when one was used.
    """

    path = Path(path)
    damaged = False

    try:
        return json.loads(path.read_text(encoding="utf-8")), "main"
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        damaged = True

    try:
        data = json.loads(backup_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None

    if damaged:
        try:
            os.replace(path, path.with_name(path.name + ".corrupt"))
        except OSError:
            pass

    if data is not None:
        # Heal the main file from the backup, so listings that look
        # for path (profiles) keep finding it.
        try:
            write_json_atomic(path, data, backup=False)
        except OSError:
            pass

    if data is None:
        return None, ("damaged" if damaged else None)

    return data, "backup"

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

# ============================================================
# Advanced flag registry
# ============================================================
#
# Full OpenFlight server flags, grouped by subsystem, mirrored
# from the argparse definitions in the installed source:
#   ~/.openflight/source/src/openflight/server.py
#
# Entry format: (key, kind, hint, choices)
#   key    -> CLI flag: --{key with underscores replaced by dashes}
#   kind   -> "bool" | "int" | "float" | "text" | "choice"
#             ("ballistics_model" maps to --ballistics/--no-ballistics)
#   hint   -> description shown beneath the control
#   choices-> option list / {value: label} dict for "choice"
#
# A blank or unchecked value means "use the OpenFlight default";
# only explicitly set flags are passed to the server.

ADVANCED_FLAG_GROUPS = [
    ("Kiosk wrapper (start-kiosk.sh)", [
        ("startup_splash", "bool",
         "Show component progress while the kiosk starts", None),
        ("startup_splash_port", "int",
         "Port used by the temporary splash server (default: web port + 1)", None),
        ("buffer_split", "text",
         "Buffer split preset: balanced, post-heavy, pre-heavy, or a raw segment count", None),
    ]),

    ("Server & web", [
        ("host", "text", "Host to bind to (default: 0.0.0.0)", None),
        ("web_port", "int",
         "Kiosk/server web port, consumed by start-kiosk.sh (default: 8080)", None),
        ("startup_status_file", "text",
         "Structured initialization progress file (set automatically when "
         "the splash is enabled)", None),
        ("mock_swing_speed", "bool",
         "Run swing speed training mode with simulated reps and no OPS radar", None),
        ("mock_enrichment_ms", "float",
         "With --mock, simulate IWR6843/camera enrichment taking this many ms (default: 0)", None),
        ("debug", "bool", "Enable verbose FFT/CFAR debug output", None),
        ("radar_log", "bool", "Log raw radar data to console (Python logging)", None),
        ("show_raw", "bool", "Show raw radar readings in console (signed values)", None),
    ]),

    ("Trigger & capture", [
        ("trigger_threshold", "float",
         "Speed-trigger threshold in mph (aliases: --speed-trigger-threshold, --trigger-speed; hardware default: 25)", None),
        ("trigger_magnitude", "int",
         "OPS243 internal trigger magnitude (SMn; default: 25)", None),
        ("pre_trigger_segments", "int",
         "Hardware-trigger pre-trigger segments (S#n; default: 6)", None),
        ("sound_pre_trigger", "int",
         "Pre-trigger segments, 0-32 (default: 16 = 50/50 split)", None),
    ]),

    ("OPS243 radar", [
        ("ops_baud", "int", "Serial baud rate for the OPS243", None),
        ("sample_rate", "int",
         "Radar sample rate in ksps (default: 30). Lower = longer buffer, lower max speed", None),
    ]),

    ("IWR6843 angle radar", [
        ("iwr6843_port", "text", "TI serial port (auto-detect by default)", None),
        ("iwr6843_config", "text", "TI RF config matching the flashed L3 firmware", None),
        ("iwr6843_cal", "text", "TI complex array/range calibration JSON", None),
        ("iwr6843_trigger_pin", "int",
         "BCM GPIO receiving the shared sound-trigger edge (default: 17)", None),
        ("iwr6843_tee_m", "float", "Antenna-center to tee slant range in metres (default: 1.575)", None),
        ("iwr6843_net_m", "float", "Antenna-center to net range in metres (default: 4.6)", None),
        ("iwr6843_tilt_deg", "float", "Override mount tilt from the TI calibration JSON", None),
        ("iwr6843_radar_height_m", "float",
         "Override antenna-center height from the TI calibration JSON", None),
        ("iwr6843_ball_height_m", "float",
         "Ball-center height above the floor/mat in metres (default: 0.040)", None),
        ("iwr6843_tx_order", "choice", "TI TDM chirp order (default: auto)",
         ["auto", "normal", "reversed"]),
        ("iwr6843_capture_timeout", "float",
         "Max seconds an OPS shot waits for its TI UART dump (default: 16.0)", None),
        ("iwr6843_output_dir", "text",
         "Raw TI dump directory when --debug is enabled", None),
        ("iwr6843_azimuth_offset_deg", "float",
         "Boresight azimuth relative to the target line, degrees (positive = right of target)", None),
        ("iwr6843_horizontal_phase_reference_rad", "float",
         "Static target-line phase from horizontal aim calibration (radians)", None),
    ]),

    ("Inclinometer", [
        ("inclinometer", "bool",
         "Enable LIS3DH enclosure pitch compensation for IWR6843 tilt", None),
        ("inclinometer_zero_offset", "float",
         "Degrees added to raw LIS3DH pitch (default: 0)", None),
    ]),

    ("Ballistics & spin", [
        ("ballistics_model", "choice",
         "Carry model (default: physics simulator)",
         {"physics": "--ballistics (physics model)",
          "legacy": "--no-ballistics (legacy table)"}),
        ("calculated_spin", "bool",
         "Replace radar-measured spin with the kinematic estimate "
         "when the launch angle was measured", None),
    ]),

    ("Swing speed", [
        ("swing_speed", "bool",
         "Run club-only swing speed training mode (no impact or ball required)", None),
        ("swing_speed_threshold", "float",
         "Outbound speed threshold that starts a rep in mph (default: 30)", None),
        ("swing_speed_max", "float",
         "Maximum plausible swing speed in mph; 0 disables (default: 130)", None),
        ("swing_speed_min_readings", "int",
         "Minimum qualifying radar readings per rep (default: 3)", None),
        ("swing_speed_single_peak", "float",
         "Peak speed that can count as a swing from one reading (default: 60 mph)", None),
        ("swing_speed_num_reports", "int",
         "OPS speed candidates reported per sample cycle (default: 8)", None),
        ("swing_speed_end_ms", "float",
         "Milliseconds below threshold before ending a rep (default: 1000)", None),
        ("swing_speed_cooldown_ms", "float",
         "Cooldown after a rep before accepting another (default: 750)", None),
        ("swing_speed_rejected_cooldown_ms", "float",
         "Cooldown after an ignored short motion (default: 100)", None),
    ]),

    ("High-speed camera", [
        ("camera_capture", "bool",
         "Enable high-speed rolling-buffer capture and replay", None),
        ("camera_shot_analysis", "bool",
         "Enable camera capture with experimental impact-aware ball and club analysis", None),
        ("camera_capture_width", "int", "Capture width (default: 640)", None),
        ("camera_capture_height", "int", "Capture height (default: 400)", None),
        ("camera_capture_fps", "float", "Capture frame rate (default: 300)", None),
        ("camera_capture_pre_ms", "float",
         "Milliseconds retained before the trigger (default: 150)", None),
        ("camera_capture_post_ms", "float",
         "Milliseconds retained after the trigger (default: 50)", None),
        ("camera_capture_exposure_us", "int",
         "Exposure seed for startup calibration (default: 1000)", None),
        ("camera_capture_gain", "float",
         "Analogue gain seed for startup calibration (default: 4.0)", None),
        ("camera_capture_mount_height_m", "float",
         "Camera optical-center height above the hitting surface (default: 0.20955)", None),
        ("camera_capture_horizontal_offset_deg", "float",
         "Target-line correction for horizontal launch angles (default: 0)", None),
        ("camera_capture_lateral_offset_m", "float",
         "Camera position relative to radar center; positive is target-right (default: 0)", None),
        ("camera_capture_roll_deg", "float",
         "Clockwise image-roll correction (default: 0)", None),
        ("camera_capture_stream", "choice", "Camera stream to persist (default: raw)",
         ["raw", "main-y"]),
        ("camera_capture_scaler_crop", "text",
         "Optional Picamera2 scaler crop as X,Y,W,H", None),
        ("camera_capture_rotate_180", "bool", "Rotate saved frames 180 degrees", None),
        ("camera_capture_mirror_horizontal", "bool",
         "Mirror saved frames left-to-right after rotation", None),
    ]),

    ("Logging & session", [
        ("session_location", "text",
         "Location identifier for session logs, e.g. range, course, home (default: range)", None),
        ("log_dir", "text",
         "Directory for session logs (default: ~/openflight_sessions)", None),
        ("profiles_path", "text", "Profile store path", None),
        ("no_logging", "bool", "Disable session logging", None),
    ]),

    ("Simulators & power", [
        ("sim", "bool",
         "Enable simulator connectors from config/sim.json "
         "(GSPro / OpenGolfSim / PAR-TEE)", None),
        ("battery", "choice", "Show battery and external-power status",
         ["geekworm", "mock"]),
    ]),

    ("Legacy K-LD7 (deprecated)", [
        ("kld7", "bool",
         "[DEPRECATED] Enable K-LD7 vertical angle radar (launch angle)", None),
        ("kld7_port", "text", "K-LD7 vertical serial port (auto-detect)", None),
        ("kld7_angle_offset", "float",
         "Vertical boresight offset in degrees (default: 1.5)", None),
        ("kld7_mount_tilt", "float",
         "REQUIRED with --kld7: mount tilt in degrees - wrong values silently "
         "corrupt the launch angle", None),
        ("kld7_ball_distance", "float",
         "Radar-to-tee distance in feet (default: 5.0)", None),
        ("net_distance", "float",
         "Ball-to-net/screen distance in feet for two_ray (default: 10.0)", None),
        ("kld7_radar_height_inches", "float",
         "Radar height above the ball for the ball-speed cosine correction (default: 4.0)", None),
        ("kld7_vertical_raw", "bool",
         "TEST MODE: show the raw vertical launch angle, bypassing display guardrails", None),
        ("kld7_horizontal", "bool",
         "[DEPRECATED] Enable K-LD7 horizontal angle radar (club path)", None),
        ("kld7_horizontal_port", "text", "K-LD7 horizontal serial port", None),
        ("kld7_horizontal_offset", "float",
         "K-LD7 horizontal angle offset in degrees (default: 0.0)", None),
    ]),

    # Groups below come from OpenFlight's feat/iwr-self-trigger
    # branch. New groups go at the END of this registry: the
    # settings-QR key codes are positional, so inserting earlier
    # would remap every later flag in QRs from older managers.
    ("IWR6843 self-trigger (feat/iwr-self-trigger)", [
        ("iwr6843_self_trigger", "bool",
         "Trigger from the IWR's club track crossing the tee instead of "
         "the sound gate; freezes the IWR ring and sends S! to the OPS", None),
        ("iwr6843_self_trigger_bin", "int",
         "Range-FFT bin the self-trigger watches (default: the tape bin "
         "from tee distance + array depth + range bias + correction). "
         "Not with the offset below", None),
        ("iwr6843_self_trigger_offset_m", "float",
         "Move the default trigger bin this far downrange in whole bins; "
         "negative moves it toward the radar (default: 0)", None),
        ("iwr6843_self_trigger_snr", "float",
         "Club threshold as a multiple of the firmware noise floor, "
         "at least 1 (default: 1)", None),
        ("iwr6843_range_correction_m", "float",
         "This rig's measured range correction in metres "
         "(tee_range_offset.py); set, the trigger aims at that bin with "
         "no lead or offset (default: from the calibration)", None),
        ("iwr6843_array_depth_m", "float",
         "Antenna array depth behind the enclosure front, added to the "
         "tee and net ranges (default: calibration, else 0.027; about "
         "0.016 on the v1 front)", None),
        ("iwr6843_ball_detector", "choice",
         "Firmware ball-placement detector: on locks the ball and drives "
         "the setup banner; follow also aims the trigger at the locked "
         "ball (default: off). Its poll can drop a sound-trigger edge",
         ["off", "on", "follow"]),
        ("iwr6843_follow_lead_bins", "int",
         "With the detector on follow: aim this many bins (4.7 cm each, "
         "0-8) short of the locked ball. Needs firmware 1.0.6 "
         "(default: 0)", None),
        ("iwr6843_setup_poll_s", "float",
         "Seconds between ball status polls for the setup banner "
         "(default: 1.0)", None),
        ("iwr6843_veto_no_ball", "bool",
         "Skip the IWR readback and rearm when the firmware saw no ball "
         "flight (waggles). Off by default: the ball tracker still "
         "misses real balls", None),
        ("iwr6843_no_ball_practice", "bool",
         "Show a swing as practice, sent to no simulator, when no ball "
         "left the tee and the OPS ball speed does not fit the club", None),
    ]),

    ("IWR6843 tracking (feat/iwr-self-trigger)", [
        ("iwr6843_ball_snr", "float",
         "Ball tracker threshold as a multiple of its noise floor, "
         "1-1e6 (default: the firmware's, 1)", None),
        ("iwr6843_tee_band_bins", "float",
         "Width in range bins of the noisy tee band the trackers ignore; "
         "0 = off, experimental (default: 6)", None),
        ("iwr6843_flight", "choice",
         "net clamps tracks at the net; range or course keeps returns "
         "past it (default: net)",
         ["net", "range", "course"]),
        ("no_iwr6843_onboard_track", "bool",
         "Plan track cells on the Pi (l3sparse) even when the firmware "
         "can (l3track)", None),
        ("iwr6843_full_capture", "bool",
         "Transfer every IWR sample for diagnosis (about 7 s per shot). "
         "Requires Debug in Server & web", None),
    ]),

    ("Flight environment (feat/iwr-self-trigger)", [
        ("temperature_c", "float",
         "Air temperature for the flight model in C (default: 15)", None),
        ("pressure_hpa", "float",
         "Station pressure in hPa (default: standard, or from the "
         "altitude below)", None),
        ("altitude_m", "float",
         "Range altitude in metres, used for pressure when none is set", None),
        ("humidity", "float",
         "Relative humidity 0-1 for the flight model (default: 0)", None),
    ]),
]

# ============================================================
# State
# ============================================================

process = None
launching = False

# Guard against a double-tap on INSTALL while the clone runs.
cloning = False

log_lines = []

if LOG_FILE.exists():
    try:
        log_lines = LOG_FILE.read_text().splitlines()[-500:]
    except Exception:
        pass

# UI references
dashboard_footer = {}
install_version_widgets = {}
flag_controls = {}
ops_result_label = None
battery_result_label = None
camera_result_label = None
iwr_result_label = None
log_textarea = None

# How long plain toasts stay on the kiosk screen.
TOAST_SECONDS = 20

def notify(message, **kwargs):
    """Show a toast, kiosk-timed.

    Same signature as ui.notify, but plain toasts stay on screen
    for 20 seconds; timeout=0 (persist until dismissed) and
    already-long timeouts are preserved.
    """

    timeout = kwargs.get("timeout")

    if timeout is None:
        timeout = TOAST_SECONDS
    elif 0 < timeout < TOAST_SECONDS:
        timeout = TOAST_SECONDS

    kwargs["timeout"] = timeout

    ui.notify(message, **kwargs)

# Widget values at the time settings were last autosaved; the
# autosave timer compares live values against this baseline.
saved_widget_values = {}

# Autosave cadence: check every 0.25 s and persist once the
# widgets have been untouched for 1.5 s (so typing a value like
# a port number is not committed halfway).
AUTOSAVE_TICK = 0.25
AUTOSAVE_SETTLE = 1.5

# True once the native window's own page has executed JS and
# reached back to the app (see the /of-diag route). Used to tell a
# window failure from a normal close when the server stops.
native_window_seen = False

# ============================================================
# Logging
# ============================================================

def log(message):
    timestamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{timestamp}] {message}"

    log_lines.append(line)

    if len(log_lines) > 500:
        log_lines.pop(0)

    try:
        with LOG_FILE.open("a") as file:
            file.write(line + "\n")
    except Exception:
        pass

    _update_log_view()

# Diagnostics for the view-push pipeline: written straight to the
# manager log (bypassing a possibly-broken view push), dedupe-
# limited so the repeating timers cannot spam the file.
_diag_seen = set()

def _log_diag(message):
    if message in _diag_seen:
        return

    _diag_seen.add(message)

    if len(_diag_seen) > 64:
        _diag_seen.clear()

        _diag_seen.add(message)

    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] (diag) {message}"

    log_lines.append(line)

    try:
        with LOG_FILE.open("a") as file:
            file.write(line + "\n")
    except Exception:
        pass

def _safe_set(element, text):
    """Push text into an element inside its own client context.

    Only value-capable elements accept the right setter: labels
    have set_text; input-family elements (textarea, number,
    select, input) only have set_value. Picking whichever exists
    keeps this helper type-safe for any element.

    Everything is inside one try: reading `element.client`
    itself raises RuntimeError once the element's client has
    been deleted (e.g. a timer from an old webview connection
    still firing after the page rebuilt) — that must stay a
    quiet diagnostic, never a page-killing exception.
    """

    if element is None:
        return

    try:
        with element.client:
            setter = getattr(element, "set_text", None)

            if setter is None:
                setter = element.set_value

            setter(text)

    except RuntimeError as error:
        if "deleted" in str(error):
            _log_diag(
                "push skipped: the view's client was deleted "
                "(page rebuilt since); that view will not update"
            )

        else:
            _log_diag(f"push failed: {error!r}")

    except ValueError:
        _log_diag(
            "push skipped: the view's client was deleted "
            "(page rebuilt?); that view will not update"
        )

    except Exception as error:
        _log_diag(f"push failed: {error!r}")

def _update_log_view():
    """Push the current log lines into the Logs-tab textarea.

    NOTE: ui.textarea is a value element and has no set_text —
    that silent failure was the frozen Logs tab. The correct call
    is set_value, scheduled in the element's own client context.
    """

    view = log_textarea

    if view is None:
        _log_diag("log view not built; nothing to push into")

        return

    text = "\n".join(log_lines[-500:])

    try:
        with view.client:
            view.set_value(text)

    except ValueError:
        _log_diag(
            "push skipped: the view's client was deleted "
            "(page rebuilt?); that view will not update"
        )

    except Exception as error:
        _log_diag(f"log push failed: {error!r}")

def clear_logs():
    log_lines.clear()

    try:
        LOG_FILE.write_text("")
    except Exception as error:
        _log_diag(f"could not clear log file: {error}")

    _log_diag("clear clicked; view push attempted")

    _update_log_view()

# ============================================================
# Log parsing
# ============================================================
#
# Popup notifications for error-looking OpenFlight process
# output, throttled so an error burst shows one toast instead
# of flooding the kiosk.

LOG_ERROR_RE = re.compile(
    r"traceback \(most recent call last\)"
    r"|\berror\b"
    r"|\bfatal\b"
    r"|\bexception\b"
    r"|\bfail(?:ed|ure)\b"
    # Exception names like FileNotFoundError / RuntimeError,
    # which carry no standalone "error" word boundary.
    r"|\b\w+(?:Error|Exception)\b",
    re.IGNORECASE,
)

ERROR_NOTIFY_COOLDOWN = 15.0
ERROR_NOTIFY_MAXCHARS = 140

# Lines known to be benign GPU/browser chatter (Electron's VA-API
# and Xlib probes fail on every Pi kiosk launch, fall back to
# software rendering, and never affect functionality). They match
# the error patterns but must not raise a toast.
BENIGN_NOISE_RE = re.compile(
    r"\bXlib:"
    r"|\bDRI2\b"
    r"|\blibva\b"
    r"|\bvaapi\b"
    r"|\bvaInitialize\b"
    r"|\bvaGetDriverNames\b",
    re.IGNORECASE,
)

last_error_popup = {"at": 0.0}

def maybe_notify_log_error(line):
    """Show a popup if a process-output line looks like an error."""

    text = line.strip()

    if not text or not LOG_ERROR_RE.search(text):
        return

    if BENIGN_NOISE_RE.search(text):
        return

    now = monotonic()

    if now - last_error_popup["at"] < ERROR_NOTIFY_COOLDOWN:
        return

    last_error_popup["at"] = now

    if len(text) > ERROR_NOTIFY_MAXCHARS:
        text = text[: ERROR_NOTIFY_MAXCHARS - 3] + "..."

    try:
        # timeout=0 keeps the toast up until dismissed, so a
        # failure is still on screen long after the error burst.
        notify(
            f"OpenFlight: {text}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
    except Exception as error:
        # Never let a UI problem kill the process reader; the
        # popup will recover on the next non-throttled hit.
        log(f"Could not show error notification: {error}")

# ============================================================
# OPS243 tools
# ============================================================
#
# Firmware and rolling-buffer checks run through the OpenFlight
# repo's own venv so they use the same battle-tested driver the
# server uses (including UART baud negotiation).

OPS_CHECK_SCRIPT = r'''
import json
import sys

try:
    from openflight.ops243 import OPS243Radar
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

port = sys.argv[1] if len(sys.argv) > 1 else ""

result = {}

radar = None

try:
    radar = OPS243Radar(port=port or None)
    radar.connect()

    info = radar.get_info()

    try:
        mode = radar._send_command("G?")
    except Exception:
        mode = ""

    result = {
        "ok": True,
        "port": radar.port,
        "baud": radar.baud,
        "info": {
            key: value
            for key, value in info.items()
            if isinstance(value, (str, int, float, bool))
        },
        "mode_raw": (mode or "").strip()[:400],
        "fw_minimum": ".".join(
            str(part)
            for part in getattr(
                OPS243Radar,
                "INTERNAL_TRIGGER_FIRMWARE_MINIMUM",
                (),
            )
        ),
    }

except Exception as error:
    result = {"ok": False, "error": str(error)}

finally:
    # Always hand the serial port back, even on failure, so the
    # next OpenFlight launch can grab it immediately.
    try:
        if radar is not None:
            radar.disconnect()

    except Exception:
        pass

print(json.dumps(result))
'''

def server_python():
    """The OpenFlight repo venv's Python interpreter, if present."""

    for parts in (
        (".venv", "bin", "python"),
        (".venv", "bin", "python3"),
        (".venv", "Scripts", "python.exe"),
    ):
        candidate = SOURCE.joinpath(*parts)

        if candidate.is_file():
            return candidate

    return None

def _parse_ops_check_output(output):
    """Return the last JSON line of the check script's output."""

    for line in reversed((output or "").splitlines()):
        line = line.strip()

        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                pass

    return None


def _uv_sync_camera_extra_command():
    """The exact install the kiosk runs for camera support."""

    return [
        bash_executable(), "-c",
        'export PATH="$HOME/.local/bin:$PATH"; '
        'export UV_PYTHON=/usr/bin/python3; '
        'uv sync --extra camera --quiet',
    ]


def _uv_pip_install_zxing_command(python):
    """Add the ZXing-C++ QR decoder to the OpenFlight venv."""

    return [
        bash_executable(), "-c",
        'export PATH="$HOME/.local/bin:$PATH"; '
        'uv pip install --quiet --python "$1" zxing-cpp',
        "_", str(python),
    ]


async def _venv_can_import(python, modules):
    """True when the venv imports every module, the scan script's way."""

    # Probe exactly the way the scan script imports: the system
    # dist-packages path must be exposed, or picamera2 (an OS
    # package, not a pip one) is invisible even when installed.
    probe_code = (
        "import sys\n"
        'dist = "/usr/lib/python3/dist-packages"\n'
        "if dist not in sys.path:\n"
        "    sys.path.append(dist)\n"
        f"import {', '.join(modules)}\n"
    )

    # env=child_environment(): the frozen app sets LD_LIBRARY_PATH
    # to its extraction dir, and -I ignores PYTHON* variables but
    # NOT the loader path - the venv's cv2 would try to load the
    # bundle's libraries and fail, sending the installer into an
    # endless "packages missing" loop while every import actually
    # works. Scrubbing the inherited env is what the QR capture
    # subprocess already does.
    try:
        probe = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-I", "-c", probe_code],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )

    except (OSError, subprocess.TimeoutExpired):
        return False

    return probe.returncode == 0


async def ensure_camera_packages():
    """Make cv2 + picamera2 (+ ZXing-C++) work: probe, install if missing."""

    python = await asyncio.to_thread(server_python)

    if python is None:
        return None

    if not await _venv_can_import(python, ("cv2", "picamera2")):
        log("Camera packages missing - installing automatically...")

        await run_command(
            _uv_sync_camera_extra_command(),
            cwd=SOURCE,
            timeout=600,
        )

        if not await _venv_can_import(python, ("cv2", "picamera2")):
            return None

    # ZXing-C++ decodes the settings QR. OpenFlight does not declare
    # it, so every `uv sync` (installs, updates, the camera extra
    # above) prunes it again: probe and re-add it on each scan. A
    # failed install is not fatal - the scan script falls back to
    # OpenCV's detector.
    if not await _venv_can_import(python, ("zxingcpp",)):
        log("Installing the ZXing-C++ QR decoder...")

        installed, _ = await run_command(
            _uv_pip_install_zxing_command(python),
            cwd=SOURCE,
            timeout=300,
        )

        if not installed:
            log("ZXing-C++ unavailable; QR scanning falls back "
                "to OpenCV's detector.")

    return python


# ============================================================
# OPS243 rolling buffer wizard (native serial dialogue)
# ============================================================
#
# An interactive wizard that talks to the OPS243 directly over its
# own serial connection (pyserial is bundled); no OpenFlight
# installation, venv or script is involved. It implements the
# OmniPreSense workaround for the OPS243-A HOST_INT mode-switch bug:
#
#   1. PI, GC, PA, S=rate, S#pre, PA - enter rolling buffer mode
#   2. A! - save to the radar's persistent memory
#   3. Operator power cycles the board (physical step)
#   4. Verify via G? that the board boots in rolling buffer mode
#   5. Trigger test: wait for HOST_INT dumps and verify I/Q data
#
# Command sequences, timings and dump-end detection mirror the
# OpenFlight OPS243 driver (single source of truth upstream).

_OPS_BAUDS = (230400, 19200, 115200, 57600, 9600)
_OPS_SEGMENT_MS = 128 / 30000 * 1000  # ~4.27 ms per buffer segment at 30 ksps

_OPS_UART_HINT = (
    "For the J3 UART wiring: TX/RX are crossed (OPS J3 pin 7 to Pi "
    "RXD0, Pi TXD0 to OPS J3 pin 6), 5V and ground on J3 pins 9/10, "
    "the OPS USB cable must be unplugged, and the Linux serial "
    "console disabled on that port."
)

ops_wizard = {
    "serial": None,
    "port": "",
    "baud": 0,
    "cancel": None,
    "dialog": None,
    "steps": None,
    "status_label": None,
}

def _ops_candidates():
    """Serial ports to try: the configured one first, then USB/UART."""

    ports = []

    configured = (settings.get("ops_port") or "").strip()

    if configured:
        ports.append(configured)

    try:
        discovered = sorted(list_serial_ports())

        ports += [
            device for device, _label in discovered
            if any(tag in device for tag in
                   ("USB", "ACM", "AMA", "serial0"))
        ]

    except Exception:
        pass

    for fallback in ("/dev/ttyUSB0", "/dev/ttyACM0", "/dev/serial0",
                     "/dev/ttyAMA0"):
        if fallback not in ports:
            ports.append(fallback)

    return ports

def _ops_reply(ser, cmd, quiet_s=0.35):
    """Send a command, return the reply read until the line goes quiet."""

    ser.reset_input_buffer()
    ser.write((cmd + "\r").encode("ascii"))
    ser.flush()

    chunks = []
    end = monotonic() + quiet_s

    while monotonic() < end:
        waiting = ser.in_waiting

        if waiting:
            chunks.append(
                ser.read(waiting).decode("ascii", errors="replace")
            )
            end = monotonic() + 0.2

        sleep(0.01)

    return "".join(chunks)

def _ops_probe_firmware(ser):
    """Firmware version string if the radar answers ?V, else None."""

    import json as _json

    reply = _ops_reply(ser, "?V", quiet_s=1.0)

    for line in reply.splitlines():
        line = line.strip()

        if not line.startswith("{"):
            continue

        try:
            data = _json.loads(line)
        except _json.JSONDecodeError:
            continue

        if isinstance(data, dict) and "Version" in data:
            return str(data["Version"])

    return None

def _ops_connect(on_progress=None):
    """Open a radar connection, probing ports and bauds.

    on_progress(text) narrates every attempt into the popup, so the
    probing period is never silent. Returns (serial, port, baud,
    firmware) or raises ConnectionError.
    """

    import serial as _serial

    def progress(text):
        if on_progress is not None:
            on_progress(text)

    for port in _ops_candidates():
        for baud in _OPS_BAUDS:
            progress(f"Trying {port} at {baud} baud...")

            try:
                ser = _serial.Serial(
                    port=port,
                    baudrate=baud,
                    timeout=0.3,
                    write_timeout=1.0,
                )

            except (OSError, _serial.SerialException) as error:
                progress(f"{port}: cannot open ({error})")
                continue

            progress(f"{port} @ {baud}: probing for a radar...")

            try:
                firmware = _ops_probe_firmware(ser)

            except Exception:
                firmware = None

            if firmware:
                progress(f"Radar found: {port} @ {baud} baud.")
                return ser, port, baud, firmware

            ser.close()

    raise ConnectionError(
        "No OPS243 answered on any port at any baud. "
        + _OPS_UART_HINT
    )
def _ops_mode(ser):
    """The current OperationMode string from G?."""

    import json as _json

    reply = _ops_reply(ser, "G?", quiet_s=1.0)

    for line in reply.splitlines():
        line = line.strip()

        if not line.startswith("{"):
            continue

        try:
            data = _json.loads(line)
        except _json.JSONDecodeError:
            continue

        if isinstance(data, dict) and "OperationMode" in data:
            return str(data["OperationMode"])

    return ""

def _ops_wait_trigger(ser, timeout, cancel_event):
    """Native HOST_INT wait: returns the raw dump string ("" on timeout).

    Marker-based like the upstream driver: idle bytes are discarded
    until a {"sample_time"/"trigger_time" marker appears; once the
    dump is in flight the deadline extends by a baud-scaled grace and
    the capture is complete when ]} closes after the last "Q".
    """

    markers = (b'{"sample_time"', b'{"trigger_time"')
    response = bytearray()
    idle = bytearray()
    capture_started = False
    grace = max(8.0, 45000.0 / max(1.0, ser.baudrate / 10.0) + 2.0)

    start = monotonic()
    deadline = start + timeout
    last_data = None

    while monotonic() < deadline:
        if cancel_event.is_set() and not capture_started:
            return ""

        try:
            waiting = ser.in_waiting

        except Exception:
            break

        if waiting:
            chunk = ser.read(waiting)

            if not capture_started:
                idle += chunk

                offsets = [idle.find(marker) for marker in markers]
                offsets = [offset for offset in offsets if offset >= 0]

                if not offsets:
                    idle = idle[-64:]
                    sleep(0.01)
                    continue

                capture_started = True
                last_data = monotonic()
                deadline = max(deadline, last_data + grace)

            response += chunk

            # (deadline was already extended at first byte)

            full = response.decode("ascii", errors="ignore")
            q_index = full.rfind('"Q"')

            if q_index >= 0 and "]}'" not in full[:0] and (
                "]}," in full[q_index:]
                or "])}" in full[q_index:]
                or full[q_index:].rstrip().endswith("]")
            ):
                break

        sleep(0.02)

    if not capture_started:
        return ""

    return response.decode("ascii", errors="ignore")

def _ops_arm(ser, pre_trigger):
    """(Re)arm after setup or a capture: PA, S#n, PA."""

    ser.reset_input_buffer()
    ser.write(b"PA")
    sleep(0.1)
    ser.write(f"S#{pre_trigger}\r".encode("ascii"))
    ser.flush()
    sleep(0.1)
    ser.write(b"PA")
    sleep(0.2)
    ser.reset_input_buffer()

def _ops_close():
    ser = ops_wizard.get("serial")

    if ser is not None:
        try:
            ser.close()
        except Exception:
            pass

    ops_wizard["serial"] = None

_OPS_TONE_COLORS = {
    "good": "#4ade80",
    "warn": "#fbbf24",
    "busy": "#60a5fa",
}

def _ops_status(message, tone=None):
    """Narrate a wizard step in the popup AND the Logs tab.

    tone: "good"/"warn"/"busy" recolors the popup status line so the
    operator can tell at a glance whether the state is a verdict or
    work in progress.
    """

    status_label = ops_wizard["status_label"]

    if status_label is not None:
        try:
            with status_label.client:
                status_label.set_text(message)
                color = _OPS_TONE_COLORS.get(tone if tone else "")
                status_label.style(
                    "white-space: pre-wrap; width: 100%;"
                    + (f" color: {color};" if color else "")
                )

        except Exception:
            pass

    log(message)

def _ops_wizard_rebuild(builder):
    steps = ops_wizard.get("steps")

    if steps is None:
        return

    with steps:
        steps.clear()

    with steps:
        builder()

def _ops_rebuild_with_buttons(button_defs):
    """Rebuild the wizard's step area with a fresh button list."""

    def builder():
        ui.label("").classes("h-2")

        for label_text, icon, handler in button_defs:
            ui.button(
                label_text, icon=icon,
                on_click=lambda **_kw: handler(),
            ).classes("of-md-btn w-full")

    _ops_wizard_rebuild(builder)

def _buffer_server_guard(action):
    """Refuse radar work while the OpenFlight server owns the port.

    Returns "busy" when the server process is present. Callers
    surface this inside the wizard dialog (visible, with a retry
    button) rather than as a lone toast.
    """

    try:
        check = subprocess.run(
            ["pgrep", "-f", "openflight-server"],
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=5,
        )

    except Exception:
        return None

    return "busy" if check.returncode == 0 else None

async def start_ops_wizard():
    """Open the rolling buffer wizard dialog."""

    ops_wizard["cancel"] = threading.Event()
    ops_wizard["serial"] = None
    ops_wizard["port"] = ""
    ops_wizard["baud"] = 0

    dialog = ui.dialog().props("persistent").style(
        "width: min(94vw, 560px)"
    )

    with dialog, ui.card().classes("of-qr-card"):
        ui.label("OPS243 Rolling Buffer Wizard").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Fixes the OPS243-A HOST_INT bug: rolling buffer mode is "
            "configured and saved to the radar's persistent memory, "
            "the board is power cycled by hand, and triggers are "
            "verified. Talks to the radar directly over serial."
        ).classes("text-caption opacity-60")

        steps = ui.column().classes("w-full")

        status_label = ui.label("Starting...").classes(
            "text-caption of-footer"
        ).style("white-space: pre-wrap; width: 100%;")

        with ui.row().classes("w-full justify-end"):
            ui.button(
                "CLOSE",
                icon="close",
                on_click=_ops_close_button,
            ).props("flat")

    dialog.open()

    ops_wizard["dialog"] = dialog
    ops_wizard["steps"] = steps
    ops_wizard["status_label"] = status_label

    ops_wizard_intro()

def _ops_close_button():
    cancel = ops_wizard.get("cancel")

    if cancel is not None:
        cancel.set()

    _ops_close()

    dialog = ops_wizard.get("dialog")

    if dialog is not None:
        try:
            dialog.close()
        except Exception:
            pass

def ops_wizard_intro():
    """Step 0: look for the radar."""

    async def on_connect():
        busy = _buffer_server_guard("configure the radar")

        if busy:
            _ops_status(
                "OpenFlight is running and owns the radar. Stop it, "
                "wait a few seconds for it to exit, then press CHECK "
                "AGAIN."
            )

            _ops_rebuild_with_buttons([
                ("CHECK AGAIN", "refresh", on_connect),
            ])
            return

        _ops_status("Looking for the radar (ports x bauds)...")

        try:
            ser, port, baud, firmware = await asyncio.to_thread(
                _ops_connect,
                lambda text: _ops_status(text, "busy"),
            )

        except ConnectionError as error:
            _ops_status(str(error))

            _ops_rebuild_with_buttons([
                ("RETRY", "refresh", lambda: ops_wizard_intro()),
            ])
            return

        except Exception as error:
            _ops_status(f"Connect failed: {error!r}")

            _ops_rebuild_with_buttons([
                ("RETRY", "refresh", lambda: ops_wizard_intro()),
            ])
            return

        cancel = ops_wizard.get("cancel")

        if cancel is not None and cancel.is_set():
            _ops_close()
            return

        ops_wizard["serial"] = ser
        ops_wizard["port"] = port
        ops_wizard["baud"] = baud

        mode = await asyncio.to_thread(_ops_mode, ser)

        lowered = mode.lower()
        already_buffering = (
            "continuous" in lowered or "rolling" in lowered
        )

        if already_buffering:
            _ops_status(
                "GOOD TO GO: the radar is already in rolling buffer "
                f"mode ({port} @ {baud} baud, firmware {firmware}). "
                "RUN TRIGGER TEST - clap near the sensor or swing a "
                "club to fire the hardware trigger.",
                "good",
            )
            _ops_rebuild_with_buttons([
                ("RUN TRIGGER TEST", "graphic_eq",
                 lambda: asyncio.ensure_future(ops_step_test())),
                ("RECONFIGURE AND SAVE", "save",
                 lambda: asyncio.ensure_future(ops_step_configure())),
            ])

        else:
            _ops_status(
                f"Connected: {port} @ {baud} baud, firmware ",
                f"{firmware}. Mode: {mode or 'unknown'} - the radar "
                "needs CONFIGURE AND SAVE below (one flash save, "
                "then a power cycle).",
                "warn",
            )

            _ops_rebuild_with_buttons([
                ("CONFIGURE AND SAVE", "save",
                 lambda: asyncio.ensure_future(ops_step_configure())),
            ])

    _ops_rebuild_with_buttons([
        ("BEGIN", "play_arrow",
         lambda: asyncio.ensure_future(on_connect())),
    ])

async def ops_step_configure():
    """Step 1: send the mode sequence, persist with A!."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    flags = settings.get("flags") or {}

    pre_trigger = max(
        0, min(32, int(flags.get("sound_pre_trigger") or 12))
    )
    sample_rate = int(flags.get("sample_rate") or 30)

    sequence = [
        ("PI", "Reset to idle"),
        ("GC", "Enter rolling buffer mode"),
        ("PA", "Activate sampling"),
        (f"S={sample_rate}", f"Sample rate {sample_rate} ksps"),
        (f"S#{pre_trigger}", f"Trigger split S#{pre_trigger} "
         f"(~{pre_trigger * _OPS_SEGMENT_MS:.1f} ms pre-trigger)"),
        ("PA", "Re-activate sampling"),
    ]

    total = len(sequence)

    for index, (cmd, label) in enumerate(sequence, 1):
        _ops_status(f"[{index}/{total}] {label}...", "busy")

        reply = await asyncio.to_thread(_ops_reply, ser, cmd)

        evidence = reply.strip().splitlines()[-1:] or ["(no reply)"]
        log(f"[OPS] {cmd}: {evidence[0][:120]}")

    _ops_status("[*] Saving to persistent memory (A!)...")
    await asyncio.to_thread(_ops_reply, ser, "A!", quiet_s=0.6)

    _ops_status(
        "SAVED to the radar's persistent memory.\n\n"
        "POWER CYCLE the radar now:\n"
        "- GPIO wiring: pull the 5V jumper on OPS J3 pin 9 for 3 s, "
        "reconnect (leave TX/RX and ground connected).\n"
        "- USB wiring: unplug the USB cable for 3 s, replug.\n\n"
        "Then tap CONTINUE and restore power - the wizard will "
        "confirm whether the board came back in rolling buffer "
        "mode."
    )

    _ops_rebuild_with_buttons([
        ("POWER CYCLED - CONTINUE", "restart_alt",
         lambda: asyncio.ensure_future(ops_step_verify())),
    ])

async def ops_step_verify():
    """Step 3: confirm the board boots in rolling buffer mode."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    _ops_status("Verifying the radar's mode after the power cycle...")

    try:
        firmware = await asyncio.to_thread(_ops_probe_firmware, ser)

    except Exception:
        firmware = None

    if not firmware:
        _ops_status(
            "No reply from the radar after the power cycle - is the "
            "USB cable back in (USB wiring) or the 5V jumper seated "
            "(GPIO wiring)? Tap VERIFY again once power is restored."
        )

        _ops_rebuild_with_buttons([
            ("VERIFY", "help",
             lambda: asyncio.ensure_future(ops_step_verify())),
        ])
        return

    mode = await asyncio.to_thread(_ops_mode, ser)
    lowered = mode.lower()
    good = "continuous" in lowered or "rolling" in lowered

    if good:
        result_text = f"Mode: {mode} - rolling buffer active."
    else:
        result_text = (
            f"Mode: {mode or 'unknown'} - the board did NOT come up "
            "in rolling buffer mode. Run CONFIGURE AND SAVE again, "
            "then power cycle."
        )

    _ops_status(
        f"Connected: {ops_wizard['port']} @ {ops_wizard['baud']} baud, "
        f"firmware {firmware}. {result_text}"
   ,
        "good" if good else "warn",
    )

    if good:
        _ops_rebuild_with_buttons([
            ("RUN TRIGGER TEST", "graphic_eq",
             lambda: asyncio.ensure_future(ops_step_test())),
        ])
    else:
        _ops_rebuild_with_buttons([
            ("CONFIGURE AND SAVE AGAIN", "save",
             lambda: asyncio.ensure_future(ops_step_configure())),
        ])

async def ops_step_test():
    """Step 4: live trigger test loop with a per-trigger readout."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    flags = settings.get("flags") or {}

    pre_trigger = max(
        0, min(32, int(flags.get("sound_pre_trigger") or 12))
    )

    cancel_event = threading.Event()

    old_cancel = ops_wizard["cancel"]

    if old_cancel is not None:
        old_cancel.set()

    ops_wizard["cancel"] = cancel_event

    pre_ms = pre_trigger * _OPS_SEGMENT_MS

    _ops_status(
        f"Armed (S#{pre_trigger}, ~{pre_ms:.1f} ms pre-trigger). "
        "Waiting for the first trigger..."
    )

    await asyncio.to_thread(_ops_arm, ser, pre_trigger)

    def on_stop():
        cancel_event.set()

    steps = ops_wizard.get("steps")

    if steps is not None:
        with steps:
            steps.clear()

        with steps:
            ui.button(
                "STOP TEST",
                icon="stop",
                on_click=on_stop,
            ).props("color=negative").classes("of-md-btn w-full")

    counts = {"triggers": 0, "valid": 0}

    while not cancel_event.is_set():
        _ops_status(
            f"Waiting for trigger... ({counts['triggers']} so far, "
            f"{counts['valid']} with valid I/Q)"
        )

        response = await asyncio.to_thread(
            _ops_wait_trigger, ser, 30.0, cancel_event
        )

        if cancel_event.is_set() and not response:
            break

        if not response:
            _ops_status(
                "No trigger received in 30 s. Make a sound near the "
                "sensor - or run CONFIGURE AND SAVE again (and power "
                "cycle) if this keeps happening."
            )
            continue

        counts["triggers"] += 1

        i_present = '"I"' in response and '"Q"' in response
        samples = 0

        if i_present:
            import re as _re

            match = _re.search(r'"I"\s*:\s*\[([^\]]*)', response)

            if match:
                samples = len(
                    [n for n in match.group(1).split(",") if n.strip()]
                )

        ok = bool(i_present and samples > 100)

        if ok:
            counts["valid"] += 1

        _ops_status(
            f"TRIGGER {counts['triggers']}: {len(response)} bytes, "
            f"I/Q {'present' if i_present else 'MISSING'}, "
            f"{samples} I samples. Re-arming (S#{pre_trigger})..."
        )

        await asyncio.to_thread(_ops_arm, ser, pre_trigger)

    _ops_close()

    summary = (
        f"Wizard finished. Triggers: {counts['triggers']}, "
        f"valid I/Q captures: {counts['valid']}. SETUP is only "
        "needed again when the sample rate or pre-trigger changes."
    )

    _ops_status(summary, "good")

    notify(
        "Rolling buffer wizard finished: "
        f"{counts['valid']}/{counts['triggers']} captures verified.",
        type="positive",
        timeout=6,
    )

    _ops_rebuild_with_buttons([
        ("RUN AGAIN", "refresh",
         lambda: start_ops_wizard()),
    ])

# ============================================================
# Header battery indicator
# ============================================================

battery_ui = {"row": None, "icon": None, "label": None}

def _battery_icon_name(percent, external_power):
    """Material battery icon matching the level and power state."""

    if external_power:
        return "battery_charging_full"

    if percent >= 95:
        return "battery_full"

    tiers = (
        (85, "battery_6_bar"),
        (70, "battery_5_bar"),
        (55, "battery_4_bar"),
        (40, "battery_3_bar"),
        (25, "battery_2_bar"),
        (10, "battery_1_bar"),
    )

    for threshold, name in tiers:
        if percent >= threshold:
            return name

    return "battery_0_bar"

async def refresh_battery_icon():
    """Probe the UPS and update the header battery indicator."""

    row = battery_ui["row"]

    if row is None:
        return

    data = await _run_hw_check(BATTERY_CHECK_SCRIPT, ["geekworm"], 30)

    available = bool(
        data and data.get("ok") and data.get("available")
    )

    try:
        with row.client:
            row.set_visibility(available)

    except Exception:
        pass

    if not available:
        return

    percent = float(data.get("battery_percent") or 0)
    external = bool(data.get("external_power"))
    name = _battery_icon_name(percent, external)

    icon = battery_ui["icon"]
    label = battery_ui["label"]

    try:
        with icon.client:
            icon.set_name(name)
            icon.style(
                "color: %s;" % ("#4ade80" if external else
                                ("#ef4444" if percent <= 15
                                 else "inherit"))
            )

    except Exception:
        pass

    _safe_set(label, f"{percent:.0f}%")

async def run_ops_check():
    """Check OPS243 firmware version and rolling-buffer state."""

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(server_python)

    if python is None:
        notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    pending_error = flush_pending_settings()

    if pending_error:
        ui.notify(f"Blocked: {pending_error}", type="negative")
        return

    port = (settings.get("ops_port") or "").strip()

    log(f"Checking OPS243 on {port or 'USB auto-detect'}...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                OPS_CHECK_SCRIPT,
                port,
            ],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        log("OPS check timed out.")

        notify(
            "OPS check timed out.",
            type="warning",
        )
        return

    data = _parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"OPS check failed: {detail}")

        notify("Could not read the OPS243.", type="negative",
                  timeout=0, close_button="Dismiss")
        return

    if not data.get("ok"):
        error = str(data.get("error", "unknown error"))

        log(f"OPS check error: {error}")

        notify(
            f"OPS243: {error[:100]}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    mode_raw = str(data.get("mode_raw", ""))

    # The board answers G? with human-readable JSON, e.g.
    # {"OperationMode":"Continuous Sampling Mode"}. "Continuous
    # Sampling" is what the GC command (rolling buffer, used by
    # OpenFlight's capture path) reports; CW/speed modes are the
    # non-rolling-buffer states.
    lowered_mode = mode_raw.lower()

    if "continuous" in lowered_mode:
        state = "Rolling buffer / continuous sampling (GC)"

    elif "cw" in lowered_mode or "speed" in lowered_mode:
        state = "CW / speed streaming (GS) - not rolling buffer"

    else:
        state = "Mode unknown"

    firmware = str(data.get("info", {}).get("Version", "unknown"))
    minimum = str(data.get("fw_minimum", ""))

    report = "\n".join([
        f"Port: {data.get('port')} @ {data.get('baud')} baud",
        f"Firmware: {firmware}",
        f"Internal trigger needs >= {minimum}"
        if minimum else "",
        f"Mode: {state}",
        f"Raw reply: {mode_raw[:120]}" if mode_raw else "",
    ])

    log(report.replace("\n", " | "))

    notify("OPS243 checked. See Hardware for details.",
              type="positive", timeout=3)

    ops_result_label.set_text(report)

# ============================================================
# Battery check
# ============================================================
#
# Detects a Geekworm-style UPS (X1202/X1206: MAX17043 fuel gauge
# at I2C 0x36 + GPIO6 AC-detect) through the same OpenFlight
# power reader the --battery flag uses. Read-only probe.

BATTERY_CHECK_SCRIPT = r'''
import json
import sys

try:
    from openflight.power.factory import create_power_reader
except Exception as error:
    print(json.dumps(
        {"ok": False, "available": False,
         "error": f"power module unavailable: {error}"}))
    raise SystemExit(0)

provider = sys.argv[1] if len(sys.argv) > 1 else "geekworm"

result = {"ok": False, "provider": provider,
          "available": False}

reader = None

try:
    reader = create_power_reader(provider)
    sample = reader.read()

    result = {
        "ok": True,
        "available": True,
        "provider": provider,
        "battery_percent": round(sample.battery_percent, 1),
        "battery_voltage_v": round(sample.battery_voltage_v, 3),
        "external_power": sample.external_power,
    }

except Exception as error:
    result["error"] = str(error)

finally:
    try:
        if reader is not None:
            reader.close()

    except Exception:
        pass

print(json.dumps(result))
'''

async def run_battery_check():
    """Probe for a Geekworm UPS via OpenFlight's power reader."""

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(server_python)

    if python is None:
        notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    provider = "geekworm"

    log(f"Checking for battery ({provider} provider)...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                BATTERY_CHECK_SCRIPT,
                provider,
            ],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        log("Battery check timed out.")

        notify(
            "Battery check timed out.",
            type="warning",
        )
        return

    data = _parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"Battery check failed: {detail}")

        notify("Battery check failed.", type="warning")
        return

    if data.get("ok"):
        percent = data.get("battery_percent")
        voltage = data.get("battery_voltage_v")

        if data.get("external_power"):
            power_text = "external power: plugged in"
        else:
            power_text = "external power: on battery"

        report = (
            f"Battery detected: {percent}% @ {voltage}V "
            f"({power_text})"
        )

        notify(
            f"Battery: {percent}% @ {voltage}V",
            type="positive",
            timeout=3,
        )

    else:
        error = str(data.get("error", "no response"))

        report = f"Battery not detected: {error}"

        log(f"Battery check: {report}")

        notify(
            "No battery detected.",
            type="info",
            timeout=3,
        )

    log(report)

    battery_result_label.set_text(report)

# ============================================================
# Camera driver check
# ============================================================
#
# OpenFlight uses a patched ov9282 kernel module (the high-speed
# OV9281 driver, installed by scripts/setup/install_ov9281_high
# _speed_driver.sh). The stock module backup left beside it is
# the install marker; /sys/module reports what is loaded; and
# libcamera enumeration shows the sensor the kernel bound.

CAMERA_CHECK_SCRIPT = r'''
import json
import os
import platform
import subprocess
import sys

result = {"ok": True, "platform": platform.system()}

if platform.system() != "Linux":
    result["ok"] = False
    result["error"] = "only meaningful on the Raspberry Pi"
    print(json.dumps(result))
    raise SystemExit(0)

kernel = platform.release()

try:
    module_path = subprocess.run(
        ["modinfo", "-n", "ov9282"],
        capture_output=True, text=True, timeout=10,
    ).stdout.strip()
except Exception:
    module_path = ""

module_exists = bool(module_path) and os.path.isfile(module_path)

stock_backup = (
    f"{module_path}.openflight-stock-{kernel}"
    if module_exists
    else ""
)

result = {
    "ok": True,
    "kernel": kernel,
    "module": module_path,
    "module_found": module_exists,
    "stock_backup": bool(stock_backup) and os.path.isfile(stock_backup),
    "loaded": os.path.isdir("/sys/module/ov9282"),
}

# Camera enumeration: rpicam-hello --list-cameras is the
# Raspberry Pi's own listing tool (no Python bindings needed).
import re

cameras = []

try:
    hello = subprocess.run(
        ["rpicam-hello", "--list-cameras"],
        capture_output=True, text=True, timeout=20,
    )

    if hello.returncode != 0:
        hello = subprocess.run(
            ["libcamera-hello", "--list-cameras"],
            capture_output=True, text=True, timeout=20,
        )

    for line in (hello.stdout or "").splitlines():
        match = re.match(r"\s*(\d+)\s*:\s*(\w+)", line)

        if match:
            cameras.append({
                "id": match.group(1),
                "model": match.group(2),
                "location": line.strip()[:90],
            })

except Exception as error:
    result["rpicam_error"] = str(error)

result["cameras"] = cameras

# Secondary probe via picamera2, mirroring OpenFlight's
# ensure_picamera2_import_path (dist-packages append), for the
# extra detail the Python stack can add.
try:
    if "/usr/lib/python3/dist-packages" not in sys.path:
        sys.path.append("/usr/lib/python3/dist-packages")

    # picamera2's own import fix needs its package dir first.
    import picamera2

    sys.path.append(
        os.path.dirname(os.path.dirname(picamera2.__file__))
    )

    from picamera2 import Picamera2

    for camera in Picamera2.global_camera_info()[:4]:
        entry = {
            "model": str(camera.get("Model", "?")),
            "id": str(camera.get("Id", "?")),
            "location": str(camera.get("Location", "?")),
        }

        if entry not in cameras:
            cameras.append(entry)

except Exception as error:
    result["picamera_error"] = str(error)

print(json.dumps(result))
'''

# ============================================================
# IWR6843 connectivity check
# ============================================================
#
# Uses the same detection handshake as the production driver:
# open each candidate serial port DTR/RTS-safe, send `help`,
# and look for `sensorStart` (the mmWave CLI banner) in the
# reply. Read-only; every port is closed again afterwards.

IWR_CHECK_SCRIPT = r'''
import json
import sys
import time

try:
    from openflight.iwr6843.driver import IWR6843Radar, open_port
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

result = {"ok": True, "detected": False, "port": None}

try:
    port = IWR6843Radar.detect_port()

    explicit = sys.argv[1] if len(sys.argv) > 1 else ""

    if not port and explicit:
        ser = None

        try:
            ser = open_port(explicit)
            ser.reset_input_buffer()
            ser.write(b"help\n")

            reply = b""
            deadline = time.time() + 1.5

            while time.time() < deadline and b"sensorStart" not in reply:
                reply += ser.read(512)

            if b"sensorStart" in reply:
                port = explicit

        finally:
            if ser is not None:
                ser.close()

    result["port"] = port
    result["detected"] = bool(port)

except Exception as error:
    result = {"ok": False, "detected": False, "error": str(error)}

print(json.dumps(result))
'''

async def run_iwr_check():
    """Check whether an IWR6843 answers the mmWave CLI handshake."""

    if not is_installed():
        ui.notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(server_python)

    if python is None:
        ui.notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    # Passing the OPS port would send `help` into the radar's
    # CLI port only; the IWR lives on its own USB/UART. Auto
    # detection scans the ttyUSB family, matching production.
    log("Checking for IWR6843...")

    data = await _run_hw_check(IWR_CHECK_SCRIPT, [], 30)

    if data is None:
        log("IWR check failed (timeout or driver missing).")

        ui.notify(
            "IWR check failed. See logs.",
            type="warning",
        )
        return

    if not data.get("ok"):
        error = str(data.get("error", "unknown"))

        log(f"IWR check error: {error}")

        ui.notify(
            f"IWR check: {error[:100]}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    if data.get("detected"):
        report = f"IWR6843 detected on {data.get('port')}"

        ui.notify(
            "IWR6843 found.",
            type="positive",
            timeout=3,
        )
    else:
        report = "IWR6843 not detected (no CLI reply on ttyUSB*)"

        ui.notify(
            "IWR6843 not detected.",
            type="info",
            timeout=3,
        )

    log(report)

    iwr_result_label.set_text(report)

async def run_camera_check():
    """Check the OV9281/OV9282 kernel driver and sensor binding."""

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(server_python)

    if python is None:
        notify(
            "OpenFlight venv not found. Run setup first.",
            type="negative",
        )
        return

    log("Checking camera driver...")

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(python),
                "-I",
                "-c",
                CAMERA_CHECK_SCRIPT,
            ],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        log("Camera check timed out.")

        notify(
            "Camera check timed out.",
            type="warning",
        )
        return

    data = _parse_ops_check_output(result.stdout)

    if data is None:
        detail = (result.stdout or "").strip()[:160]

        log(f"Camera check failed: {detail}")

        notify(
            "Camera check failed.",
            type="warning",
        )
        return

    if not data.get("ok"):
        notify(
            f"Camera check: {str(data.get('error'))[:80]}",
            type="warning",
        )
        return

    if data.get("stock_backup"):
        if data.get("loaded"):
            state = (
                "OpenFlight high-speed driver installed and "
                "loaded for the running kernel"
            )
        else:
            state = (
                "High-speed driver installed but NOT loaded "
                "- reboot to switch over"
            )
    elif data.get("module_found"):
        state = "Stock OV9282 module (high-speed patch not applied)"
    else:
        state = "ov9282 module not found"

    cameras = data.get("cameras") or []

    if cameras:
        camera_text = ", ".join(
            f"{item['model']} (id {item['id']})"
            for item in cameras
        )
    else:
        camera_text = "none detected"

    report = "\n".join(filter(None, [
        f"Driver: {state}",
        f"Camera(s): {camera_text}",
        f"Kernel: {data.get('kernel')}"
        if data.get("kernel") else "",
        str(data.get("picamera_error", ""))[:120],
    ]))

    log(report.replace("\n", " | "))

    ok = bool(cameras) and data.get("stock_backup") and data.get("loaded")

    if ok:
        notify(
            "Camera driver OK.",
            type="positive",
            timeout=3,
        )
    else:
        notify(
            "Camera driver needs attention. See details.",
            type="warning",
            timeout=4,
        )

    camera_result_label.set_text(report)


async def reset_camera_exposure():
    """Delete the per-camera exposure override file.

    The OpenFlight UI writes camera-exposure.json under the user's
    config directory; removing it forces the defaults to be used.
    """

    path = Path.home() / ".config" / "openflight" / "camera-exposure.json"

    try:
        path.unlink(missing_ok=True)
        log(f"Removed {path}")
        notify("Camera exposure config removed.", type="positive")
    except Exception as e:
        log(f"Failed to remove {path}: {e}")
        notify(f"Could not delete config: {e}", type="negative")


# ============================================================
# Command execution
# ============================================================

def child_environment(**overrides):
    """Environment for child processes, scrubbed of PyInstaller paths.

    A frozen onefile binary prefixes LD_LIBRARY_PATH and PATH with its
    extraction directory (/tmp/_MEIxxxx, carrying build-machine copies
    of libgcc_s etc.). Children inherit them and system binaries then
    resolve against the older bundled libraries — Pi OS chromium, for
    example, aborts with "libgcc_s.so.1: version 'GCC_14.0' not found"
    when the manager's START launches the kiosk. Strip every _MEI/pyi-
    path component, plus the manager's own venv, so children launch
    exactly as they would from source.
    """

    env = {}

    for key, value in os.environ.items():
        if key.startswith("VIRTUAL_ENV"):
            continue

        if "_MEI" in value or "pyi-" in value:
            parts = [
                part
                for part in value.split(os.pathsep)
                if part and "_MEI" not in part
                and "pyi-" not in part
            ]

            if not parts:
                continue

            value = os.pathsep.join(parts)

        env[key] = value

    env.update(overrides)

    return env

async def run_command(command, cwd=None, timeout=300):
    """Execute a command asynchronously."""

    command = [str(arg) for arg in command]

    log("$ " + " ".join(command))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            command,
            cwd=cwd or ROOT,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )

        output = result.stdout or ""

        for line in output.splitlines():
            log(line)

        if result.returncode != 0:
            log(f"Command failed: exit code {result.returncode}")

        return result.returncode == 0, output.splitlines()

    except subprocess.TimeoutExpired:
        log("Command timed out.")
        return False, []

    except Exception as error:
        log(f"Command error: {error}")
        return False, []

# ============================================================
# OpenFlight detection
# ============================================================

def is_installed():
    return (SOURCE / ".git").is_dir()

def is_running():
    return process is not None and process.poll() is None

# ============================================================
# Serial port detection
# ============================================================

def list_serial_ports():
    """Available serial ports as {device: label}.

    pyserial enumerates USB/PCI-attached ports; on single-board
    computers the on-board UART nodes (the Pi's /dev/ttyAMA0,
    /dev/serial0 alias, ttyAMA* and friends) are not bus devices,
    so common /dev nodes are scanned as well.
    """

    ports = {}

    try:
        from serial.tools import list_ports

        for port in sorted(
            list_ports.comports(),
            key=lambda item: item.device,
        ):
            extras = [
                item
                for item in (port.description, port.manufacturer)
                if item and item != port.device
            ]

            label = port.device

            if extras:
                label += f" ({'; '.join(extras)})"

            ports[port.device] = label

    except ImportError:
        log("pyserial unavailable; scanning /dev nodes only.")

    if os.name != "nt":
        import glob

        patterns = (
            "/dev/serial/by-id/*",
            "/dev/serial0",
            "/dev/serial1",
            "/dev/ttyAMA*",
            "/dev/ttyACM*",
            "/dev/ttyUSB*",
        )

        for pattern in patterns:
            for path in glob.glob(pattern):
                if path in ports:
                    continue

                label = path

                if "/serial/by-id/" in path:
                    label += " (USB by-id alias)"

                ports[path] = label

    def sort_key(device):
        name = device.lower()

        if "ttyS" in name and "ttySAC" not in name:
            return 2, name

        if any(part in name for part in (
            "acm", "usb", "ama", "serial",
        )):
            return 0, name

        return 1, name

    return dict(sorted(ports.items(), key=lambda kv: sort_key(kv[0])))

# ============================================================
# Git information
# ============================================================

def git_info():
    """Get the actual installed Git version."""

    info = {
        "installed": False,
        "branch": "Not installed",
        "commit": "",
        "short_commit": "",
        "tag": "None",
        "date": "",
        "subject": "",
        "modified": False,
        "status": "Not installed",
    }

    if not is_installed():
        return info

    def git(*args):
        result = subprocess.run(
            ["git", *args],
            cwd=SOURCE,
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

        return result.stdout.strip()

    try:
        info["installed"] = True

        info["branch"] = (
            git("branch", "--show-current")
            or "Detached HEAD"
        )

        info["commit"] = git(
            "rev-parse", "HEAD"
        )

        info["short_commit"] = git(
            "rev-parse", "--short", "HEAD"
        )

        info["date"] = git(
            "show", "-s", "--format=%cI", "HEAD"
        )

        info["subject"] = git(
            "show", "-s", "--format=%s", "HEAD"
        )

        try:
            info["tag"] = git(
                "describe",
                "--tags",
                "--exact-match",
                "HEAD",
            )
        except Exception:
            info["tag"] = "No matching tag"

        info["modified"] = bool(
            git("status", "--porcelain")
        )

        info["status"] = (
            "Modified"
            if info["modified"]
            else "Clean"
        )

    except Exception as error:
        info["branch"] = f"Git error: {error}"
        info["status"] = "Unable to read Git information"

    return info

# ============================================================
# Version UI
# ============================================================

def create_version_panel():
    """Create a persistent version display."""

    widgets = {}

    ui.separator()

    ui.label("INSTALLED VERSION").classes(
        "of-section text-subtitle1 font-bold"
    )

    widgets["branch"] = ui.label("Branch: Checking...")
    widgets["commit"] = ui.label("Commit: Checking...")
    widgets["tag"] = ui.label("Tag: Checking...")
    widgets["date"] = ui.label("Commit date: Checking...")
    widgets["status"] = ui.label("Working tree: Checking...")

    # Upstream freshness: text is set by check_openflight_update()
    # and deliberately left out of update_version_panel's sweep.
    widgets["update"] = ui.label("").classes(
        "text-caption text-warning"
    )

    with ui.expansion("Full Git information").classes("w-full"):
        widgets["full_commit"] = ui.label("")
        widgets["subject"] = ui.label("")

    ui.separator()

    return widgets

def update_version_panel(widgets, info=None):
    """Update existing version labels without rebuilding UI."""

    if info is None:
        info = git_info()

    updates = {}

    if not info["installed"]:
        updates = {
            "branch": "OpenFlight is not installed.",
            "commit": "",
            "tag": "",
            "date": "",
            "status": "",
            "full_commit": "",
            "subject": "",
        }

    else:
        formatted_date = info["date"]

        try:
            formatted_date = datetime.fromisoformat(
                info["date"]
            ).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

        updates = {
            "branch": f"Branch: {info['branch']}",
            "commit": f"Commit: {info['short_commit']}",
            "tag": f"Tag: {info['tag']}",
            "date": f"Commit date: {formatted_date}",
            "status": f"Working tree: {info['status']}",
            "full_commit": f"Full commit SHA: {info['commit']}",
            "subject": f"Commit message: {info['subject']}",
        }

    for name, text in updates.items():
        label = widgets.get(name)

        if label is not None:
            _safe_set(label, text)

# ============================================================
# Dashboard
# ============================================================

def refresh_status():
    """Refresh the dashboard version footer, the Install tab's
    version panel and the configuration summary."""

    info = git_info()

    version_text = (
        f"manager {APP_VERSION} (build {APP_STAMP})"
        if APP_VERSION else f"manager build {APP_STAMP}"
    )

    if update_channel() == "beta":
        version_text += " · beta channel"

    if info["installed"]:
        line = (
            f"{info['branch']} @ {info['short_commit']}"
            f" — {version_text}"
        )
    else:
        line = f"Not installed — {version_text}"

    if install_version_widgets:
        update_version_panel(install_version_widgets, info)

    if dashboard_footer.get("line") is not None:
        _safe_set(dashboard_footer["line"], line)

    # Only refresh while the app's event loop is running; at
    # import time the UI is still being built and no labels
    # exist to update yet.
    if core.loop is not None:
        update_config_summary()

# Dashboard widgets: the profile card and the settings tiles.
dash_widgets = {}

# Filled by build_ui: lets a dashboard tile open its Settings section.
settings_nav = {}

def _fmt_num(value):
    """12.0 -> 12, 17.1 -> 17.1 for compact tile text."""

    try:
        number = float(value)

    except (TypeError, ValueError):
        return str(value)

    return str(int(number)) if number.is_integer() else f"{number:g}"

def _active_flag_count(flag_values):
    count = 0

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, _kind, _hint, _choices in entries:
            if flag_values.get(key) not in (None, "", False):
                count += 1

    return count

# (tile key, title, Settings section it opens)
DASH_TILES = (
    ("trigger", "Trigger", "OPS243"),
    ("ops", "OPS243", "OPS243"),
    ("iwr", "IWR6843", "IWR6843"),
    ("camera", "Camera", "Camera"),
    ("ballistics", "Ballistics", "Advanced"),
    ("ble", "Bluetooth LE", "OPS243"),
    ("session", "Session", "Advanced"),
    ("mock", "Mock mode", "OPS243"),
    ("flags", "Launch flags", "Advanced"),
)

def _open_settings_section(section):
    tabs = settings_nav.get("tabs")
    rail = settings_nav.get("rail")

    if tabs is None or rail is None:
        return

    if section == "Trigger-IWR":
        section = "IWR6843"

    tabs.set_value(settings_nav.get("settings_tab"))
    rail.set_value(section)

def _known_session_locations():
    """Locations seen in past session logs, newest first, plus presets."""

    root = sessions_viewer.sessions_root(
        (settings.get("flags") or {}).get("log_dir")
    )

    seen = []

    try:
        logs = sorted(
            root.glob("session_*.jsonl"),
            key=lambda path: path.name,
            reverse=True,
        )

        for path in logs[:200]:
            parts = path.stem.split("_", 3)

            if len(parts) == 4 and parts[3] and parts[3] not in seen:
                seen.append(parts[3])

    except OSError:
        pass

    for preset in ("range", "course", "home"):
        if preset not in seen:
            seen.append(preset)

    return seen[:8]

def _set_session_location(value):
    flags = settings.setdefault("flags", {})
    flags["session_location"] = value
    save_settings()
    _apply_settings_to_widgets()
    update_config_summary()
    log(f"Session location set to {value or 'default'} from the Dashboard.")

async def open_session_location_dialog():
    """Change --session-location without leaving the Dashboard."""

    import re

    current = str(
        (settings.get("flags") or {}).get("session_location") or ""
    )

    # Pinned to the top so the on-screen keyboard leaves it visible.
    dialog = ui.dialog().props("position=top")

    with dialog, ui.card().classes("of-loc-card"):
        ui.label("Session location").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Used for log and capture names from the next start."
        ).classes("text-caption opacity-60")

        with ui.row().classes("w-full gap-2"):
            for name in _known_session_locations():
                ui.button(
                    name,
                    icon="check" if name == current else None,
                    on_click=lambda _e, n=name: dialog.submit(n),
                ).props(
                    "no-caps " + ("" if name == current else "outline")
                ).classes("of-loc-chip")

        with ui.row().classes("w-full no-wrap items-center"):
            entry = ui.input(
                "Or type a new location", value=current,
            ).classes("flex-grow")

            def submit_typed():
                dialog.submit(("typed", (entry.value or "").strip()))

            entry.on("keydown.enter", lambda _e: submit_typed())

            ui.button(
                "SAVE",
                icon="check",
                on_click=submit_typed,
            ).classes("of-md-btn")

            ui.button(
                icon="close",
                on_click=lambda: dialog.submit(None),
            ).props("flat round").tooltip("Cancel")

    result = await dialog

    if result is None:
        return

    value = result[1] if isinstance(result, tuple) else result

    if value and not re.fullmatch(r"[\w\-]{1,40}", value):
        notify(
            "Location: letters, numbers, dashes or underscores only.",
            type="warning",
        )
        return

    if value == current:
        return

    _set_session_location(value)

    notify(
        f"Session location: {value or 'default (range)'}",
        type="positive",
        timeout=3,
    )

def create_config_summary():
    """Build the Dashboard settings tiles.

    Plain labels updated via set_text: cross-task safe, unlike
    refreshable views which depend on their creation slot.
    """

    with ui.element("div").classes("of-dash-tiles w-full"):
        for key, title, section in DASH_TILES:
            tile = ui.element("div").classes("of-dash-tile")

            with tile:
                ui.label(title).classes("of-dash-tile-title")
                value = ui.label("").classes("of-dash-tile-value")
                sub = ui.label("").classes("of-dash-tile-sub")

            if key == "session":
                tile.on("click", open_session_location_dialog)

            else:
                tile.on(
                    "click",
                    lambda _e, key=key, section=section: _open_settings_section(
                        dash_widgets.get(f"{key}_section", section)
                    ),
                )

            dash_widgets[f"{key}_tile"] = tile
            dash_widgets[f"{key}_value"] = value
            dash_widgets[f"{key}_sub"] = sub

    with ui.expansion(
        "Enabled launch flags", icon="terminal",
    ).classes("w-full of-dash-flags") as flags_expansion:
        dash_widgets["flags_list"] = ui.label("").classes(
            "of-dash-flag-list"
        )

    dash_widgets["flags_expansion"] = flags_expansion

    update_config_summary()

def _dash_tile_values():
    """{tile key: (value, sub, on)} from the current settings."""

    f = settings.get("flags") or {}

    def flag(key):
        value = f.get(key)
        return None if value in (None, "") else value

    tiles = {}

    if f.get("iwr6843_self_trigger"):
        parts = []

        if flag("iwr6843_ball_detector"):
            parts.append(str(f["iwr6843_ball_detector"]))

        if flag("iwr6843_setup_poll_s") is not None:
            parts.append(f"poll {_fmt_num(f['iwr6843_setup_poll_s'])} s")

        tiles["trigger"] = (
            "IWR self-trigger", " · ".join(parts) or "IWR6843", True
        )
        dash_widgets["trigger_section"] = "IWR6843"

    else:
        parts = []

        if flag("trigger_threshold") is not None:
            parts.append(f"threshold {_fmt_num(f['trigger_threshold'])}")

        if flag("sound_pre_trigger") is not None:
            parts.append(f"pre {_fmt_num(f['sound_pre_trigger'])}")

        tiles["trigger"] = (
            str(settings.get("trigger") or "hardware").capitalize(),
            " · ".join(parts) or "OPS243",
            True,
        )
        dash_widgets["trigger_section"] = "OPS243"

    ops_parts = []

    if flag("ops_baud") is not None:
        ops_parts.append(f"{_fmt_num(f['ops_baud'])} baud")

    if flag("sample_rate") is not None:
        ops_parts.append(f"{_fmt_num(f['sample_rate'])} Hz")

    tiles["ops"] = (
        settings.get("ops_port") or "Auto detect",
        " · ".join(ops_parts) or "serial port",
        True,
    )

    if settings.get("iwr6843"):
        iwr_parts = [flag("iwr6843_port") or "auto port"]

        if flag("iwr6843_config"):
            iwr_parts.append(Path(str(f["iwr6843_config"])).stem)

        tiles["iwr"] = ("Enabled", " · ".join(iwr_parts), True)

    else:
        tiles["iwr"] = ("Off", "angle radar not used", False)

    if f.get("camera_capture"):
        size = ""

        if flag("camera_capture_width") and flag("camera_capture_height"):
            size = (
                f"{_fmt_num(f['camera_capture_width'])}×"
                f"{_fmt_num(f['camera_capture_height'])}"
            )

        fps = flag("camera_capture_fps")

        tiles["camera"] = (
            f"{_fmt_num(fps)} fps" if fps is not None else "On",
            size or "capture on",
            True,
        )

    else:
        tiles["camera"] = ("Off", "no shot capture", False)

    model = f.get("ballistics_model")

    if model == "legacy":
        tiles["ballistics"] = ("Legacy", "carry table", True)

    else:
        tiles["ballistics"] = (
            "Physics",
            "calculated spin" if f.get("calculated_spin") else "carry model",
            True,
        )

    tiles["ble"] = (
        ("On", "mobile app", True)
        if settings.get("ble")
        else ("Off", "no app link", False)
    )

    if f.get("no_logging"):
        tiles["session"] = ("Not logged", "--no-logging", False)

    else:
        tiles["session"] = (
            str(flag("session_location") or "range"),
            str(flag("log_dir") or "~/openflight_sessions"),
            True,
        )

    tiles["mock"] = (
        ("On", "no radar hardware", True)
        if settings.get("mock")
        else ("Off", "real hardware", False)
    )

    count = _active_flag_count(f)
    extra = (settings.get("extra_args") or "").strip()

    tiles["flags"] = (
        f"{count} set",
        f"+ {extra}" if extra else "no extra args",
        True,
    )

    return tiles

def launch_flag_lines():
    """The launch arguments, one flag (with its value) per line."""

    try:
        args = build_command()[2:]

    except ValueError as error:
        return [f"(extra args could not be parsed: {error})"]

    lines = []

    for arg in args:
        if arg.startswith("-") or not lines:
            lines.append(arg)

        else:
            lines[-1] += f" {shlex.quote(arg)}"

    return lines

def update_config_summary():
    """Refresh the Dashboard profile card and settings tiles."""

    if not dash_widgets:
        return

    flag_lines = launch_flag_lines()

    _safe_set(dash_widgets.get("flags_list"), "\n".join(flag_lines) or "None")

    expansion = dash_widgets.get("flags_expansion")

    if expansion is not None:
        try:
            expansion.props(
                f'caption="{len(flag_lines)} passed to start-kiosk.sh"'
            )

        except Exception:
            pass

    for key, (value, sub, on) in _dash_tile_values().items():
        _safe_set(dash_widgets.get(f"{key}_value"), value)
        _safe_set(dash_widgets.get(f"{key}_sub"), sub)

        tile = dash_widgets.get(f"{key}_tile")

        if tile is not None:
            try:
                if on:
                    tile.classes(remove="of-dash-off")
                else:
                    tile.classes(add="of-dash-off")

            except Exception:
                pass

    name, state = active_profile_state()

    _safe_set(dash_widgets.get("profile_name"), name or "No profile")

    badge = dash_widgets.get("profile_badge")

    if badge is not None:
        text, css = {
            "none": ("Custom", "of-badge-off"),
            "saved": ("Saved", "of-badge-ok"),
            "edited": ("Edited", "of-badge-mod"),
            "missing": ("Deleted", "of-badge-off"),
        }[state]

        _safe_set(badge, text)

        try:
            badge.classes(
                replace=f"of-badge {css}"
            )

        except Exception:
            pass

    running = is_running()

    status = "OpenFlight running" if running else "OpenFlight stopped"

    if settings.get("branch"):
        status += f" · {settings['branch']}"

    _safe_set(dash_widgets.get("status"), status)

    dot = dash_widgets.get("status_dot")

    if dot is not None:
        try:
            dot.classes(
                replace="of-dot " + ("of-dot-on" if running else "of-dot-off")
            )

        except Exception:
            pass

# ============================================================
# Camera driver install (elevated)
# ============================================================
#
# OpenFlight's install_ov9281_high_speed_driver.sh runs as the normal
# user and calls `sudo` for each privileged step. It must not run as
# root (it builds under $HOME and adds $USER to the video group), so
# the manager asks for the user's password once, checks it, and hands
# it to those sudo calls through SUDO_ASKPASS. The password lives in a
# 0600 file inside a private temp folder for the length of the install
# only, and is never logged or saved.

def camera_driver_script():
    return SOURCE / "scripts" / "setup" / "install_ov9281_high_speed_driver.sh"

def camera_driver_installed():
    """True when the high-speed driver is installed for this kernel.

    The installer keeps the stock module beside the installed one as
    <module>.openflight-stock-<kernel>; that backup is its marker.
    """

    modinfo = shutil.which("modinfo") or "/sbin/modinfo"

    try:
        release = os.uname().release
        result = subprocess.run(
            [modinfo, "-n", "ov9282"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )

    except (OSError, AttributeError, subprocess.TimeoutExpired):
        return False

    module = (result.stdout or "").strip()

    if result.returncode != 0 or not module:
        return False

    return Path(f"{module}.openflight-stock-{release}").exists()

def _sudo_path():
    return shutil.which("sudo") or "/usr/bin/sudo"

def _sudo_passwordless():
    try:
        result = subprocess.run(
            [_sudo_path(), "-n", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return result.returncode == 0

    except (OSError, subprocess.TimeoutExpired):
        return False

def _sudo_password_valid(password):
    try:
        result = subprocess.run(
            [_sudo_path(), "-S", "-k", "-p", "", "true"],
            input=password + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return result.returncode == 0

    except (OSError, subprocess.TimeoutExpired):
        return False

def _make_askpass_env(password):
    """(env, temp dir) that answer every `sudo` with the password."""

    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="of-sudo-"))
    os.chmod(folder, 0o700)

    secret = folder / "secret"
    descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    with os.fdopen(descriptor, "w") as handle:
        handle.write(password + "\n")

    askpass = folder / "askpass"
    askpass.write_text(f"#!/bin/sh\nexec cat {shlex.quote(str(secret))}\n")
    os.chmod(askpass, 0o700)

    # The script calls plain `sudo`; this shim adds -A so sudo asks
    # the helper instead of a terminal that does not exist here.
    shim = folder / "sudo"
    shim.write_text(f"#!/bin/sh\nexec {shlex.quote(_sudo_path())} -A \"$@\"\n")
    os.chmod(shim, 0o700)

    env = child_environment()
    env["SUDO_ASKPASS"] = str(askpass)
    env["PATH"] = f"{folder}{os.pathsep}{env.get('PATH', os.defpath)}"
    env["DEBIAN_FRONTEND"] = "noninteractive"

    return env, folder

async def offer_reboot(title, text):
    """Ask to reboot now; True if a reboot was started."""

    done = ui.dialog()

    with done, ui.card().classes("of-loc-card"):
        ui.label(title).classes("of-section text-subtitle1 font-bold")

        ui.label(text).classes("text-caption opacity-60")

        with ui.row().classes("w-full no-wrap"):
            ui.button(
                "LATER",
                on_click=lambda: done.submit(False),
            ).props("flat").classes("of-md-btn flex-grow")

            ui.button(
                "REBOOT NOW",
                icon="restart_alt",
                on_click=lambda: done.submit(True),
            ).classes("of-md-btn flex-grow")

    if await done is not True:
        return False

    log(f"Rebooting: {title}.")

    return await power_action("reboot")

async def power_action(kind):
    """Reboot or power off the Pi ("reboot" / "poweroff").

    systemctl works for the desktop user through polkit on Raspberry
    Pi OS; otherwise sudo, asking for the password when it needs one.
    """

    verb = "reboot" if kind == "reboot" else "shut down"

    if is_running():
        log(f"OpenFlight is running; it stops with the {verb}.")

    log(f"Power: {kind} requested from the Manager.")

    ok, _ = await run_command(["systemctl", kind], timeout=30)

    if ok:
        return True

    if not shutil.which("sudo"):
        notify(f"Could not {verb} from here. Do it manually.", type="warning")
        return False

    if await asyncio.to_thread(_sudo_passwordless):
        ok, _ = await run_command(
            [_sudo_path(), "-n", "systemctl", kind], timeout=30,
        )

    else:
        password = await _ask_sudo_password(f"To {verb} the Pi needs sudo.")

        if password is None:
            return False

        def run_with_password():
            result = subprocess.run(
                [_sudo_path(), "-S", "-p", "", "systemctl", kind],
                input=password + "\n",
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=30,
            )
            return result.returncode == 0

        try:
            ok = await asyncio.to_thread(run_with_password)
        except (OSError, subprocess.TimeoutExpired):
            ok = False

        password = None

    if not ok:
        notify(f"Could not {verb} from here. Do it manually.", type="warning")

    return ok

# ============================================================
# Settings > System: Wi-Fi, screen brightness, system info
# ============================================================

def _run_quiet(command, timeout=30, input_text=None):
    """Run a command without logging its arguments (they can hold a
    Wi-Fi password). Returns (ok, output)."""

    try:
        result = subprocess.run(
            [str(part) for part in command],
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            timeout=timeout,
            env=child_environment(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)

    return result.returncode == 0, (result.stdout or "").strip()

async def run_as_root(command, why, timeout=60, input_text=None):
    """Run a short command with sudo, asking for the password only
    when sudo needs one. Returns (ok, output); ok is None if the
    password prompt was cancelled."""

    if not shutil.which("sudo"):
        return False, "sudo is not installed"

    if await asyncio.to_thread(_sudo_passwordless):
        return await asyncio.to_thread(
            _run_quiet, [_sudo_path(), "-n", *command], timeout, input_text,
        )

    password = await _ask_sudo_password(why)

    if password is None:
        return None, ""

    stdin = password + "\n" + (input_text or "")
    password = None

    return await asyncio.to_thread(
        _run_quiet, [_sudo_path(), "-S", "-p", "", *command], timeout, stdin,
    )

def _nmcli_fields(line):
    """Split one line of `nmcli -t` output (':' separated, '\\:'
    escaped)."""

    fields, current, escaped = [], "", False

    for char in line:
        if escaped:
            current += char
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append(current)
            current = ""
        else:
            current += char

    fields.append(current)
    return fields

def wifi_available():
    return shutil.which("nmcli") is not None

def wifi_status():
    """{'radio': bool, 'device': 'wlan0'|None, 'ssid': str|None,
    'state': str} from NetworkManager."""

    status = {"radio": False, "device": None, "ssid": None, "state": ""}

    if not wifi_available():
        return status

    ok, out = _run_quiet(["nmcli", "-t", "radio", "wifi"], 10)
    status["radio"] = ok and out.strip() == "enabled"

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"], 10,
    )

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 4 and fields[1] == "wifi":
            status["device"] = fields[0]
            status["state"] = fields[2]

            if fields[2] == "connected":
                status["ssid"] = _wifi_active_ssid() or fields[3]

            break

    return status

def _wifi_active_ssid():
    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi", "list",
         "--rescan", "no"], 10,
    )

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 2 and fields[0] == "yes":
            return fields[1]

    return None

def wifi_saved():
    """Names of the saved Wi-Fi connections."""

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"], 10,
    )

    names = set()

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) >= 2 and fields[1] == "802-11-wireless":
            names.add(fields[0])

    return names

def wifi_scan():
    """Visible networks, strongest first: [{'ssid', 'signal',
    'secure', 'active'}]."""

    ok, out = _run_quiet(
        ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
         "device", "wifi", "list", "--rescan", "yes"], 40,
    )

    networks = {}

    for line in out.splitlines() if ok else []:
        fields = _nmcli_fields(line)

        if len(fields) < 4 or not fields[1]:
            continue

        try:
            signal = int(fields[2])
        except ValueError:
            signal = 0

        entry = {
            "ssid": fields[1],
            "signal": signal,
            "secure": fields[3] not in ("", "--"),
            "active": fields[0] == "yes",
        }

        known = networks.get(entry["ssid"])

        if known is None or entry["signal"] > known["signal"] \
                or entry["active"]:
            entry["active"] = entry["active"] or bool(
                known and known["active"]
            )
            networks[entry["ssid"]] = entry

    return sorted(
        networks.values(), key=lambda n: (not n["active"], -n["signal"]),
    )

def _nm_denied(output):
    text = output.lower()
    return "not authorized" in text or "insufficient privileges" in text

async def wifi_connect(ssid, password=None, saved=False):
    """Join a network (a saved one by name). Returns (ok, message)."""

    if saved and not password:
        command = ["nmcli", "connection", "up", "id", ssid]
    else:
        command = ["nmcli", "device", "wifi", "connect", ssid]

        if password:
            command += ["password", password]

    log(f"Wi-Fi: connecting to {ssid}.")

    ok, out = await asyncio.to_thread(_run_quiet, command, 60)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(
            command, "Joining a Wi-Fi network needs sudo here.",
        )

    password = None
    command = None

    if ok is None:
        return False, "Cancelled."

    if ok:
        log(f"Wi-Fi: connected to {ssid}.")
        return True, f"Connected to {ssid}."

    log(f"Wi-Fi: could not connect to {ssid}: {out[-200:]}")

    if "secrets were required" in out.lower() or "password" in out.lower():
        return False, f"Wrong password for {ssid}?"

    return False, out.splitlines()[-1] if out else "Could not connect."

async def wifi_forget(ssid):
    command = ["nmcli", "connection", "delete", "id", ssid]
    ok, out = await asyncio.to_thread(_run_quiet, command, 20)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(command, "Forgetting a network needs sudo.")

    log(f"Wi-Fi: forget {ssid}: {'ok' if ok else out}")
    return bool(ok)

async def wifi_set_radio(on):
    command = ["nmcli", "radio", "wifi", "on" if on else "off"]
    ok, out = await asyncio.to_thread(_run_quiet, command, 20)

    if not ok and _nm_denied(out):
        ok, out = await run_as_root(command, "Turning Wi-Fi on or off needs sudo.")

    return bool(ok)

BACKLIGHT_ROOT = Path(
    os.environ.get("OF_BACKLIGHT_ROOT") or "/sys/class/backlight"
)

def _backlight_label(name):
    """A friendly name for a /sys/class/backlight device."""

    try:
        device = (BACKLIGHT_ROOT / name / "device").resolve().as_posix()
    except OSError:
        device = ""

    text = (name + " " + device).lower()

    if "rpi_backlight" in text or "-0045" in text or "dsi" in text:
        return "Raspberry Pi Touch Display"

    return f"Built-in display ({name})"

def list_screens():
    """Screens whose brightness can be set from here.

    Kernel backlights (the Pi Touch Displays and most DSI panels)
    first, then HDMI monitors that answer DDC/CI through ddcutil.
    [{'id', 'kind': 'backlight'|'ddc', 'label', 'value', 'max'}]
    """

    screens = []

    if BACKLIGHT_ROOT.is_dir():
        for entry in sorted(BACKLIGHT_ROOT.iterdir()):
            try:
                value = int((entry / "brightness").read_text().strip())
                top = int((entry / "max_brightness").read_text().strip())
            except (OSError, ValueError):
                continue

            if top <= 0:
                continue

            screens.append({
                "id": entry.name,
                "kind": "backlight",
                "label": _backlight_label(entry.name),
                "value": value,
                "max": top,
            })

    if shutil.which("ddcutil"):
        ok, out = _run_quiet(["ddcutil", "detect", "--brief"], 20)
        display, model = None, None

        for line in (out.splitlines() if ok else []) + ["Display end"]:
            line = line.strip()

            if line.startswith("Display ") or line.startswith("Invalid display"):
                if display:
                    screens.append(_ddc_screen(display, model))

                display, model = None, None

                if line.startswith("Display ") and line != "Display end":
                    display = line.split()[1]

            elif line.startswith("Monitor:") and display:
                parts = line.split(":", 1)[1].strip().split(":")
                model = parts[1] if len(parts) > 1 and parts[1] else None

    return [screen for screen in screens if screen]

def _ddc_screen(display, model):
    ok, out = _run_quiet(
        ["ddcutil", "--display", display, "getvcp", "10", "--brief"], 20,
    )

    # "VCP 10 C 50 100"
    parts = out.split() if ok else []

    if len(parts) < 5 or parts[0] != "VCP":
        return None

    try:
        value, top = int(parts[3]), int(parts[4])
    except ValueError:
        return None

    return {
        "id": display,
        "kind": "ddc",
        "label": f"HDMI monitor{' ' + model if model else ''}",
        "value": value,
        "max": top or 100,
    }

async def set_screen_brightness(screen, value):
    """Set one screen's brightness (0..max). Returns True on success."""

    value = max(0, min(int(value), int(screen["max"])))

    if screen["kind"] == "ddc":
        ok, out = await asyncio.to_thread(
            _run_quiet,
            ["ddcutil", "--display", screen["id"], "setvcp", "10", value],
            20,
        )
        return ok

    path = BACKLIGHT_ROOT / screen["id"] / "brightness"

    try:
        path.write_text(f"{value}\n")
        return True
    except OSError:
        pass

    ok, _ = await run_as_root(
        ["tee", str(path)],
        "Changing the screen brightness needs sudo on this Pi.",
        input_text=f"{value}\n",
    )
    return bool(ok)

def _read_first(path, default=""):
    try:
        return Path(path).read_text(errors="replace").strip("\x00\n ")
    except OSError:
        return default

def _human_bytes(count):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024

def system_info():
    """[(label, value, warning)] for the About this Pi panel."""

    rows = []

    model = _read_first("/proc/device-tree/model") or platform.machine()
    rows.append(("Model", model, False))

    pretty = ""
    for line in _read_first("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            pretty = line.split("=", 1)[1].strip('"')
    rows.append(("OS", pretty or platform.platform(), False))

    rows.append(("Hostname", socket.gethostname(), False))

    ok, out = _run_quiet(["hostname", "-I"], 5)
    addresses = [a for a in out.split() if ok and ":" not in a]
    rows.append(("IP address", ", ".join(addresses) or "not connected",
                 not addresses))

    temp = _read_first("/sys/class/thermal/thermal_zone0/temp")
    if temp.isdigit():
        celsius = int(temp) / 1000
        rows.append(("CPU temperature", f"{celsius:.1f} °C", celsius >= 80))

    if shutil.which("vcgencmd"):
        ok, out = _run_quiet(["vcgencmd", "get_throttled"], 5)
        if ok and "=" in out:
            try:
                flags = int(out.split("=", 1)[1], 16)
            except ValueError:
                flags = None

            if flags is not None:
                if flags & 0x1:
                    text, warn = "Under-voltage now: check the power supply", True
                elif flags & 0x4:
                    text, warn = "Throttled now (heat or power)", True
                elif flags & 0x50000:
                    text, warn = "Under-voltage or throttling since boot", True
                else:
                    text, warn = "OK", False
                rows.append(("Power supply", text, warn))

    try:
        usage = shutil.disk_usage(str(Path.home()))
        free_pct = usage.free / usage.total * 100 if usage.total else 0
        rows.append((
            "Storage free",
            f"{_human_bytes(usage.free)} of {_human_bytes(usage.total)}",
            free_pct < 10,
        ))
    except OSError:
        pass

    meminfo = {}
    for line in _read_first("/proc/meminfo").splitlines():
        key, _, rest = line.partition(":")
        if rest.strip().split():
            meminfo[key] = int(rest.strip().split()[0]) * 1024
    if "MemTotal" in meminfo and "MemAvailable" in meminfo:
        rows.append((
            "Memory free",
            f"{_human_bytes(meminfo['MemAvailable'])} of "
            f"{_human_bytes(meminfo['MemTotal'])}",
            False,
        ))

    uptime = _read_first("/proc/uptime").split()
    if uptime:
        seconds = int(float(uptime[0]))
        days, rest = divmod(seconds, 86400)
        hours, rest = divmod(rest, 3600)
        minutes = rest // 60
        text = (f"{days}d " if days else "") + f"{hours}h {minutes}m"
        rows.append(("Up for", text, False))

    return rows

async def run_privileged_script(title, command, note, why, sudo=True,
                                cwd=None):
    """Run an OpenFlight setup script that calls sudo itself.

    Asks for the password when sudo needs one (None if cancelled),
    streams the output to the log and a progress dialog, and returns
    (exit code or None, last output line, all output lines).
    """

    password = None

    if sudo and not await asyncio.to_thread(_sudo_passwordless):
        password = await _ask_sudo_password(why)

        if password is None:
            return None, "", []

    env, secret_dir = (
        _make_askpass_env(password) if password is not None
        else (child_environment(), None)
    )
    password = None

    progress = ui.dialog().props("persistent")

    with progress, ui.card().classes("of-loc-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.spinner("dots", size="lg")

            ui.label(title).classes("of-section text-subtitle1 font-bold")

        progress_line = ui.label("Starting...").classes(
            "text-caption of-footer"
        ).style("white-space: pre-wrap; width: 100%;")

        ui.label(note).classes("text-caption opacity-60")

    progress.open()

    log("$ " + shlex.join(str(part) for part in command))

    lines = []

    def run_script():
        proc = subprocess.Popen(
            [str(part) for part in command],
            cwd=cwd or SOURCE,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            bufsize=1,
        )

        for line in proc.stdout:
            line = line.rstrip()

            if line:
                log(line)
                lines.append(line)

        return proc.wait()

    shown = {"count": 0}

    def show_progress():
        if lines and len(lines) != shown["count"]:
            shown["count"] = len(lines)
            _safe_set(progress_line, lines[-1][:200])

    ticker = ui.timer(0.5, show_progress)

    try:
        code = await asyncio.to_thread(run_script)

    except Exception as error:
        log(f"{title} error: {error}")
        code = -1

    finally:
        if secret_dir is not None:
            shutil.rmtree(secret_dir, ignore_errors=True)

        ticker.active = False
        progress.close()

    return code, (lines[-1] if lines else ""), lines

async def _ask_sudo_password(why="This step needs sudo."):
    """Ask for the password until sudo accepts it; None if cancelled."""

    error = {"text": ""}

    while True:
        dialog = ui.dialog().props("persistent position=top")

        with dialog, ui.card().classes("of-loc-card"):
            ui.label("Administrator password").classes(
                "of-section text-subtitle1 font-bold"
            )

            ui.label(
                f"{why} Your password is used only for this step "
                "and is never saved."
            ).classes("text-caption opacity-60")

            with ui.row().classes("w-full no-wrap items-center"):
                field = ui.input(
                    "Password for " + (os.environ.get("USER") or "this user"),
                    password=True,
                    password_toggle_button=True,
                ).classes("flex-grow")

                ui.button(
                    "CONTINUE",
                    icon="lock_open",
                    on_click=lambda: dialog.submit(field.value or ""),
                ).classes("of-md-btn")

                ui.button(
                    icon="close",
                    on_click=lambda: dialog.submit(None),
                ).props("flat round").tooltip("Cancel")

            field.on("keydown.enter", lambda _e: dialog.submit(field.value or ""))

            if error["text"]:
                ui.label(error["text"]).classes("text-caption text-negative")

        password = await dialog

        if password is None:
            return None

        if password and await asyncio.to_thread(_sudo_password_valid, password):
            return password

        error["text"] = "That password was not accepted. Try again."

async def install_camera_driver(offer=True):
    """Build and install the high-speed OV9281 driver with sudo.

    True once installed. offer=False leaves the reboot to the caller
    (the setup wizard gates its next step on it).
    """

    if os.name == "nt" or not sys.platform.startswith("linux"):
        notify("The camera driver installs on the Raspberry Pi only.",
               type="warning")
        return

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    script = camera_driver_script()

    if not script.exists():
        notify(
            "Driver installer not found. Update OpenFlight first.",
            type="negative",
        )
        return

    if not shutil.which("sudo"):
        notify("sudo is not available on this system.", type="negative")
        return

    if await asyncio.to_thread(camera_driver_installed):
        again = ui.dialog()

        with again, ui.card().classes("of-loc-card"):
            ui.label("Camera driver already installed").classes(
                "of-section text-subtitle1 font-bold"
            )

            ui.label(
                "The high-speed driver is already installed for the "
                f"running kernel ({os.uname().release}). Reinstalling "
                "rebuilds it from the current OpenFlight checkout and "
                "takes 5-15 minutes."
            ).classes("text-caption opacity-60")

            with ui.row().classes("w-full no-wrap"):
                ui.button(
                    "CANCEL",
                    on_click=lambda: again.submit(False),
                ).props("flat").classes("of-md-btn flex-grow")

                ui.button(
                    "REINSTALL",
                    icon="refresh",
                    on_click=lambda: again.submit(True),
                ).classes("of-md-btn flex-grow")

        if await again is not True:
            return

    code, last_line, _lines = await run_privileged_script(
        "Installing the camera driver",
        [bash_executable(), str(script)],
        "Downloads the kernel source and builds the driver. This "
        "can take 5-15 minutes. Leave the rig on.",
        "Installing the camera driver needs sudo.",
    )

    if code is None:
        return

    if code != 0:
        log(f"Camera driver install failed: exit code {code}")

        notify(
            "Camera driver install failed: "
            + (last_line[:120] or f"exit code {code}")
            + ". Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    log("Camera driver installed. A reboot is needed.")

    if not offer:
        return True

    await offer_reboot(
        "Camera driver installed",
        "Reboot the Pi to load the new driver, then run "
        "CHECK CAMERA DRIVER.",
    )

    return True

# ============================================================
# Geekworm X1202/X1206 battery setup (elevated) + verify
# ============================================================
#
# Runs OpenFlight's scripts/battery/geekworm/setup.sh from the
# checkout as the normal user (it calls sudo itself), offers the
# reboot it asks for, then runs `setup.sh --verify` (no sudo) on the
# first Manager start after that reboot and shows the result.

PENDING_VERIFY_FILE = ROOT / "pending-verify.json"

def geekworm_script():
    return SOURCE / "scripts" / "battery" / "geekworm" / "setup.sh"

def _boot_time():
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass

    return None

def _report_dialog(title, lines, ok):
    report = ui.dialog()

    with report, ui.card().classes("of-import-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.icon(
                "check_circle" if ok else "error"
            ).classes("text-positive" if ok else "text-negative").style(
                "font-size: 28px"
            )

            ui.label(title).classes("of-section text-subtitle1 font-bold")

        with ui.scroll_area().classes("of-import-list"):
            ui.label("\n".join(lines[-200:]) or "No output.").classes(
                "of-dash-flag-list"
            )

        ui.button("OK", on_click=report.close).classes("of-md-btn w-full")

    report.open()

def _geekworm_ready():
    if not sys.platform.startswith("linux"):
        notify("The battery setup runs on the Raspberry Pi only.",
               type="warning")
        return False

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return False

    if not geekworm_script().exists():
        notify(
            "Battery setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return False

    return True

async def verify_geekworm_battery():
    """Run setup.sh --verify (read-only, no sudo) and show the result."""

    if not _geekworm_ready():
        return

    code, _last, lines = await run_privileged_script(
        "Verifying the battery setup",
        [bash_executable(), str(geekworm_script()), "--verify"],
        "Read-only checks of the boot settings, EEPROM, kernel modules "
        "and battery readings.",
        "",
        sudo=False,
    )

    if code is None:
        return

    ok = code == 0

    log("Battery setup verify: " + ("passed" if ok else f"failed ({code})"))

    _report_dialog(
        "Battery setup verified" if ok else "Battery verify found problems",
        lines,
        ok,
    )

async def setup_geekworm_battery(offer=True):
    """Run the Geekworm battery setup with sudo, then offer a reboot.

    Returns "reboot" when the setup needs one, True when it already
    verified, None otherwise. offer=False leaves the reboot to the
    caller.
    """

    if not _geekworm_ready():
        return

    code, last_line, lines = await run_privileged_script(
        "Setting up the Geekworm battery",
        [bash_executable(), str(geekworm_script())],
        "Configures I2C, the X120x overlay and the Pi 5 EEPROM power "
        "settings. Takes a minute or two.",
        "The battery setup needs sudo.",
    )

    if code is None:
        return

    if code != 0:
        log(f"Battery setup failed: exit code {code}")

        _report_dialog("Battery setup failed", lines, False)
        return

    if any("reboot required" in line.lower() for line in lines):
        try:
            write_json_atomic(
                PENDING_VERIFY_FILE,
                {"verify": "geekworm", "at": time.time()},
                indent=None, backup=False,
            )
        except OSError as error:
            log(f"Could not remember the post-reboot verify: {error}")

        if not offer:
            return "reboot"

        await offer_reboot(
            "Battery setup done",
            "Reboot the Pi to apply the boot and EEPROM settings. The "
            "Manager checks the setup automatically after the reboot "
            "(or tap VERIFY next to the battery setup on the Install tab).",
        )
        return "reboot"

    # Nothing needed a reboot, so the script already verified.
    _report_dialog("Battery setup verified", lines, True)
    return True

async def run_pending_verify():
    """After the reboot a setup asked for, run its verify once."""

    try:
        pending = json.loads(PENDING_VERIFY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    booted = _boot_time()

    # Still the same boot as the setup: wait for the reboot.
    if booted is not None and booted < float(pending.get("at") or 0):
        return

    PENDING_VERIFY_FILE.unlink(missing_ok=True)

    if pending.get("verify") == "geekworm":
        log("Running the battery verify after the reboot.")
        await verify_geekworm_battery()

# ============================================================
# Git branch discovery
# ============================================================

async def list_remote_branches(url):
    """Branch names of a repository (main first), None if unreachable."""

    success, output = await run_command(
        ["git", "ls-remote", "--heads", url], cwd=ROOT, timeout=30,
    )

    if not success:
        return None

    branches = {
        parts[1][len("refs/heads/"):]
        for parts in (line.split() for line in output)
        if len(parts) == 2 and parts[1].startswith("refs/heads/")
    }

    return sorted(
        branches, key=lambda name: (name != "main", name.lower()),
    ) or None

async def get_git_branches():
    """Retrieve available remote branches."""

    success, output = await run_command(
        [
            "git",
            "ls-remote",
            "--heads",
            openflight_repo_url(),
        ],
        cwd=ROOT,
        timeout=30,
    )

    if not success:
        return ["main"]

    branches = []

    for line in output:
        parts = line.split()

        if len(parts) == 2:
            ref = parts[1]

            if ref.startswith("refs/heads/"):
                branches.append(
                    ref[len("refs/heads/"):]
                )

    return sorted(
        set(branches),
        key=lambda name: (
            name != "main",
            name.lower(),
        ),
    ) or ["main"]

# ============================================================
# Installation
# ============================================================

# Upstream freshness state shared across page rebuilds.
_openflight_update = {"available": False, "remote": "", "local": ""}

async def check_openflight_update():
    """Compare the installed OpenFlight HEAD with its upstream branch.

    Uses git ls-remote — refs only, no objects — so the poll is
    a couple of packets. The result is stated in the Install tab's
    version panel; a flip to "available" also raises one toast.
    """

    global _openflight_update

    if not is_installed():
        _openflight_update = {"available": False, "remote": "",
                              "local": ""}
        _safe_set(install_version_widgets.get("update"), "")
        return

    branch = (settings.get("branch") or "main").strip() or "main"

    try:
        remote_probe = await asyncio.to_thread(
            subprocess.run,
            [
                "git",
                "ls-remote",
                openflight_repo_url(),
                f"refs/heads/{branch}",
            ],
            cwd=SOURCE,
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )

        remote = remote_probe.stdout.split()[0] \
            if remote_probe.stdout.split() else ""

        local_probe = await asyncio.to_thread(
            subprocess.run,
            ["git", "rev-parse", "HEAD"],
            cwd=SOURCE,
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

        local = local_probe.stdout.strip()

    except Exception:
        # Offline or transient git trouble: keep the last known
        # state rather than flashing the panel on every failure.
        return

    if not remote or not local:
        return

    available = remote != local

    if available and not _openflight_update["available"]:
        notify(
            f"OpenFlight has an update available ({remote[:7]}). "
            "Tap UPDATE on the Install tab.",
            type="warning",
            timeout=0,
            close_button="Dismiss",
        )

    _openflight_update = {
        "available": available,
        "remote": remote,
        "local": local,
    }

    label_text = (
        f"Update available: origin/{branch} is at "
        f"{remote[:7]}; you are on {local[:7]} — tap UPDATE above."
        if available
        else ""
    )

    _safe_set(install_version_widgets.get("update"), label_text)

async def install_openflight():
    """Clone OpenFlight from GitHub, with a download progress screen."""

    global cloning

    if cloning:
        return

    if is_installed():
        log("OpenFlight is already installed.")
        refresh_status()
        return

    if SOURCE.exists() and any(SOURCE.iterdir()):
        log("Installation directory is not empty.")
        notify(
            "Installation directory is not empty.",
            type="negative",
        )
        return

    branch = branch_input.value or "main"

    settings["branch"] = branch
    save_settings()

    log(f"Installing OpenFlight branch: {branch}")

    if SOURCE.exists():
        SOURCE.rmdir()

    cloning = True

    stage = {"text": "Connecting to GitHub..."}

    # Same family as the deps-deploy modal: the download takes
    # minutes and the operator should see it is moving.
    install_modal = ui.dialog().props("persistent").style(
        "width: min(90vw, 480px)"
    )

    with install_modal, ui.card().classes("of-qr-card"):
        with ui.row().classes("w-full justify-center"):
            ui.spinner("dots", size="lg")

        ui.label("Downloading OpenFlight").classes(
            "of-section text-subtitle1 font-bold"
        )

        status = ui.label(stage["text"]).classes(
            "text-caption"
        )

        progress_label = ui.label("").classes(
            "text-caption opacity-60"
        )

        ui.label(
            "The repository is several hundred MB. Please leave "
            "this window open."
        ).classes("text-caption opacity-60")

    install_modal.open()

    _CLONE_STAGES = (
        ("enumerating objects", "Preparing the download..."),
        ("counting objects", "Preparing the download..."),
        ("compressing objects", "Preparing the download..."),
        ("resolving deltas", "Verifying the download..."),
        ("updating files", "Placing the files on the rig..."),
        ("checking out files", "Placing the files on the rig..."),
    )

    def clone_stage(line):
        """Map one git progress line to a human stage, or None."""

        lowered = (line or "").lower()

        for marker, stage_text in _CLONE_STAGES:
            if marker in lowered:
                return stage_text

        return None

    # --progress: git suppresses progress on a pipe unless told,
    # and stderr is merged into stdout, so every "Receiving
    # objects: NN%" tick reaches the stream below.
    command = [
        "git",
        "clone",
        "--branch",
        branch,
        "--single-branch",
        "--progress",
        openflight_repo_url(),
        str(SOURCE),
    ]

    success = False

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=ROOT,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
        )

        while True:
            raw = await process.stdout.readline()

            if not raw:
                break

            # Progress updates arrive on \r boundaries; git also
            # emits plain lines, so split both ways.
            text = raw.decode(errors="replace").replace(
                "\r", "\n"
            )

            for line in text.splitlines():
                line = line.strip()

                if not line:
                    continue

                log(line)

                match = re.search(
                    r"Receiving objects:\s+(\d+)%", line
                )

                if match:
                    _safe_set(
                        status,
                        "Downloading the repository...",
                    )

                    _safe_set(
                        progress_label,
                        f"{match.group(1)}% downloaded",
                    )

                    continue

                if match := re.search(
                    r"Updating files:\s+(\d+)%", line
                ):
                    _safe_set(
                        progress_label,
                        f"{match.group(1)}% of the files placed",
                    )

                stage_text = clone_stage(line)

                if stage_text:
                    _safe_set(status, stage_text)

        success = (await process.wait()) == 0

    except Exception as error:
        log(f"Could not run git clone: {error}")

    install_modal.close()

    cloning = False

    if success:
        log("OpenFlight installed successfully.")

        info = await asyncio.to_thread(git_info)

        log(f"Installed branch: {info['branch']}")
        log(f"Installed commit: {info['commit']}")

        notify(
            "OpenFlight installed successfully.",
            type="positive",
        )
    else:
        log("OpenFlight installation failed.")

        notify(
            "Installation failed. Check logs.",
            type="negative",
        )

    refresh_status()

# ============================================================
# Updating
# ============================================================

async def update_openflight():
    """Update OpenFlight using a safe Git fast-forward."""

    if not is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    if is_running():
        notify(
            "Stop OpenFlight before updating.",
            type="negative",
        )
        return

    branch = branch_input.value or "main"

    settings["branch"] = branch
    save_settings()

    timestamp = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )

    if SETTINGS_FILE.exists():
        shutil.copy2(
            SETTINGS_FILE,
            BACKUPS / f"settings-{timestamp}.json",
        )

    log(f"Updating OpenFlight to branch: {branch}")

    # Honor the dev-configured repository on existing checkouts:
    # point the clone's origin at the Settings URL before fetching,
    # so UPDATE follows the configured repo rather than the one the
    # checkout was cloned from.
    await run_command(
        ["git", "remote", "set-url", "origin", openflight_repo_url()],
        cwd=SOURCE,
    )

    # Installs clone with --single-branch, which limits the fetch
    # refspec to that one branch: without widening it, `git fetch`
    # never sees any other branch and a switch always failed.
    await run_command(
        ["git", "config", "remote.origin.fetch",
         "+refs/heads/*:refs/remotes/origin/*"],
        cwd=SOURCE,
    )

    # Fetch remote branches and tags.
    success, _ = await run_command(
        [
            "git",
            "fetch",
            "origin",
            "--prune",
            "--tags",
        ],
        cwd=SOURCE,
    )

    if not success:
        log("Git fetch failed.")
        notify("Could not reach the repository. Check logs.",
               type="negative")
        refresh_status()
        return

    # Confirm selected branch exists remotely.
    success, _ = await run_command(
        [
            "git",
            "show-ref",
            "--verify",
            f"refs/remotes/origin/{branch}",
        ],
        cwd=SOURCE,
    )

    if not success:
        log(f"Remote branch does not exist: {branch}")
        notify(f"Branch '{branch}' does not exist on the repository.",
               type="negative")
        refresh_status()
        return

    # Switch branches if necessary.
    current_branch = (
        await asyncio.to_thread(git_info)
    )["branch"]

    if current_branch != branch:
        local_exists = subprocess.run(
            [
                "git",
                "show-ref",
                "--verify",
                "--quiet",
                f"refs/heads/{branch}",
            ],
            cwd=SOURCE,
            env=child_environment(),
            check=False,
        ).returncode == 0

        if local_exists:
            success, _ = await run_command(
                ["git", "checkout", branch],
                cwd=SOURCE,
            )
        else:
            success, _ = await run_command(
                [
                    "git",
                    "checkout",
                    "-b",
                    branch,
                    "--track",
                    f"origin/{branch}",
                ],
                cwd=SOURCE,
            )

        if not success:
            log("Could not switch branches.")
            notify(
                f"Could not switch to '{branch}': the checkout has local "
                "changes in the way. Check logs.",
                type="negative",
                timeout=0,
                close_button="Dismiss",
            )
            refresh_status()
            return

        log(f"Switched branch: {current_branch} -> {branch}")

    # Fast-forward only. Never force-overwrite local commits.
    success, _ = await run_command(
        [
            "git",
            "pull",
            "--ff-only",
            "origin",
            branch,
        ],
        cwd=SOURCE,
    )

    if success:
        info = await asyncio.to_thread(git_info)

        log("OpenFlight update completed.")
        log(f"Branch: {info['branch']}")
        log(f"Commit: {info['commit']}")
        log(f"Tag: {info['tag']}")

        if info["branch"] != branch:
            notify(
                f"Still on '{info['branch']}', not '{branch}'. "
                "Check logs.",
                type="negative",
            )
        elif current_branch != branch:
            # Each branch can pin different Python/Node packages.
            notify(
                f"Switched to {branch} ({info['short_commit']}). Run "
                "RUN SETUP (DEPS) so the dependencies match it.",
                type="positive",
                timeout=0,
                close_button="OK",
            )
        else:
            notify(
                f"Updated {branch} to {info['short_commit']}",
                type="positive",
            )
    else:
        log("Update failed or could not fast-forward.")

        notify(
            "Update failed. Check logs.",
            type="negative",
        )

    refresh_status()

# ============================================================
# Dependencies
# ============================================================

def bash_executable():
    """Find a usable bash for running OpenFlight's shell scripts.

    On Windows, PATH often finds the WSL launcher in System32, which
    cannot read the Windows-path script argument. Prefer Git for
    Windows' bash, then fall back to whatever `bash` resolves to
    (which on Linux is simply bash).
    """

    bash = shutil.which("bash") or "bash"

    if os.name != "nt" or "system32" not in bash.lower():
        return bash

    for candidate in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Git" / "bin" / "bash.exe",

        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Git" / "bin" / "bash.exe",

        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs" / "Git" / "bin" / "bash.exe",
    ):
        if candidate.is_file():
            return str(candidate)

    log("Warning: only the WSL bash was found; "
        "install Git for Windows for reliable script runs.")

    return bash

def hold_open_wrapper(script_args):
    """Wrap a script run so its window survives after completion."""

    inner = (
        shlex.join(script_args)
        + ' ; echo ; read -r -p "Setup finished. Press Enter to close..."'
    )

    return [bash_executable(), "-c", inner]

def save_widget_values():
    """Current values of every Settings-tab control.

    Compared against saved_widget_values to detect unsaved
    changes for the floating save button.
    """

    values = {
        "ops_port": ops_port_input.value,
        "trigger": trigger_input.value,
        "iwr6843": iwr_checkbox.value,
        "ble": ble_checkbox.value,
        "mock": mock_checkbox.value,
        # Key must not collide with the advanced flag registry's
        # "web_port" (the kiosk --web-port flag).
        "cc_port": web_port_input.value,
        "extra_args": extra_args_input.value,
        "openflight_repo": openflight_repo_input.value,
        "manager_repo": manager_repo_input.value,
    }

    for key, widget in flag_controls.items():
        values[key] = widget.value

    return values

def open_in_terminal(command, cwd=None):
    """Run a command in its own terminal window; True when one opened.

    For steps that need a real terminal: interactive prompts, or a
    sudo password the manager has no way to ask for.
    """

    if os.name == "nt":
        try:
            subprocess.Popen(
                command,
                cwd=cwd,
                env=child_environment(),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )

            return True
        except Exception as error:
            log(f"Could not open a console window: {error}")
            return False

    for prefix in (
        ["x-terminal-emulator", "-e"],
        ["gnome-terminal", "--"],
        ["konsole", "--hold", "-e"],
        ["lxterminal", "-e"],
        ["xterm", "-e"],
    ):
        if not shutil.which(prefix[0]):
            continue

        try:
            subprocess.Popen(
                prefix + command,
                cwd=cwd,
                env=child_environment(),
            )

            log(f"Terminal window opened via {prefix[0]}.")
            return True

        except Exception as error:
            log(f"Could not launch {prefix[0]}: {error}")

    return False

async def run_full_setup():
    """Launch the full interactive setup in a terminal window.

    The one-time hardware walkthrough (OPS243 flash config, K-LD7
    rules, battery, BLE, systemd auto-start) needs a real terminal
    for its prompts and sudo, so it runs in its own window; the
    manager stays responsive.
    """

    if not is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    script = SOURCE / "scripts" / "setup" / "setup.sh"

    if not script.exists():
        log(f"Setup script not found: {script}")

        notify(
            "Setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return

    script_args = [bash_executable(), str(script)]

    if settings["ops_port"]:
        script_args.extend([
            "--ops-port",
            str(settings["ops_port"]),
        ])

    command = hold_open_wrapper(script_args)

    log(
        "Launching full interactive setup: "
        + shlex.join(script_args)
    )

    launched = open_in_terminal(command, cwd=SOURCE)

    if launched:
        log("Answer the prompts in the setup window.")

        notify(
            "Full setup launched in a terminal window.",
            type="positive",
        )

    else:
        log("No terminal available. Run this manually:")
        log("  cd " + str(SOURCE))
        log("  " + shlex.join(script_args))

        notify(
            "Could not open a terminal; run setup manually. See logs.",
            type="warning",
        )

async def install_dependencies():
    """Run the OpenFlight setup script (dependencies only).

    Uses --deps-only so the one-time interactive hardware
    configuration is skipped; a GUI button has no way to answer
    those prompts.
    """

    if not is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    setup_script = SOURCE / "scripts" / "setup" / "setup.sh"

    if not setup_script.exists():
        log(f"Setup script not found: {setup_script}")

        notify(
            "Setup script not found. Update OpenFlight first.",
            type="negative",
        )
        return

    log("Running OpenFlight setup (dependencies only)...")

    # Blocking modal: the deploy takes minutes and the operator
    # should not touch settings while the rig is mid-deploy.
    stage = {"text": "Starting the setup script..."}

    setup_modal = ui.dialog().props("persistent").style(
        "width: min(90vw, 480px)"
    )

    with setup_modal, ui.card().classes("of-qr-card"):
        with ui.row().classes("w-full justify-center"):
            ui.spinner("dots", size="lg")

        ui.label("Installing OpenFlight dependencies").classes(
            "of-section text-subtitle1 font-bold"
        )

        status = ui.label(stage["text"]).classes(
            "text-caption"
        )

        ui.label(
            "This takes several minutes (Python, Node, UI build, "
            "tests). Please leave this window open."
        ).classes("text-caption opacity-60")

    setup_modal.open()

    async def update_stage():
        """Mirror the currently running setup stage from the log."""

        for line in reversed(log_lines[-40:]):
            matched = setup_stage_from_log(line)

            if matched:
                if stage["text"] != matched:
                    stage["text"] = matched
                    _safe_set(status, matched)

                break

    stage_timer = ui.timer(1.0, update_stage)

    pending_error = flush_pending_settings()

    if pending_error:
        stage_timer.active = False
        setup_modal.close()

        ui.notify(f"Blocked: {pending_error}", type="negative")
        return

    success, _ = await run_command(
        [
            bash_executable(),
            str(setup_script),
            "--deps-only",
        ],
        cwd=SOURCE,
        timeout=900,
    )

    stage_timer.active = False
    setup_modal.close()

    if success:
        notify(
            "Dependencies installed.",
            type="positive",
        )
    else:
        notify(
            "Setup failed. Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )

_SETUP_STAGES = (
    ("creating python virtual environment",
     "Creating the Python environment..."),
    ("installing python dependencies",
     "Installing Python dependencies (this can take a few minutes)..."),
    ("installing development dependencies",
     "Installing development tools..."),
    ("installing node.js dependencies",
     "Installing the web UI packages (npm)..."),
    ("> openflight-ui@1.0.0 build",
     "Building the web UI..."),
    ("running tests to verify installation",
     "Verifying the installation (test suite)..."),
    ("setup complete",
     "Finishing up..."),
)

def setup_stage_from_log(line):
    """Match a log line to a human setup stage, or None."""

    lowered = (line or "").lower()

    for marker, stage in _SETUP_STAGES:
        if marker in lowered:
            return stage

    return None

# ============================================================
# System prerequisites (first-run dependency check)
# ============================================================
#
# What a fresh Raspberry Pi OS image needs before OpenFlight's own
# setup script can succeed: Node.js 22.12+ (NodeSource), the apt
# build packages, the GPIO UART freed from the login console, I2C
# for the UPS fuel gauge, and VNC for remote help. Each check reads
# the system directly (no sudo); FIX runs the same commands as the
# written install guide.

NODE_MIN_VERSION = (22, 12, 0)

SYSTEM_APT_PACKAGES = ("swig", "liblgpio-dev", "python3-dev")

# No Chromium check: the release build shows the Control Center
# itself in Chromium, so a rig that can run this wizard has it.

NODESOURCE_SETUP_URL = "https://deb.nodesource.com/setup_22.x"

def _boot_file(name):
    """The firmware config file: /boot/firmware on Bookworm+."""

    for folder in (Path("/boot/firmware"), Path("/boot")):
        candidate = folder / name

        if candidate.is_file():
            return candidate

    return None

def _config_txt_value(key):
    """Last uncommented `key=value` in config.txt, or None."""

    path = _boot_file("config.txt")

    if path is None:
        return None

    value = None

    try:
        for raw in path.read_text(errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip()

            if line.startswith(key + "="):
                value = line.split("=", 1)[1].strip()

    except OSError:
        return None

    return value

# The GPIO header UARTs the OPS243 can sit on. A Pi 5's debug
# connector (ttyAMA10) is not one of them, so a console there is fine.
GPIO_UART_TTYS = ("ttyAMA0", "ttyS0")

def _serial_console_state(cmdline_path):
    """(ok, detail): is the radar UART free of a login console?

    The running kernel decides first: /proc/cmdline names the real
    tty behind "serial0" (on a Pi 5 that is usually the separate
    debug connector, not the GPIO pins), and a serial getty on a
    GPIO UART is a login shell there. cmdline.txt then says what
    the next boot does.
    """

    def gpio_consoles(text):
        return [
            name for name in re.findall(r"console=([^,\s]+)", text)
            if name in GPIO_UART_TTYS
        ]

    try:
        configured = re.findall(
            r"console=(serial0|ttyAMA0|ttyS0)\b",
            cmdline_path.read_text(errors="replace"),
        )
    except OSError:
        configured = None

    try:
        running = gpio_consoles(Path("/proc/cmdline").read_text())
    except OSError:
        running = None

    for tty in GPIO_UART_TTYS:
        if _unit_active(f"serial-getty@{tty}.service") and tty not in (running or []):
            running = (running or []) + [tty]

    if running is None:
        if configured is None:
            return None, "could not read cmdline.txt"

        if configured:
            return False, f"console={configured[0]} in cmdline.txt"

        return True, "radar UART is free"

    if not running:
        return True, "radar UART is free"

    if not configured:
        return True, "free after reboot"

    return False, f"login console on /dev/{running[0]}"

def _unit_active(unit):
    if not shutil.which("systemctl"):
        return False

    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        ).returncode == 0
    except Exception:
        return False

def _config_dtparams():
    """Every dtparam name=value in config.txt, later lines winning."""

    params = {}
    path = _boot_file("config.txt")

    if path is None:
        return params

    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return params

    for raw in lines:
        line = raw.split("#", 1)[0].strip()

        for prefix in ("dtparam=", "device_tree_param="):
            if line.startswith(prefix):
                for part in line[len(prefix):].split(","):
                    name, _, value = part.strip().partition("=")
                    params[name] = value.strip().lower()

    return params

def _serial_hw_state():
    """(on, detail) for the GPIO UART the OPS243 radar uses.

    The running system wins: if the radar port from Settings,
    /dev/ttyAMA0 or /dev/serial0 exists the port is on, whatever config.txt says. Otherwise the boot
    config decides: enable_uart=1 (Pi 4 and older) or
    dtparam=uart0=on (what raspi-config writes on a Pi 5).
    """

    devices = ["/dev/ttyAMA0", "/dev/serial0"]
    port = str(settings.get("ops_port") or "")

    # The radar port set in Settings, if it is a GPIO UART name.
    if re.match(r"^/dev/(ttyAMA\d+|serial\d|ttyS\d)$", port):
        devices.insert(0, port)

    for device in devices:
        if os.path.exists(device):
            return True, f"on ({device})"

    if _config_txt_value("enable_uart") == "1":
        return True, "on after reboot (enable_uart=1)"

    if _config_dtparams().get("uart0") in ("", "on", "true", "yes", "1"):
        return True, "on after reboot (dtparam=uart0)"

    return False, "off (no /dev/serial0 or ttyAMA0)"

def _config_i2c_enabled():
    """True when config.txt turns on the header I2C (i2c_arm).

    Same rule as raspi-config's get_i2c: a dtparam line may list
    several parameters (dtparam=i2c_arm=on,spi=on), and a bare
    `i2c_arm` means on.
    """

    path = _boot_file("config.txt")

    if path is None:
        return False

    enabled = False

    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return False

    for raw in lines:
        line = raw.split("#", 1)[0].strip()

        for prefix in ("dtparam=", "device_tree_param="):
            if not line.startswith(prefix):
                continue

            for part in line[len(prefix):].split(","):
                name, _, value = part.strip().partition("=")

                if name in ("i2c_arm", "i2c"):
                    enabled = value.strip().lower() in (
                        "", "on", "true", "yes", "1",
                    )

    return enabled

def _dpkg_installed(package):
    """True/False when dpkg can tell, None without dpkg."""

    if not shutil.which("dpkg-query"):
        return None

    try:
        result = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}", package],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception:
        return None

    return result.returncode == 0 and "install ok installed" in result.stdout

def _node_version():
    """(version tuple, text) of `node -v`, or (None, reason)."""

    node = shutil.which("node")

    if not node:
        return None, "not installed"

    try:
        result = subprocess.run(
            [node, "-v"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception as error:
        return None, f"could not run node: {error}"

    text = (result.stdout or "").strip()
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", text)

    if not match:
        return None, text or "no version reported"

    return tuple(int(part) for part in match.groups()), text

def _service_enabled(*units):
    """True when any of the systemd units is enabled."""

    if not shutil.which("systemctl"):
        return None

    for unit in units:
        try:
            result = subprocess.run(
                ["systemctl", "is-enabled", unit],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            continue

        if result.stdout.strip() in ("enabled", "enabled-runtime", "static"):
            return True

    return False

VNC_UNITS = (
    "wayvnc.service",                 # Bookworm+ Wayland desktops
    "wayvnc-control.service",
    "vncserver-x11-serviced.service",  # RealVNC on X11
    "vncserver-virtuald.service",
)

VNC_PROCESSES = ("wayvnc", "vncserver-x11-core", "vncserver-x11", "Xvnc",
                 "x11vnc")

def _vnc_listening(port=5900):
    """True when something accepts connections on the VNC port."""

    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue

    return False

def _vnc_process_running():
    """True when a known VNC server process runs (reads /proc)."""

    try:
        entries = os.listdir("/proc")
    except OSError:
        return False

    for entry in entries:
        if not entry.isdigit():
            continue

        try:
            with open(f"/proc/{entry}/comm") as handle:
                name = handle.read().strip()
        except OSError:
            continue

        if name in VNC_PROCESSES:
            return True

    return False

def _vnc_state():
    """(on, detail) for remote desktop access.

    Running beats configured: a VNC server listening on 5900 or a
    VNC process means on, whichever desktop or VNC flavour put it
    there. Otherwise an enabled systemd unit (system or user) means
    it comes up after the reboot.
    """

    if _vnc_listening():
        return True, "on (port 5900)"

    if _vnc_process_running():
        return True, "on (server running)"

    enabled = _service_enabled(*VNC_UNITS)

    if not enabled and shutil.which("systemctl"):
        for unit in VNC_UNITS:
            try:
                result = subprocess.run(
                    ["systemctl", "--user", "is-enabled", unit],
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                )
            except Exception:
                continue

            if result.stdout.strip() in ("enabled", "static"):
                enabled = True
                break

    if enabled:
        return True, "on after reboot (service enabled)"

    if enabled is None:
        return None, "not checked (no systemd)"

    return False, "off"

def system_checks():
    """Check every system prerequisite. Blocking; run in a thread.

    Returns a list of dicts: key, label, ok (True, False, or None
    when the check does not apply on this machine), detail.
    """

    checks = []

    def add(key, label, ok, detail, optional=False):
        checks.append({
            "key": key, "label": label, "ok": ok, "detail": detail,
            "optional": optional,
        })

    on_linux = sys.platform.startswith("linux")

    # Node.js
    version, text = _node_version()
    minimum = ".".join(str(part) for part in NODE_MIN_VERSION)

    if version is None:
        add("node", "Node.js", False, f"{text} (needs v{minimum} or later)")
    elif version < NODE_MIN_VERSION:
        add("node", "Node.js", False, f"{text} is too old (needs v{minimum}+)")
    else:
        add("node", "Node.js", True, text)

    # apt packages
    for package in SYSTEM_APT_PACKAGES:
        state = _dpkg_installed(package) if on_linux else None

        add(
            f"apt:{package}", package, state,
            {True: "installed", False: "missing",
             None: "not checked (no dpkg)"}[state],
        )


    # Raspberry Pi interfaces (read straight from the boot files)
    cmdline = _boot_file("cmdline.txt")

    if cmdline is None:
        add("serial_cons", "Serial login console off", None,
            "not a Raspberry Pi (no cmdline.txt)")
    else:
        console_ok, console_how = _serial_console_state(cmdline)
        add("serial_cons", "Serial login console off", console_ok, console_how)

    if _boot_file("config.txt") is None:
        add("serial_hw", "Serial port hardware on", None,
            "not a Raspberry Pi (no config.txt)")
        add("i2c", "I2C interface on", None,
            "not a Raspberry Pi (no config.txt)")
    else:
        uart_on, uart_how = _serial_hw_state()
        add(
            "serial_hw", "Serial port hardware on", uart_on, uart_how,
        )

        i2c = _config_i2c_enabled()
        add(
            "i2c", "I2C interface on", i2c,
            "on" if i2c else "off (needed for the UPS battery)",
        )

    if shutil.which("raspi-config") or cmdline is not None:
        vnc, vnc_how = _vnc_state()
        add("vnc", "VNC on (optional)", vnc, vnc_how, optional=True)
    else:
        add("vnc", "VNC on (optional)", None, "not a Raspberry Pi",
            optional=True)

    return checks

def system_checks_failing(checks):
    """Failing required checks. Optional ones (VNC) never count."""

    return [
        check for check in checks
        if check["ok"] is False and not check.get("optional")
    ]

# Interface changes only apply after a reboot.
REBOOT_CHECK_KEYS = ("serial_cons", "serial_hw", "i2c")

def system_fix_script(checks, keys=None):
    """Bash that fixes the failing checks, the install guide's way.

    keys limits the fix to those checks (e.g. just the optional VNC).
    """

    failing = {
        check["key"] for check in checks
        if check["ok"] is False
        and (check["key"] in keys if keys else not check.get("optional"))
    }

    lines = ["set -e"]

    if "node" in failing:
        lines.append(
            f"curl -fsSL {NODESOURCE_SETUP_URL} | sudo -E bash -"
        )

    packages = [
        package for package in SYSTEM_APT_PACKAGES
        if f"apt:{package}" in failing
    ]

    if "node" in failing:
        packages.append("nodejs")

    if packages:
        lines.append("sudo apt-get update")
        lines.append(
            "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "
            + " ".join(packages)
        )

    if "node" in failing:
        lines.append("node -v")

    raspi = {
        "serial_cons": "do_serial_cons 1",
        "serial_hw": "do_serial_hw 0",
        "vnc": "do_vnc 0",
        "i2c": "do_i2c 0",
    }

    for key, command in raspi.items():
        if key in failing:
            lines.append(f"sudo raspi-config nonint {command}")

    lines.append('echo "System prerequisites done."')

    return "\n".join(lines)

async def fix_system_prerequisites(checks, keys=None):
    """Fix the failing checks. Returns "done", "failed" or "cancelled".

    Runs in-app like the camera and battery setups: passwordless
    sudo goes straight through, otherwise the password prompt asks.
    """

    script = system_fix_script(checks, keys)

    code, _last, lines = await run_privileged_script(
        "Installing system prerequisites",
        [bash_executable(), "-c", script],
        "apt downloads can take several minutes. Please leave this "
        "window open.",
        "Installing system packages needs sudo.",
        cwd=Path.home(),
    )

    if code is None:
        return "cancelled"

    if code == 0:
        notify("System prerequisites installed.", type="positive")
        return "done"

    _report_dialog("Fixing the system failed", lines, False)
    return "failed"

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
        _apply_settings_to_widgets()
        update_config_summary()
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
    python = await asyncio.to_thread(server_python)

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
            env=child_environment(),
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

    code, _last, _lines = await run_privileged_script(
        "Adding you to the i2c group",
        [bash_executable(), "-c", 'sudo usermod -aG i2c "$USER"'],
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
    elif not is_installed():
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
    data = await _run_hw_check(OPS_CHECK_SCRIPT, [port], 60)

    if not (data and data.get("ok")) and port:
        data = await _run_hw_check(OPS_CHECK_SCRIPT, [""], 60)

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

    data = await _run_hw_check(CAMERA_CHECK_SCRIPT, [], 60)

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

async def open_setup_wizard(start_step=0):
    """The first-run setup wizard dialog.

    start_step=None resumes where the saved progress left off.
    """

    saved = load_setup_wizard_state()
    resumed = False

    state = {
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

    if state["reboot_step"] is not None:
        booted = _boot_time()
        asked = float(saved.get("reboot_at") or 0)

        if booted is not None and booted > asked:
            # Rebooted since: pick up at the step that asked for it.
            state["step"] = int(state["reboot_step"])
            state["reboot_step"] = None
            resumed = True
            save_setup_wizard_state(
                reboot_step=None, step=state["step"],
            )
            log(f"Setup wizard: rebooted, resuming at "
                f"{SETUP_WIZARD_STEPS[state['step']]}.")

    dialog = ui.dialog().props("persistent maximized")

    with dialog, ui.card().classes("of-wizard w-full h-full column no-wrap"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.icon("rocket_launch").classes("text-primary text-h5")

            title = ui.label("").classes(
                "of-section text-subtitle1 font-bold flex-grow"
            )

            ui.button(
                icon="close",
                on_click=lambda: close(),
            ).props("flat round").tooltip(
                "Close for now. On a new install it opens again at the "
                "next start; reopen it any time from the Install tab."
            )

        progress = ui.linear_progress(
            value=0, show_value=False,
        ).props("rounded color=primary")

        body_host = ui.column().classes("w-full gap-2 no-wrap").style(
            "overflow-y: auto; flex: 1 1 0; min-height: 0"
        )

        # Nested dialogs (install progress, rolling buffer wizard)
        # are created here, outside the body that is rebuilt on
        # every step, so a rebuild never deletes an open one.
        action_host = ui.element("div").classes("hidden")

        with ui.row().classes("w-full no-wrap"):
            back_button = ui.button(
                "BACK", icon="chevron_left",
                on_click=lambda: go(state["step"] - 1, -1),
            ).props("outline").classes("of-md-btn")

            # Step-specific actions sit in the footer so they never
            # scroll out of reach on the 7-inch screen.
            footer_host = ui.row().classes(
                "flex-grow justify-center no-wrap gap-2"
            )

            next_button = ui.button(
                "NEXT",
                on_click=lambda: on_next(),
            ).props("color=primary icon-right=chevron_right").classes(
                "of-md-btn"
            )

    def close():
        # Closing never finishes the wizard: it opens again on the next
        # start until the radar and camera are verified and Finish is
        # tapped (or the operator bypasses it).
        save_setup_wizard_state(step=state["step"])
        dialog.close()

    def step_applies(step):
        needs = SETUP_WIZARD_HARDWARE_STEPS.get(SETUP_WIZARD_STEPS[step])
        return needs is None or bool(state["hardware"].get(needs))

    def go(step, direction=1):
        if state["busy"]:
            return

        last = len(SETUP_WIZARD_STEPS) - 1
        step = max(0, min(step, last))

        # Skip steps for hardware this rig does not have.
        while 0 < step < last and not step_applies(step):
            step += direction

        state["step"] = max(0, min(step, last))
        save_setup_wizard_state(step=state["step"], done=False)
        render()

    def verify_needed(step):
        """What this step still has to verify before NEXT, or None."""

        name = SETUP_WIZARD_STEPS[step]

        if name == "Rolling buffer" and not state["verified"].get("ops"):
            return "Check the radar: it has to be in rolling buffer mode."

        if name == "Camera" and state["hardware"].get("camera") \
                and not state["verified"].get("camera"):
            return "Check the camera: the high-speed driver has to be loaded."

        return None

    async def run_verify(key, check):
        ok, report = await check()
        state["verified"][key] = ok
        state["results"][state["step"]] = report
        save_setup_wizard_state(verified=state["verified"])

        notify(
            report.splitlines()[0] if not ok else
            ("Rolling buffer confirmed." if key == "ops"
             else "Camera driver confirmed."),
            type="positive" if ok else "warning",
        )

    def reboot_gated():
        return state["reboot_step"] is not None \
            and state["step"] >= int(state["reboot_step"])

    def on_next():
        if reboot_gated():
            return run_action(reboot_and_resume)

        go(state["step"] + 1)

    def require_reboot():
        """This step changed something that only applies after a reboot."""

        state["reboot_step"] = state["step"]
        state["reboot_needed"] = True

        save_setup_wizard_state(
            step=state["step"],
            reboot_step=state["step"],
            reboot_at=time.time(),
            reboot_needed=True,
            done=False,
        )

    async def ensure_start_on_boot():
        """Start the Manager on boot so the wizard can resume."""

        if await asyncio.to_thread(manager_autostart_enabled):
            return True

        if await set_manager_autostart(True):
            notify("The Control Center now starts on boot.", type="info")
            return True

        notify(
            "Could not turn on start on boot. After the reboot, open "
            "the Control Center from the desktop to continue.",
            type="warning",
        )
        return False

    async def reboot_and_resume():
        if not await confirm_action(
            "Reboot the Raspberry Pi now? The Control Center starts "
            "again after the reboot and the setup wizard continues "
            "from this step.",
            "REBOOT",
        ):
            return

        await ensure_start_on_boot()

        save_setup_wizard_state(step=state["step"], done=False)
        log("Setup wizard: rebooting to continue.")

        await power_action("reboot")

    async def run_action(action):
        """Run a step action without letting the operator move on."""

        if state["busy"]:
            return None

        state["busy"] = True
        back_button.disable()
        next_button.disable()

        try:
            with action_host:
                return await action()
        finally:
            state["busy"] = False
            back_button.enable()
            next_button.enable()
            render()

    def status_row(ok, text, detail=""):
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

    def caption(text):
        ui.label(text).classes("text-caption opacity-60")

    def result_text(text):
        if text:
            ui.label(text).classes("text-caption of-footer").style(
                "white-space: pre-wrap; width: 100%;"
            )

    async def recheck():
        state["checks"] = await asyncio.to_thread(system_checks)

        failing = system_checks_failing(state["checks"])

        log(
            "System check: "
            + (", ".join(c["label"] for c in failing) + " need attention"
               if failing else "all prerequisites found")
        )

    async def fix_all():
        checks = state["checks"] or []

        needs_reboot = any(
            check["key"] in REBOOT_CHECK_KEYS
            for check in system_checks_failing(checks)
        )

        outcome = await fix_system_prerequisites(checks)

        if outcome == "done" and needs_reboot:
            require_reboot()

        await recheck()

    async def enable_vnc():
        """Optional: remote desktop for help from someone else."""

        await fix_system_prerequisites(state["checks"] or [], keys={"vnc"})
        await recheck()

    async def run_check(action, label):
        """Run one hardware check and keep its report for the step."""

        label.set_text("")
        await action()
        state["results"][state["step"]] = (
            label.text or "No report. See the notification or Logs."
        )

    # --------------------------------------------------------
    # Steps
    # --------------------------------------------------------

    def step_system():
        caption(
            "These are what the OpenFlight install needs from the "
            "Raspberry Pi itself. FIX ALL runs the same commands as "
            "the install guide (apt, NodeSource, raspi-config)."
        )

        checks = state["checks"]

        if checks is None:
            with ui.row().classes("w-full justify-center"):
                ui.spinner("dots", size="lg")

            return

        with ui.element("div").classes("w-full").style(
            "display: grid; grid-template-columns: 1fr 1fr; "
            "column-gap: 24px; row-gap: 2px"
        ):
            for check in checks:
                status_row(
                    "optional"
                    if check.get("optional") and check["ok"] is False
                    else check["ok"],
                    check["label"], check["detail"],
                )

        failing = system_checks_failing(checks)

        with footer_host:
            ui.button(
                "RECHECK", icon="refresh",
                on_click=lambda: run_action(recheck),
            ).props("outline").classes("of-md-btn")

            if failing:
                ui.button(
                    f"FIX ALL ({len(failing)})", icon="build",
                    on_click=lambda: run_action(fix_all),
                ).props("color=warning").classes("of-md-btn")

            if any(
                c["key"] == "vnc" and c["ok"] is False for c in checks
            ):
                ui.button(
                    "TURN ON VNC", icon="cast",
                    on_click=lambda: run_action(enable_vnc),
                ).props("outline").classes("of-md-btn")

        if failing:
            caption(
                "FIX ALL changes to serial or I2C need a reboot "
                "before the wizard can go on."
            )
        else:
            status_row(True, "Everything the install needs is here.")

        ui.button(
            "BYPASS INITIAL INSTALL", icon="fast_forward",
            on_click=lambda: run_action(bypass),
        ).props("flat").classes("of-md-btn")

    async def bypass():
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
        dialog.close()

    def step_install():
        if is_installed():
            info = git_info()
            branch = info.get("branch") if isinstance(info, dict) else None

            status_row(
                True, "OpenFlight is installed",
                f"branch {branch}" if branch else str(SOURCE),
            )
            caption(
                "To switch branches or update, use the Install tab "
                "after the wizard."
            )
            return

        repo_now = (settings.get("openflight_repo") or "").strip()

        if "repo_choice" not in state:
            custom = repo_now and repo_now.rstrip("/") \
                != _OPENFLIGHT_REPO_DEFAULT.rstrip("/")
            state["repo_choice"] = "custom" if custom else "main"
            state["custom_repo"] = repo_now if custom else ""
            state["branches"] = None
            state["branch"] = settings.get("branch") or "main"
            state["branch_error"] = ""

        def chosen_repo():
            if state["repo_choice"] == "main":
                return _OPENFLIGHT_REPO_DEFAULT
            return (state["custom_repo"] or "").strip()

        async def load_branches():
            url = chosen_repo()

            if not url.startswith(("http://", "https://", "git@")):
                state["branches"] = None
                state["branch_error"] = "Enter the repository URL first."
                return

            state["branch_error"] = ""
            branches = await list_remote_branches(url)

            if branches is None:
                state["branches"] = None
                state["branch_error"] = (
                    "Could not reach that repository. Check the URL "
                    "and the network, then tap FIND BRANCHES."
                )
                return

            state["branches"] = branches
            state["branch_url"] = url

            if state["branch"] not in branches:
                state["branch"] = "main" if "main" in branches \
                    else branches[0]

        def set_choice(value):
            state["repo_choice"] = value
            state["branches"] = None
            render()

        ui.label("Use the main OpenFlight repository?").classes(
            "text-body2"
        )

        ui.toggle(
            {"main": "YES, MAIN REPO", "custom": "NO, ANOTHER REPO"},
            value=state["repo_choice"],
            on_change=lambda event: set_choice(event.value),
        ).props("spread").classes("w-full")

        if state["repo_choice"] == "main":
            caption(_OPENFLIGHT_REPO_DEFAULT)
        else:
            with ui.row().classes("w-full items-end no-wrap gap-2"):
                repo_field = ui.input(
                    "Repository URL",
                    value=state["custom_repo"],
                    placeholder="https://github.com/you/openflight",
                ).classes("flex-grow")

                def remember(event):
                    state["custom_repo"] = event.value or ""

                repo_field.on_value_change(remember)

                ui.button(
                    "FIND BRANCHES", icon="cloud",
                    on_click=lambda: run_action(load_branches),
                ).props("outline").classes("of-md-btn")

        if state["branch_error"]:
            status_row(False, state["branch_error"])

        branches = state["branches"]

        if branches is None:
            if state["repo_choice"] == "main" and not state["branch_error"]:
                with ui.row().classes("w-full items-center gap-2"):
                    ui.spinner("dots")
                    caption("Finding branches...")

                if not state.get("branch_loading"):
                    state["branch_loading"] = True

                    async def first_load():
                        try:
                            await load_branches()
                        finally:
                            state["branch_loading"] = False

                    with action_host:
                        ui.timer(0.1, lambda: run_action(first_load),
                                 once=True)
            return

        ui.select(
            branches,
            label=f"Branch ({len(branches)} found)",
            value=state["branch"],
            on_change=lambda event: state.update(branch=event.value),
        ).classes("w-full")

        caption(
            f"Downloads OpenFlight into {SOURCE}. Use main unless you "
            "were told otherwise."
        )

        async def install():
            url = state.get("branch_url") or chosen_repo()
            stored = "" if url == _OPENFLIGHT_REPO_DEFAULT else url

            # Same place as Settings > Developer, so updates and the
            # Install tab follow the repository picked here.
            settings["openflight_repo"] = stored
            openflight_repo_input.set_value(stored)
            settings["branch"] = state["branch"] or "main"
            save_settings()

            branch_input.set_value(state["branch"] or "main")
            await install_openflight()

        ui.button(
            "INSTALL", icon="download",
            on_click=lambda: run_action(install),
        ).props("color=positive").classes("of-md-btn w-full")

    def step_deps():
        if not is_installed():
            status_row(False, "Install OpenFlight first (previous step).")
            return

        has_venv = server_python() is not None

        status_row(
            has_venv,
            "Python environment found" if has_venv
            else "Dependencies not installed yet",
        )

        node_check = next(
            (c for c in state["checks"] or [] if c["key"] == "node"),
            None,
        )

        if node_check and node_check["ok"] is False:
            status_row(
                False, "Node.js is missing or too old",
                "fix it on the System check step first",
            )

        caption(
            "Runs OpenFlight's setup script (dependencies only): "
            "Python packages, the web UI build and a test run. It "
            "takes several minutes."
        )

        ui.button(
            "RUN SETUP (DEPS)" if not has_venv else "RUN SETUP AGAIN",
            icon="inventory",
            on_click=lambda: run_action(install_dependencies),
        ).props(
            "color=positive" if not has_venv else "outline"
        ).classes("of-md-btn w-full")

    def step_hardware():
        caption(
            "Which hardware does this rig have? The wizard skips the "
            "steps for anything you don't have, and OpenFlight's "
            "launch settings follow your answers (you can change them "
            "later in Settings)."
        )

        status_row(True, "OPS243 radar", "required")

        def toggle(key, value):
            hardware = state["hardware"]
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
                render()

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
                    value=bool(state["hardware"].get(key)),
                    on_change=lambda event, key=key: toggle(key, event.value),
                ).classes("text-body2")

                ui.label(hint).classes(
                    "text-caption opacity-60 flex-grow text-right"
                )

    def step_iwr():
        caption(
            "Checks that the IWR6843 answers on its USB serial port "
            "(ttyUSB*). Stop OpenFlight first, it owns the radar "
            "while it runs."
        )

        ui.button(
            "CHECK IWR6843", icon="radar",
            on_click=lambda: run_action(
                lambda: run_check(run_iwr_check, iwr_result_label)
            ),
        ).props("color=primary").classes("of-md-btn w-full")

        result_text(state["results"].get(state["step"]))

    def step_inclinometer():
        caption(
            "Adafruit LIS3DH on the Pi header: red 3.3V pin 17, black "
            "GND pin 20, blue SDA pin 3, yellow SCL pin 5 (never 5 V). "
            "Mount it flat with the Y arrow pointing at the ball. It "
            "answers on I2C 0x18."
        )

        async def read_sensor():
            ok, report, permission = await inclinometer_read()
            state["results"][state["step"]] = report
            state["i2c_permission"] = permission

        async def fix_i2c_permission():
            if await inclinometer_allow_i2c():
                state["i2c_permission"] = False
                state["results"][state["step"]] = (
                    "Added to the i2c group. It applies after a reboot."
                )
                require_reboot()

        async def calibrate():
            try:
                reference = float(reference_field.value or 0)
            except (TypeError, ValueError):
                notify("Enter the phone level reading in degrees.",
                       type="warning")
                return

            _offset, report = await inclinometer_calibrate(reference)
            state["results"][state["step"]] = report

        ui.button(
            "READ SENSOR", icon="screen_rotation",
            on_click=lambda: run_action(read_sensor),
        ).props("color=primary").classes("of-md-btn w-full")

        if state.get("i2c_permission"):
            ui.button(
                "ALLOW I2C ACCESS", icon="lock_open",
                on_click=lambda: run_action(fix_i2c_permission),
            ).props("color=warning").classes("of-md-btn w-full")

        flags = settings.get("flags") or {}

        with ui.row().classes("w-full items-end no-wrap gap-2"):
            reference_field = ui.number(
                "Floor tilt under the rig (°)",
                value=0.0, step=0.1, format="%.1f",
            ).classes("flex-grow")

            ui.button(
                "CALIBRATE", icon="straighten",
                on_click=lambda: run_action(calibrate),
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

        caption(
            CALIBRATE_HELP + " Antenna tilt: the angle of the TI "
            "antenna face against the enclosure base, not the floor."
        )

        result_text(state["results"].get(state["step"]))

    def step_rolling_buffer():
        caption(
            "Saves rolling buffer mode to the OPS243 radar's memory "
            "and verifies hardware triggers. Power cycle the radar "
            "board when the wizard asks."
        )

        ui.button(
            "OPEN ROLLING BUFFER WIZARD", icon="auto_fix_high",
            on_click=lambda: run_action(start_ops_wizard),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK RADAR", icon="sensors",
            on_click=lambda: run_action(
                lambda: run_verify("ops", verify_rolling_buffer)
            ),
        ).props("outline").classes("of-md-btn w-full")

        status_row(
            bool(state["verified"].get("ops")),
            "Rolling buffer confirmed" if state["verified"].get("ops")
            else "Rolling buffer not confirmed yet",
        )

        result_text(state["results"].get(state["step"]))

    def step_camera():
        caption(
            "Installs OpenFlight's high-speed OV9281 driver for the "
            "running kernel (asks for your password if sudo needs "
            "one), then checks the driver and sensor. A new driver "
            "needs a reboot before the wizard can go on."
        )

        async def install_driver():
            if await install_camera_driver(offer=False):
                state["verified"]["camera"] = False
                save_setup_wizard_state(verified=state["verified"])
                state["results"][state["step"]] = (
                    "Driver installed. Reboot to load it; the wizard "
                    "checks it again right after."
                )
                require_reboot()

        ui.button(
            "INSTALL CAMERA DRIVER", icon="memory",
            on_click=lambda: run_action(install_driver),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK CAMERA DRIVER", icon="camera",
            on_click=lambda: run_action(
                lambda: run_verify("camera", verify_camera_driver)
            ),
        ).props("outline").classes("of-md-btn w-full")

        status_row(
            bool(state["verified"].get("camera")),
            "Camera driver confirmed" if state["verified"].get("camera")
            else "Camera driver not confirmed yet",
        )

        result_text(state["results"].get(state["step"]))

    def step_battery():
        caption(
            "Only for a Geekworm X1202/X1206 UPS: configures I2C, the "
            "battery overlay and the Pi 5 power settings. Skip this "
            "step if your rig has no UPS. If the setup needs a reboot "
            "the wizard asks for it and is verified after."
        )

        async def setup_battery():
            outcome = await setup_geekworm_battery(offer=False)

            if outcome == "reboot":
                state["results"][state["step"]] = (
                    "Battery set up. Reboot to apply it; the setup is "
                    "verified automatically after the reboot."
                )
                require_reboot()
            elif outcome:
                state["results"][state["step"]] = "Battery set up and verified."

        ui.button(
            "SET UP GEEKWORM BATTERY", icon="battery_charging_full",
            on_click=lambda: run_action(setup_battery),
        ).props("color=primary").classes("of-md-btn w-full")

        ui.button(
            "CHECK BATTERY", icon="fact_check",
            on_click=lambda: run_action(
                lambda: run_check(run_battery_check, battery_result_label)
            ),
        ).props("outline").classes("of-md-btn w-full")

        result_text(state["results"].get(state["step"]))

    def step_finish():
        checks = state["checks"] or []
        failing = system_checks_failing(checks)

        status_row(
            not failing if checks else None,
            "System prerequisites",
            f"{len(failing)} need attention" if failing
            else ("ready" if checks else "not checked"),
        )
        status_row(is_installed(), "OpenFlight installed")
        status_row(
            server_python() is not None if is_installed() else False,
            "Dependencies installed",
        )

        status_row(
            bool(state["verified"].get("ops")),
            "OPS243 in rolling buffer mode",
        )

        if state["hardware"].get("camera"):
            status_row(
                bool(state["verified"].get("camera")),
                "Camera driver loaded",
            )

        missing = [
            name for name, ok in (
                ("Rolling buffer", state["verified"].get("ops")),
                ("Camera", not state["hardware"].get("camera")
                 or state["verified"].get("camera")),
            ) if not ok
        ]

        if missing:
            caption(
                "Finish unlocks once these are confirmed: "
                + ", ".join(missing)
                + ". Go back to those steps and run their checks."
            )

        hardware = state["hardware"]
        status_row(
            True, "Hardware",
            ", ".join(["OPS243"] + [
                name for name, key in (
                    ("camera", "camera"), ("battery", "battery"),
                    ("IWR6843", "iwr"), ("inclinometer", "inclinometer"),
                ) if hardware.get(key)
            ]),
        )

        caption(
            "Reboot so the serial, I2C and driver changes "
            "take effect. After the reboot, start OpenFlight from the "
            "Dashboard."
            if state["reboot_needed"] else
            "A reboot is recommended after a first install so every "
            "driver and interface change takes effect."
        )

        async def reboot():
            if not await confirm_action(
                "Reboot the Raspberry Pi now?", "REBOOT",
            ):
                return

            await ensure_start_on_boot()
            mark_setup_wizard_done()
            log("Rebooting after the setup wizard.")

            await power_action("reboot")

        with footer_host:
            def done():
                mark_setup_wizard_done()
                dialog.close()

            done_button = ui.button(
                "DONE", icon="check",
                on_click=done,
            ).props("outline").classes("of-md-btn")

            reboot_button = ui.button(
                "REBOOT NOW", icon="restart_alt",
                on_click=lambda: run_action(reboot),
            ).props("color=warning").classes("of-md-btn")

            if missing:
                done_button.disable()
                reboot_button.disable()

    STEP_BUILDERS = (
        step_system, step_install, step_deps, step_hardware,
        step_rolling_buffer, step_camera, step_battery, step_iwr,
        step_inclinometer, step_finish,
    )

    def render():
        step = state["step"]
        total = len(SETUP_WIZARD_STEPS)

        _safe_set(
            title,
            f"Setup wizard · {step + 1} of {total}: "
            f"{SETUP_WIZARD_STEPS[step]}",
        )
        progress.set_value((step + 1) / total)

        back_button.set_visibility(step > 0)
        next_button.set_visibility(step < total - 1)

        pending_check = None if reboot_gated() else verify_needed(step)

        if pending_check:
            next_button.disable()
        elif not state["busy"]:
            next_button.enable()

        if reboot_gated():
            next_button.set_text("REBOOT TO CONTINUE")
            next_button.props("color=warning icon-right=restart_alt")
        else:
            next_button.props("color=primary icon-right=chevron_right")

            if SETUP_WIZARD_STEPS[step] in (
                "Battery", "IWR6843", "Inclinometer",
            ):
                next_button.set_text(
                    "NEXT" if state["results"].get(step) else "SKIP"
                )
            else:
                next_button.set_text("NEXT")

        body_host.clear()
        footer_host.clear()

        with body_host:
            if reboot_gated():
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    ui.icon("restart_alt", size="sm").classes("text-warning")
                    ui.label(
                        "Reboot to continue. The changes on this step "
                        "only apply after a reboot; the Control Center "
                        "starts again on boot and the wizard picks up here."
                    ).classes("text-body2")

            STEP_BUILDERS[step]()

            if pending_check:
                caption(pending_check + " NEXT unlocks once it passes.")

    render()
    dialog.open()

    # First check runs once the dialog is up; the timer lives in
    # action_host so a body rebuild cannot delete it mid-check.
    if state["checks"] is None:
        with action_host:
            ui.timer(0.1, lambda: run_action(recheck), once=True)

    # Back from the camera driver's reboot: check it straight away.
    if resumed and SETUP_WIZARD_STEPS[state["step"]] == "Camera":
        with action_host:
            ui.timer(
                1.0,
                lambda: run_action(
                    lambda: run_verify("camera", verify_camera_driver)
                ),
                once=True,
            )

# ============================================================
# OpenFlight configuration
# ============================================================

def flag_name(key):
    """Turn a registry key into its CLI flag."""

    return f"--{key.replace('_', '-')}"

def build_command():
    """Build the start-kiosk.sh launch command with all set flags.

    The script consumes --web-port (kiosk port) and --ops-port
    (radar port mapping) itself and forwards every other flag to
    the OpenFlight server unchanged.
    """

    command = [
        bash_executable(),
        str(SOURCE / "scripts" / "start-kiosk.sh"),
    ]

    if settings["ops_port"]:
        command.extend([
            "--ops-port",
            str(settings["ops_port"]),
        ])

    if settings.get("trigger"):
        command.extend([
            "--trigger",
            str(settings["trigger"]),
        ])

    if settings["iwr6843"]:
        command.append("--iwr6843")

    if settings["mock"]:
        command.append("--mock")

    if settings.get("ble"):
        command.append("--ble")

    flag_values = settings.get("flags") or {}

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:

            if key == "ballistics_model":
                model = flag_values.get("ballistics_model")
                if model == "physics":
                    command.append("--ballistics")
                elif model == "legacy":
                    command.append("--no-ballistics")
                continue

            value = flag_values.get(key)

            # Unset means "let OpenFlight use its default".
            if value in (None, "", False):
                continue

            if kind == "bool":
                command.append(flag_name(key))

            else:
                command.append(flag_name(key))
                command.append(str(value))

    if settings["extra_args"].strip():
        command.extend(
            shlex.split(settings["extra_args"])
        )

    return command

# ============================================================
# Process management
# ============================================================

def native_window_guarded(action):
    """Run a native-window action if the kiosk window exists.

    Browser-mode sessions (and torn-down windows) simply skip
    the window control; errors are logged, never fatal.
    """

    try:
        window = app.native.main_window

        if window is not None:
            action(window)

    except Exception as error:
        log(f"Window control failed: {error}")

def minimize_manager():
    """Minimize the manager while OpenFlight owns the screen."""

    native_window_guarded(lambda window: window.minimize())

def restore_manager():
    """Bring the manager back when OpenFlight is gone."""

    native_window_guarded(lambda window: window.restore())

async def read_process_output(proc):
    """Read OpenFlight output in the background."""

    global process

    try:
        while True:
            line = await asyncio.to_thread(
                proc.stdout.readline
            )

            if not line:
                break

            text = line.rstrip()

            log(text)
            maybe_notify_log_error(text)

        await asyncio.to_thread(proc.wait)

        if proc.returncode:
            log(f"OpenFlight exited with code {proc.returncode}.")

            now = monotonic()

            if now - last_error_popup["at"] >= ERROR_NOTIFY_COOLDOWN:
                last_error_popup["at"] = now

                notify(
                    f"OpenFlight exited with code "
                    f"{proc.returncode}.",
                    type="negative",
                    timeout=0,
                    close_button="Dismiss",
                )

        else:
            log("OpenFlight process stopped.")

    except Exception as error:
        log(f"Process reader error: {error}")

    finally:
        if process is proc:
            process = None

        # OpenFlight is gone; give the screen back to the manager.
        restore_manager()
        unpark_kiosk_browser()

        # Status updates must never take the log reader down;
        # UI errors are logged instead of fatal.
        try:
            refresh_status()

        except Exception as error:
            log(f"Could not refresh status: {error}")

async def start_openflight():
    """Launch start-kiosk.sh; OpenFlight stops itself."""

    global process, launching

    # Guard against touch double-taps: the script's instance
    # lock rejects a second server, but without this guard the
    # manager would lose track of the first bash process.
    if launching:
        return

    if is_running():
        log("OpenFlight is already running.")
        return

    if not is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    launching = True

    try:
        # Commit anything typed within the autosave settle window
        # so the launch uses exactly what the UI shows.
        pending_error = flush_pending_settings()

        if pending_error:
            ui.notify(
                f"Start blocked: {pending_error}",
                type="negative",
                timeout=0,
                close_button="Dismiss",
            )
            return

        command = build_command()

        log("Starting OpenFlight...")
        log("$ " + " ".join(command))

        # The manager's own venv must not leak into the kiosk
        # launcher: uv would warn that it does not match the
        # OpenFlight project environment. child_environment() also
        # strips the frozen build's extraction paths, without which
        # chromium inherits the bundled libgcc_s and fails to start.
        launch_env = child_environment(
            PYTHONUNBUFFERED="1",
        )

        try:
            process = subprocess.Popen(
                command,
                cwd=SOURCE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=launch_env,
            )

            # Run the reader inside the client's slot context so
            # the UI calls it makes (log view, notifications)
            # resolve; a bare asyncio task has no slot and every
            # UI call would fail with "slot stack is empty".
            background_tasks.create(
                read_process_output(process),
                name="openflight-process-reader",
                context=ui.context.client,
            )

            log(f"OpenFlight started. PID: {process.pid}")

            # Minimize only after a real spawn; the reader task
            # restores the window whenever OpenFlight exits.
            minimize_manager()

            # Headless builds: close the chromium kiosk outright
            # to free its memory; reopened when OpenFlight exits.
            schedule_kiosk_park(process)

            notify(
                "OpenFlight launched.",
                type="positive",
                timeout=2,
            )

        except Exception as error:
            log(f"Could not start OpenFlight: {error}")

            notify(
                "Could not start OpenFlight.",
                type="negative",
            )

        refresh_status()

    finally:
        launching = False

# ============================================================
# Settings
# ============================================================

def apply_configuration():
    """Validate and persist the Settings-tab controls.

    Returns None on success, or an error message that the
    autosave indicator can show.
    """

    try:
        if web_port_input.value is None:
            raise ValueError("Control Center port is empty")

        web_port = int(web_port_input.value)

        if not 1 <= web_port <= 65535:
            raise ValueError("Invalid Control Center port")

        ops_port = (ops_port_input.value or "").strip()

        # The OPS "port" is a serial device (e.g. /dev/ttyAMA0,
        # /dev/serial/by-id/..., COM3), not a TCP port number.
        # Only reject emptiness quirks and characters that could
        # not appear in any real device path.
        if ops_port:
            bad_chars = [
                char
                for char in ops_port
                if not (
                    char.isalnum()
                    or char in "/:\\._-"
                )
            ]

            if bad_chars:
                raise ValueError(
                    "Invalid OPS243 serial port "
                    f"({''.join(sorted(set(bad_chars)))[:10]!r})"
                )

        old_port = settings["web_port"]

        # Dev repository URLs: blank is allowed and means "use the
        # built-in default at read time".
        openflight_repo = (openflight_repo_input.value or "").strip()
        manager_repo = (manager_repo_input.value or "").strip()

        for repo_value, repo_label in (
            (openflight_repo, "OpenFlight repository"),
            (manager_repo, "Manager repository"),
        ):
            if repo_value and not repo_value.startswith(
                ("http://", "https://", "git@")
            ):
                raise ValueError(
                    f"Invalid {repo_label} URL: {repo_value!r}"
                )

        settings["openflight_repo"] = openflight_repo
        settings["manager_repo"] = manager_repo

        settings["branch"] = branch_input.value or "main"
        settings["web_port"] = web_port
        settings["ops_port"] = ops_port
        settings["trigger"] = trigger_input.value
        settings["iwr6843"] = iwr_checkbox.value
        settings["mock"] = mock_checkbox.value
        settings["ble"] = ble_checkbox.value
        settings["extra_args"] = extra_args_input.value

        settings["flags"] = save_flag_values()

        save_settings()

        update_config_summary()

        saved_widget_values.clear()
        saved_widget_values.update(save_widget_values())

        log("Configuration autosaved.")

        if settings["web_port"] != old_port:
            notify(
                "Port change applies after the Control Center restarts.",
                type="warning",
                timeout=4,
            )

        return None

    except (ValueError, TypeError) as error:
        return str(error)

# ============================================================
# Advanced flag UI
# ============================================================

def iwr6843_config_default():
    """OpenFlight's default --iwr6843-config, or "" if unreadable."""

    try:
        match = re.search(
            r"""^DEFAULT_IWR6843_CONFIG\s*=\s*["']([^"']+)["']""",
            (SOURCE / "src" / "openflight" / "iwr6843" / "monitor.py")
            .read_text(encoding="utf-8"),
            re.MULTILINE,
        )

    except OSError:
        return ""

    return match.group(1) if match else ""

def iwr6843_config_options(current=""):
    """Picker options: Default, every config/iwr6843_*.cfg, `current`.

    Values are the repo-relative paths the flag takes (start-kiosk.sh
    runs the server from the OpenFlight checkout), the same list
    OpenFlight's own firmware checks offer. A custom path that is not
    in the folder stays selectable.
    """

    default = iwr6843_config_default()

    options = {
        "": f"Default ({Path(default).name})" if default else "Default",
    }

    try:
        for path in sorted((SOURCE / "config").glob("iwr6843_*.cfg")):
            options[f"config/{path.name}"] = path.name
    except OSError:
        pass

    if current and current not in options:
        options[current] = f"{current} (custom)"

    return options

def set_iwr6843_config_value(widget, value):
    """Select `value` in the picker, adding it first if it is new."""

    value = value or ""

    if value not in widget.options:
        widget.set_options(iwr6843_config_options(value))

    widget.value = value

def create_flag_input(key, kind, hint, choices=None):
    """Create one advanced-flag control in the Settings tab."""

    saved = (settings.get("flags") or {}).get(key)

    if key == "ballistics_model":
        label = "--ballistics / --no-ballistics"
    else:
        label = flag_name(key)

    with ui.column().classes("w-full gap-0 mb-2"):
        if kind == "bool":
            widget = ui.checkbox(label, value=bool(saved))

        elif kind == "choice":
            if key == "ballistics_model":
                options = {"": "Default", **choices}
            else:
                options = {"": "Default"}
                for item in choices:
                    options[item] = item

            widget = ui.select(
                options,
                label=label,
                value=saved if saved else "",
            ).classes("w-full")

        elif kind in ("int", "float"):
            widget = ui.number(
                label,
                value=saved,
            ).classes("w-full")

        elif key == "iwr6843_config":
            # A text flag shown as a picker of the checkout's cfgs.
            # Typing still adds a custom path; the stored value stays
            # the plain path, so QRs and the command are unchanged.
            widget = ui.select(
                iwr6843_config_options(saved or ""),
                label=label,
                value=saved or "",
                with_input=True,
                new_value_mode="add-unique",
            ).classes("w-full")

            def refresh_config_options(_event=None, picker=widget):
                # Re-list on open: an OpenFlight update can add cfgs.
                picker.set_options(
                    iwr6843_config_options(picker.value or ""),
                    value=picker.value or "",
                )

            widget.on("popup-show", refresh_config_options)

        else:
            widget = ui.input(
                label,
                value=saved if saved else "",
            ).classes("w-full")

        ui.label(hint).classes("text-caption opacity-60")

    flag_controls[key] = widget

    return widget

def save_flag_values():
    """Collect and validate advanced flag values from the UI.

    Returns the dict to store, or raises ValueError on bad input.
    """

    values = {}

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            raw = flag_controls[key].value

            if kind == "bool":
                # Store booleans explicitly, even when False. If
                # unset flags were omitted instead, DEFAULT_
                # SETTINGS flags would silently re-enable them
                # (absent == "use default") on the next start.
                values[key] = bool(raw)
                continue

            if kind in ("int", "float"):
                if raw is None or raw == "":
                    # Explicitly unset: stored as null so it stays
                    # unset after the defaults merge on reload.
                    values[key] = None
                    continue

                try:
                    number = float(raw)
                except (TypeError, ValueError):
                    raise ValueError(
                        f"{flag_name(key)} needs a number"
                    )

                values[key] = (
                    int(number)
                    if kind == "int"
                    else number
                )

                continue

            # Any flag with a value (text/choice): an empty entry
            # is stored as "" so switching back to "Default" is a
            # persisted choice, not an invitation for the default
            # to resurrect on the next load.
            values[key] = (
                str(raw) if raw is not None else ""
            ).strip()

    return values

# ============================================================
# OpenFlight cloud uploader
# ============================================================
#
# OpenFlight's `openflight-cloud` uploader keeps its server and its
# device token in ~/.config/openflight/cloud.json (mode 0600). The
# manager changes only the endpoint there and pairs through the
# uploader's own `link` command, so the file stays OpenFlight's. The
# endpoint is deliberately NOT a manager setting: it never travels
# in exports, profiles or settings QRs.

CLOUD_CONFIG_PATH = Path.home() / ".config" / "openflight" / "cloud.json"

# OpenFlight's own default, used only when its source cannot be read.
_CLOUD_ENDPOINT_FALLBACK = "https://flightweb.fly.dev"

_CLOUD_LINK_LINE = re.compile(r"Go to (\S+) and enter code:\s*(\S+)")

# Settings-tab widgets, assigned by build_ui().
cloud_endpoint_input = None
cloud_status_label = None
cloud_link_button = None
cloud_raw_switch = None

def cloud_default_endpoint():
    """The upload server OpenFlight uses when none is configured."""

    config_source = SOURCE / "src" / "openflight" / "cloud" / "config.py"

    try:
        match = re.search(
            r"""^DEFAULT_ENDPOINT\s*=\s*["']([^"']+)["']""",
            config_source.read_text(encoding="utf-8"),
            re.MULTILINE,
        )

        if match:
            return match.group(1).rstrip("/")

    except OSError:
        pass

    return _CLOUD_ENDPOINT_FALLBACK

def load_cloud_config():
    """cloud.json as a dict; {} when it is absent or unreadable."""

    try:
        data = json.loads(CLOUD_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}

def cloud_endpoint_override():
    """The configured server, or "" when OpenFlight's default applies."""

    endpoint = str(load_cloud_config().get("endpoint") or "")
    endpoint = endpoint.strip().rstrip("/")

    return "" if endpoint == cloud_default_endpoint() else endpoint

def cloud_endpoint():
    """The server uploads actually go to."""

    return cloud_endpoint_override() or cloud_default_endpoint()

def _write_cloud_config(data):
    """Atomically write cloud.json, never world-readable (bearer token)."""

    CLOUD_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)

    temporary = CLOUD_CONFIG_PATH.with_name(CLOUD_CONFIG_PATH.name + ".tmp")

    descriptor = os.open(
        str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")

    os.chmod(temporary, 0o600)
    os.replace(temporary, CLOUD_CONFIG_PATH)

def normalize_cloud_endpoint(value):
    """A typed server as stored: "" for OpenFlight's default.

    Raises ValueError for anything that is not an http(s) URL.
    """

    endpoint = (value or "").strip().rstrip("/")

    if endpoint and not endpoint.startswith(("http://", "https://")):
        raise ValueError(f"Invalid cloud upload server: {endpoint!r}")

    return "" if endpoint == cloud_default_endpoint() else endpoint

def cloud_is_linked():
    """True when cloud.json holds a device token and id."""

    data = load_cloud_config()

    return bool(data.get("device_token") and data.get("device_id"))

def cloud_server_healthy(endpoint, timeout=6):
    """True when `endpoint` answers the uploader's health check."""

    import urllib.request

    try:
        with urllib.request.urlopen(
                f"{endpoint.rstrip('/')}/v1/health",
                timeout=timeout) as response:
            return 200 <= response.status < 300

    except Exception:
        return False

def set_cloud_endpoint(value):
    """Point the uploader at `value`; blank means OpenFlight's default.

    A device token belongs to the server that issued it, so a real
    server change clears the link: uploads stop until the rig is
    linked to the new server. Returns True when the rig was unlinked
    by the change. Raises ValueError for a URL that is not http(s).
    """

    endpoint = normalize_cloud_endpoint(value)

    if endpoint == cloud_endpoint_override():
        return False

    data = load_cloud_config()
    unlinked = bool(data.get("device_token") or data.get("device_id"))

    if endpoint:
        data["endpoint"] = endpoint
    else:
        data.pop("endpoint", None)   # OpenFlight falls back to its default

    if "device_token" in data or "device_id" in data:
        data["device_token"] = ""
        data["device_id"] = ""

    try:
        _write_cloud_config(data)
    except OSError as error:
        raise ValueError(f"Could not save the cloud server: {error}")

    log(f"Cloud upload server set to {endpoint or cloud_default_endpoint()}"
        + (" (default)" if not endpoint else "")
        + ("; this rig was unlinked from the previous server."
           if unlinked else "."))

    return unlinked

def cloud_status_text():
    """One line on where uploads go and whether this rig is linked."""

    data = load_cloud_config()
    endpoint = cloud_endpoint()

    if data.get("device_token") and data.get("device_id"):
        state = "linked"

        if data.get("enabled") is False:
            state += ", uploads paused"

        return (f"{state.capitalize()} to {endpoint} "
                f"(device {str(data['device_id'])[:8]})")

    return f"Not linked to {endpoint}. Uploads are off until you link."

def refresh_cloud_status():
    """Re-read cloud.json into the Settings-tab cloud controls."""

    if cloud_status_label is not None:
        _safe_set(cloud_status_label, cloud_status_text())

    if cloud_link_button is not None:
        _safe_set(cloud_link_button,
                  "RELINK CLOUD" if cloud_is_linked() else "LINK CLOUD")

    if cloud_raw_switch is not None:
        cloud_raw_switch.set_value(
            load_cloud_config().get("upload_raw") is True)

async def run_cloud_cli(*arguments, timeout=180):
    """Run `openflight-cloud <arguments>` in OpenFlight's venv.

    Returns (succeeded, output lines). The uploader never prints the
    device token, so its output is safe to log and show.
    """

    python = await asyncio.to_thread(server_python)

    if python is None or not is_installed():
        return False, ["OpenFlight is not installed."]

    command = [str(python), "-m", "openflight.cloud.cli", *arguments]

    log("$ openflight-cloud " + " ".join(arguments))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            command,
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    except subprocess.TimeoutExpired:
        return False, [f"Timed out after {timeout} s."]

    except OSError as error:
        return False, [f"Could not run the uploader: {error}"]

    lines = (result.stdout or "").strip().splitlines()

    for line in lines:
        log(f"[cloud] {line}")

    return result.returncode == 0, lines

async def confirm_action(question, action_label):
    """A yes/no dialog; True only when the action is confirmed."""

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        ui.label(question).classes("text-body1")

        with ui.row().classes("w-full"):
            ui.button(
                "CANCEL", icon="close",
                on_click=lambda: dialog.submit(False),
            ).classes("of-md-btn flex-grow")

            ui.button(
                action_label, icon="check",
                on_click=lambda: dialog.submit(True),
            ).classes("of-md-btn flex-grow").props("color=primary")

    return await dialog is True

async def link_cloud(on_finish=None):
    """Pair this rig with the upload server via `openflight-cloud link`.

    The uploader prints a code and polls the server until the code is
    approved on its /link page (or expires), then stores the device
    token itself. The dialog mirrors the code, plus a QR of the /link
    page so a phone can open it.
    """

    if not is_installed():
        notify("Install OpenFlight first.", type="negative")
        return

    python = await asyncio.to_thread(server_python)

    if python is None:
        notify("OpenFlight's Python environment is missing. "
               "Run the setup first.", type="negative")
        return

    endpoint = cloud_endpoint()

    log(f"Linking this rig to the cloud at {endpoint}...")

    try:
        proc = await asyncio.to_thread(
            subprocess.Popen,
            [str(python), "-u", "-m", "openflight.cloud.cli", "link"],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )

    except OSError as error:
        log(f"Cloud link could not start: {error}")
        notify("Could not start the cloud link. Check logs.",
               type="negative")
        return

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        ui.label("LINK CLOUD").classes(
            "of-section text-subtitle1 font-bold")

        with ui.row().classes("items-center no-wrap gap-4"):
            link_qr = ui.image("").classes("of-qr-image").props(
                "fit=contain")
            link_qr.set_visibility(False)

            with ui.column().classes("of-qr-text"):
                code_label = ui.label("").classes(
                    "text-h4 font-mono font-bold")

                message = ui.label(
                    f"Contacting {endpoint}..."
                ).classes("text-caption")

        cancelled = {"on": False}

        def cancel():
            if proc.poll() is None:
                cancelled["on"] = True
                proc.terminate()
            else:
                dialog.close()

        close_button = ui.button(
            "CANCEL", icon="close", on_click=cancel,
        ).classes("of-md-btn w-full")

    dialog.open()

    last_line = ""

    try:
        while True:
            line = await asyncio.to_thread(proc.stdout.readline)

            if not line:
                break

            text = line.strip()

            if not text:
                continue

            last_line = text
            log(f"[cloud] {text}")

            match = _CLOUD_LINK_LINE.search(text)

            if match:
                link_url, code = match.groups()

                _safe_set(code_label, code)
                _safe_set(message,
                          f"Open {link_url} (or scan the QR), sign in "
                          "and approve this code.")

                try:
                    link_qr.set_source(
                        "data:image/png;base64,"
                        + render_settings_qr(link_url))
                    link_qr.set_visibility(True)
                except Exception:
                    pass   # the code and URL still show

        await asyncio.to_thread(proc.wait)

    except Exception as error:
        log(f"Cloud link error: {error}")

        if proc.poll() is None:
            proc.terminate()

    if cancelled["on"]:
        log("Cloud link cancelled.")
        dialog.close()

    elif proc.returncode == 0:
        log("Cloud link complete.")

        _safe_set(message, f"Linked to {endpoint}. Uploads are on.")
        _safe_set(close_button, "CLOSE")

        notify("This rig is linked to the cloud.", type="positive",
               timeout=5)

    else:
        _safe_set(message, f"Not linked: {last_line or 'see Logs'}")
        _safe_set(close_button, "CLOSE")

    if on_finish is not None:
        on_finish()

# ============================================================
# Settings export / import
# ============================================================

SETTINGS_FILE_TYPES = ("JSON files (*.json)",)

# QR handoff between the manager and a phone: the whole settings
# payload is compact JSON, zlib-deflated and base64url'd. The
# current payload (OFC1) carries ALL settings with compacted key
# names, so a rig's full configuration transfers exactly as-is
# even when the receiving rig has different defaults; the legacy
# full format (OFM1) remains decode-able.
QR_PAYLOAD_PREFIX = "OFM1:"
QR_COMPACT_PREFIX = "OFC1:"

PREVIEW_PATH = Path("/tmp/of_qr_preview.jpg")
QR_RESULT_PATH = Path("/tmp/of_qr_result.json")

_QR_ALPHABET = (
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz-_"
)

def _qr_keymap():
    """Settings names -> 2-char compact codes (deterministic)."""

    keys = [
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ]

    for _group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, _kind, _hint, _choices in entries:
            keys.append(key)

    return {
        key: _QR_ALPHABET[index // 64] + _QR_ALPHABET[index % 64]
        for index, key in enumerate(keys)
    }

def _qr_code_reverse():
    return {code: name for name, code in _qr_keymap().items()}

def _flag_default(key, kind):
    """Starting value a flag has when absent from settings."""

    default_flags = DEFAULT_SETTINGS.get("flags") or {}

    if key in default_flags:
        return default_flags[key]

    return (
        False if kind == "bool"
        else None if kind in ("int", "float")
        else ""
    )

def settings_qr_payload():
    """The configuration as a MINIMIZED QR payload (OFC1).

    Space tricks, in order of impact:
      - booleans: only True-valued flags are encoded (absent
        decodes to False on the receiver)
      - unset/empty values are omitted (decode falls back to
        "not passed")
      - whole floats are written without the trailing ".0"
      - key names become 2-character codes
    Booleans and unset states therefore do not survive
    manager-version differences, but same-version managers
    decode to exactly the sending rig's effective values.
    """

    keymap = _qr_keymap()

    top = {}

    for key in (
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ):
        value = settings.get(key)

        if value in (None, "", False):
            continue

        top[keymap[key]] = value

    flags = settings.get("flags") or {}

    compact = {"s": top, "f": {}}

    for group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            value = flags.get(key, _flag_default(key, kind))
            code = keymap[key]

            if kind == "bool":
                if value:
                    compact["f"][code] = 1

                continue

            if value in (None, ""):
                continue

            if isinstance(value, float) and value.is_integer():
                value = int(value)

            compact["f"][code] = value

    blob = base64.urlsafe_b64encode(
        zlib.compress(json.dumps(compact, separators=(",", ":"))
                      .encode("utf-8"), 9)
    ).decode("ascii")

    return QR_COMPACT_PREFIX + blob

def parse_qr_payload(payload):
    """Decode a QR payload into sanitized settings, or None."""

    try:
        text = (payload or "").strip()

        if text.startswith(QR_COMPACT_PREFIX):
            blob = text[len(QR_COMPACT_PREFIX):]

            raw = zlib.decompress(
                base64.urlsafe_b64decode(blob.encode("ascii"))
            ).decode("utf-8")

            compact = json.loads(raw)
            reverse = _qr_code_reverse()

            if not isinstance(compact, dict):
                return None

            merged = {
                **DEFAULT_SETTINGS,
                "flags": {**DEFAULT_SETTINGS.get("flags", {})},
            }

            for code, value in (compact.get("s") or {}).items():
                name = reverse.get(code)

                if name in merged and name != "flags":
                    merged[name] = value

            for code, value in (compact.get("f") or {}).items():
                name = reverse.get(code)

                if name is not None:
                    merged["flags"][name] = value

            return _sanitize_imported_settings(merged)

        if text.startswith(QR_PAYLOAD_PREFIX):
            # Legacy OFM1: full-JSON format from earlier builds.
            blob = text[len(QR_PAYLOAD_PREFIX):]

            raw = zlib.decompress(
                base64.urlsafe_b64decode(blob.encode("ascii"))
            ).decode("utf-8")

            return _sanitize_imported_settings(json.loads(raw))

        return _sanitize_imported_settings(json.loads(text))

    except Exception:
        return None

def render_settings_qr(payload):
    """Render a payload as a PNG (base64 data URI) via segno.

    Scale is generous: fewer, fatter modules decode far better
    in low-resolution camera frames.
    """

    import segno

    qr = segno.make(payload, error="l")

    buffer = io.BytesIO()
    qr.save(buffer, kind="png", scale=12, border=4, light="#f4f2ec")

    return base64.b64encode(buffer.getvalue()).decode("ascii")


CAMERA_QR_SCRIPT = r'''
import json
import os
import sys
import time
from pathlib import Path

PREVIEW_PATH = "/tmp/of_qr_preview.jpg"
RESULT_PATH = "/tmp/of_qr_result.json"

result = {"ok": False, "payload": "", "error": "", "attempts": []}

def write_result():
    """Publish the current status for the manager dialog."""

    try:
        Path(RESULT_PATH).write_text(json.dumps(result))
    except Exception:
        pass

def finish():
    """Write the result for the manager and release everything."""

    write_result()

    global picam

    try:
        if picam is not None:
            picam.stop()
            picam.close()   # full release, OpenFlight needs it next
    except Exception:
        pass

    picam = None

    print(json.dumps(result))

try:
    # The camera stack normally lives in the repo venv (camera
    # extra). Only if that is missing, fall back to the
    # Raspberry Pi OS dist-packages that OpenFlight's uv venv
    # uses with system-site-packages.
    try:
        import cv2  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        from picamera2 import Picamera2  # noqa
    except ImportError:
        dist = str(Path("/usr/lib/python3/dist-packages"))

        if dist not in sys.path:
            sys.path.append(dist)

        import cv2  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        from picamera2 import Picamera2  # noqa
except Exception as error:
    result = {"ok": False,
              "payload": "",
              "error": f"camera stack unavailable: {error!r}"}
    finish()
    raise SystemExit(0)

# ZXing-C++ is the decoder: it finds, de-skews and decodes in one
# pass, and reads codes OpenCV's QRCodeDetector only locates. The
# manager installs it on demand; when that failed (offline rig),
# OpenCV still decodes, just worse.
try:
    import zxingcpp  # noqa: PLC0415  pylint: disable=import-outside-toplevel
except Exception:
    zxingcpp = None

if zxingcpp is not None:
    try:
        from importlib.metadata import version  # noqa: PLC0415
        result["decoder"] = "zxing-cpp " + version("zxing-cpp")
    except Exception:
        result["decoder"] = "zxing-cpp"
else:
    result["decoder"] = "opencv (fallback)"

timeout = float(sys.argv[1]) if len(sys.argv) > 1 else 45.0

picam = None

# The camera may be briefly held by OpenFlight (running, or still
# releasing hardware after its shutdown), so retry the init with
# a widening back-off.
for wait in (0, 3, 6, 12):
    if wait:
        time.sleep(wait)

    try:
        picam = Picamera2()
        break
    except Exception as error:
        result["attempts"].append(str(error))

if picam is None:
    try:
        cameras = [
            str(camera)
            for camera in Picamera2.global_camera_info()
        ]
    except Exception:
        cameras = []

    result["error"] = (
        "camera init failed after all attempts "
        f"(libcamera cameras detected: {len(cameras)}: {cameras})"
    )
    finish()
    raise SystemExit(0)

try:
    # Ask for the highest resolution the ov9281 pipeline accepts:
    # the sensor is 1280x800 native; the 320x200 often seen in
    # production is just OpenFlight's configured size, not a
    # hardware limit. Highest-to-lowest, so QR decoding gets the
    # sharpest input available.
    for size in ((1280, 800), (1280, 720), (640, 480), (320, 200)):
        try:
            picam.configure(picam.create_video_configuration(
                main={"size": size, "format": "RGB888"},
                buffer_count=6,
                display=None,
                encode=None,
            ))
            break
        except Exception as config_error:
            result["attempts"].append(
                f"config {size} rejected: {config_error}")

    picam.start()

    # Publish what we are actually running at: the scanner dialog
    # shows this so the operator knows the real resolution.
    try:
        result["resolution"] = str(
            picam.camera_configuration()["main"]["size"])
    except Exception:
        result["resolution"] = "unknown"

    result["frames"] = 0

    write_result()

    # Let exposure settle towards a bright phone screen.
    time.sleep(0.8)

    deadline = time.time() + timeout

    def barcode_valid(barcode):
        """A ZXing result that decoded cleanly (not just located)."""

        valid = getattr(barcode, "valid", None)

        if valid is not None:
            return bool(valid)

        return not getattr(barcode, "error", None)

    # read_barcodes keywords vary across zxing-cpp releases:
    # return_errors (2.3+) also reports QRs that were located but
    # failed to decode, which drives the "QR visible" counter. The
    # first call form the installed version accepts is kept.
    qr_format = getattr(
        getattr(zxingcpp, "BarcodeFormat", None), "QRCode", None)

    read_forms = [
        {"formats": qr_format, "return_errors": True},
        {"formats": qr_format},
        {},
    ]

    def zxing_read(gray):
        """Return (decoded text or "", QR located in the frame)."""

        for index, form in enumerate(read_forms):
            kwargs = {k: v for k, v in form.items() if v is not None}

            try:
                found = zxingcpp.read_barcodes(gray, **kwargs)
            except TypeError:
                continue

            del read_forms[:index]   # remember the accepted form
            break
        else:
            raise RuntimeError("zxingcpp.read_barcodes rejected "
                               "every call form")

        for barcode in found:
            if barcode_valid(barcode) and barcode.text:
                return barcode.text, True

        return "", bool(found)

    detector = cv2.QRCodeDetector() if zxingcpp is None else None

    def opencv_read(gray):
        """Fallback decoder when ZXing-C++ is not installed."""

        text, points, _ = detector.detectAndDecode(gray)

        return text or "", points is not None

    decode = zxing_read if zxingcpp is not None else opencv_read

    while time.time() < deadline:
        try:
            frame = picam.capture_array()

            # Decoded at the camera's own resolution. "RGB888"
            # delivers BGR byte order, which cv2 expects.
            gray = (
                frame if frame.ndim == 2
                else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            )

            text, qr_visible = decode(gray)

            # A washed-out phone screen: stretch the contrast and
            # give the decoder one more look at the same frame.
            if not text:
                text, seen_again = decode(cv2.equalizeHist(gray))
                qr_visible = qr_visible or seen_again

            if qr_visible:
                result["qr_seen"] = (
                    int(result.get("qr_seen", 0)) + 1)

            # Preview for the manager dialog, written atomically.
            ok, buffer = cv2.imencode(
                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])

            if ok:
                Path(PREVIEW_PATH + ".tmp").write_bytes(buffer.tobytes())
                os.replace(PREVIEW_PATH + ".tmp", PREVIEW_PATH)

            result["frames"] = int(result.get("frames", 0)) + 1
            write_result()

        except Exception:
            continue

        if text:
            result["payload"] = text.strip()
            break

finally:
    finish()
'''

async def show_settings_qr():
    """Display the current settings as a scannable QR code."""

    error = apply_configuration()

    if error:
        ui.notify(
            f"Cannot export: {error}",
            type="negative",
        )
        return

    payload = settings_qr_payload()
    png = render_settings_qr(payload)

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-qr-card"):
        with ui.row().classes("items-center no-wrap gap-4"):
            ui.image(f"data:image/png;base64,{png}").classes(
                "of-qr-image"
            ).props("fit=contain")

            ui.label(
                "Photograph this to carry every setting and "
                "flag. To import on another rig: show this QR "
                "from your phone (or any QR generator) and tap "
                "SCAN QR FROM CAMERA there."
            ).classes("text-caption opacity-60 of-qr-text")

        ui.button("CLOSE", icon="close", on_click=dialog.close
                  ).classes("of-md-btn w-full")

    dialog.open()

async def scan_settings_from_camera():
    """Live camera preview; scan for a settings QR until decoded.

    Runs the capture in a subprocess of the OpenFlight venv and
    mirrors its frames into the dialog; the subprocess fully
    releases the camera on every exit path.
    """

    if not is_installed():
        ui.notify("Install OpenFlight first.", type="negative")
        return

    python = await ensure_camera_packages()

    if python is None:
        ui.notify(
            "Camera stack unavailable. "
            "Stop OpenFlight and try again.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    log("Opening camera preview; looking for a settings QR...")

    # The camera's usual owner is the OpenFlight server itself;
    # refuse early with a clear message instead of retrying into
    # a wall.
    try:
        check = await asyncio.to_thread(
            subprocess.run,
            ["pgrep", "-f", "openflight-server"],
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=5,
        )

        if check.returncode == 0:
            pids = " ".join(check.stdout.split())

            log(f"Scan blocked: openflight-server running ({pids})")

            ui.notify(
                "OpenFlight is running and owns the camera. "
                "Stop it first, then scan.",
                type="warning",
                timeout=0,
                close_button="Dismiss",
            )
            return

    except Exception:
        pass  # pgrep unavailable: let the scan script report

    PREVIEW_PATH.unlink(missing_ok=True)
    QR_RESULT_PATH.unlink(missing_ok=True)

    proc = await asyncio.to_thread(
        subprocess.Popen,
        [str(python), "-I", "-c", CAMERA_QR_SCRIPT, "60"],
        cwd=SOURCE,
        env=child_environment(),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )

    dialog = ui.dialog().props("persistent")

    with dialog, ui.card().classes("of-scan-card"):
        with ui.row().classes("items-center no-wrap gap-4"):
            with ui.element("div").classes("of-scan-wrap"):
                preview = ui.image("").classes(
                    "of-qr-image of-mirror of-preview"
                )
                with ui.element("div").classes("of-scan-guide"):
                    pass

            with ui.column().classes("of-scan-info"):
                status_message = ui.label(
                    "Starting camera..."
                ).classes("text-caption of-scan-message")

                status_resolution = ui.label("").classes(
                    "text-caption font-mono"
                )

                status_frames = ui.label("").classes(
                    "text-caption font-mono"
                )

                status_seen = ui.label("").classes(
                    "text-caption font-mono of-scan-accent"
                )

        running = {"on": True}

        stop_button = ui.button(
            "STOP PREVIEW",
            icon="close",
            on_click=lambda: (
                proc.terminate()
                if running["on"] and proc.poll() is None
                else dialog.close()
            ),
        ).classes("of-md-btn w-full")

    dialog.open()

    preview_signature = ""

    try:
        frames_checked = 0

        while True:
            await asyncio.sleep(0.5)

            if proc.poll() is not None:
                break

            # Live scan diagnostics from the capture script.
            try:
                scan_state = json.loads(
                    QR_RESULT_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                scan_state = None

            if isinstance(scan_state, dict) and (
                    scan_state.get("resolution")
                    or scan_state.get("frames") is not None):
                frames_checked = int(
                    scan_state.get("frames", 0))

                resolution = str(
                    scan_state.get("resolution", "unknown"))

                decoder = str(scan_state.get("decoder", ""))

                seen = int(scan_state.get("qr_seen", 0))

                _safe_set(
                    status_resolution,
                    f"resolution: {resolution}"
                    + (f" · {decoder}" if decoder else ""),
                )

                _safe_set(
                    status_frames,
                    f"frames scanned: {frames_checked}",
                )

                if seen:
                    _safe_set(
                        status_seen,
                        f"QR visible: {seen} (decoding)",
                    )

                else:
                    _safe_set(status_seen, "")

            try:
                bytes_read = PREVIEW_PATH.read_bytes()
            except OSError:
                continue

            signature = len(bytes_read)

            if signature == preview_signature:
                continue

            preview_signature = signature

            # Simple source swap on a live ui.image: this is the
            # revision that reliably displays on the kiosk. Throttled
            # to ~2 fps so the per-frame flash stays modest.
            encoded = base64.b64encode(bytes_read).decode("ascii")
            source = f"data:image/jpeg;base64,{encoded}"

            try:
                with preview.client:
                    preview.set_source(source)
            except RuntimeError:
                # Client deleted: the dialog was closed/rebuilt.
                break

        out, _ = await asyncio.to_thread(proc.communicate)

        outcome = _parse_ops_check_output(out)

    except Exception as error:
        log(f"Preview error: {error}")

        if proc.poll() is None:
            proc.terminate()

        await asyncio.to_thread(proc.communicate)

    _safe_set(stop_button, "CLOSE")

    result = None

    try:
        text = QR_RESULT_PATH.read_text(encoding="utf-8")
        result = json.loads(text)
    except (OSError, json.JSONDecodeError):
        pass

    if not result and outcome:
        result = outcome

    payload = (result or {}).get("payload") or ""

    if result and result.get("decoder"):
        log(f"QR decoder: {result['decoder']}")

    if not result or not result.get("ok") and not payload:
        error = str((result or {}).get("error", "unknown"))

        log(f"Camera QR scan failed: {error}")

        if result and result.get("busy"):
            _safe_set(status_message, "Camera busy: Is OpenFlight running?")
        else:
            _safe_set(status_message, f"Scan failed: {error[:80]}")

        return

    payload = result.get("payload") or ""

    if not payload:
        _safe_set(status_message, "No QR decoded. Try brightness/focus.")
        return

    cleaned = parse_qr_payload(payload)

    if cleaned is None:
        log(f"QR decoded but not recognized: {payload[:60]}...")

        _safe_set(status_message, "That QR is not a settings QR.")
        return

    # Show what would change and let the operator approve it.
    changes = settings_diff_lines(cleaned)

    if not changes:
        _safe_set(status_message, "No changes: the QR matches this rig.")

        ui.notify(
            "The scanned QR matches the current settings.",
            type="info",
            timeout=4,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"The QR would change {len(changes)} "
            + ("setting:" if len(changes) == 1 else "settings:")
        ).classes("of-section text-caption")

        with ui.scroll_area().classes("of-diff-scroll"):
            for line in changes:
                ui.label(line).classes(
                    "text-caption font-mono of-diff-line"
                )

        with ui.row().classes("w-full"):
            ui.button(
                "DISCARD",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow").props("color=negative")

            ui.button(
                "IMPORT",
                icon="download",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    approved = await confirm

    if approved is not True:
        _safe_set(status_message, "Import discarded.")

        log("Camera QR import discarded by the operator.")

        ui.notify("Import discarded.", type="info", timeout=3)
        return

    # The update channel belongs to the rig, not the export: an
    # imported file never moves a rig on or off beta.
    cleaned["update_channel"] = settings.get("update_channel", "stable")
    cleaned["show_logs"] = bool(settings.get("show_logs", False))
    cleaned["active_profile"] = str(settings.get("active_profile") or "")

    settings.clear()
    settings.update(cleaned)

    save_settings()

    _apply_settings_to_widgets()

    update_config_summary()

    _safe_set(status_message, "Settings imported from the QR.")

    log("Settings imported from camera-scanned QR "
        f"({len(changes)} changes).")

    ui.notify(
        "Settings imported from the QR.",
        type="positive",
        timeout=5,
    )

def settings_diff_lines(incoming):
    """Human-readable old -> new lines for a QR/settings import."""

    def fmt(kind, value):
        if value in (None, ""):
            return "not set"

        if kind == "bool":
            return "on" if value else "off"

        # Imports store numbers as floats; 35 and 35.0 are the same
        # setting and must not show up as a change.
        if isinstance(value, float) and value.is_integer():
            value = int(value)

        return str(value)

    lines = []

    for key in (
        "branch", "web_port", "ops_port", "trigger",
        "iwr6843", "mock", "ble", "extra_args",
        "openflight_repo", "manager_repo",
    ):
        new = incoming.get(key)
        old = settings.get(key)

        if new != old:
            lines.append(f"{key}: {old!r} -> {new!r}")

    old_flags = settings.get("flags") or {}
    new_flags = incoming.get("flags") or {}

    for group_name, entries in ADVANCED_FLAG_GROUPS:
        for key, kind, _hint, _choices in entries:
            new = new_flags.get(key, _flag_default(key, kind))
            old = old_flags.get(key, _flag_default(key, kind))

            old_text = fmt(kind, old)
            new_text = fmt(kind, new)

            # Compare formatted values: None and "" mean the same
            # thing ("not passed") and must not produce noise.
            if old_text == new_text:
                continue

            lines.append(
                f"{flag_name(key)}: "
                f"{old_text} -> {new_text}"
            )

    return lines

# ============================================================
# Running profiles
# ============================================================
#
# Named snapshots of the shooting configuration. A profile captures
# everything that changes between rigs' use cases (radar, trigger,
# flags) but deliberately excludes machine-level keys: the web port,
# the OpenFlight branch and the dev repository URLs. Applying a
# profile switches the live configuration in one tap; the QR share
# stays tied to the configuration that is currently active.

PROFILE_EXCLUDED_KEYS = (
    "branch", "web_port", "openflight_repo", "manager_repo",
    "update_channel", "show_logs", "active_profile",
)

def _profile_path(name):
    return PROFILES_DIR / f"{name}.json"

def list_profiles():
    """Sorted profile names found on disk."""

    try:
        return sorted(
            path.stem for path in PROFILES_DIR.glob("*.json")
        )

    except OSError:
        return []

def profile_snapshot():
    """The current settings minus the machine-level keys."""

    return {
        key: value
        for key, value in settings.items()
        if key not in PROFILE_EXCLUDED_KEYS
    }

def _profile_name_valid(name):
    import re

    return bool(name) and bool(
        re.fullmatch(r"[\w\-().][\w \-().]{0,63}", name)
    )

async def save_profile():
    """Snapshot the current configuration under the given name."""

    name = (profile_name_input.value or "").strip()

    if not _profile_name_valid(name):
        notify(
            "Profile name: use letters, numbers, spaces, dots, "
            "dashes or parentheses.",
            type="warning",
        )
        return

    pending_error = flush_pending_settings()

    if pending_error:
        ui.notify(
            f"Blocked: {pending_error}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    existed = _profile_path(name).exists()

    try:
        write_json_atomic(_profile_path(name), profile_snapshot())

    except OSError as io_error:
        log(f"Profile save failed: {io_error}")

        notify(
            "Profile save failed. Check logs.",
            type="negative",
        )
        return

    log(f"Profile {'overwritten' if existed else 'saved'}: {name}")

    _set_active_profile(name)

    notify(
        f"Profile {name} "
        + ("overwritten" if existed else "saved")
        + ".",
        type="positive",
        timeout=4,
    )

    _refresh_profile_ui()

def _set_active_profile(name):
    """Remember which profile the rig is running and refresh."""

    settings["active_profile"] = name or ""
    save_settings()
    update_config_summary()

_profile_state_cache = {}

def active_profile_state():
    """(name, state) for the Dashboard's profile card.

    state is "none" (no profile applied), "saved" (settings match
    the profile file), "edited" (changed since it was applied) or
    "missing" (the profile file was deleted or is unreadable).
    """

    name = str(settings.get("active_profile") or "")

    if not name:
        return "", "none"

    path = _profile_path(name)

    try:
        stat = path.stat()
        key = (name, stat.st_mtime_ns, stat.st_size)

        profile = _profile_state_cache.get(key)

        if profile is None:
            profile, _source = read_json_with_backup(path)

            if profile is None:
                return name, "missing"

            _profile_state_cache.clear()
            _profile_state_cache[key] = profile

    except (OSError, json.JSONDecodeError):
        return name, "missing"

    if not isinstance(profile, dict):
        return name, "missing"

    merged = _sanitize_imported_settings({**settings, **profile})

    if merged is None:
        return name, "missing"

    return name, ("edited" if settings_diff_lines(merged) else "saved")

def _profile_apply_merged(merged):
    """Replace the per-profile keys and refresh the whole UI."""

    for key, value in merged.items():
        # machine-level keys (branch, ports, repo URLs) survive a
        # profile switch: they belong to the rig, not the profile.
        if key in PROFILE_EXCLUDED_KEYS:
            continue

        settings[key] = value

    save_settings()
    _apply_settings_to_widgets()
    update_config_summary()

async def apply_profile():
    """Switch the live configuration to the Settings-tab selection."""

    await apply_profile_by_name(profile_select.value)

async def apply_profile_by_name(name):
    """Switch the live configuration to the named profile."""

    if not name:
        notify("Pick a profile first.", type="info", timeout=3)
        return

    pending_error = flush_pending_settings()

    if pending_error:
        ui.notify(
            f"Blocked: {pending_error}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    profile, source = read_json_with_backup(_profile_path(name))

    if source == "backup":
        log(f"Profile {name} was damaged; using its backup copy.")

    if profile is None:
        log(f"Profile read failed ({name}): {source or 'missing'}")

        notify(
            "Could not read that profile.",
            type="negative",
        )
        return

    if not isinstance(profile, dict):
        notify("That profile file is not valid.", type="negative")
        return

    merged = _sanitize_imported_settings({**settings, **profile})

    if merged is None:
        notify("That profile file is not valid.", type="negative")
        return

    changes = settings_diff_lines(merged)

    if not changes:
        _set_active_profile(name)

        notify(
            f"{name} matches the current configuration.",
            type="info",
            timeout=4,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-loc-card"):
        ui.label(
            f"Applying {name} changes "
            f"{len(changes)} setting"
            + ("" if len(changes) == 1 else "s") + ":"
        ).classes("of-section text-subtitle2 font-bold")

        with ui.scroll_area().classes("of-diff-scroll"):
            for line in changes:
                ui.label(line).classes(
                    "text-body2 font-mono of-diff-line"
                )

        with ui.row().classes("w-full"):
            ui.button(
                "DISCARD",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow").props("color=negative")

            ui.button(
                "APPLY",
                icon="download",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    approved = await confirm

    if approved is not True:
        notify("Profile switch discarded.", type="info", timeout=3)
        return

    settings["active_profile"] = name

    _profile_apply_merged(merged)

    log(f"Profile applied: {name} ({len(changes)} changes).")

    notify(f"Profile {name} applied.", type="positive", timeout=4)

async def delete_profile():
    """Remove the selected profile file from the rig."""

    name = profile_select.value

    if not name:
        notify("Pick a profile first.", type="info", timeout=3)
        return

    def do_delete():
        target = _profile_path(name)

        try:
            target.unlink(missing_ok=True)
            backup_path(target).unlink(missing_ok=True)

        except OSError as io_error:
            log(f"Profile delete failed: {io_error}")

            notify("Profile delete failed. Check logs.", type="negative")
            return

        log(f"Profile deleted: {name}")

        if settings.get("active_profile") == name:
            _set_active_profile("")

        notify(f"Profile {name} deleted.", type="positive", timeout=4)
        _refresh_profile_ui()

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"Delete profile {name} from this rig?"
        ).classes("of-section text-caption")

        with ui.row().classes("w-full"):
            ui.button(
                "KEEP",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow")

            ui.button(
                "DELETE",
                icon="delete",
                on_click=lambda: confirm.submit(True),
            ).props("color=negative").classes("of-md-btn flex-grow")

    if await confirm is True:
        do_delete()

# Every profile select widget across pages, filled by build_ui.
profile_widget_selects = []

def _refresh_profile_ui():
    """Reload every profile select's options from disk."""

    for select in profile_widget_selects:
        if select is None:
            continue

        try:
            with select.client:
                select.options = list_profiles()

                if select.value not in select.options:
                    select.value = None

                select.update()

        except Exception:
            pass

def _sanitize_imported_settings(data):
    """Validate an exported settings dict.

    Returns a clean settings dict, or None when the file is not a
    recognizable export. Unknown/invalid values are ignored in
    favour of the current defaults; flag keys outside the registry
    are dropped.
    """

    if not isinstance(data, dict):
        return None

    clean = {
        **DEFAULT_SETTINGS,
        "flags": {**DEFAULT_SETTINGS.get("flags", {})},
    }

    for key, value in data.items():
        if key != "flags" and key in clean:
            clean[key] = value

    flags_in = data.get("flags")

    if isinstance(flags_in, dict):
        for _group_name, entries in ADVANCED_FLAG_GROUPS:
            for key, kind, _hint, choices in entries:

                if key not in flags_in:
                    continue

                value = flags_in[key]

                if kind == "bool":
                    clean["flags"][key] = bool(value)

                elif kind in ("int", "float"):
                    if value in (None, ""):
                        # Explicitly unset in the export; keep it
                        # unset instead of resurrecting defaults.
                        clean["flags"][key] = None
                        continue

                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        clean["flags"][key] = None
                        continue

                    clean["flags"][key] = (
                        int(number)
                        if kind == "int"
                        else number
                    )

                elif key == "ballistics_model":
                    if value is None or value in ("", "physics", "legacy"):
                        clean["flags"][key] = "" if value is None else value

                elif kind == "choice":
                    if value is None or value == "" or value in choices:
                        clean["flags"][key] = value if value is not None else ""

                else:
                    if value is None:
                        clean["flags"][key] = ""
                    elif isinstance(value, str):
                        clean["flags"][key] = value.strip()

    try:
        clean["web_port"] = int(clean["web_port"])

        if not 1 <= clean["web_port"] <= 65535:
            raise ValueError(clean["web_port"])

    except (TypeError, ValueError):
        clean["web_port"] = DEFAULT_SETTINGS["web_port"]

    if clean.get("trigger") not in ("sound", "speed", "hardware"):
        clean["trigger"] = DEFAULT_SETTINGS["trigger"]

    for key in ("ops_port", "extra_args"):
        if not isinstance(clean.get(key), str):
            clean[key] = DEFAULT_SETTINGS[key]

    for key in ("openflight_repo", "manager_repo"):
        if not isinstance(clean.get(key), str):
            clean[key] = DEFAULT_SETTINGS[key]

    clean["iwr6843"] = bool(clean.get("iwr6843"))
    clean["mock"] = bool(clean.get("mock"))
    clean["ble"] = bool(clean.get("ble"))

    return clean

def _apply_settings_to_widgets():
    """Push the current settings into the Settings-tab controls."""

    try:
        branch_input.set_value(settings["branch"])
        ops_port_input.set_value(settings.get("ops_port", ""))
        trigger_input.set_value(settings["trigger"])
        iwr_checkbox.value = settings["iwr6843"]
        ble_checkbox.value = settings.get("ble", False)
        mock_checkbox.value = settings["mock"]
        web_port_input.value = settings["web_port"]
        extra_args_input.value = settings.get("extra_args", "")
        openflight_repo_input.value = settings.get("openflight_repo", "")
        manager_repo_input.value = settings.get("manager_repo", "")

        flag_values = settings.get("flags") or {}

        for _group_name, entries in ADVANCED_FLAG_GROUPS:
            for key, kind, _hint, _choices in entries:
                widget = flag_controls.get(key)

                if widget is None:
                    continue

                value = flag_values.get(key)

                if kind == "bool":
                    widget.value = bool(value)

                elif kind == "choice":
                    widget.value = value if value else ""

                elif key == "iwr6843_config":
                    # A picker rejects values it does not list.
                    set_iwr6843_config_value(widget, value)

                elif value in (None, ""):
                    widget.value = (
                        None if kind in ("int", "float") else ""
                    )

                else:
                    widget.value = value

        saved_widget_values.clear()
        saved_widget_values.update(save_widget_values())

        log("Settings controls refreshed.")

    except Exception as error:
        log(f"Could not refresh settings controls: {error}")

async def export_settings_file():
    """Export all settings and flags to a JSON file."""

    error = apply_configuration()

    if error:
        notify(
            f"Cannot export: {error}",
            type="negative",
        )
        return

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    default_name = f"settings-export-{timestamp}.json"

    target = None

    try:
        import webview

        window = app.native.main_window

        if window is not None:
            chosen = await window.create_file_dialog(
                webview.FileDialog.SAVE,
                directory=str(Path.home()),
                save_filename=default_name,
                file_types=SETTINGS_FILE_TYPES,
            )

            if chosen:
                target = Path(chosen[0])

    except Exception:
        target = None

    fallback = False

    if target is None:
        target = BACKUPS / default_name
        fallback = True

    try:
        target.write_text(
            json.dumps(settings, indent=2),
            encoding="utf-8",
        )

    except OSError as io_error:
        log(f"Export failed: {io_error}")

        notify(
            "Export failed. Check logs.",
            type="negative",
        )
        return

    log(f"Settings exported: {target}")

    notify(
        f"Exported to {target}"
        + (" (no file dialog in this session)" if fallback else ""),
        type="positive",
        timeout=0 if fallback else 4,
        close_button="Dismiss",
    )

def _import_candidate_dirs():
    """(label, folder, depth) places a settings file is likely to be."""

    home = Path.home()

    places = [
        ("Backups", BACKUPS, 1),
        ("Profiles", PROFILES_DIR, 1),
        ("Downloads", home / "Downloads", 1),
        ("Desktop", home / "Desktop", 1),
        ("Documents", home / "Documents", 1),
        ("Home", home, 1),
    ]

    # USB drives: Raspberry Pi OS mounts them under /media/<user>/.
    for media_root in (Path("/media") / home.name, Path("/media"), Path("/mnt")):
        try:
            for mount in sorted(media_root.iterdir()):
                if mount.is_dir() and not mount.name.startswith("."):
                    places.append((f"USB · {mount.name}", mount, 2))

        except OSError:
            continue

    return places

def list_importable_settings_files(limit=60):
    """JSON files a settings import can use, newest first.

    Returns [(path, place label, modified datetime)].
    """

    found = {}

    for label, folder, depth in _import_candidate_dirs():
        patterns = ["*.json"] + (["*/*.json"] if depth > 1 else [])

        for pattern in patterns:
            try:
                for path in folder.glob(pattern):
                    if path.name == SETTINGS_FILE.name:
                        continue

                    try:
                        if not path.is_file() or path.stat().st_size > 512_000:
                            continue

                        resolved = path.resolve()

                        if resolved in found:
                            continue

                        found[resolved] = (
                            path,
                            label,
                            datetime.fromtimestamp(path.stat().st_mtime),
                        )

                    except OSError:
                        continue

            except OSError:
                continue

    return sorted(
        found.values(), key=lambda item: item[2], reverse=True,
    )[:limit]

async def import_settings_file():
    """Import settings and flags from an exported JSON file.

    The kiosk has no native file dialog, so a touch list shows the
    JSON files in the backups folder, the usual home folders and
    any USB drive; UPLOAD takes a file from the browser instead
    (useful when the Control Center is opened from a laptop).
    """

    picker = ui.dialog()

    with picker, ui.card().classes("of-import-card"):
        ui.label("Import settings").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Pick an export or backup. Files are listed from "
            "~/.openflight/backups, Downloads, Desktop, Documents, "
            "your home folder and USB drives."
        ).classes("text-caption opacity-60")

        list_box = ui.scroll_area().classes("of-import-list")
        list_box.props('content-style="width: 100%"')

        def fill_list():
            list_box.clear()

            files = list_importable_settings_files()

            with list_box:
                if not files:
                    ui.label(
                        "No JSON files found. Plug in a USB drive or use "
                        "EXPORT SETTINGS first."
                    ).classes("text-caption opacity-60")

                for path, label, modified in files:
                    with ui.element("div").classes(
                        "of-import-row"
                    ).on(
                        "click",
                        lambda _e, path=path: picker.submit(("path", path)),
                    ):
                        ui.icon("description").classes("of-import-icon")

                        with ui.column().classes("gap-0 of-import-text"):
                            ui.label(path.name).classes("of-import-name")
                            ui.label(
                                f"{label} · "
                                f"{modified.strftime('%b %d, %Y %H:%M')}"
                            ).classes("of-import-meta")

        fill_list()

        async def on_upload(event):
            try:
                content = await event.file.read()

            except Exception as read_error:
                log(f"Upload read failed: {read_error}")
                content = b""

            name = getattr(event.file, "name", "") or "upload.json"

            picker.submit(("upload", name, content))

        with ui.row().classes("w-full no-wrap items-center"):
            ui.button(
                "RESCAN",
                icon="refresh",
                on_click=fill_list,
            ).props("outline").classes("of-md-btn")

            uploader = ui.upload(
                auto_upload=True,
                max_files=1,
                on_upload=on_upload,
            ).props('accept=".json,application/json"').classes("hidden")

            ui.button(
                "UPLOAD FROM THIS DEVICE",
                icon="upload_file",
                on_click=lambda: uploader.run_method("pickFiles"),
            ).props("outline").classes("of-md-btn flex-grow")

            ui.button(
                icon="close",
                on_click=lambda: picker.submit(None),
            ).props("flat round").tooltip("Cancel")

    choice = await picker

    if not choice:
        return

    if choice[0] == "path":
        source = choice[1]
        source_name = source.name

        try:
            data = json.loads(source.read_text(encoding="utf-8"))

        except (OSError, json.JSONDecodeError) as io_error:
            log(f"Import failed reading {source}: {io_error}")

            notify(f"Could not read {source.name}.", type="negative")
            return

    else:
        _kind, source_name, content = choice
        source = source_name

        try:
            data = json.loads(
                content.decode("utf-8") if isinstance(content, bytes)
                else str(content)
            )

        except (UnicodeDecodeError, json.JSONDecodeError) as parse_error:
            log(f"Import failed parsing upload {source_name}: {parse_error}")

            notify(f"Could not read {source_name}.", type="negative")
            return

    cleaned = _sanitize_imported_settings(data)

    if cleaned is None:
        notify(
            f"{source_name} is not a settings export.",
            type="negative",
        )
        return

    # The update channel belongs to the rig, not the export: an
    # imported file never moves a rig on or off beta.
    cleaned["update_channel"] = settings.get("update_channel", "stable")
    cleaned["show_logs"] = bool(settings.get("show_logs", False))
    cleaned["active_profile"] = str(settings.get("active_profile") or "")

    changes = settings_diff_lines(cleaned)

    if not changes:
        notify(
            f"{source_name} matches the current configuration.",
            type="info",
            timeout=4,
        )
        return

    confirm = ui.dialog().props("persistent")

    with confirm, ui.card().classes("of-qr-card"):
        ui.label(
            f"Importing {source_name} changes {len(changes)} setting"
            + ("" if len(changes) == 1 else "s") + ":"
        ).classes("of-section text-caption")

        with ui.scroll_area().classes("of-diff-scroll"):
            for line in changes:
                ui.label(line).classes(
                    "text-caption font-mono of-diff-line"
                )

        with ui.row().classes("w-full"):
            ui.button(
                "DISCARD",
                icon="block",
                on_click=lambda: confirm.submit(False),
            ).classes("of-md-btn flex-grow").props("color=negative")

            ui.button(
                "IMPORT",
                icon="file_upload",
                on_click=lambda: confirm.submit(True),
            ).classes("of-md-btn flex-grow").props("color=positive")

    if await confirm is not True:
        notify("Import discarded.", type="info", timeout=3)
        return

    settings.clear()
    settings.update(cleaned)

    save_settings()

    _apply_settings_to_widgets()

    update_config_summary()

    log(f"Settings imported: {source}")

    notify(
        f"Imported {source_name}",
        type="positive",
        timeout=4,
    )

def flush_pending_settings():
    """Persist unsaved Settings-tab changes before acting on them.

    START and the hardware tools must never act on a value you
    just typed but that the autosave settle window (1.5 s) has
    not committed yet. Returns None, or an error message.
    """

    if save_widget_values() == saved_widget_values:
        return None

    return apply_configuration()

async def _run_hw_check(script, arguments, timeout):
    """Run one hardware check script; return parsed JSON or None."""

    python = await asyncio.to_thread(server_python)

    if python is None:
        return None

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-I", "-c", script, *arguments],
            cwd=SOURCE,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None

    return _parse_ops_check_output(result.stdout)

async def adapt_defaults_to_hardware():
    """Probe the rig and enable/disable capability defaults.

    Battery → geekworm provider on/off; OPS243 → detected
    serial port or auto-detect; camera → capture flags on
    only when the high-speed driver and sensor both answer.
    Returns human-readable per-hardware lines for the log.
    """

    report = []

    battery = await _run_hw_check(BATTERY_CHECK_SCRIPT, ["geekworm"], 30)

    if battery and battery.get("ok") and battery.get("available"):
        settings["flags"]["battery"] = "geekworm"

        report.append(
            f"Battery: detected at "
            f"{battery.get('battery_percent')}% - enabled"
        )
    else:
        settings["flags"].pop("battery", None)
        report.append("Battery: not detected - disabled")

    # OPS243: try the configured/default port first, then fall
    # back to a USB auto-detect pass.
    ops = await _run_hw_check(
        OPS_CHECK_SCRIPT, [str(settings.get("ops_port") or "")], 60
    )

    if not (ops and ops.get("ok")):
        ops = await _run_hw_check(OPS_CHECK_SCRIPT, [""], 60)

    if ops and ops.get("ok"):
        if ops.get("port"):
            settings["ops_port"] = str(ops.get("port"))

        report.append(
            f"OPS243: found on {ops.get('port')} "
            f"@ {ops.get('baud')} baud - port set"
        )
    else:
        settings["ops_port"] = ""
        report.append(
            "OPS243: not found - port reset to auto-detect"
        )

    camera = await _run_hw_check(CAMERA_CHECK_SCRIPT, [], 60)

    camera_ok = (
        bool(camera)
        and camera.get("ok")
        and camera.get("stock_backup")
        and camera.get("loaded")
        and bool(camera.get("cameras"))
    )

    if camera_ok:
        settings["flags"].setdefault("camera_capture", True)

        report.append(
            "Camera: high-speed driver + sensor found - enabled"
        )
    else:
        settings["flags"].pop("camera_capture", None)
        settings["flags"].pop("camera_shot_analysis", None)

        report.append(
            "Camera: driver/sensor check failed - disabled"
        )

    iwr = await _run_hw_check(IWR_CHECK_SCRIPT, [], 30)

    if iwr and iwr.get("ok"):
        if iwr.get("detected"):
            settings["iwr6843"] = True

            report.append(
                f"IWR6843: found on {iwr.get('port')} - enabled"
            )
        else:
            settings["iwr6843"] = False

            report.append(
                "IWR6843: no CLI reply on ttyUSB* - disabled"
            )
    else:
        # Probe itself failed (no driver/venv): leave the
        # default rather than disabling a working radar.
        report.append(
            "IWR6843: probe unavailable - left enabled"
        )

    return report

async def load_default_settings():
    """Reset every setting and flag to its default value.

    The current configuration is backed up first, so a reset is
    always reversible from Settings → IMPORT SETTINGS. After the
    reset the rig is probed (battery, OPS243, camera) and the
    capability flags are adapted to what actually answers.
    """

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUPS / f"settings-backup-{timestamp}.json"

    try:
        backup.write_text(
            json.dumps(settings, indent=2),
            encoding="utf-8",
        )

    except OSError as io_error:
        log(f"Default reset aborted: backup failed: {io_error}")

        notify(
            "Could not back up current settings; reset aborted.",
            type="negative",
        )
        return

    settings.clear()
    settings.update({
        **DEFAULT_SETTINGS,
        "flags": {**DEFAULT_SETTINGS.get("flags", {})},
    })

    save_settings()

    _apply_settings_to_widgets()

    update_config_summary()

    log(f"Settings reset to defaults. Backup: {backup}")

    notify(
        "Defaults loaded. Detecting hardware "
        "(battery, OPS243, camera; up to ~2 minutes)...",
        type="info",
        timeout=8,
    )

    report = await adapt_defaults_to_hardware()

    save_settings()

    _apply_settings_to_widgets()

    update_config_summary()

    for line in report:
        log(f"Hardware adapt: {line}")

    notify(
        "Hardware-adapted defaults saved. "
        + " | ".join(item.split(" - ")[0] for item in report),
        type="positive",
        timeout=0,
        close_button="Dismiss",
    )

# ============================================================
# Manager self-update
# ============================================================

# Dashboard banner elements, filled by build_ui. The row carries
# two phases: UPDATE MANAGER while a newer release is out there,
# then CLOSE NOW once the download is on disk.
update_ui = {"row": None, "label": None, "button": None,
             "restart": None, "tag": None, "downloaded": None}

# Update-check failure streak: one log line per outage, not one
# per 15-minute poll.
_update_check_failed = False

def _version_tuple(text):
    """Sortable key for a release tag, or None for non-versions.

    'v0.1.2' -> ((0, 1, 2), (1,)); prerelease tags such as
    'v0.3.0-beta.2' or 'v0.3.0-rc1' sort below their final release
    and by their dotted suffix. Numeric suffix parts compare as
    numbers, so beta.10 follows beta.9.
    """

    match = re.fullmatch(
        r"v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?",
        (text or "").strip(),
    )

    if not match:
        return None

    numbers = tuple(int(part) for part in match.group(1).split("."))

    # Pad so v0.3 and v0.3.0 compare equal.
    numbers = numbers + (0,) * max(0, 3 - len(numbers))

    if not match.group(2):
        return (numbers, (1,))

    parts = []

    for piece in re.findall(r"\d+|[A-Za-z]+", match.group(2)):
        if piece.isdigit():
            parts.append((0, int(piece), ""))
        else:
            parts.append((1, 0, piece.lower()))

    return (numbers, (0, *parts))

def _is_prerelease(tag):
    """True for tags carrying a prerelease suffix (v1.2.0-beta.1)."""

    key = _version_tuple(tag)

    return bool(key) and key[1][0] == 0

def update_channel():
    """The manager's self-update channel: "stable" or "beta"."""

    return "beta" if settings.get("update_channel") == "beta" else "stable"

def _update_offer_valid(tag):
    """Whether tag is worth installing over the running build.

    Anything strictly newer qualifies. A rig that has left beta for
    stable while running a prerelease may also take the newest
    stable release even when it is older: that is the way back.
    """

    mine = _version_tuple(APP_VERSION)
    theirs = _version_tuple(tag)

    if not (mine and theirs):
        return False

    if theirs > mine:
        return True

    return (
        update_channel() == "stable"
        and _is_prerelease(APP_VERSION)
        and not _is_prerelease(tag)
    )

def _latest_release_tag(api):
    """Newest release tag on this rig's channel (raises on errors).

    Stable reads /releases/latest, which GitHub never points at a
    prerelease or draft. Beta lists recent releases and takes the
    highest version across prereleases and full releases alike, so
    a beta rig also moves on to a stable that supersedes the beta.
    """

    import urllib.request

    if update_channel() != "beta":
        request = urllib.request.Request(
            f"{api}/releases/latest",
            headers={"User-Agent": "openflight-manager"},
        )

        with urllib.request.urlopen(request, timeout=10) as response:
            return str(json.load(response).get("tag_name") or "")

    request = urllib.request.Request(
        f"{api}/releases?per_page=30",
        headers={"User-Agent": "openflight-manager"},
    )

    with urllib.request.urlopen(request, timeout=10) as response:
        releases = json.load(response)

    best_tag, best_key = "", None

    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or release.get("draft"):
            continue

        tag = str(release.get("tag_name") or "")
        key = _version_tuple(tag)

        if key and (best_key is None or key > best_key):
            best_tag, best_key = tag, key

    return best_tag

def _update_available():
    """Newest manager release tag, or None when nothing to do.

    Frozen builds only: the running version comes from the tag the
    CI baked in. Returns the tag when it is genuinely newer on this
    rig's channel (or the way back to stable, see
    _update_offer_valid), and None on same/older/unknown (a failed
    check must not nag or block the operator).
    """

    if not APP_VERSION:
        return None

    try:
        api = _manager_repo_api()

        if not api:
            # A non-GitHub mirror in the dev settings: no releases
            # API to poll, so stay quiet rather than fail forever.
            return None

        tag = _latest_release_tag(api)

    except Exception as error:
        # A permanently offline rig would log one of these every 15
        # minutes; only the first failure of a streak speaks, and a
        # later success resets it.
        global _update_check_failed

        if not _update_check_failed:
            log(f"Update check failed: {error}")
            _update_check_failed = True

        return None

    _update_check_failed = False

    if _update_offer_valid(tag):
        return tag

    return None

def _remove_path(path):
    """Remove a file or a folder, quietly.

    Onefile installs keep the previous binary as a plain file, which
    shutil.rmtree(ignore_errors=True) silently leaves behind.
    """

    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass

def _fetch_release_checksum(url):
    """The SHA-256 hex digest published at url (raises on failure).

    The file is sha256sum's own output ("<hex>  <name>"); only the
    first field is used.
    """

    import urllib.request

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "openflight-manager"},
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read(4096).decode("ascii", "replace")
    except Exception as error:
        raise OSError(
            f"No checksum published for this release ({error}); "
            "not installing."
        ) from error

    field = (text.split() or [""])[0].lower()

    if not re.fullmatch(r"[0-9a-f]{64}", field):
        raise OSError("The release's checksum file is not a SHA-256 "
                      "digest; not installing.")

    return field

def _looks_runnable(path):
    """Whether path is an executable ELF file, or a onedir folder
    holding one."""

    path = Path(path)

    if path.is_dir():
        path = path / "openflight-manager"

    try:
        with path.open("rb") as handle:
            magic = handle.read(4)
    except OSError:
        return False

    return magic == b"\x7fELF" and os.access(path, os.X_OK)

# Update rollback
#
# After a self-update the previous build is kept as
# ~/.openflight/openflight-manager.prev and UPDATE_PENDING_FILE
# records the new tag and how many times it has been launched.
# Every launcher (desktop entry, menu entry, boot unit) runs
# ROLLBACK_SCRIPT before the manager: the first launch is the new
# build's try; if it is launched again and the new build never
# confirmed a clean start, the script swaps .prev back in and
# leaves ROLLED_BACK_FILE for the restored build to report.
UPDATE_PENDING_FILE = ROOT / "update-pending"
ROLLED_BACK_FILE = ROOT / "update-rolled-back"
ROLLBACK_SCRIPT = ROOT / "rollback-check.sh"
PREVIOUS_BINARY = ROOT / "openflight-manager.prev"

# Seconds a new build must keep serving (or the first page it
# serves) before its update counts as good.
UPDATE_CONFIRM_SECONDS = 20.0

ROLLBACK_SCRIPT_TEXT = """\
#!/bin/sh
# Written by OpenFlight Manager. Runs before every launch: when a
# self-update's new build was launched before and never reported a
# clean start, put the previous build back.
T="$HOME/.openflight"
P="$T/update-pending"
BIN="$T/openflight-manager"
PREV="$T/openflight-manager.prev"
[ -f "$P" ] || exit 0
if ! [ -e "$PREV" ]; then rm -f "$P"; exit 0; fi
n=$(sed -n 1p "$P"); tag=$(sed -n 2p "$P")
case "$n" in ''|*[!0-9]*) n=0;; esac
n=$((n + 1))
if [ "$n" -lt 2 ]; then
    printf '%s\\n%s\\n' "$n" "$tag" > "$P"
    exit 0
fi
rm -rf "$BIN.failed"
mv -f "$BIN" "$BIN.failed" 2>/dev/null
if mv -f "$PREV" "$BIN"; then
    printf '%s\\n' "$tag" > "$T/update-rolled-back"
    rm -f "$P"
    mkdir -p "$T/logs"
    echo "[rollback] $tag did not start; restored the previous build" >> "$T/logs/manager.log"
else
    mv -f "$BIN.failed" "$BIN" 2>/dev/null
fi
exit 0
"""

def write_rollback_script():
    """Install ROLLBACK_SCRIPT (best effort; launchers skip it when
    it is missing)."""

    try:
        if not ROLLBACK_SCRIPT.exists() \
                or ROLLBACK_SCRIPT.read_text(encoding="utf-8") \
                != ROLLBACK_SCRIPT_TEXT:
            write_text_atomic(ROLLBACK_SCRIPT, ROLLBACK_SCRIPT_TEXT,
                              backup=False)

        ROLLBACK_SCRIPT.chmod(0o755)

    except OSError as error:
        log(f"Could not write the rollback check: {error}")

def _arm_update_rollback(tag):
    """Record a fresh update so a failed first start rolls back."""

    write_rollback_script()

    try:
        write_text_atomic(UPDATE_PENDING_FILE, f"0\n{tag}\n",
                          backup=False)
        log(f"Kept the previous build until {tag} starts cleanly.")

    except OSError as error:
        # Without the marker there is nothing to roll back to on
        # purpose: drop .prev rather than keep 100+ MB around.
        log(f"Could not arm the update rollback: {error}")
        _remove_path(PREVIOUS_BINARY)

def _pending_update_tag():
    try:
        lines = UPDATE_PENDING_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    return lines[1].strip() if len(lines) > 1 else ""

_update_confirm_lock = threading.Lock()

def confirm_update_started(reason):
    """The new build is up: drop the rollback copy and marker."""

    with _update_confirm_lock:
        tag = _pending_update_tag()

        if tag is None or tag != (APP_VERSION or ""):
            return

        UPDATE_PENDING_FILE.unlink(missing_ok=True)
        _remove_path(PREVIOUS_BINARY)

        log(f"Update to {tag} confirmed ({reason}); removed the "
            "previous build.")

# Shown once on the first page (see inject_client_scripts).
_startup_notes = []

def startup_notes():
    """Messages for the operator from this start's recovery checks."""

    notes = list(_startup_notes)

    if settings_recovery_note:
        notes.insert(0, settings_recovery_note)

    return notes

def note_update_startup():
    """Called early in main(): report a rollback, and start the
    clock that confirms a pending update."""

    try:
        failed = ROLLED_BACK_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        failed = None

    if failed is not None:
        ROLLED_BACK_FILE.unlink(missing_ok=True)

        text = (f"The update to {failed or 'the new version'} did not "
                "start, so the previous version was restored.")

        log(text)
        _startup_notes.append(text)

    # Keep the script current on every start, so launchers that
    # call it always find it.
    if getattr(sys, "frozen", False):
        write_rollback_script()

    tag = _pending_update_tag()

    if tag is None:
        return

    if tag != (APP_VERSION or ""):
        log(f"Update to {tag} is pending, but this is "
            f"{APP_VERSION or 'a source run'}; leaving it.")
        return

    log(f"Update to {tag}: first start; confirming in "
        f"{UPDATE_CONFIRM_SECONDS:g} s.")

    timer = threading.Timer(
        UPDATE_CONFIRM_SECONDS,
        confirm_update_started,
        args=("kept running",),
    )
    timer.daemon = True
    timer.start()

def _download_manager_update(tag):
    """Install the release's package over the current install.

    The release package is a tarball whose top level is always an
    entry named "openflight-manager": the onefile binary today, or
    an application folder in a onedir build. It is downloaded and
    unpacked into a staging folder, then swapped into
    ~/.openflight/ with renames: the running process keeps its old
    inode through the swap, so a failure never leaves a broken
    install.

    Returns True on success.
    """

    ball = None
    stage = None

    try:
        target_exe = Path(sys.executable).resolve()

        # New-style installs run from inside the application folder;
        # legacy onefile installs are the bare file next to it.
        if target_exe.parent.name == "openflight-manager":
            app_dir = target_exe.parent
        else:
            app_dir = target_exe.parent / "openflight-manager"

        base = app_dir.parent
        ball = base / "update.tar.gz"
        stage = base / ".update-stage"
        prev = base / "openflight-manager.prev"

        url = (
            f"{manager_repo_url()}/releases/download/{tag}"
            "/openflight-manager-linux-arm64.tar.gz"
        )

        import hashlib
        import urllib.request

        # The release publishes the tarball's SHA-256 next to it
        # (see the CI Package step). A release without one, or a
        # download that does not match it, is never installed.
        expected = _fetch_release_checksum(url + ".sha256")
        digest = hashlib.sha256()

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "openflight-manager"},
        )

        size = 0

        with urllib.request.urlopen(request, timeout=60) as response, \
                ball.open("wb") as out:
            while True:
                chunk = response.read(1 << 16)

                if not chunk:
                    break

                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)

                if size and size % (16 << 20) < (1 << 16):
                    log(f"Manager update download: {size} bytes...")

        if digest.hexdigest() != expected:
            raise OSError(
                f"Checksum mismatch for {tag}: expected {expected}, "
                f"got {digest.hexdigest()}. Not installing."
            )

        log(f"Manager update {tag}: checksum OK ({expected[:12]}...).")

        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)

        tar_exit = subprocess.run(
            ["tar", "-xzf", str(ball), "-C", str(stage)],
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=300,
        ).returncode

        staged = stage / "openflight-manager"

        if tar_exit != 0 or not staged.exists():
            raise OSError(f"Package extraction failed (tar exit {tar_exit})")

        if not _looks_runnable(staged):
            raise OSError("The downloaded package holds no runnable "
                          "openflight-manager; not installing.")

        _remove_path(prev)

        if app_dir.exists():
            shutil.move(str(app_dir), str(prev))

        shutil.move(str(staged), str(app_dir))

        shutil.rmtree(stage, ignore_errors=True)

        # The previous build stays as .prev until the new one has
        # started once (note_update_startup). The launchers run
        # rollback-check.sh first, which puts .prev back when the
        # new build never got that far.
        if app_dir == INSTALLED_BINARY and prev.exists():
            _arm_update_rollback(tag)
        else:
            _remove_path(prev)

        ball.unlink(missing_ok=True)

        log(f"Manager update installed: {app_dir} "
            f"({size} bytes downloaded).")

        _refresh_installed_launcher()

        return True

    except Exception as error:
        log(f"Manager update failed: {error}")

        try:
            if ball is not None:
                ball.unlink(missing_ok=True)
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            pass

        return False

LAUNCHER_DESKTOP = """\
[Desktop Entry]
Type=Application
Name=OpenFlight Manager
Comment=Downloads (once) and starts the OpenFlight Control Center
Exec=/bin/sh -c 'T="$HOME/.openflight"; LOG="$T/logs"; BASE="https://github.com/Toylerrr/OpenFlight-Manager"; URL="$BASE/releases/latest/download/openflight-manager"; ICON="$BASE/raw/main/photos/manager-logo.png"; BIN="$T/openflight-manager"; mkdir -p "$T" "$LOG"; if ! [ -x "$BIN" ]; then echo "[$(date +%%T)] downloading $URL" >> "$LOG/desktop.log"; a=0; until curl -fsSL "$URL" -o "$T/part" && [ -s "$T/part" ]; do a=$((a+1)); if [ "$a" -ge 3 ]; then notify-send -u critical "OpenFlight" "Download failed - see $LOG/desktop.log" || true; echo "[$(date +%%T)] download from $URL failed after 3 attempts" >> "$LOG/desktop.log"; rm -f "$T/part"; exit 1; fi; echo "[$(date +%%T)] download attempt $a failed; retrying in 5 s" >> "$LOG/desktop.log"; sleep 5; done; chmod +x "$T/part" && mv -f "$T/part" "$BIN" || { echo "[$(date +%%T)] install step failed" >> "$LOG/desktop.log"; exit 1; }; mkdir -p "$HOME/.local/share/icons/hicolor/256x256/apps"; curl -fsSL "$ICON" -o "$HOME/.local/share/icons/hicolor/256x256/apps/openflight-manager.png" || true; echo "[$(date +%%T)] installed from $URL" >> "$LOG/desktop.log"; fi; [ -x "$T/rollback-check.sh" ] && "$T/rollback-check.sh"; exec "$BIN"'
TryExec=curl
Terminal=false
Icon=openflight-manager
Categories=Utility;Electronics;
StartupNotify=true
X-GNOME-UsesNotifications=true
"""

def _refresh_installed_launcher():
    """Keep copied launchers in step with the current install layout.

    The manager installs as the bare onefile binary
    ~/.openflight/openflight-manager. Copies of the launcher in the
    applications menu and on the desktop are rewritten with the
    current Exec shape (LAUNCHER_DESKTOP mirrors the repository's
    openflight-manager.desktop).
    """

    home = Path.home()

    candidates = [
        home / ".local/share/applications"
        / "openflight-manager.desktop",

        home / "Desktop" / "openflight-manager.desktop",
    ]

    for path in candidates:
        try:
            if not path.exists():
                continue

            path.write_text(
                LAUNCHER_DESKTOP, encoding="utf-8", newline="\n"
            )
            path.chmod(0o755)
            log(f"Launcher refreshed: {path}")

        except OSError as error:
            log(f"Could not refresh {path}: {error}")

    # The autostart unit carries the same Exec path; refresh it and
    # reload the user manager so the next boot executes the current
    # install.
    unit = home / ".config/systemd/user" / AUTOSTART_SERVICE

    try:
        if unit.exists():
            unit.write_text(
                MANAGER_UNIT, encoding="utf-8", newline="\n"
            )

            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                env=child_environment(),
                capture_output=True,
                text=True,
                timeout=10,
            )

            log("Autostart unit refreshed.")

    except OSError as error:
        log(f"Could not refresh the autostart unit: {error}")

INSTALLED_BINARY = ROOT / "openflight-manager"

def install_binary_copy():
    """Copy the running frozen binary to ~/.openflight if none is there.

    The launcher and the boot autostart unit both start
    ~/.openflight/openflight-manager. Returns True when that file is
    in place afterwards.
    """

    if not getattr(sys, "frozen", False):
        return INSTALLED_BINARY.is_file()

    try:
        running = Path(sys.executable).resolve()

        if INSTALLED_BINARY.is_dir():
            log(f"Install check: {INSTALLED_BINARY} is a folder "
                "(old layout); leaving it alone.")
            return False

        if INSTALLED_BINARY.exists():
            return True

        part = ROOT / "openflight-manager.part"

        shutil.copy2(running, part)
        part.chmod(0o755)
        os.replace(part, INSTALLED_BINARY)

        log(f"Installed a copy of {running} at {INSTALLED_BINARY}.")

        return True

    except OSError as error:
        log(f"Install check: could not copy the binary: {error}")
        return False

def ensure_installed_layout():
    """Put the manager where its launcher and updater expect it.

    Frozen builds only. If the running binary was started from
    somewhere else (Downloads, a USB stick) and nothing is installed
    yet, it copies itself to ~/.openflight/openflight-manager. If no
    launcher exists, it writes one to the applications menu and the
    desktop. An existing install or launcher is never overwritten
    here: an older binary run from elsewhere must not replace a newer
    install.
    """

    if not getattr(sys, "frozen", False) \
            or not sys.platform.startswith("linux"):
        return

    home = Path.home()

    # 1. The binary, minus leftovers: the launcher's interrupted
    # download (~/.openflight/part) and a previous binary kept by
    # an older updater.
    stale_paths = [ROOT / "part"]

    # .prev is the rollback copy while an update is pending.
    if not UPDATE_PENDING_FILE.exists():
        stale_paths.append(PREVIOUS_BINARY)

    for stale in stale_paths:
        try:
            if stale.is_file() \
                    and datetime.now().timestamp() - stale.stat().st_mtime > 600:
                stale.unlink()
                log(f"Removed leftover {stale}.")
        except OSError:
            pass

    install_binary_copy()

    # 2. The autostart unit, if enabled earlier, runs the current
    # unit text (it always starts ~/.openflight/openflight-manager).
    unit = AUTOSTART_UNIT_DIR / AUTOSTART_SERVICE

    try:
        if unit.exists() and unit.read_text(encoding="utf-8") != MANAGER_UNIT:
            unit.write_text(MANAGER_UNIT, encoding="utf-8", newline="\n")

            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                env=child_environment(),
                capture_output=True,
                timeout=10,
            )

            log("Autostart unit updated to the current layout.")

    except (OSError, subprocess.SubprocessError) as error:
        log(f"Install check: could not update the autostart unit: {error}")

    # Launchers written by an older build: bring them up to the
    # current Exec line (it runs the update rollback check).
    for path in (home / ".local/share/applications"
                 / "openflight-manager.desktop",
                 home / "Desktop" / "openflight-manager.desktop"):
        try:
            if path.is_file() \
                    and path.read_text(encoding="utf-8") != LAUNCHER_DESKTOP:
                _refresh_installed_launcher()
                break
        except OSError:
            pass

    # 3. The launcher, with its icon.
    menu = home / ".local/share/applications" / "openflight-manager.desktop"
    desktop_dir = home / "Desktop"

    # The desktop folder can be renamed or localised; ask XDG.
    try:
        found = subprocess.run(
            ["xdg-user-dir", "DESKTOP"],
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()

        if found and Path(found) != home and Path(found).is_dir():
            desktop_dir = Path(found)
    except (OSError, subprocess.SubprocessError):
        pass

    on_desktop = desktop_dir / "openflight-manager.desktop"

    # Each location is filled on its own: a menu entry from an
    # earlier install must not stop the desktop icon from appearing.
    targets = [
        path for path in (menu, on_desktop)
        if not path.exists()
        and (path is menu or desktop_dir.is_dir())
    ]

    if not targets:
        return

    icon = (
        home / ".local/share/icons/hicolor/256x256/apps"
        / "openflight-manager.png"
    )

    try:
        if not icon.exists() and LOGO_FILE is not None:
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(LOGO_FILE, icon)
    except OSError as error:
        log(f"Install check: could not write the launcher icon: {error}")

    for path in targets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(LAUNCHER_DESKTOP, encoding="utf-8", newline="\n")
            path.chmod(0o755)

            # Raspberry Pi OS's desktop asks before running an
            # untrusted launcher; mark ours trusted where gio exists.
            if path == on_desktop and shutil.which("gio"):
                subprocess.run(
                    ["gio", "set", str(path), "metadata::trusted", "true"],
                    env=child_environment(),
                    capture_output=True,
                    timeout=10,
                )

            log(f"Created launcher: {path}")

        except (OSError, subprocess.SubprocessError) as error:
            log(f"Install check: could not create {path}: {error}")

async def run_manager_update():
    """Install the newer release and restart the manager into it."""

    if not getattr(sys, "frozen", False):
        notify(
            "Self-update applies to the installed manager build.",
            type="info",
            timeout=4,
        )
        return

    tag = update_ui.get("tag")

    if not tag:
        notify(
            "Checking for a newer release...",
            type="info",
            timeout=3,
        )

        tag = await asyncio.to_thread(_update_available)

    # Version guard: a banner can survive a restart in a reconnected
    # page's DOM and offer a version that is already running (seen
    # live after the v0.2.4 swap). Only a strictly newer release
    # may trigger the swap; anything else clears the banner.
    if not (tag and _update_offer_valid(str(tag))):
        update_ui["tag"] = None

        row = update_ui["row"]

        if row is not None:
            row.set_visibility(False)

        notify(
            "You are already up to date.",
            type="info",
            timeout=3,
        )
        return

    notify(
        f"Downloading {tag}...",
        type="info",
        timeout=30,
    )

    if not await asyncio.to_thread(_download_manager_update, tag):
        notify(
            "Update failed. Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    # Deliberately no live swap here: the running UI keeps serving,
    # the download lands in place, and the banner turns into
    # CLOSE NOW. Closing is an operator decision and a clean
    # exit; reopening the launcher runs the new build.
    update_ui["tag"] = None
    update_ui["downloaded"] = tag

    _safe_set(
        update_ui["label"],
        f"Updated to {tag} - close to run it.",
    )

    button = update_ui["button"]

    if button is not None:
        button.set_visibility(False)

    restart = update_ui["restart"]

    if restart is not None:
        restart.set_visibility(True)

    log(f"Manager updated to {tag}; close to run it.")

    notify(
        f"Manager updated to {tag}. Tap CLOSE NOW, then reopen from "
        "the launcher whenever you are ready.",
        type="positive",
        timeout=8,
    )

async def run_manager_close():
    """Close the Control Center after an update lands.

    The downloaded build is already on disk in place; the operator
    reopens the launcher and the updated binary runs. Closing is a
    plain, clean exit - no exec, no swap, nothing left racing.
    """

    if not getattr(sys, "frozen", False):
        notify(
            "Closing applies to the installed manager build.",
            type="info",
            timeout=4,
        )
        return

    tag = update_ui.get("downloaded") or ""

    try:
        flush_pending_settings()
    except Exception:
        pass

    log(f"Manager closing to run {tag or 'the updated build'}.")

    # Closing the tracked kiosk window is enough: the kiosk watcher
    # sees the browser die and exits the process - which is exactly
    # what is wanted here, unlike during an exec-based restart where
    # that hard exit outran the swap.
    pid = kiosk_browser_pid

    if pid is not None and _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

        return

    def stop():
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=stop, daemon=True).start()

async def check_update():
    """Refresh the Dashboard's update banner (frozen builds only)."""

    if update_ui.get("downloaded"):
        # A downloaded update waits for the close; the CLOSE NOW
        # banner stays up regardless of what the release API says.
        return

    update_ui["tag"] = await asyncio.to_thread(_update_available)

    row = update_ui["row"]

    if row is None:
        return

    if update_ui["tag"]:
        tag = update_ui["tag"]

        if _version_tuple(tag) <= _version_tuple(APP_VERSION):
            text = f"Stable release available: {tag} (leaves beta)"
        elif _is_prerelease(tag):
            text = f"Beta update available: {tag}"
        else:
            text = f"Update available: {tag}"

        _safe_set(update_ui["label"], text)

        row.set_visibility(True)

    else:
        row.set_visibility(False)

# ============================================================
# Manager autostart
# ============================================================

AUTOSTART_SERVICE = "openflight-manager.service"
AUTOSTART_UNIT_DIR = Path.home() / ".config/systemd/user"

# A user-session unit bound to default.target: Raspberry Pi OS's
# labwc session never activates graphical-session.target, so an
# enabled unit after it simply never runs (seen live on trixie).
# default.target of the user manager is always reached at login;
# ExecStartPre then waits for the desktop's XWayland socket before
# the manager starts, so chromium gets a real display. The manager
# itself exits when its kiosk closes, so Restart stays off. The
# rollback check (see Update rollback) runs first; "-" lets the
# start go ahead when the script is missing or fails.
MANAGER_UNIT = """\
[Unit]
Description=OpenFlight Control Center

[Service]
Environment=DISPLAY=:0
ExecStartPre=/bin/sh -c 'd=0; while [ $d -lt 120 ] && ! [ -S /tmp/.X11-unix/X0 ]; do sleep 1; d=$((d+1)); done'
ExecStartPre=-%h/.openflight/rollback-check.sh
ExecStart=%h/.openflight/openflight-manager

[Install]
WantedBy=default.target
"""

def manager_autostart_enabled():
    """Current is-enabled state, tolerant of systemd oddities."""

    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-enabled", AUTOSTART_SERVICE],
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return False

    return result.returncode == 0 \
        and result.stdout.strip() == "enabled"

async def set_manager_autostart(enabled):
    """Install/remove and enable/disable the autostart unit."""

    try:
        if enabled:
            # The unit starts ~/.openflight/openflight-manager: make
            # sure it is there, or boot would start nothing.
            if not await asyncio.to_thread(install_binary_copy):
                log(f"Autostart: {INSTALLED_BINARY} is missing; the "
                    "boot start will fail until it is installed.")

            await asyncio.to_thread(
                AUTOSTART_UNIT_DIR.mkdir, parents=True, exist_ok=True)

            await asyncio.to_thread(
                (AUTOSTART_UNIT_DIR / AUTOSTART_SERVICE).write_text,
                MANAGER_UNIT,
            )

        commands = (
            ("daemon-reload", ["systemctl", "--user", "daemon-reload"]),
            ("enable" if enabled else "disable",
             ["systemctl", "--user",
              "enable" if enabled else "disable",
              AUTOSTART_SERVICE]),
        )

        for name, command in commands:
            result = await asyncio.to_thread(
                subprocess.run,
                command,
                env=child_environment(),
                capture_output=True,
                text=True,
                timeout=10,
            )

            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()
                log(f"systemctl --user {name} failed: {detail}")
                return False

        log(f"Manager autostart {'enabled' if enabled else 'disabled'}.")

        return True

    except Exception as error:
        log(f"Autostart change failed: {error}")
        return False

def build_ui():
    """Build the whole UI for the connected client.

    NiceGUI's native kiosk mode rebuilds the UI for every client
    connection; passing this function as ui.run(root=...) keeps
    that flow working in frozen (PyInstaller) builds, where
    re-executing the script file itself is impossible
    (sys.argv[0] is the binary).
    """
    global branch_input, branch_select
    global ops_port_input, ops_port_select
    global trigger_input, iwr_checkbox, ble_checkbox, mock_checkbox
    global web_port_input, extra_args_input
    global openflight_repo_input, manager_repo_input
    global cloud_endpoint_input, cloud_status_label
    global cloud_link_button, cloud_raw_switch
    global profile_select, profile_name_input
    global log_textarea
    global iwr_result_label
    global ops_result_label, battery_result_label, camera_result_label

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

        if not await confirm_action(question, label):
            return

        if kind == "close":
            close_control_center()
        else:
            await power_action(kind)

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

        if not wifi_available():
            _safe_set(
                label,
                "Wi-Fi settings need NetworkManager (Raspberry Pi OS "
                "Bookworm or newer).",
            )
            switch.visible = False
            system_ui["scan_btn"].visible = False
            return

        status = await asyncio.to_thread(wifi_status)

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
            asyncio.to_thread(wifi_scan),
            asyncio.to_thread(wifi_saved),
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
            if await wifi_forget(ssid):
                notify(f"Forgot {ssid}.", type="positive")
            else:
                notify(f"Could not forget {ssid}.", type="warning")

        elif choice == "connect":
            if network["secure"] and not known and not secret:
                notify("Enter the network's password.", type="warning")
                return

            _safe_set(system_ui["wifi_label"], f"Connecting to {ssid}...")
            ok, message = await wifi_connect(ssid, secret, saved=known)
            notify(message, type="positive" if ok else "warning")

        secret = None

        if choice:
            await refresh_wifi(scan=True)

    async def on_wifi_switch(event):
        if bool(event.value) == system_ui.get("radio"):
            return

        system_ui["radio"] = bool(event.value)

        if not await wifi_set_radio(bool(event.value)):
            notify("Could not change Wi-Fi.", type="warning")

        await asyncio.sleep(1)
        await refresh_wifi(scan=bool(event.value))

    async def refresh_screens():
        box = system_ui.get("screen_box")

        if box is None:
            return

        screens = await asyncio.to_thread(list_screens)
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

                        if not await set_screen_brightness(s, value):
                            notify(
                                f"Could not set {s['label']} brightness.",
                                type="warning",
                            )

                    slider.on("change", on_release)

    async def refresh_info():
        box = system_ui.get("info_box")

        if box is None:
            return

        rows = await asyncio.to_thread(system_info)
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

            battery_ui["row"] = battery_row
            battery_ui["icon"] = battery_icon
            battery_ui["label"] = battery_label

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
                update_ui["row"] = update_banner

                update_ui["label"] = ui.label(
                    "Update available"
                ).classes("text-caption flex-grow")

                update_ui["button"] = ui.button(
                    "UPDATE MANAGER",
                    icon="cloud_download",
                    on_click=run_manager_update,
                ).classes("of-md-btn")

                update_ui["restart"] = ui.button(
                    "CLOSE NOW",
                    icon="close",
                    on_click=run_manager_close,
                ).classes("of-md-btn").set_visibility(False)

            async def open_profile_swap():
                names = list_profiles()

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
                    await apply_profile_by_name(chosen)

            with ui.element("div").classes("of-dash-card w-full"):
                with ui.column().classes("of-dash-id gap-0"):
                    ui.label("Active profile").classes("of-dash-kicker")

                    with ui.row().classes("items-center no-wrap gap-2"):
                        dash_widgets["profile_name"] = ui.label(
                            ""
                        ).classes("of-dash-name")

                        dash_widgets["profile_badge"] = ui.label(
                            ""
                        ).classes("of-badge")

                    with ui.row().classes("items-center no-wrap gap-0"):
                        dash_widgets["status_dot"] = ui.element(
                            "span"
                        ).classes("of-dot")

                        dash_widgets["status"] = ui.label("").classes(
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
                        on_click=start_openflight,
                    ).props(
                        "color=positive"
                    ).classes(
                        "of-md-btn of-dash-start"
                    )

            create_config_summary()

            # Keeps the footer version line and the Install tab's
            # version panel current (also runs after each action).
            ui.timer(10.0, refresh_status)
            ui.timer(5.0, check_update, once=True)
            ui.timer(900.0, check_update)
            ui.timer(3.0, refresh_battery_icon, once=True)
            ui.timer(6.0, run_pending_verify, once=True)
            ui.timer(1.5, maybe_open_setup_wizard, once=True)
            ui.timer(120.0, refresh_battery_icon)


            # Faint provenance line at the bottom of the dashboard.
            dashboard_footer["line"] = ui.label("").classes(
                "of-footer text-caption"
            )

            refresh_status()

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

                branches = await get_git_branches()

                branch_select.options = branches
                branch_select.value = None
                branch_select.update()
                branch_select.set_visibility(True)

                log(f"Found branches: {', '.join(branches)}")

                notify(
                    f"Found {len(branches)} branch(es). "
                    "Pick one to fill the branch field.",
                    type="info",
                )

            with ui.row().classes("w-full items-end no-wrap gap-2"):
                branch_input = ui.input(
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

            branch_select = ui.select(
                [],
                label="Available branches",
                on_change=lambda event: (
                    branch_input.set_value(event.value)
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
                    on_click=install_openflight,
                ).props(
                    "color=positive"
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "UPDATE",
                    icon="system_update",
                    on_click=update_openflight,
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "RUN SETUP (DEPS)",
                    icon="inventory",
                    on_click=install_dependencies,
                ).classes(
                    "of-md-btn w-full"
                )

                ui.button(
                    "FULL SETUP (INTERACTIVE)",
                    icon="construction",
                    on_click=run_full_setup,
                ).classes(
                    "of-md-btn w-full"
                )

            install_version_widgets.update(
                create_version_panel()
            )

            # Set-once steps, folded away below the installed
            # version so the everyday controls stay in view.
            with ui.expansion(
                "First-time setup order", icon="checklist", value=False,
            ).classes("w-full"):

                ui.button(
                    "SETUP WIZARD",
                    icon="rocket_launch",
                    on_click=lambda: open_setup_wizard(),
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
                    on_click=start_ops_wizard,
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
                    on_click=install_camera_driver,
                ).classes("of-md-btn w-full")

                ui.label(
                    "Builds and installs OpenFlight's high-speed OV9281 "
                    "driver for the running kernel. Asks for your password "
                    "(sudo) and needs a reboot afterwards."
                ).classes("text-caption opacity-60")

                ui.button(
                    "5. CHECK CAMERA DRIVER",
                    icon="camera",
                    on_click=run_camera_check,
                ).classes("of-md-btn w-full")

                ui.label(
                    "Confirms the high-speed camera driver and sensor are "
                    "ready for capture."
                ).classes("text-caption opacity-60")

                with ui.row().classes("w-full no-wrap"):
                    ui.button(
                        "6. SET UP GEEKWORM BATTERY",
                        icon="battery_charging_full",
                        on_click=setup_geekworm_battery,
                    ).classes("of-md-btn flex-grow")

                    ui.button(
                        "VERIFY",
                        icon="fact_check",
                        on_click=verify_geekworm_battery,
                    ).props("outline").classes("of-md-btn")

                ui.label(
                    "Only for a Geekworm X1202/X1206 UPS. Configures I2C, the "
                    "battery overlay and the Pi 5 power settings (asks for "
                    "your password if sudo needs one), then checks the setup "
                    "automatically after the reboot."
                ).classes("text-caption opacity-60")

            # Upstream freshness check shortly after the tab first
            # paints, then every 15 minutes.
            ui.timer(2.0, check_openflight_update, once=True)
            ui.timer(900.0, check_openflight_update)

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
                            create_flag_input(key, kind, hint, choices)
                    return

                ui.label(name).classes("of-settings-sub")

                for key, kind, hint, choices in entries:
                    create_flag_input(key, kind, hint, choices)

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

                settings_nav.update(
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
                                profile_select = ui.select(
                                    list_profiles(),
                                    label="Saved profile",
                                    value=None,
                                ).classes("flex-grow")

                                profile_widget_selects.append(profile_select)

                                ui.button(
                                    icon="refresh",
                                    on_click=_refresh_profile_ui,
                                ).props("flat round").tooltip("Reload the profile list")

                            with ui.row().classes("w-full items-center"):
                                profile_name_input = ui.input(
                                    "New profile name",
                                    value="",
                                    placeholder="e.g. indoor net, driving range",
                                ).classes("flex-grow")

                                ui.button(
                                    "SAVE PROFILE",
                                    icon="save",
                                    on_click=save_profile,
                                ).classes("of-md-btn")

                            with ui.row().classes("w-full"):
                                ui.button(
                                    "APPLY PROFILE",
                                    icon="download",
                                    on_click=apply_profile,
                                ).classes("of-md-btn flex-grow")

                                ui.button(
                                    "DELETE PROFILE",
                                    icon="delete",
                                    on_click=delete_profile,
                                ).props("color=negative").classes("of-md-btn flex-grow")

                        ui.label("DEFAULTS").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        ui.button(
                            "LOAD DEFAULT SETTINGS",
                            icon="restart_alt",
                            on_click=load_default_settings,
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

                            found = await asyncio.to_thread(list_serial_ports)

                            if not found:
                                log("No serial ports found.")

                                notify(
                                    "No serial ports found.",
                                    type="warning",
                                )
                                return

                            ops_port_select.options = found
                            ops_port_select.value = None
                            ops_port_select.update()
                            ops_port_select.set_visibility(True)

                            log(f"Found ports: {', '.join(found)}")

                            notify(
                                f"Found {len(found)} serial port(s). "
                                "Pick one to fill the port field.",
                                type="info",
                            )

                        with ui.row().classes("w-full items-end no-wrap gap-2"):
                            ops_port_input = ui.input(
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

                        ops_port_select = ui.select(
                            [],
                            label="Detected ports",
                            on_change=lambda event: (
                                ops_port_input.set_value(event.value)
                                if event.value
                                else None
                            ),
                        ).classes("w-full").set_visibility(False)

                        trigger_input = ui.select(
                            ["sound", "speed", "hardware"],
                            label="Trigger mode",
                            value=settings["trigger"],
                        ).classes("w-full")

                        iwr_checkbox = ui.checkbox(
                            "Enable IWR6843 angle radar",
                            value=settings["iwr6843"],
                        )
                        ble_checkbox = ui.checkbox(
                            "Advertise shots over Bluetooth LE (OpenFlight mobile app)",
                            value=settings.get("ble", False),
                        )
                        mock_checkbox = ui.checkbox(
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
                            ok, report, permission = await inclinometer_read()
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

                            offset, report = await inclinometer_calibrate(reference)
                            incl_result.set_text(report)
                            notify(
                                f"Zero offset {offset:+g} saved." if offset is not None
                                else "Calibration failed. See details.",
                                type="positive" if offset is not None else "warning",
                                timeout=4,
                            )

                        async def on_incl_i2c():
                            if await inclinometer_allow_i2c():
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
                            CALIBRATE_HELP + " The zero offset it finds is saved "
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
                            on_click=run_ops_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        ops_result_label = ui.label("").classes(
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
                            on_click=run_battery_check,
                        ).classes(
                            "of-md-btn w-full"
                        )


                        battery_result_label = ui.label("").classes(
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
                            on_click=run_camera_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        camera_result_label = ui.label("").classes(
                            "text-caption of-footer"
                        ).style(
                            "white-space: pre-wrap; width: 100%;"
                        )

                        ui.button(
                            "RESET CAMERA EXPOSURE",
                            icon="refresh",
                            on_click=reset_camera_exposure,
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
                            on_click=run_iwr_check,
                        ).classes(
                            "of-md-btn w-full"
                        )

                        iwr_result_label = ui.label("").classes(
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

                        ui.timer(0.1, refresh_status, once=True)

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

                        extra_args_input = ui.textarea(
                            value=settings["extra_args"],
                            placeholder="Example: --debug --radar-log",
                        ).classes("w-full")

                        ui.label("Control Center port").classes(
                            "of-section text-subtitle1 font-bold"
                        )

                        web_port_input = ui.number(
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
                                on_click=show_settings_qr,
                            ).tooltip(
                                "Display a QR of every current setting; "
                                "photograph or scan it with a phone"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                            ui.button(
                                "SCAN QR FROM CAMERA",
                                icon="document_scanner",
                                on_click=scan_settings_from_camera,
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
                                on_click=export_settings_file,
                            ).tooltip(
                                "Save every setting and flag to a JSON file"
                            ).classes(
                                "of-md-btn flex-grow"
                            )

                            ui.button(
                                "IMPORT SETTINGS",
                                icon="file_upload",
                                on_click=import_settings_file,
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
                            value=manager_autostart_enabled(),
                        ).classes("w-full")

                        ui.label(
                            "Installs a systemd user unit that starts the "
                            "installed manager (~/.openflight/openflight-manager) "
                            "when the rig boots to its desktop. Turning this off "
                            "removes it again."
                        ).classes("text-caption opacity-60")

                        async def on_autostart_change(event):
                            ok = await set_manager_autostart(bool(event.value))

                            if not ok:
                                notify(
                                    "Could not change the startup setting. Check logs.",
                                    type="negative",
                                    timeout=0,
                                    close_button="Dismiss",
                                )

                                autostart_switch.value = manager_autostart_enabled()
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
                                value=update_channel() == "beta",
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
                                update_ui["tag"] = None
                                await check_update()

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

                                if update_ui.get("downloaded"):
                                    notify(
                                        "An update is already downloaded. "
                                        "Close the Control Center to finish it.",
                                        type="info",
                                    )
                                    return

                                update_ui["tag"] = None
                                await check_update()

                                channel = update_channel()
                                tag = update_ui.get("tag")

                                if tag:
                                    log(f"Manual update check: {tag} available.")
                                    notify(
                                        f"{tag} is available. Install it from "
                                        "the banner on the Dashboard.",
                                        type="positive",
                                    )
                                elif _update_check_failed:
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

                            openflight_repo_input = ui.input(
                                "OpenFlight repository",
                                value=settings.get("openflight_repo") or "",
                                placeholder=_OPENFLIGHT_REPO_DEFAULT,
                            ).classes("w-full")

                            manager_repo_input = ui.input(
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

                            cloud_endpoint_input = ui.input(
                                "Cloud upload server",
                                value=cloud_endpoint_override(),
                                placeholder=cloud_default_endpoint(),
                            ).classes("w-full")

                            cloud_status_label = ui.label(
                                cloud_status_text()
                            ).classes("text-caption font-mono")

                            async def on_link_cloud():
                                try:
                                    endpoint = normalize_cloud_endpoint(
                                        cloud_endpoint_input.value)
                                except ValueError as error:
                                    notify(str(error), type="negative")
                                    return

                                target = endpoint or cloud_default_endpoint()
                                changing = endpoint != cloud_endpoint_override()

                                if cloud_is_linked():
                                    if changing:
                                        question = (
                                            f"Send uploads to {target}? This rig "
                                            f"is unlinked from {cloud_endpoint()} "
                                            "and must be linked to the new server.")
                                    else:
                                        question = (
                                            f"Link this rig to {target} again? "
                                            "The server will list it as a new "
                                            "device.")

                                    if not await confirm_action(question, "LINK"):
                                        return

                                if changing:
                                    # A typo must not cost the current link.
                                    _safe_set(cloud_status_label,
                                              f"Checking {target}...")

                                    healthy = await asyncio.to_thread(
                                        cloud_server_healthy, target)

                                    if not healthy:
                                        refresh_cloud_status()
                                        notify(
                                            f"{target} did not answer. Check the "
                                            "address; nothing was changed.",
                                            type="negative",
                                            timeout=0,
                                            close_button="Dismiss",
                                        )
                                        return

                                    try:
                                        set_cloud_endpoint(endpoint)
                                    except ValueError as error:
                                        refresh_cloud_status()
                                        notify(str(error), type="negative")
                                        return

                                    refresh_cloud_status()

                                await link_cloud(on_finish=refresh_cloud_status)

                            cloud_link_button = ui.button(
                                "RELINK CLOUD" if cloud_is_linked() else "LINK CLOUD",
                                icon="link",
                                on_click=on_link_cloud,
                            ).tooltip(
                                "Pair this rig with the upload server"
                            ).classes("of-md-btn w-full")

                            ui.label("UPLOADS").classes(
                                "of-section text-subtitle2 font-bold")

                            cloud_raw_switch = ui.switch(
                                "Upload raw radar data and IWR6843 dumps (testing)",
                                value=load_cloud_config().get("upload_raw") is True,
                            ).classes("w-full")

                            async def on_raw_change(event):
                                wanted = bool(event.value)

                                # refresh_cloud_status() also sets this switch;
                                # only a real change runs the uploader.
                                if (load_cloud_config().get("upload_raw") is True) \
                                        == wanted:
                                    return

                                ok, lines = await run_cloud_cli(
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

                                refresh_cloud_status()

                            cloud_raw_switch.on_value_change(on_raw_change)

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

                                _ok, lines = await run_cloud_cli("status", timeout=60)

                                show_cloud_report(lines)
                                refresh_cloud_status()

                            async def on_cloud_push():
                                if not cloud_is_linked():
                                    notify("Link this rig first.", type="warning")
                                    return

                                _safe_set(cloud_report, "Uploading...")
                                cloud_report.set_visibility(True)

                                ok, lines = await run_cloud_cli("push", timeout=900)

                                show_cloud_report(lines)
                                refresh_cloud_status()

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
                current = save_widget_values()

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

                error = apply_configuration()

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
            saved_widget_values.update(save_widget_values())

        # --------------------------------------------------------
        # Logs
        # --------------------------------------------------------

        with ui.tab_panel(logs_tab):

            ui.label("System Logs").classes("text-h6")

            # Ref assigned so log() can push lines from any task.
            log_textarea = ui.textarea(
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

    refresh_status()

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

        await asyncio.to_thread(confirm_update_started, "page served")

        for note in startup_notes():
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

@app.post("/of-shutdown")
def of_shutdown():
    """Stop the Control Center when the browser kiosk exits.

    The close button calls this from JS in headless builds (where
    there is no native window to destroy). Closing the kiosk browser
    is the whole job: the watcher in launch_kiosk_browser() notices
    the browser dying and shuts the server down. Without a tracked
    browser (no display, or the page opened elsewhere), the server
    stops itself after a short grace period.
    """

    log("Shutdown requested; closing.")

    pid = kiosk_browser_pid

    if pid is not None and _pid_alive(pid):
        # Closing the kiosk window - spawned or attached across a
        # self-update - is the whole job: the watcher notices the
        # browser dying and shuts the server down.
        closing = threading.Thread(
            target=os.kill,
            args=(pid, signal.SIGTERM),
            daemon=True,
        )
        closing.start()

        return {"ok": True}

    def stop():
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=stop, daemon=True).start()

    return {"ok": True}

@app.post("/of-kiosk-reopen")
def of_kiosk_reopen():
    """Bring a parked Control Center window back early.

    A second launch (desktop icon) while OpenFlight runs finds the
    port taken and calls this, so the icon still opens the manager
    instead of doing nothing until OpenFlight exits.
    """

    return {"reopened": unpark_kiosk_browser()}

# ============================================================
# Session viewer routes (read-only)
# ============================================================

def _sessions_root():
    return sessions_viewer.sessions_root(
        (settings.get("flags") or {}).get("log_dir")
    )

@app.get("/of-sessions/index")
def of_sessions_index():
    """Session logs and camera folders for the Sessions tab."""

    return sessions_viewer.build_index(_sessions_root())

@app.get("/of-sessions/file")
def of_sessions_file(path: str = ""):
    """One session log or capture file, never anything else."""

    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    target = sessions_viewer.resolve_file(_sessions_root(), path)

    if target is None:
        raise HTTPException(status_code=404)

    return FileResponse(target, headers={"Cache-Control": "no-cache"})

@app.post("/of-sessions/delete")
async def of_sessions_delete(request: Request):
    """Delete one session log and its camera captures (Sessions tab)."""

    from fastapi import HTTPException

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Bad request")

    log_path = str(body.get("path") or "")
    captures = [str(item) for item in (body.get("captures") or [])][:500]
    root = _sessions_root()

    target = (root / log_path) if log_path else None

    # The newest log may still be open for writing while OpenFlight runs.
    if is_running() and target is not None:
        try:
            if time.time() - target.stat().st_mtime < 600:
                raise HTTPException(
                    status_code=409,
                    detail="OpenFlight is running and may still be writing "
                    "this session. Stop it first.",
                )
        except OSError:
            pass

    try:
        _deleted, removed, skipped = await asyncio.to_thread(
            sessions_viewer.delete_session, root, log_path, captures,
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Session not found")
    except OSError as error:
        log(f"Session delete failed ({log_path}): {error}")
        raise HTTPException(status_code=500, detail="Delete failed. Check logs.")

    log(
        f"Session deleted: {log_path} ({removed} captures"
        + (f", skipped {len(skipped)}" if skipped else "") + ")"
    )

    return {"deleted": True, "captures": removed, "skipped": skipped}

@app.get("/of-sessions/npz")
def of_sessions_npz(path: str = ""):
    """An uncompressed copy of a frames.npz for older WebKit."""

    from fastapi import HTTPException
    from fastapi.responses import Response

    target = sessions_viewer.resolve_file(_sessions_root(), path)

    if target is None or target.suffix.lower() != ".npz":
        raise HTTPException(status_code=404)

    try:
        data = sessions_viewer.stored_npz(target)
    except Exception:
        raise HTTPException(status_code=422)

    return Response(data, media_type="application/zip")

@app.get("/of-version")
def of_version():
    """Identity of this build for the version-guarded page reload."""

    return {"version": APP_VERSION or APP_STAMP}

@app.get("/of-diag")
def ofh_scroll_diagnostics(coarse: str = "", type: str = "",
                           native: str = "", ua: str = ""):
    """Receive the kiosk browser's pointer/touch probe via JS."""

    global native_window_seen

    if not native_window_seen:
        # First UI connection of any kind — GTK's native window,
        # QtWebEngine, or a browser tab — means the app rendered.
        # Only a run where nothing ever connects is a failure.
        native_window_seen = True
        log("Native window connected")

    _log_diag(
        "scroll diagnostics: coarse-pointer="
        f"{coarse}, first-pointer={type or 'none'}, "
        f"touchstart-supported={native}, engine={ua}"
    )

    return {"ok": True}

# ============================================================
# Main
# ============================================================

def kill_window_processes():
    """Terminate the spawned native-window child before a hard exit.

    The window process runs daemon-style, so a normal interpreter
    teardown terminates it — but the hard exits in main() skip that
    cleanup, and os._exit would leave the child alive. An orphaned
    child is exactly what keeps running in the background when
    startup fails: it loops waiting for the server port, or inherits
    the terminal after its parent is gone.
    """

    if not sys.platform.startswith("linux"):
        return

    targets = []

    for entry in Path("/proc/self/task").glob("*/children"):
        try:
            child_pids = [int(pid) for pid in entry.read_text().split()]
        except OSError:
            continue

        for pid in child_pids:
            try:
                text = Path(f"/proc/{pid}/cmdline").read_bytes().decode(
                    errors="replace")
            except OSError:
                continue

            # Multiprocessing spawn children (--multiprocessing-fork)
            # are the window process; the resource tracker matters
            # for the execv restart, which replaces the image before
            # atexit can tell the tracker to finish up.
            if ("multiprocessing-fork" in text
                    or "spawn_main" in text
                    or "resource_tracker" in text):
                targets.append(pid)

    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    deadline = monotonic() + 1.0

    for pid in targets:
        while monotonic() < deadline:
            try:
                os.kill(pid, 0)

            except OSError:  # gone
                break

            sleep(0.1)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

def gui_backend_available():
    """Whether a pywebview backend can load in this interpreter.

    The same two families pywebview itself probes: GTK (PyGObject —
    available when app.py runs from source on the Pi) and Qt (qtpy
    with a Qt binding — available when one is pip-installed or
    bundled). A frozen build without either has no window to open;
    main() then serves the UI headless instead of failing, like the
    released binaries always did.
    """

    import importlib

    for name in ("gi", "qtpy"):
        try:
            importlib.import_module(name)

        except ImportError:
            continue

        return True

    return False

# Browser process PID tracked by the kiosk watcher, used by
# /of-shutdown to close the window the app owns (spawned or
# attached across a self-update restart).
kiosk_browser_pid = None

# Parking: while OpenFlight runs, its own kiosk owns the screen and
# needs the memory (radar, camera). The manager's browser is then
# closed outright, freeing a few hundred MB, and reopened when
# OpenFlight exits. The server keeps running meanwhile, so it still
# logs OpenFlight's output and notices the exit.
#
# States: "open" (normal), "parking" (browser told to close),
# "parked" (closed, waiting), "reopen" (OpenFlight gone, respawn).
# The watcher only shuts the manager down when the browser closes
# in the "open" state, i.e. when the operator closed it.
kiosk_state = {"mode": "open"}
kiosk_condition = threading.Condition()

# Seconds to wait after starting OpenFlight before closing the
# manager's browser, so OpenFlight's kiosk is on screen first and
# a launch that fails at once never closes anything.
KIOSK_PARK_DELAY = 5.0

def park_kiosk_browser(proc):
    """Close the manager's kiosk browser while proc (OpenFlight) runs.

    Only applies to the chromium kiosk of headless builds; native
    windows keep the minimize/restore behaviour.
    """

    if proc.poll() is not None or process is not proc:
        return

    with kiosk_condition:
        pid = kiosk_browser_pid

        if (kiosk_state["mode"] != "open" or pid is None
                or not _pid_alive(pid)):
            return

        kiosk_state["mode"] = "parking"

    log("Closing the Control Center window while OpenFlight runs "
        "to free memory; it reopens when OpenFlight exits.")

    try:
        os.kill(pid, signal.SIGTERM)

    except OSError as error:
        log(f"Could not close the Control Center window: {error}")

        with kiosk_condition:
            if kiosk_state["mode"] == "parking":
                kiosk_state["mode"] = "open"

def schedule_kiosk_park(proc):
    """Park the kiosk browser once OpenFlight has had time to show."""

    if kiosk_browser_pid is None:
        return

    timer = threading.Timer(KIOSK_PARK_DELAY, park_kiosk_browser,
                            args=(proc,))
    timer.daemon = True
    timer.start()

def unpark_kiosk_browser():
    """Reopen the manager's kiosk browser if it was parked."""

    with kiosk_condition:
        if kiosk_state["mode"] in ("parking", "parked"):
            kiosk_state["mode"] = "reopen"
            kiosk_condition.notify_all()

            return True

    return False

def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def _find_running_kiosk(port):
    """PID of a chromium already running this app's kiosk, or None.

    Match on the URL alone, not the "--kiosk" flag: the flag list
    may carry other options between --kiosk and the address (the
    keyring/first-run flags do), and pgrep would also swallow a
    leading "--kiosk" as its own option flag.
    """

    url = f"http://127.0.0.1:{port}"

    try:
        probe = subprocess.run(
            ["pgrep", "-f", url],
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return None

    pids = probe.stdout.split()

    return int(pids[0]) if pids else None

def launch_kiosk_browser(port):
    """Open the UI in the rig's own chromium kiosk (headless builds).

    A frozen binary has no window of its own, but the rig already
    runs OpenFlight's UI in a chromium kiosk the same way. Wait for
    the server to accept connections, open chromium fullscreen, and
    shut the manager down when the browser is closed — so the rig
    is never left with a background server after the operator is
    done. Skipped entirely when there is no display or no chromium;
    the app then behaves as a plain headless server.
    """

    browser = (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("x-www-browser")
    )

    if os.environ.get("DISPLAY", "").strip() == "" or browser is None:
        return

    def run():
        deadline = monotonic() + 30

        while monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), 0.5):
                    break

            except OSError:
                sleep(0.1)
        else:
            return

        global kiosk_browser_pid

        # A leftover kiosk can still be alive across a self-update
        # restart — or hold an error page from an F5 pressed during
        # the server swap, whose dead page has no poller to recover.
        # Chromium allows one instance per profile, so the previous
        # window is replaced: terminate it, then spawn a fresh kiosk
        # so the screen never keeps a dead page and the watcher
        # always owns the browser.
        leftover = _find_running_kiosk(port)

        if leftover:
            log(f"Replacing the previous kiosk browser (PID {leftover}).")

            try:
                os.kill(leftover, signal.SIGTERM)
            except OSError:
                pass

            grace = monotonic() + 5

            while monotonic() < grace and _pid_alive(leftover):
                sleep(0.25)

        # --password-store=basic: keep chromium out of the GNOME
        # keyring, whose unlock prompt otherwise blocks the kiosk
        # (the manager stores nothing secret). --no-first-run skips
        # the welcome page on fresh rigs. --user-data-dir: a profile
        # of its own, so this is a separate chromium from
        # OpenFlight's kiosk. With a shared profile, one chromium
        # hosts both windows, and closing the manager's while
        # OpenFlight runs (parking) would take OpenFlight's down too.
        profile = ROOT / "kiosk-profile"

        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        command = [
            browser,
            "--kiosk",
            "--password-store=basic",
            "--no-first-run",
            f"--user-data-dir={profile}",
            f"http://127.0.0.1:{port}",
        ]

        while True:
            try:
                browser_proc = subprocess.Popen(
                    command,
                    env=child_environment(),
                )

            except Exception as error:
                log(f"Could not open the kiosk browser: {error}")
                return

            kiosk_browser_pid = browser_proc.pid

            log(f"Kiosk browser opened (PID {browser_proc.pid}).")

            browser_proc.wait()

            with kiosk_condition:
                if kiosk_state["mode"] == "parking":
                    kiosk_state["mode"] = "parked"

                if kiosk_state["mode"] == "parked":
                    kiosk_browser_pid = None
                    log("Kiosk browser parked while OpenFlight runs.")

                    kiosk_condition.wait_for(
                        lambda: kiosk_state["mode"] == "reopen"
                    )

                reopen = kiosk_state["mode"] == "reopen"
                kiosk_state["mode"] = "open"

            if reopen:
                log("Reopening the kiosk browser.")
                continue

            break

        log("Kiosk browser closed; shutting down.")
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=run, daemon=True).start()

# Where onefile builds unpack themselves: /var/tmp since builds
# pass --runtime-tmpdir /var/tmp (disk, not RAM), /tmp before that.
# Both are swept so dirs left by older builds still get cleaned.
EXTRACTION_PARENTS = (Path("/var/tmp"), Path("/tmp"))

def cleanup_stale_extracted_bundles():
    """Delete _MEI extraction dirs orphaned by self-updates.

    Replacing the running image skips PyInstaller's normal temp-dir
    cleanup, so every update would leave its whole extracted Python
    (~130 MB, in RAM where /tmp is a tmpfs) behind. A dir is ours
    and orphaned only if it carries this app's version marker and
    no running process still has _MEIPASS2 pointed at it.
    """

    ours = str(getattr(sys, "_MEIPASS", "") or "")

    referenced = set()

    try:
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                environment = (entry / "environ").read_bytes()
            except OSError:
                continue

            for item in environment.split(b"\0"):
                if item.startswith(b"_MEIPASS2="):
                    referenced.add(
                        item[10:].decode(errors="replace")
                    )

    except Exception as error:
        log(f"Extraction cleanup skipped: {error}")
        return

    candidates = [
        directory
        for parent in EXTRACTION_PARENTS
        for directory in parent.glob("_MEI*")
    ]

    for directory in candidates:
        if str(directory) == ours or str(directory) in referenced:
            continue

        if not (directory / "build_version.txt").exists():
            continue

        try:
            shutil.rmtree(directory)
            log(f"Removed stale extraction dir {directory}.")
        except OSError:
            pass

def _ask_running_manager_to_reopen(port):
    """True if a manager on port reopened its parked window."""

    import urllib.request

    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/of-kiosk-reopen",
        data=b"",
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return bool(json.load(response).get("reopened"))

    except Exception:
        return False

def main():
    log(f"Control Center build {APP_STAMP}")

    if settings_recovery_note:
        log(settings_recovery_note)

    # A new manager build that reached this point has started:
    # finish (or roll back the bookkeeping of) a pending update.
    note_update_startup()

    try:
        port = int(settings["web_port"])

        if not 1 <= port <= 65535:
            raise ValueError(port)

    except (TypeError, ValueError):
        log(f"Invalid web port in settings: "
            f"{settings['web_port']!r}. Using 8081.")

        port = 8081

    host = "127.0.0.1"

    # ui.run() spawns the native-window child before uvicorn binds, so
    # discovering the bind failure only after that spawn would leave
    # the child looping forever on `wait for the port to open` and keep
    # running in the background. Probe the bind here and leave cleanly
    # without spawning anything.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        probe.bind((host, port))

    except OSError as error:
        # Usually a manager that is already running. If it parked
        # its window while OpenFlight runs, ask it to reopen, so
        # the launcher icon still brings the manager up.
        if _ask_running_manager_to_reopen(port):
            log(f"Port {port} is in use by a running manager; asked "
                "it to reopen its window. Closing.")
            os._exit(0)

        log(f"Port {port} is already in use; closing. ({error})")
        os._exit(1)

    finally:
        probe.close()

    # Shed extraction dirs orphaned by earlier self-update swaps.
    cleanup_stale_extracted_bundles()

    # Frozen builds: copy the binary into ~/.openflight and create a
    # launcher when either is missing.
    ensure_installed_layout()

    exit_code = 0
    gui_window = gui_backend_available()

    if not gui_window:
        # Frozen server build (no GUI stack bundled): serve the UI
        # headless on the port below and keep running — the window
        # story lives in source runs, not here. The rig's chromium
        # provides the fullscreen kiosk instead, and closing it
        # shuts the server down.
        log("No GUI backend in this build; serving headless at "
            f"http://{host}:{port}")
        launch_kiosk_browser(port)

    try:
        ui.run(
            title="OpenFlight Control Center",
            native=gui_window,
            fullscreen=gui_window,
            favicon=str(LOGO_FILE) if LOGO_FILE else None,
            root=build_ui,
            host=host,
            port=port,
            reload=False,
            dark=True,
        )

    except SystemExit as code:
        # uvicorn exits this way after an unrecoverable serving error
        # (a port taken in a race with the probe above, for example).
        exit_code = code.code if isinstance(code.code, int) else 1

    except KeyboardInterrupt:
        log("Interrupted; closing.")

    except Exception as error:
        log(f"Server stopped with an error: "
            f"{type(error).__name__}: {error}")
        exit_code = 1

    # Best-effort flush of a value typed within the last settle
    # window, so closing right after an edit does not lose it.
    try:
        flush_pending_settings()
    except Exception:
        pass

    kill_window_processes()

    # Exit hard: normal interpreter teardown waits on leftover
    # non-daemon threads (uvloop, process pools), which left the
    # frozen app hanging as a headless zombie after failures. Exit 1
    # when a windowed run never reached the UI — in headless server
    # builds there is no window to wait for.
    if not native_window_seen and gui_window:
        log("Native window never connected; closing.")
        exit_code = 1

    os._exit(exit_code)

if __name__ == "__main__":
    # Required in frozen (PyInstaller) builds: each multiprocessing
    # spawn child re-executes this script unless freeze_support()
    # routes it to its target, so native-mode window children would
    # boot the whole server again (seen as repeated build stamps in
    # manager.log and as port-bind failures).
    import multiprocessing
    multiprocessing.freeze_support()
    main()
