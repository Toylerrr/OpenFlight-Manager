"""Settings export/import, QR payloads and the flag registry."""

import base64
import copy
import json
import zlib

from openflight_manager import config, flag_registry, profiles, transfer


def test_flag_registry_entries_are_well_formed(fresh_settings):
    seen = set()
    kinds = {"bool", "int", "float", "text", "choice"}

    for _group, entries in flag_registry.ADVANCED_FLAG_GROUPS:
        for entry in entries:
            key, kind, _hint, choices = entry
            assert key not in seen, f"duplicate flag {key}"
            seen.add(key)
            assert kind in kinds, f"{key}: unknown kind {kind}"
            if kind == "choice":
                assert choices, f"{key}: choice without choices"

    # The QR keymap is 2 chars over a 64-symbol alphabet.
    assert len(seen) + 10 <= 64 * 64


def test_qr_round_trip_preserves_settings(fresh_settings):
    config.settings.update({
        "branch": "dev",
        "web_port": 9000,
        "trigger": "sound",
        "mock": True,
        "extra_args": "--foo bar",
    })
    config.settings["flags"].update({
        "trigger_threshold": 42,
        "camera_capture_fps": 300,
        "camera_capture_pre_ms": 20.5,
        "session_location": "range",
    })

    payload = transfer.settings_qr_payload()
    assert payload.startswith(transfer.QR_COMPACT_PREFIX)

    decoded = transfer.parse_qr_payload(payload)

    for key in ("branch", "web_port", "trigger", "mock", "extra_args"):
        assert decoded[key] == config.settings[key], key

    for key, value in config.settings["flags"].items():
        if value in (None, ""):
            continue
        assert decoded["flags"].get(key) == value, key


def test_qr_payload_decodes_legacy_and_plain_json(fresh_settings):
    data = {"branch": "legacy", "flags": {"trigger_threshold": 7}}
    legacy = transfer.QR_PAYLOAD_PREFIX + base64.urlsafe_b64encode(
        zlib.compress(json.dumps(data).encode())
    ).decode()

    for payload in (legacy, json.dumps(data)):
        decoded = transfer.parse_qr_payload(payload)
        assert decoded["branch"] == "legacy"
        assert decoded["flags"]["trigger_threshold"] == 7


def test_qr_payload_rejects_garbage(fresh_settings):
    for payload in ("", "OFC1:%%%", "hello", "[1, 2]", None):
        assert transfer.parse_qr_payload(payload) is None


def test_sanitize_rejects_non_dict(fresh_settings):
    assert profiles._sanitize_imported_settings([1]) is None


def test_sanitize_coerces_and_drops_bad_values(fresh_settings):
    clean = profiles._sanitize_imported_settings({
        "web_port": "70000",
        "trigger": "laser",
        "ops_port": 5,
        "mock": "yes",
        "unknown_key": 1,
        "flags": {
            "trigger_threshold": "12.5",
            "camera_capture_width": "320.9",
            "camera_capture_pre_ms": "bad",
            "camera_capture": 0,
            "ballistics_model": "warp",
            "not_a_flag": True,
        },
    })

    defaults = config.DEFAULT_SETTINGS
    assert clean["web_port"] == defaults["web_port"]
    assert clean["trigger"] == defaults["trigger"]
    assert clean["ops_port"] == defaults["ops_port"]
    assert clean["mock"] is True
    assert "unknown_key" not in clean
    assert clean["flags"]["trigger_threshold"] == 12.5
    assert clean["flags"]["camera_capture_width"] == 320
    assert clean["flags"]["camera_capture_pre_ms"] is None
    assert clean["flags"]["camera_capture"] is False
    assert clean["flags"]["ballistics_model"] == "physics"
    assert "not_a_flag" not in clean["flags"]


def test_sanitize_keeps_explicitly_unset_numbers(fresh_settings):
    clean = profiles._sanitize_imported_settings(
        {"flags": {"trigger_threshold": ""}},
    )

    assert clean["flags"]["trigger_threshold"] is None


def test_settings_diff_lines_is_empty_for_identical(fresh_settings):
    # Importing the rig's own settings must not list whole-number
    # floats (35 vs 35.0) as changes.
    same = profiles._sanitize_imported_settings(
        copy.deepcopy(config.settings),
    )

    assert transfer.settings_diff_lines(same) == []


def test_profile_names(fresh_settings):
    valid = profiles._profile_name_valid

    assert valid("Range day (v2)")
    assert valid("home-1.5")
    assert not valid("")
    assert not valid(" leading space")
    assert not valid("../escape")
    assert not valid("a/b")
    assert not valid("x" * 65)


def test_settings_diff_lines_lists_real_changes(fresh_settings):
    incoming = profiles._sanitize_imported_settings({
        "branch": "dev",
        "flags": {"trigger_threshold": 40, "camera_capture": False},
    })

    assert transfer.settings_diff_lines(incoming) == [
        "branch: 'main' -> 'dev'",
        "--trigger-threshold: 35 -> 40",
        "--camera-capture: on -> off",
    ]
