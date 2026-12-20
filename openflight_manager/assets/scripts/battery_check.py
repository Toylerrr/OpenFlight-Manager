import json
import sys

try:
    from openflight.power.factory import create_power_reader
except Exception as error:
    print(json.dumps(
        {"ok": False, "available": False,
         "error": f"power module unavailable: {error}"}))
    raise SystemExit(0)

provider = sys.argv[1] if len(sys.argv) > 1 else "geekworm"

result = {"ok": False, "provider": provider,
          "available": False}

reader = None

try:
    reader = create_power_reader(provider)
    sample = reader.read()

    result = {
        "ok": True,
        "available": True,
        "provider": provider,
        "battery_percent": round(sample.battery_percent, 1),
        "battery_voltage_v": round(sample.battery_voltage_v, 3),
        "external_power": sample.external_power,
    }

except Exception as error:
    result["error"] = str(error)

finally:
    try:
        if reader is not None:
            reader.close()

    except Exception:
        pass

print(json.dumps(result))
