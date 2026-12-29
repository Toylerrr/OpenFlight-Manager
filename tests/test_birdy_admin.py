"""Pairing with a Birdy and managing it, against a pretend one."""

import asyncio
import shutil
import stat

import pytest

from fake_birdy import FakeBirdy, make_certificate

from openflight_manager import (
    birdy, birdy_admin, birdy_ui, hotspot, system_settings,
)


pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="needs the openssl command",
)


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    return make_certificate(tmp_path_factory.mktemp("certificate"))


@pytest.fixture
def device(certificate, monkeypatch, tmp_path, fresh_settings):
    monkeypatch.setattr(birdy_admin, "KEYS_FILE", tmp_path / "keys.json")
    fake = FakeBirdy(certificate)
    fresh_settings["birdy_address"] = fake.target

    yield fake

    fake.close()


def paired(device):
    return birdy_admin.Admin(device.target, birdy_admin.pair(device.target))


def test_pairing_keeps_the_key_private(device):
    admin = paired(device)
    assert admin.ask("system")["version"] == "1.1.0"

    mode = stat.S_IMODE(birdy_admin.KEYS_FILE.stat().st_mode)
    assert mode == 0o600

    # Closed after the first pairing.
    with pytest.raises(birdy_admin.AdminError) as refused:
        birdy_admin.pair(device.target)

    assert refused.value.code == "pairing_closed"


def test_a_stand_in_never_gets_the_key(device, tmp_path):
    admin = paired(device)
    other = FakeBirdy(make_certificate(tmp_path, "other"))
    seen = []
    other._admin = lambda *args: seen.append(args)

    try:
        admin.entry["port"] = other.admin.server_port

        with pytest.raises(birdy_admin.AdminError) as refused:
            admin.ask("system")

    finally:
        other.close()

    assert refused.value.code == "certificate"
    assert seen == []


def test_unpair(device):
    admin = paired(device)
    admin.unpair()
    assert device.keys == set()
    assert birdy_admin.pairing(device.id) is None

    with pytest.raises(birdy_admin.AdminError) as refused:
        admin.ask("system")

    assert refused.value.code == "unauthorized"


def test_unpair_when_switched_off(device, monkeypatch):
    admin = paired(device)

    def off(*_args, **_kwargs):
        raise birdy_admin.AdminError("no_answer", "off")

    monkeypatch.setattr(birdy_admin, "_call", off)
    admin.unpair()
    assert birdy_admin.pairing(device.id) is None


def test_old_software(device, monkeypatch):
    monkeypatch.setattr(device, "id", "not an id")

    with pytest.raises(birdy.BirdyError):
        birdy_admin.info(device.target)

    def missing(*_args):
        error = birdy.BirdyError("HTTPError")
        error.status = 404
        raise error

    monkeypatch.setattr(birdy, "_ask", missing)
    assert birdy_admin.info(device.target) is None

    with pytest.raises(birdy_admin.AdminError) as refused:
        birdy_admin.pair(device.target)

    assert refused.value.code == "old"


def test_the_address_follows_the_birdy(device, monkeypatch):
    birdy_id = birdy_admin.pair(device.target)
    assert birdy_admin.paired_at(device.target) == birdy_id

    monkeypatch.setattr(birdy, "find", lambda: [
        "127.0.0.1:1", device.target,
    ])
    assert birdy_admin.find_again(birdy_id) == device.target
    assert birdy_admin.find_again("0" * 16) is None

    birdy_admin.note_address(birdy_id, "10.0.0.7:8080")
    assert birdy_admin.paired_at(device.target) is None
    assert birdy_admin.paired_at("10.0.0.7:8080") == birdy_id

    # Asked, it says who it is.
    birdy_admin.note_address(None, device.target)
    assert birdy_admin.paired_at(device.target) == birdy_id


def fake_nmcli(answers):
    def run(command, *_args, **_kwargs):
        text = " ".join(command)

        for part, answer in answers.items():
            if part in text:
                return True, answer

        return False, ""

    return run


HOME = {
    "UUID,TYPE": "aa-11:802-11-wireless",
    "802-11-wireless.ssid": "Home",
    "802-11-wireless-security.key-mgmt": "wpa-psk",
    "802-11-wireless-security.psk": "home password",
}


def test_a_paired_birdy_is_followed_by_its_id(device, tmp_path, monkeypatch):
    birdy_id = birdy_admin.pair(device.target)
    assert birdy_admin.moved(device.target) is None

    # The router gave its old address to nobody, then to another Birdy.
    other = FakeBirdy(make_certificate(tmp_path, "other"))
    other.id = "f" * 16

    # No announcements: only the address search finds anything.
    monkeypatch.setattr(birdy, "find", lambda: [other.target, device.target])

    try:
        for old in ("127.0.0.1:9", other.target):
            birdy_admin.note_address(birdy_id, old)
            birdy.settings["birdy_address"] = old

            assert birdy_admin.moved(old) == device.target
            assert birdy_admin.current().ask("system")["version"] == "1.1.0"

        # Not found: the pairing is kept for the next try.
        monkeypatch.setattr(birdy, "find", lambda: [other.target])
        assert birdy_admin.moved(other.target) is None
        assert birdy_admin.pairing(birdy_id)

    finally:
        other.close()


