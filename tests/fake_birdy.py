"""A pretend Birdy with the device addresses, for tests and by hand.

Follows docs/API.md of the openflight-birdy repository: /api/v1/info
over HTTP and the rest over HTTPS with a key.
"""

import json
import secrets
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_certificate(folder, name="birdy"):
    """(certificate, key) files made with the openssl command."""

    certificate, key = folder / f"{name}.pem", folder / f"{name}.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
         "ec_paramgen_curve:prime256v1", "-nodes", "-subj", "/CN=birdy",
         "-days", "7300", "-keyout", str(key), "-out", str(certificate)],
        check=True, capture_output=True,
    )

    return certificate, key


class FakeBirdy:
    id = "3f9c0a7be1d24c55"

    def __init__(self, certificate, host="127.0.0.1", port=0, admin_port=0):
        self.open = True
        self.keys = set()
        self.calls = []
        self.networks = {"Home": None}
        self.wifi = {"mode": "client", "ssid": "Home", "signal": 71,
                     "wired": False, "job": None}
        self.update = {"state": "idle", "version": "1.1.0", "latest": None,
                       "available": False, "message": ""}

        self.web = self._serve(host, port, self._info)
        self.admin = self._serve(host, admin_port, self._admin, certificate)
        self.target = f"{host}:{self.web.server_port}"

    def close(self):
        for server in (self.web, self.admin):
            server.shutdown()
            server.server_close()

    def _serve(self, host, port, answer, certificate=None):
        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                key = (self.headers.get("Authorization") or "")[7:]
                status, reply = answer(self.path, body, key)
                text = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)

            do_GET = do_POST = _reply

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer((host, port), Handler)
        server.daemon_threads = True

        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*certificate)
            server.socket = context.wrap_socket(
                server.socket, server_side=True,
            )

        threading.Thread(target=server.serve_forever, daemon=True).start()

        return server

    def _info(self, path, _body, _key):
        if path != "/api/v1/info":
            return 404, {"error": "not_found", "message": "No such address."}

        return 200, {
            "device": "birdy", "api": 1, "id": self.id, "name": "Birdy",
            "version": self.update["version"],
            "admin_port": self.admin.server_port,
        }

    def _admin(self, path, body, key):
        name = path.removeprefix("/api/v1/")

        if name == "pair":
            if body is None:
                return 200, {"open": self.open, "seconds_left": None}

            if not self.open:
                return 403, {"error": "pairing_closed", "message": "Closed."}

            self.open = False
            key = secrets.token_hex(32)
            self.keys.add(key)

            return 200, {"key": key, "id": self.id, "name": "Birdy"}

        if key not in self.keys:
            return 401, {"error": "unauthorized", "message": "Pair again."}

        if body is not None:
            self.calls.append((name, body))

        ssid = (body or {}).get("ssid")

        if name == "unpair":
            self.keys.discard(key)
        elif name == "system":
            return 200, {"id": self.id, "name": "Birdy", "temp_c": 52.1,
                         "version": self.update["version"]}
        elif name == "wifi":
            return 200, {**self.wifi, "networks": [
                {"ssid": known, "priority": 0} for known in self.networks
            ]}
        elif name == "wifi/scan":
            return 200, {"networks": [
                {"ssid": "Home", "signal": 71, "secure": True},
                {"ssid": "<b>Cafe</b>", "signal": 40, "secure": False},
            ]}
        elif name == "wifi/save":
            self.networks[ssid] = body["password"]
        elif name in ("wifi/join", "wifi/forget") \
                and ssid not in self.networks:
            return 404, {"error": "not_found",
                         "message": f"{ssid} isn't saved."}
        elif name == "wifi/join":
            self.wifi["job"] = {"ssid": ssid, "state": "waiting",
                                "error": None, "message": ""}
        elif name == "wifi/forget":
            del self.networks[ssid]
        elif name == "update":
            return 200, self.update
        elif name == "update/check":
            self.update.update(latest="1.2.0", available=True)
        elif name == "update/start":
            self.update.update(state="done", version="1.2.0", available=False)
        elif name not in ("system/restart", "system/shutdown"):
            return 404, {"error": "not_found", "message": "No such address."}

        return 200, {"ok": True}
