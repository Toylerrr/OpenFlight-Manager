"""Launch command, release version ordering and small parsers."""

import pytest

from openflight_manager import (
    cloud, config, launcher, ops243, self_update, system_settings,
)


def test_build_command_with_defaults(fresh_settings):
    command = launcher.build_command()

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
    # Unset, OpenFlight would assume the old enclosure's 0.1524 m.
    index = command.index("--iwr6843-radar-height-m")
    assert command[index + 1] == "0.05"
    index = command.index("--camera-capture-mount-height-m")
    assert command[index + 1] == "0.093"


def test_build_command_skips_unset_and_splits_extra_args(fresh_settings):
    config.settings.update({
        "ops_port": "",
        "iwr6843": False,
        "extra_args": "--log-dir '/tmp/my logs'",
    })
    config.settings["flags"].update({
        "ballistics_model": "legacy",
        "trigger_threshold": None,
        "camera_capture": False,
    })

    command = launcher.build_command()

    assert "--ops-port" not in command
    assert "--iwr6843" not in command
    assert "--no-ballistics" in command
    assert "--trigger-threshold" not in command
    assert "--camera-capture" not in command
    assert command[-2:] == ["--log-dir", "/tmp/my logs"]


def test_flag_name(fresh_settings):
    assert launcher.flag_name("camera_capture_fps") == "--camera-capture-fps"


@pytest.mark.parametrize("older, newer", [
    ("v0.6.2", "v0.6.3"),
    ("v0.6.3", "v0.10.0"),
    ("v0.7.0-beta.1", "v0.7.0"),
    ("v0.7.0-beta.9", "v0.7.0-beta.10"),
    ("v0.7.0-beta.2", "v0.7.0-rc.1"),
    ("0.6", "v0.6.1"),
])
def test_version_ordering(fresh_settings, older, newer):
    assert self_update._version_tuple(older) < self_update._version_tuple(newer)


def test_version_parsing(fresh_settings):
    assert self_update._version_tuple("v0.3") == self_update._version_tuple(
        "v0.3.0",
    )
    assert self_update._version_tuple("main") is None
    assert self_update._version_tuple("") is None
    assert self_update._is_prerelease("v1.0.0-beta.1")
    assert not self_update._is_prerelease("v1.0.0")
    assert not self_update._is_prerelease("nightly")


def test_update_offer(fresh_settings, monkeypatch):
    monkeypatch.setattr(self_update, "APP_VERSION", "v0.6.3")

    assert self_update._update_offer_valid("v0.6.4")
    assert not self_update._update_offer_valid("v0.6.3")
    assert not self_update._update_offer_valid("v0.6.2")
    assert not self_update._update_offer_valid("garbage")


def test_update_offer_from_beta_back_to_stable(fresh_settings, monkeypatch):
    monkeypatch.setattr(self_update, "APP_VERSION", "v0.7.0-beta.2")

    config.settings["update_channel"] = "stable"
    assert self_update._update_offer_valid("v0.6.3")

    config.settings["update_channel"] = "beta"
    assert not self_update._update_offer_valid("v0.6.3")


def test_source_runs_are_never_offered_updates(fresh_settings, monkeypatch):
    monkeypatch.setattr(self_update, "APP_VERSION", None)

    assert not self_update._update_offer_valid("v9.9.9")


def test_normalize_cloud_endpoint(fresh_settings):
    normalize = cloud.normalize_cloud_endpoint

    assert normalize("") == ""
    assert normalize(" https://example.test/ ") == "https://example.test"
    assert normalize(cloud.cloud_default_endpoint()) == ""
    with pytest.raises(ValueError):
        normalize("ftp://example.test")


def test_parse_ops_check_output(fresh_settings):
    output = 'noise\n{"ok": true}\n{"ok": false, "fw": "1.2"}\ntrailer\n'

    assert ops243._parse_ops_check_output(output) == {
        "ok": False, "fw": "1.2",
    }
    assert ops243._parse_ops_check_output("") is None
    assert ops243._parse_ops_check_output("{broken}") is None


def test_nmcli_fields(fresh_settings):
    assert system_settings._nmcli_fields(r"yes:My\:Net:80") == [
        "yes", "My:Net", "80",
    ]
    assert system_settings._nmcli_fields("") == [""]
