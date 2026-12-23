import json
import sys
import time

try:
    from openflight.iwr6843.driver import IWR6843Radar, open_port
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

result = {"ok": True, "detected": False, "port": None}

try:
    port = IWR6843Radar.detect_port()

    explicit = sys.argv[1] if len(sys.argv) > 1 else ""

    if not port and explicit:
        ser = None

        try:
            ser = open_port(explicit)
            ser.reset_input_buffer()
            ser.write(b"help\n")

            reply = b""
            deadline = time.time() + 1.5

            while time.time() < deadline and b"sensorStart" not in reply:
                reply += ser.read(512)

            if b"sensorStart" in reply:
                port = explicit

        finally:
            if ser is not None:
                ser.close()

    result["port"] = port
    result["detected"] = bool(port)

except Exception as error:
    result = {"ok": False, "detected": False, "error": str(error)}

print(json.dumps(result))
