"""Registry of OpenFlight server flags shown in the UI."""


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
        ("iwr6843_tee_m", "float",
         "Distance to the ball center in metres (default: 1.575). On "
         "feat/iwr-self-trigger, tape from the enclosure's front face at "
         "antenna height; on main, measure from the antenna center", None),
        ("iwr6843_net_m", "float",
         "Distance to the net in metres, from the same point as the tee "
         "distance, not from the ball (default: 4.6)", None),
        ("iwr6843_tilt_deg", "float", "Override mount tilt from the TI calibration JSON", None),
        ("iwr6843_radar_height_m", "float",
         "Floor to antenna center in metres, case on its feet: 0.056 on the "
         "v1 radar front, 0.050 on the enclosure PR 12 front. Measure yours "
         "if it sits on a stand. Blank uses the old enclosure's 0.1524", None),
        ("iwr6843_ball_height_m", "float",
         "Floor to ball center in metres: mat height + 0.021, from the same "
         "floor as the radar height (default: 0.040)", None),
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
         "tee and net ranges (default: calibration, else 0.027, which fits "
         "the enclosure PR 12 front). The v1 front is shallower: 0.009 in "
         "its CAD, 0.016 in OpenFlight's docs, so tape front face to board", None),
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