def test_the_section_moves_along(device, monkeypatch):
    birdy_id = birdy_admin.pair(device.target)
    old = "127.0.0.1:9"
    birdy_admin.note_address(birdy_id, old)
    birdy.settings["birdy_address"] = old
    monkeypatch.setattr(birdy, "find", lambda: [device.target])

    section = birdy_ui._Section.__new__(birdy_ui._Section)

    assert asyncio.run(section._search_moved(old))
    assert birdy.address() == device.target
    assert birdy_admin.paired_at(device.target) == birdy_id
    assert not asyncio.run(section._search_moved(device.target))


def test_wifi_details(monkeypatch):
    def read(**changes):
        monkeypatch.setattr(
            system_settings, "_run_quiet", fake_nmcli({**HOME, **changes}),
        )
        return asyncio.run(birdy_admin.wifi_details())

    assert read() == ("Home", "home password")
    assert read(**{"802-11-wireless-security.key-mgmt": ""}) == ("Home", None)
    assert read(**{"802-11-wireless-security.key-mgmt": "wpa-eap"}) is None
    # Without the right to see it, nmcli answers with a blank.
    assert read(**{"802-11-wireless-security.psk": ""}) is None
    assert read(**{"UUID,TYPE": ""}) is None


def test_birdy_follows_to_the_hotspot(device, monkeypatch):
    paired(device)

    async def details(ask=False):
        return "OpenFlight", "secret123"

    monkeypatch.setattr(birdy_admin, "hotspot_details", details)
    asyncio.run(birdy_admin.before_hotspot())

    assert device.calls == [
        ("wifi/save", {"ssid": "OpenFlight", "password": "secret123"}),
        ("wifi/join", {"ssid": "OpenFlight", "wait_s": 120}),
    ]


class Radio:
    """This Pi's Wi-Fi: which connection is up, and what was done."""

    def __init__(self, device, monkeypatch, on="home"):
        self.on, self.steps, self.works = on, [], {"range", "home"}
        self.reach = {"home", hotspot.UUID}  # where the Birdy answers
        names = {"home": "Home", "range": "Range"}
        ask = birdy_admin.Admin.ask

        def run(command, _timeout):
            return True, self.on or ""

        async def nmcli(command, _why):
            self.steps.append(f"up {command[-1]}")
            if command[-1] in self.works | {hotspot.UUID}:
                self.on = command[-1]
                return True, ""
            return False, ""

        async def connect(ssid, _password=None, saved=False):
            self.steps.append(f"connect {ssid}")
            self.on = "range" if "range" in self.works else None
            return (True, "Connected.") if self.on else (False, "Wrong?")

        def reachable(admin, *args, **kwargs):
            if self.on not in self.reach:
                raise birdy_admin.AdminError("no_answer", "")
            return ask(admin, *args, **kwargs)

        async def quick(_seconds):
            pass

        async def details(ask=False):
            return "Range", "saved password"

        monkeypatch.setattr(system_settings, "_run_quiet", run)
        monkeypatch.setattr(system_settings, "wifi_connect", connect)
        monkeypatch.setattr(system_settings, "wifi_status",
                            lambda: {"ssid": names.get(self.on)})
        monkeypatch.setattr(hotspot, "_nmcli", nmcli)
        monkeypatch.setattr(hotspot, "active", lambda: self.on == hotspot.UUID)
        monkeypatch.setattr(hotspot, "_active_wifi_uuid",
                            lambda: self.on if self.on in names else None)
        monkeypatch.setattr(birdy_admin.Admin, "ask", reachable)
        monkeypatch.setattr(birdy_admin, "wifi_details", details)
        monkeypatch.setattr(birdy_admin.asyncio, "sleep", quick)

    def join(self, password="range password", saved=False):
        return asyncio.run(
            birdy_admin.join_wifi("Range", password, True, saved))


def changes(device):
    return [call for call in device.calls if not call[0].startswith("system")]


def test_birdy_follows_to_a_wifi_that_works(device, monkeypatch):
    paired(device)
    radio = Radio(device, monkeypatch)

    assert radio.join() == (True, "Connected.")
    assert radio.steps == ["connect Range", "up home", "up range"]
    assert changes(device) == [
        ("wifi/save", {"ssid": "Range", "password": "range password"}),
        ("wifi/join", {"ssid": "Range", "wait_s": 0}),
    ]


