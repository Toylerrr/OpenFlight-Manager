"""The Birdy: addresses, the search and reading putts, without one."""

import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from openflight_manager import birdy, birdy_draw, profiles


@pytest.fixture
def device():
    """A small web server whose answers a test can set."""

    answers = {}
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            found = self.path in answers
            body = json.dumps(answers.get(self.path)).encode()
            self.send_response(200 if found else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _reply

        def do_POST(self):
            size = int(self.headers["Content-Length"])
            posts.append((self.headers["Content-Type"],
                          json.loads(self.rfile.read(size))))
            self._reply()

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.answers, server.posts = answers, posts
    server.target = f"127.0.0.1:{server.server_port}"

    yield server

    server.shutdown()
    server.server_close()


BIRDY_SETTINGS = {"exp": 500, "gain": 8.0, "flip": True, "ltr": True}


@pytest.mark.parametrize("typed, expected", [
    ("192.168.1.50", "192.168.1.50:8080"),
    (" http://Birdy.local:8080/ ", "birdy.local:8080"),
    ("birdy.local:9000/state", "birdy.local:9000"),
    ("", None),
    (None, None),
    ("birdy.local:99999", None),
    ('x" onload="y', None),
    ("user@host", None),
])
def test_clean_address(typed, expected):
    assert birdy.clean_address(typed) == expected


def test_only_a_birdy_is_accepted(device):
    device.answers["/settings"] = BIRDY_SETTINGS
    assert birdy.camera_settings(device.target)["ltr"] is True

    for other in ({"theme": "dark"}, ["exp"], None):
        device.answers["/settings"] = other

        with pytest.raises(birdy.BirdyError):
            birdy.camera_settings(device.target)

    device.answers.clear()

    with pytest.raises(birdy.BirdyError):
        birdy.camera_settings(device.target)


def test_find_ball_posts_json(device):
    # The Birdy refuses anything that is not marked as JSON.
    device.answers["/ball"] = {"ok": True}
    birdy.find_ball(device.target)
    assert device.posts == [("application/json", {"x": None, "y": None})]


def test_own_networks(monkeypatch):
    def link(name, local, prefix):
        return {"ifname": name,
                "addr_info": [{"local": local, "prefixlen": prefix}]}

    links = [link("lo", "127.0.0.1", 8), link("docker0", "172.17.0.1", 16),
             link("wlan0", "10.1.2.3", 16), {"ifname": "eth0"}]
    monkeypatch.setattr(birdy, "_ip_addresses", lambda: json.dumps(links))

    assert birdy.own_networks() == [
        (ipaddress.ip_address("10.1.2.3"), ipaddress.ip_network("10.1.2.0/24")),
    ]

    monkeypatch.setattr(birdy, "_ip_addresses", lambda: "")
    assert birdy.own_networks() == []


def test_find_works_whatever_birdy_is_called(monkeypatch):
    asked = []
    birdys = ("10.0.0.9", "10.0.0.20", "10.0.0.30")

    def probe(host):
        asked.append(host)
        return host if host in birdys else None

    def look_up(name):
        if name == "ah-openflight-birdy.local":
            return "10.0.0.20"
        raise OSError("unknown name")

    monkeypatch.setattr(birdy, "_probe", probe)
    monkeypatch.setattr(birdy.socket, "gethostbyname", look_up)
    monkeypatch.setattr(birdy, "_announced", lambda: {
        "10.0.0.20": "ah-openflight-birdy.local",
        "10.0.0.30": "not-looked-up.local",
    })
    monkeypatch.setattr(birdy, "own_networks", lambda: [
        (ipaddress.ip_address("10.0.0.5"), ipaddress.ip_network("10.0.0.0/24")),
    ])

    # By name where that works, else by number, announced or not.
    assert birdy.find() == [
        "10.0.0.9:8080", "ah-openflight-birdy.local:8080", "10.0.0.30:8080",
    ]
    assert "10.0.0.5" not in asked
    assert len(asked) == 253


def test_describe_putt():
    putt = {"mph": 4.52, "deg": -1.24, "miss_in": -2.1, "in": False,
            "ft": 8.0, "roll_ft": 9.5}

    assert birdy.describe_putt(putt) == ("4.5 mph", [
        "Started 1.2° left",
        "Passes 2.1 in left of the hole at 8 ft",
        "Estimated roll 9.5 ft",
    ])
    assert birdy.describe_putt({**putt, "deg": 0.0, "in": True})[1][:2] == [
        "Started on line", "On line for the hole at 8 ft",
    ]
    assert birdy.describe_putt({"mph": 3}) == ("3.0 mph", [])
    assert birdy.describe_putt({"why": "too short"})[1][1] == "too short"


def test_overlay_survives_an_unknown_answer():
    draw = birdy_draw.picture_overlay

    assert "<circle" in draw({"ball": {"x": 100, "y": 250, "r": 17}}, True)
    assert "<circle" not in draw({"ball": {"x": "<b>"}}, True)
    assert "<line" not in draw({"aim": {"a": 1, "b": 2}}, False)
    assert "<polygon" in draw({}, True, [[1, 1], [9, 1], [9, 9], [1, 9]])


def test_overhead_needs_a_path():
    putt = {"path": [[0, 0], [2.1, 0.5]], "ft": 8, "roll_ft": 5.3,
            "end_deg": 1.2}

    assert "<polyline" in birdy_draw.overhead(putt)
    assert birdy_draw.overhead({"mph": 3}) == ""
    assert birdy_draw.overhead({**putt, "path": []}) == ""
    assert birdy_draw.overhead({**putt, "roll_ft": None}) == ""


def test_change_settings_sends_the_whole_set(device):
    device.answers["/settings"] = BIRDY_SETTINGS
    birdy.change_settings(device.target, ltr=False)
    assert device.posts[0][1] == {**BIRDY_SETTINGS, "ltr": False}


def test_aim_passes_on_why_birdy_refused(device):
    device.answers["/aim"] = {"ok": True}
    assert birdy.aim(device.target, "begin") is None

    device.answers["/aim"] = {"ok": False, "why": "I can't see the marker."}
    assert birdy.aim(device.target, "marker") == "I can't see the marker."
    assert [body for _kind, body in device.posts] == [
        {"step": "begin"}, {"step": "marker"},
    ]


def test_placement_checks():
    def failed(ball, ltr=True, light=None):
        return [name for ok, name, _value, _advice
                in birdy.placement(ball, ltr, light) if not ok]

    good = {"x": 128, "y": 240, "r": 17}
    assert failed(good, light={"mean": 150, "hot": 0}) == []
    assert failed(good, ltr=False) == ["Ball position"]
    assert failed({**good, "r": 30}) == ["Distance"]
    assert failed({**good, "y": 100}) == ["Height"]
    assert failed(good, light={"mean": 40, "hot": 0}) == ["Light"]
    assert failed(good, light={"mean": 150, "hot": 0.2}) == ["Light"]


def test_the_address_stays_with_the_rig(fresh_settings):
    fresh_settings["birdy_address"] = "10.0.0.9:8080"
    assert birdy.address() == "10.0.0.9:8080"
    assert "birdy_address" not in profiles.profile_snapshot()

    profiles._profile_apply_merged({"birdy_address": "", "trigger": "sound"})
    assert birdy.address() == "10.0.0.9:8080"
