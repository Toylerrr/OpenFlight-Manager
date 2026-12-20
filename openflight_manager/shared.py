"""Process-wide mutable state and shared UI references."""


from .paths import LOG_FILE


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

# Widgets created by build_ui and used across modules.
ble_checkbox = None
branch_input = None
branch_select = None
extra_args_input = None
iwr_checkbox = None
manager_repo_input = None
mock_checkbox = None
openflight_repo_input = None
ops_port_input = None
ops_port_select = None
profile_name_input = None
profile_select = None
trigger_input = None
web_port_input = None
