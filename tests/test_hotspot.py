"""Hotspot details, state files and the background script."""

import subprocess

import pytest

from openflight_manager import hotspot
from openflight_manager.paths import ASSETS_DIR


@pytest.mark.parametrize("ssid, password, fine", [
    ("OpenFlight", "abcd2345", True),
    ("Tyler's rig", "abcd2345", False),
    ("My rig-2", "p;a:s\\s,\"#", True),
    (" OpenFlight", "abcd2345", False),
    ("", "abcd2345", False),
    ("x" * 33, "abcd2345", False),
    ("OpenFlight", "short", False),
    ("OpenFlight", "with space", False),
    ("OpenFlight", "line\nbreak1", False),
    ("OpenFlight", "x" * 64, False),
    ("Home", "abcd2345", False),
])
def test_check_details(ssid, password, fine):
    problem = hotspot.check_details(ssid, password, {"Home"})

    assert (problem is None) == fine


def test_new_password_is_valid():
    assert hotspot.check_details("OpenFlight", hotspot.new_password()) is None


def test_keyfile_never_starts_by_itself_and_escapes():
    text = hotspot.keyfile("OpenFlight", "back\\slash")

    assert "autoconnect=false" in text
    assert "psk=back\\\\slash\n" in text


def test_qr_payload_escapes():
    assert hotspot.qr_payload("Rig", 'a;b,c:d"e\\f') == (
        'WIFI:T:WPA;S:Rig;P:a\\;b\\,c\\:d\\"e\\\\f;;'
    )


def test_state_files(tmp_path, monkeypatch):
    monkeypatch.setattr(hotspot, "RUN_DIR", tmp_path)

    assert not hotspot.running()
    assert hotspot.devices() == []
    hotspot.hold()
    assert not (tmp_path / "hold").exists()

    (tmp_path / "state").write_text("on\n")
    (tmp_path / "devices").write_text(
        "aa:bb\t10.42.0.5\tphone\ncc:dd\t\t\n"
    )
    (tmp_path / "hold").write_text("99999999999999\n")
    hotspot.hold()

    assert hotspot.running()
    assert hotspot.devices() == [
        {"mac": "aa:bb", "ip": "10.42.0.5", "name": "phone"},
        {"mac": "cc:dd", "ip": "", "name": ""},
    ]
    held = (tmp_path / "hold").read_text().split()
    assert len(held) == 1 and len(held[0]) < 14


# ============================================================
# hotspot_watch.sh against a pretend nmcli and iw
# ============================================================

NMCLI = f"""#!/bin/sh
cd "$FAKE"
case "$*" in
    "-t -f DEVICE,TYPE,STATE,CON-UUID device")
        echo "eth0:ethernet:connected:eth"
        echo "wlan0:wifi:$(cat wifi)"
        echo "p2p-dev-wlan0:wifi-p2p:disconnected:" ;;
    "-t -f UUID,TYPE connection show")
        echo "{hotspot.UUID}:802-11-wireless"
        cat saved ;;
    *"connection up uuid"*)
        echo up >> calls
        [ -e broken ] && {{ echo "Error: no country set"; exit 4; }}
        echo "connected:{hotspot.UUID}" > wifi ;;
    "connection down uuid"*)
        echo down >> calls
        echo "disconnected:" > wifi ;;
    "device set wlan0 autoconnect yes") echo autoconnect >> calls ;;
    *) echo "unexpected: $*" >> calls ;;
esac
"""


