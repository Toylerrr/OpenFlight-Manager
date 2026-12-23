"""Crash-safe writes and backup recovery (settings, profiles)."""

import json

import pytest

from openflight_manager import config, storage


def test_atomic_write_keeps_previous_version_as_backup(tmp_path):
    target = tmp_path / "settings.json"

    storage.write_json_atomic(target, {"v": 1})
    storage.write_json_atomic(target, {"v": 2})

    assert json.loads(target.read_text()) == {"v": 2}
    assert json.loads(storage.backup_path(target).read_text()) == {"v": 1}
    # No temporary files are left behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "settings.json", "settings.json.bak",
    ]


def test_atomic_write_without_backup(tmp_path):
    target = tmp_path / "a.json"

    storage.write_json_atomic(target, {"v": 1}, backup=False)
    storage.write_json_atomic(target, {"v": 2}, backup=False)

    assert not storage.backup_path(target).exists()


def test_read_main_file(tmp_path):
    target = tmp_path / "a.json"
    storage.write_json_atomic(target, {"v": 1})

    assert storage.read_json_with_backup(target) == ({"v": 1}, "main")


def test_read_missing_file(tmp_path):
    assert storage.read_json_with_backup(tmp_path / "nope.json") == (
        None, None,
    )


def test_read_falls_back_to_backup_and_heals(tmp_path):
    target = tmp_path / "a.json"
    storage.write_json_atomic(target, {"v": 1})
    storage.write_json_atomic(target, {"v": 2})
    target.write_text('{"v": 2, trunc')  # torn write

    data, source = storage.read_json_with_backup(target)

    assert (data, source) == ({"v": 1}, "backup")
    assert json.loads(target.read_text()) == {"v": 1}
    assert (tmp_path / "a.json.corrupt").exists()


def test_read_damaged_without_backup(tmp_path):
    target = tmp_path / "a.json"
    target.write_text("not json")

    assert storage.read_json_with_backup(target) == (None, "damaged")
    assert (tmp_path / "a.json.corrupt").exists()


def test_load_settings_merges_new_flag_defaults(monkeypatch, tmp_path):
    target = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_FILE", target)
    storage.write_json_atomic(target, {
        "branch": "dev",
        "flags": {"trigger_threshold": 50},
    })

    loaded = config.load_settings()

    assert loaded["branch"] == "dev"
    assert loaded["web_port"] == config.DEFAULT_SETTINGS["web_port"]
    assert loaded["flags"]["trigger_threshold"] == 50
    assert loaded["flags"]["camera_capture"] is True


@pytest.mark.parametrize("flags, expected", [
    ({}, 0.056),
    ({"iwr6843_radar_height_m": 0.229}, 0.229),
    # Saved blank is a choice, not a gap for the default to fill.
    ({"iwr6843_radar_height_m": None}, None),
])
def test_load_settings_keeps_saved_radar_height(
    monkeypatch, tmp_path, flags, expected,
):
    target = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_FILE", target)
    storage.write_json_atomic(target, {"flags": flags})

    loaded = config.load_settings()

    assert loaded["flags"]["iwr6843_radar_height_m"] == expected


def test_load_settings_defaults_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "none.json")

    assert config.load_settings() == config.DEFAULT_SETTINGS
