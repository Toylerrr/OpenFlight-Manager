"""Root half of the hotspot setup. Reads one JSON object from stdin.

{"action": "apply", "keyfile", "conf", "watch", "unit"}: install or
change the hotspot. {"action": "auto", "conf"}: only the automatic
start. {"action": "remove"}: take everything out again.

Prints what went wrong and exits 1 on failure, with the previous files
back in place.
"""

import json
import os
import shutil
import subprocess
import sys

UUID = "0f1b7c1e-6f70-4e66-8a4c-6f70656e666c"
SERVICE = "openflight-hotspot.service"
FILES = {
    "keyfile": ("/etc/NetworkManager/system-connections/"
                "openflight-hotspot.nmconnection", 0o600),
    "conf": ("/etc/openflight-hotspot.conf", 0o644),
    "watch": ("/usr/local/lib/openflight/hotspot-watch.sh", 0o755),
    "unit": (f"/etc/systemd/system/{SERVICE}", 0o644),
}
# NetworkManager runs dnsmasq to hand out addresses.
PACKAGES = {"dnsmasq": "dnsmasq-base", "iw": "iw"}


def run(*command, check=True):
    result = subprocess.run(
        command, text=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"},
    )

    if check and result.returncode != 0:
        lines = result.stdout.strip().splitlines() or ["no output"]
        raise RuntimeError(f"{command[0]}: {lines[-1]}")

    return result


def write(path, data, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # NetworkManager ignores names starting with a dot.
    temporary = os.path.join(os.path.dirname(path),
                             "." + os.path.basename(path) + ".new")

    if os.path.lexists(temporary):
        os.unlink(temporary)

    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        os.fchmod(handle.fileno(), mode)
        handle.flush()
        os.fsync(handle.fileno())

    os.replace(temporary, path)


def read(path):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def activate():
    keyfile = FILES["keyfile"][0]
    loaded = run("nmcli", "connection", "load", keyfile)

    # "load" exits with 0 even for a file NetworkManager rejects.
    if "could not load" in loaded.stdout.lower():
        raise RuntimeError(loaded.stdout.strip().splitlines()[0])

    run("nmcli", "connection", "show", "uuid", UUID)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", SERVICE)
    run("systemctl", "restart", SERVICE)


def hotspot_active():
    shown = run("nmcli", "-t", "-f", "UUID", "connection", "show",
                "--active", check=False)
    return UUID in shown.stdout.split()


def remove():
    run("systemctl", "disable", "--now", SERVICE, check=False)
    run("nmcli", "connection", "delete", "uuid", UUID, check=False)

    for path, _mode in FILES.values():
        if os.path.exists(path):
            os.unlink(path)

    shutil.rmtree("/run/openflight-hotspot", ignore_errors=True)
    run("systemctl", "daemon-reload", check=False)
    run("nmcli", "connection", "reload", check=False)


def apply(payload):
    missing = [package for tool, package in PACKAGES.items()
               if not shutil.which(tool)]

    if missing:
        run("apt-get", "install", "-y", *missing)

    names = [name for name in FILES if name in payload]
    before = {name: read(FILES[name][0]) for name in names}

    try:
        for name in names:
            path, mode = FILES[name]
            write(path, payload[name].encode(), mode)

        activate()

    except Exception:
        if before["keyfile"] is None:
            remove()
        else:
            for name in names:
                if before[name] is not None:
                    write(FILES[name][0], before[name], FILES[name][1])

            activate()
        raise

    if hotspot_active():
        # Devices have to use the new name and password from now on.
        run("nmcli", "-w", "45", "connection", "up", "uuid", UUID)


def main():
    payload = json.load(sys.stdin)
    action = payload["action"]

    if action == "apply":
        apply(payload)
    elif action == "auto":
        write(FILES["conf"][0], payload["conf"].encode(), FILES["conf"][1])
        run("systemctl", "restart", SERVICE)
    elif action == "remove":
        remove()


if __name__ == "__main__":
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"

    try:
        main()
    except Exception as error:
        print(error)
        sys.exit(1)
