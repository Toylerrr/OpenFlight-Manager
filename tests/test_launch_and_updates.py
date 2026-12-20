"""Launch command, release version ordering and small parsers."""

import pytest


def test_build_command_with_defaults(app_module):
    command = app_module.build_command()

    assert command[1].endswith("scripts/start-kiosk.sh")
    assert command[2:4] == ["--ops-port", "/dev/ttyAMA0"]
    assert ["--trigger", "hardware"] == command[4:6]
    assert "--iwr6843" in command
    assert "--ble" in command
    assert "--mock" not in command
    # ballistics_model maps onto the script's own switch.
    assert "--ballistics" in command
    assert "--ballistics-model" not in command
    # Bool flags are bare switches, values follow their flag.
    assert "--camera-capture" in command
    index = command.index("--trigger-threshold")
    assert command[index + 1] == "35"


def test_build_command_skips_unset_and_splits_extra_args(app_module):
    app_module.settings.update({
        "ops_port": "",
        "iwr6843": False,
        "extra_args": "--log-dir '/tmp/my logs'",
    })
    app_module.settings["flags"].update({
        "ballistics_model": "legacy",
        "trigger_threshold": None,
        "camera_capture": False,
    })

    command = app_module.build_command()

    assert "--ops-port" not in command
    assert "--iwr6843" not in command
    assert "--no-ballistics" in command
    assert "--trigger-threshold" not in command
    assert "--camera-capture" not in command
    assert command[-2:] == ["--log-dir", "/tmp/my logs"]


def test_flag_name(app_module):
    assert app_module.flag_name("camera_capture_fps") == "--camera-capture-fps"


@pytest.mark.parametrize("older, newer", [
    ("v0.6.2", "v0.6.3"),
    ("v0.6.3", "v0.10.0"),
    ("v0.7.0-beta.1", "v0.7.0"),
    ("v0.7.0-beta.9", "v0.7.0-beta.10"),
    ("v0.7.0-beta.2", "v0.7.0-rc.1"),
    ("0.6", "v0.6.1"),
])
def test_version_ordering(app_module, older, newer):
    assert app_module._version_tuple(older) < app_module._version_tuple(newer)


def test_version_parsing(app_module):
    assert app_module._version_tuple("v0.3") == app_module._version_tuple(
        "v0.3.0",
    )
    assert app_module._version_tuple("main") is None
    assert app_module._version_tuple("") is None
    assert app_module._is_prerelease("v1.0.0-beta.1")
    assert not app_module._is_prerelease("v1.0.0")
    assert not app_module._is_prerelease("nightly")


def test_update_offer(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "v0.6.3")

    assert app_module._update_offer_valid("v0.6.4")
    assert not app_module._update_offer_valid("v0.6.3")
    assert not app_module._update_offer_valid("v0.6.2")
    assert not app_module._update_offer_valid("garbage")


def test_update_offer_from_beta_back_to_stable(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "v0.7.0-beta.2")

    app_module.settings["update_channel"] = "stable"
    assert app_module._update_offer_valid("v0.6.3")

    app_module.settings["update_channel"] = "beta"
    assert not app_module._update_offer_valid("v0.6.3")


def test_source_runs_are_never_offered_updates(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", None)

    assert not app_module._update_offer_valid("v9.9.9")


def test_normalize_cloud_endpoint(app_module):
    normalize = app_module.normalize_cloud_endpoint

    assert normalize("") == ""
    assert normalize(" https://example.test/ ") == "https://example.test"
    assert normalize(app_module.cloud_default_endpoint()) == ""
    with pytest.raises(ValueError):
        normalize("ftp://example.test")


def test_parse_ops_check_output(app_module):
    output = 'noise\n{"ok": true}\n{"ok": false, "fw": "1.2"}\ntrailer\n'

    assert app_module._parse_ops_check_output(output) == {
        "ok": False, "fw": "1.2",
    }
    assert app_module._parse_ops_check_output("") is None
    assert app_module._parse_ops_check_output("{broken}") is None


def test_nmcli_fields(app_module):
    assert app_module._nmcli_fields(r"yes:My\:Net:80") == [
        "yes", "My:Net", "80",
    ]
    assert app_module._nmcli_fields("") == [""]
