"""Crash-safe writes and backup recovery (settings, profiles)."""

import json


def test_atomic_write_keeps_previous_version_as_backup(app_module, tmp_path):
    target = tmp_path / "settings.json"

    app_module.write_json_atomic(target, {"v": 1})
    app_module.write_json_atomic(target, {"v": 2})

    assert json.loads(target.read_text()) == {"v": 2}
    assert json.loads(app_module.backup_path(target).read_text()) == {"v": 1}
    # No temporary files are left behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "settings.json", "settings.json.bak",
    ]


def test_atomic_write_without_backup(app_module, tmp_path):
    target = tmp_path / "a.json"

    app_module.write_json_atomic(target, {"v": 1}, backup=False)
    app_module.write_json_atomic(target, {"v": 2}, backup=False)

    assert not app_module.backup_path(target).exists()


def test_read_main_file(app_module, tmp_path):
    target = tmp_path / "a.json"
    app_module.write_json_atomic(target, {"v": 1})

    assert app_module.read_json_with_backup(target) == ({"v": 1}, "main")


def test_read_missing_file(app_module, tmp_path):
    assert app_module.read_json_with_backup(tmp_path / "nope.json") == (
        None, None,
    )


def test_read_falls_back_to_backup_and_heals(app_module, tmp_path):
    target = tmp_path / "a.json"
    app_module.write_json_atomic(target, {"v": 1})
    app_module.write_json_atomic(target, {"v": 2})
    target.write_text('{"v": 2, trunc')  # torn write

    data, source = app_module.read_json_with_backup(target)

    assert (data, source) == ({"v": 1}, "backup")
    assert json.loads(target.read_text()) == {"v": 1}
    assert (tmp_path / "a.json.corrupt").exists()


def test_read_damaged_without_backup(app_module, tmp_path):
    target = tmp_path / "a.json"
    target.write_text("not json")

    assert app_module.read_json_with_backup(target) == (None, "damaged")
    assert (tmp_path / "a.json.corrupt").exists()


def test_load_settings_merges_new_flag_defaults(app_module, monkeypatch,
                                                tmp_path):
    target = tmp_path / "settings.json"
    monkeypatch.setattr(app_module, "SETTINGS_FILE", target)
    app_module.write_json_atomic(target, {
        "branch": "dev",
        "flags": {"trigger_threshold": 50},
    })

    loaded = app_module.load_settings()

    assert loaded["branch"] == "dev"
    assert loaded["web_port"] == app_module.DEFAULT_SETTINGS["web_port"]
    assert loaded["flags"]["trigger_threshold"] == 50
    assert loaded["flags"]["camera_capture"] is True


def test_load_settings_defaults_when_missing(app_module, monkeypatch,
                                             tmp_path):
    monkeypatch.setattr(app_module, "SETTINGS_FILE", tmp_path / "none.json")

    assert app_module.load_settings() == app_module.DEFAULT_SETTINGS
