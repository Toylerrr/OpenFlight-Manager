"""Serial port discovery."""

import os

from .logs import log


# ============================================================
# Serial port detection
# ============================================================

def list_serial_ports():
    """Available serial ports as {device: label}.

    pyserial enumerates USB/PCI-attached ports; on single-board
    computers the on-board UART nodes (the Pi's /dev/ttyAMA0,
    /dev/serial0 alias, ttyAMA* and friends) are not bus devices,
    so common /dev nodes are scanned as well.
    """

    ports = {}

    try:
        from serial.tools import list_ports

        for port in sorted(
            list_ports.comports(),
            key=lambda item: item.device,
        ):
            extras = [
                item
                for item in (port.description, port.manufacturer)
                if item and item != port.device
            ]

            label = port.device

            if extras:
                label += f" ({'; '.join(extras)})"

            ports[port.device] = label

    except ImportError:
        log("pyserial unavailable; scanning /dev nodes only.")

    if os.name != "nt":
        import glob

        patterns = (
            "/dev/serial/by-id/*",
            "/dev/serial0",
            "/dev/serial1",
            "/dev/ttyAMA*",
            "/dev/ttyACM*",
            "/dev/ttyUSB*",
        )

        for pattern in patterns:
            for path in glob.glob(pattern):
                if path in ports:
                    continue

                label = path

                if "/serial/by-id/" in path:
                    label += " (USB by-id alias)"

                ports[path] = label

    def sort_key(device):
        name = device.lower()

        if "ttyS" in name and "ttySAC" not in name:
            return 2, name

        if any(part in name for part in (
            "acm", "usb", "ama", "serial",
        )):
            return 0, name

        return 1, name

    return dict(sorted(ports.items(), key=lambda kv: sort_key(kv[0])))