class Watcher:
    """The script, stepped one tick at a time at a chosen uptime."""

    def __init__(self, folder, auto):
        self.folder = folder
        tools = folder / "bin"
        tools.mkdir()

        for name, text in (
            ("nmcli", NMCLI),
            ("iw", '#!/bin/sh\ncat "$FAKE/stations"\n'),
        ):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)

        self.wifi("disconnected:")
        self.write("saved", "home:802-11-wireless\n")
        self.write("stations", "")
        self.write("calls", "")
        self.write("uptime", "0.0 0.0\n")
        self.write("conf", hotspot.conf(auto) + "TICK=0\n")
        self.process = subprocess.Popen(
            ["/bin/sh", str(ASSETS_DIR / "scripts/hotspot_watch.sh")],
            env={
                "PATH": f"{tools}:/usr/bin:/bin",
                "FAKE": str(folder),
                "OF_HOTSPOT_CONF": str(folder / "conf"),
                "OF_HOTSPOT_RUN": str(folder / "run"),
                "OF_HOTSPOT_LEASES": str(folder),
                "OF_HOTSPOT_UPTIME": str(folder / "uptime"),
            },
            text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.finish_tick()

    def write(self, name, text):
        (self.folder / name).write_text(text)

    def wifi(self, state):
        self.write("wifi", state + "\n")

    def finish_tick(self):
        for line in self.process.stdout:
            if line == "tick\n":
                return
        raise AssertionError("the script ended")

    def at(self, uptime):
        """Run one tick; the calls that changed something."""

        self.write("calls", "")
        self.write("uptime", f"{uptime}.5 1.0\n")
        self.process.stdin.write("\n")
        self.process.stdin.flush()
        self.finish_tick()
        return (self.folder / "calls").read_text().split()

    def run_file(self, name):
        path = self.folder / "run" / name
        return path.read_text().strip() if path.exists() else None


@pytest.fixture
def watch(tmp_path):
    started = []

    def start(auto=True):
        started.append(Watcher(tmp_path, auto))
        return started[-1]

    yield start

    for watcher in started:
        watcher.process.communicate(timeout=5)


def test_starts_after_waiting(watch):
    rig = watch()

    assert rig.at(29) == []
    assert rig.at(30) == ["up"]
    assert rig.at(35) == []
    assert rig.run_file("state") == "on"


def test_leaves_wifi_alone(watch):
    rig = watch()

    rig.wifi("connected:home")
    assert rig.at(500) == []
    # Switched off on purpose, or no adapter yet.
    rig.wifi("unavailable:")
    assert rig.at(1000) == []
    # The wait starts over once Wi-Fi is really missing.
    rig.wifi("disconnected:")
    assert rig.at(1005) == []
    assert rig.at(1034) == []
    assert rig.at(1035) == ["up"]


def test_a_join_in_progress_gets_longer(watch):
    rig = watch()

    rig.wifi("connecting (getting IP configuration):home")
    assert rig.at(89) == []
    assert rig.at(90) == ["up"]


def test_does_nothing_when_automatic_start_is_off(watch):
    rig = watch(auto=False)

    assert rig.at(5000) == []


def test_waits_while_a_network_is_being_picked(watch):
    rig = watch()

    (rig.folder / "run" / "hold").write_text("200\n")
    assert rig.at(100) == []
    assert rig.at(200) == ["up"]


def test_ignores_a_hold_too_far_ahead(watch):
    rig = watch()

    (rig.folder / "run" / "hold").write_text("999999999\n")
    assert rig.at(100) == ["up"]


def test_failure_goes_back_to_wifi_and_retries_later(watch):
    rig = watch()

    rig.write("broken", "")
    assert rig.at(30) == ["up", "down", "autoconnect"]
    assert rig.run_file("error") == "Error: no country set"
    assert rig.at(329) == []
    (rig.folder / "broken").unlink()
    assert rig.at(360) == ["up"]
    rig.at(365)
    assert rig.run_file("error") is None


def test_unused_hotspot_looks_for_saved_wifi(watch):
    rig = watch()

    rig.at(30)
    rig.at(35)
    assert rig.at(634) == []
    assert rig.at(635) == ["down"]
    assert rig.at(640) == []
    # Still nothing around: back on.
    assert rig.at(670) == ["up"]


def test_used_hotspot_stays_on(watch):
    rig = watch()

    rig.at(30)
    rig.write("stations", "Station aa:bb (on wlan0)\n\tsignal: -40 dBm\n"
                          "Station cc:dd (on wlan0)\n\tsignal: -50 dBm\n")
    rig.write("dnsmasq-wlan0.leases",
              "1 aa:bb 10.42.0.5 phone 01:aa\n2 cc:dd 10.42.0.6 * *\n"
              "3 ee:ff 10.42.0.7 gone *\n")
    assert rig.at(35) == []
    assert rig.at(5000) == []
    assert rig.run_file("devices") == (
        "aa:bb\t10.42.0.5\tphone\ncc:dd\t10.42.0.6"
    )
    # Ten minutes count from when the last device left.
    rig.write("stations", "")
    assert rig.at(5005) == []
    assert rig.at(5604) == []
    assert rig.at(5605) == ["down"]


def test_without_saved_networks_it_stays_on(watch):
    rig = watch()

    rig.write("saved", "")
    rig.at(30)
    rig.at(35)
    assert rig.at(5000) == []


def test_hotspot_started_by_hand_stays_on(watch):
    rig = watch()

    rig.wifi(f"connected:{hotspot.UUID}")
    rig.at(10)
    assert rig.at(5000) == []
    assert rig.run_file("state") == "on"
