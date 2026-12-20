import json
import os
import platform
import subprocess
import sys

result = {"ok": True, "platform": platform.system()}

if platform.system() != "Linux":
    result["ok"] = False
    result["error"] = "only meaningful on the Raspberry Pi"
    print(json.dumps(result))
    raise SystemExit(0)

kernel = platform.release()

try:
    module_path = subprocess.run(
        ["modinfo", "-n", "ov9282"],
        capture_output=True, text=True, timeout=10,
    ).stdout.strip()
except Exception:
    module_path = ""

module_exists = bool(module_path) and os.path.isfile(module_path)

stock_backup = (
    f"{module_path}.openflight-stock-{kernel}"
    if module_exists
    else ""
)

result = {
    "ok": True,
    "kernel": kernel,
    "module": module_path,
    "module_found": module_exists,
    "stock_backup": bool(stock_backup) and os.path.isfile(stock_backup),
    "loaded": os.path.isdir("/sys/module/ov9282"),
}

# Camera enumeration: rpicam-hello --list-cameras is the
# Raspberry Pi's own listing tool (no Python bindings needed).
import re

cameras = []

try:
    hello = subprocess.run(
        ["rpicam-hello", "--list-cameras"],
        capture_output=True, text=True, timeout=20,
    )

    if hello.returncode != 0:
        hello = subprocess.run(
            ["libcamera-hello", "--list-cameras"],
            capture_output=True, text=True, timeout=20,
        )

    for line in (hello.stdout or "").splitlines():
        match = re.match(r"\s*(\d+)\s*:\s*(\w+)", line)

        if match:
            cameras.append({
                "id": match.group(1),
                "model": match.group(2),
                "location": line.strip()[:90],
            })

except Exception as error:
    result["rpicam_error"] = str(error)

result["cameras"] = cameras

# Secondary probe via picamera2, mirroring OpenFlight's
# ensure_picamera2_import_path (dist-packages append), for the
# extra detail the Python stack can add.
try:
    if "/usr/lib/python3/dist-packages" not in sys.path:
        sys.path.append("/usr/lib/python3/dist-packages")

    # picamera2's own import fix needs its package dir first.
    import picamera2

    sys.path.append(
        os.path.dirname(os.path.dirname(picamera2.__file__))
    )

    from picamera2 import Picamera2

    for camera in Picamera2.global_camera_info()[:4]:
        entry = {
            "model": str(camera.get("Model", "?")),
            "id": str(camera.get("Id", "?")),
            "location": str(camera.get("Location", "?")),
        }

        if entry not in cameras:
            cameras.append(entry)

except Exception as error:
    result["picamera_error"] = str(error)

print(json.dumps(result))
