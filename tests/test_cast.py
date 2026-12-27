"""Casting: the TV page server and starting / stopping, without a TV."""

import json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from openflight_manager import cast


DASHCAST = "84912283"


class FakeCast:
    """Stands in for pychromecast's connection to a TV."""

    name = "Living Room TV"

    def __init__(self, app_id=None):
        self.app_id = app_id
        self.quits = 0
        self.disconnects = 0

    def quit_app(self):
        self.quits += 1
        self.app_id = None

    def disconnect(self, timeout=None):
        self.disconnects += 1


@pytest.fixture
def tv(monkeypatch, fresh_settings):
    """A TV whose cast app opens the page it is given."""

    fake = FakeCast()

    def open_page(connection, server):
        connection.app_id = DASHCAST
        fetch(server.url + "state")

    monkeypatch.setattr(cast, "_connect", lambda _device: fake)
    monkeypatch.setattr(cast, "_open_page", open_page)
    monkeypatch.setattr(cast, "display_running", lambda _port: False)

    yield fake

    if cast.session is not None:
        cast.session.server.close()
        cast.session = None


DEVICE = SimpleNamespace(friendly_name="Living Room TV", host="127.0.0.1")


def fetch(url):
    with urllib.request.urlopen(url, timeout=5) as reply:
        return reply.read().decode()


def test_openflight_port(fresh_settings):
    assert cast.openflight_port() == 8080

    fresh_settings["extra_args"] = "--web-port 9000"
    assert cast.openflight_port() == 9000

    fresh_settings["extra_args"] = "--web-port=9001"
    assert cast.openflight_port() == 9001

    fresh_settings["extra_args"] = 'broken "quote'
    assert cast.openflight_port() == 8080


def test_page_server(monkeypatch, fresh_settings):
    monkeypatch.setattr(cast, "display_running", lambda _port: True)
    server = cast.PageServer("127.0.0.1")

    try:
        assert "Waiting for session start" in fetch(server.url)
        # Opening the page is not enough: its script has to run.
        assert not server.seen_recently()

        assert json.loads(fetch(server.url + "state")) == {
            "running": True, "port": 8080,
        }
        assert server.seen_recently()

        with pytest.raises(urllib.error.HTTPError):
            fetch(server.url + "settings.json")

    finally:
        server.close()


def test_start_and_stop(tv):
    cast.start(DEVICE)
    assert cast.session.showing()

    cast.stop()
    assert cast.session is None
    assert tv.quits == 1
    assert tv.disconnects == 2


def test_stop_leaves_another_app_alone(tv):
    cast.start(DEVICE)
    tv.app_id = "netflix"

    cast.stop()
    assert cast.session is None
    assert tv.quits == 0


def test_failed_start_closes_the_tv_app(tv, monkeypatch):
    def unreachable(connection, _server):
        connection.app_id = DASHCAST
        raise cast.CastError("could not reach this Pi")

    monkeypatch.setattr(cast, "_open_page", unreachable)

    with pytest.raises(cast.CastError, match="could not reach"):
        cast.start(DEVICE)

    assert cast.session is None
    assert tv.quits == 1


def test_tv_switched_off(tv, monkeypatch):
    def refuse(_device):
        raise OSError("no route to host")

    cast.start(DEVICE)
    monkeypatch.setattr(cast, "_connect", refuse)

    cast.stop()
    assert cast.session is None

    with pytest.raises(cast.CastError, match="Check that it is on"):
        cast.start(DEVICE)
