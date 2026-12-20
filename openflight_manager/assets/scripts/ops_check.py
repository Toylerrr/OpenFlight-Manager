import json
import sys

try:
    from openflight.ops243 import OPS243Radar
except Exception as error:
    print(json.dumps(
        {"ok": False,
         "error": f"openflight driver unavailable: {error}"}))
    raise SystemExit(0)

port = sys.argv[1] if len(sys.argv) > 1 else ""

result = {}

radar = None

try:
    radar = OPS243Radar(port=port or None)
    radar.connect()

    info = radar.get_info()

    try:
        mode = radar._send_command("G?")
    except Exception:
        mode = ""

    result = {
        "ok": True,
        "port": radar.port,
        "baud": radar.baud,
        "info": {
            key: value
            for key, value in info.items()
            if isinstance(value, (str, int, float, bool))
        },
        "mode_raw": (mode or "").strip()[:400],
        "fw_minimum": ".".join(
            str(part)
            for part in getattr(
                OPS243Radar,
                "INTERNAL_TRIGGER_FIRMWARE_MINIMUM",
                (),
            )
        ),
    }

except Exception as error:
    result = {"ok": False, "error": str(error)}

finally:
    # Always hand the serial port back, even on failure, so the
    # next OpenFlight launch can grab it immediately.
    try:
        if radar is not None:
            radar.disconnect()

    except Exception:
        pass

print(json.dumps(result))