def test_a_saved_wifi_is_passed_on_with_its_password(device, monkeypatch):
    paired(device)
    radio = Radio(device, monkeypatch)
    radio.reach.add("range")  # two names of one router

    assert radio.join(None, saved=True)[0]
    assert radio.steps == ["connect Range"]
    assert device.networks["Range"] == "saved password"


def test_birdy_stays_when_this_pi_fails(device, monkeypatch):
    paired(device)
    device.networks["Range"] = "good password"
    radio = Radio(device, monkeypatch)
    radio.works.discard("range")

    assert radio.join("mistyped") == (False, "Wrong?")
    assert radio.on == "home"
    assert changes(device) == []
    assert device.networks["Range"] == "good password"


def test_failing_to_return_says_where_birdy_went(device, monkeypatch):
    paired(device)
    radio = Radio(device, monkeypatch)
    nmcli = hotspot._nmcli

    async def once(command, why):
        if command[-1] == "range":
            return False, ""
        return await nmcli(command, why)

    monkeypatch.setattr(hotspot, "_nmcli", once)
    ok, message = radio.join()
    assert not ok and "Birdy has moved there" in message


def test_leaving_the_hotspot(device, monkeypatch):
    paired(device)
    radio = Radio(device, monkeypatch, on=hotspot.UUID)

    assert radio.join()[0]
    assert radio.steps == ["connect Range"]
    assert device.networks["Range"] == "range password"


def test_leaving_the_hotspot_fails(device, monkeypatch):
    paired(device)
    radio = Radio(device, monkeypatch, on=hotspot.UUID)
    radio.works.discard("range")

    assert not radio.join("mistyped")[0]
    assert radio.on == hotspot.UUID
    assert "Range" not in device.networks

    # One the Birdy already knew is never touched.
    device.networks["Range"] = "good password"
    assert not radio.join("mistyped")[0]
    assert device.networks["Range"] == "good password"


def test_birdy_on_another_network_is_left_alone(device, monkeypatch):
    paired(device)
    device.wifi["ssid"] = None
    radio = Radio(device, monkeypatch)

    assert radio.join()[0]
    assert radio.steps == ["connect Range"]
    assert changes(device) == []


def test_changes_go_ahead_without_a_birdy(device, monkeypatch):
    async def connect(*_args, **_kwargs):
        return True, "Connected."

    monkeypatch.setattr(system_settings, "wifi_connect", connect)
    monkeypatch.setattr(birdy, "find", lambda: [])
    join = birdy_admin.join_wifi

    # Not paired: nothing is asked.
    assert asyncio.run(join("Range", "password", True, False))[0]
    asyncio.run(birdy_admin.before_hotspot())
    assert device.calls == []

    # Paired, but switched off.
    paired(device)
    monkeypatch.setattr(birdy, "address", lambda: "127.0.0.1:1")
    assert asyncio.run(join("Range", "password", True, False))[0]
    assert device.calls == []


@pytest.fixture
def own_wifi(device, monkeypatch):
    """This Pi on Home, with the Birdy on its own Wi-Fi."""

    steps = []

    async def details(ask=False):
        return "Home", "home password"

    async def connect(ssid, _password=None, saved=False):
        steps.append(f"connect {ssid}")
        return True, ""

    async def forget(ssid):
        steps.append(f"forget {ssid}")
        return True

    async def nmcli(command, _why):
        steps.append(f"back to {command[-1]}")
        return True, ""

    async def nothing(ask=False):
        return None

    monkeypatch.setattr(birdy_admin, "wifi_details", details)
    monkeypatch.setattr(birdy_admin, "hotspot_details", nothing)
    monkeypatch.setattr(hotspot, "active", lambda: False)
    monkeypatch.setattr(hotspot, "_active_wifi_uuid", lambda: "aa-11")
    monkeypatch.setattr(hotspot, "_nmcli", nmcli)
    monkeypatch.setattr(system_settings, "wifi_saved", lambda: {"Home"})
    monkeypatch.setattr(system_settings, "wifi_connect", connect)
    monkeypatch.setattr(system_settings, "wifi_forget", forget)
    monkeypatch.setattr(hotspot, "ADDRESS", "127.0.0.1")
    monkeypatch.setattr(birdy, "PORT", device.web.server_port)
    monkeypatch.setattr(birdy, "find", lambda: [device.target])

    return steps


BACK = ["connect Birdy", "forget Birdy", "back to aa-11"]


def test_set_up_over_own_wifi(device, own_wifi):
    found = asyncio.run(
        birdy_admin.set_up_over_own_wifi("openflight", lambda _text: None),
    )

    assert found == device.target
    assert own_wifi == BACK
    assert [name for name, _body in device.calls] == ["wifi/save", "wifi/join"]


def test_set_up_always_goes_back_to_wifi(device, own_wifi):
    device.open = False

    with pytest.raises(birdy_admin.AdminError):
        asyncio.run(
            birdy_admin.set_up_over_own_wifi("openflight", lambda _text: None),
        )

    assert own_wifi == BACK
