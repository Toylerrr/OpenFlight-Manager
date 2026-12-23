import json
import os
import sys
import time
from pathlib import Path

PREVIEW_PATH = "/tmp/of_qr_preview.jpg"
RESULT_PATH = "/tmp/of_qr_result.json"

result = {"ok": False, "payload": "", "error": "", "attempts": []}

def write_result():
    """Publish the current status for the manager dialog."""

    try:
        Path(RESULT_PATH).write_text(json.dumps(result))
    except Exception:
        pass

def finish():
    """Write the result for the manager and release everything."""

    write_result()

    global picam

    try:
        if picam is not None:
            picam.stop()
            picam.close()   # full release, OpenFlight needs it next
    except Exception:
        pass

    picam = None

    print(json.dumps(result))

try:
    # The camera stack normally lives in the repo venv (camera
    # extra). Only if that is missing, fall back to the
    # Raspberry Pi OS dist-packages that OpenFlight's uv venv
    # uses with system-site-packages.
    try:
        import cv2  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        from picamera2 import Picamera2  # noqa
    except ImportError:
        dist = str(Path("/usr/lib/python3/dist-packages"))

        if dist not in sys.path:
            sys.path.append(dist)

        import cv2  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        from picamera2 import Picamera2  # noqa
except Exception as error:
    result = {"ok": False,
              "payload": "",
              "error": f"camera stack unavailable: {error!r}"}
    finish()
    raise SystemExit(0)

# ZXing-C++ is the decoder: it finds, de-skews and decodes in one
# pass, and reads codes OpenCV's QRCodeDetector only locates. The
# manager installs it on demand; when that failed (offline rig),
# OpenCV still decodes, just worse.
try:
    import zxingcpp  # noqa: PLC0415  pylint: disable=import-outside-toplevel
except Exception:
    zxingcpp = None

if zxingcpp is not None:
    try:
        from importlib.metadata import version  # noqa: PLC0415
        result["decoder"] = "zxing-cpp " + version("zxing-cpp")
    except Exception:
        result["decoder"] = "zxing-cpp"
else:
    result["decoder"] = "opencv (fallback)"

timeout = float(sys.argv[1]) if len(sys.argv) > 1 else 45.0

picam = None

# The camera may be briefly held by OpenFlight (running, or still
# releasing hardware after its shutdown), so retry the init with
# a widening back-off.
for wait in (0, 3, 6, 12):
    if wait:
        time.sleep(wait)

    try:
        picam = Picamera2()
        break
    except Exception as error:
        result["attempts"].append(str(error))

if picam is None:
    try:
        cameras = [
            str(camera)
            for camera in Picamera2.global_camera_info()
        ]
    except Exception:
        cameras = []

    result["error"] = (
        "camera init failed after all attempts "
        f"(libcamera cameras detected: {len(cameras)}: {cameras})"
    )
    finish()
    raise SystemExit(0)

try:
    # Ask for the highest resolution the ov9281 pipeline accepts:
    # the sensor is 1280x800 native; the 320x200 often seen in
    # production is just OpenFlight's configured size, not a
    # hardware limit. Highest-to-lowest, so QR decoding gets the
    # sharpest input available.
    for size in ((1280, 800), (1280, 720), (640, 480), (320, 200)):
        try:
            picam.configure(picam.create_video_configuration(
                main={"size": size, "format": "RGB888"},
                buffer_count=6,
                display=None,
                encode=None,
            ))
            break
        except Exception as config_error:
            result["attempts"].append(
                f"config {size} rejected: {config_error}")

    picam.start()

    # Publish what we are actually running at: the scanner dialog
    # shows this so the operator knows the real resolution.
    try:
        result["resolution"] = str(
            picam.camera_configuration()["main"]["size"])
    except Exception:
        result["resolution"] = "unknown"

    result["frames"] = 0

    write_result()

    # Let exposure settle towards a bright phone screen.
    time.sleep(0.8)

    deadline = time.time() + timeout

    def barcode_valid(barcode):
        """A ZXing result that decoded cleanly (not just located)."""

        valid = getattr(barcode, "valid", None)

        if valid is not None:
            return bool(valid)

        return not getattr(barcode, "error", None)

    # read_barcodes keywords vary across zxing-cpp releases:
    # return_errors (2.3+) also reports QRs that were located but
    # failed to decode, which drives the "QR visible" counter. The
    # first call form the installed version accepts is kept.
    qr_format = getattr(
        getattr(zxingcpp, "BarcodeFormat", None), "QRCode", None)

    read_forms = [
        {"formats": qr_format, "return_errors": True},
        {"formats": qr_format},
        {},
    ]

    def zxing_read(gray):
        """Return (decoded text or "", QR located in the frame)."""

        for index, form in enumerate(read_forms):
            kwargs = {k: v for k, v in form.items() if v is not None}

            try:
                found = zxingcpp.read_barcodes(gray, **kwargs)
            except TypeError:
                continue

            del read_forms[:index]   # remember the accepted form
            break
        else:
            raise RuntimeError("zxingcpp.read_barcodes rejected "
                               "every call form")

        for barcode in found:
            if barcode_valid(barcode) and barcode.text:
                return barcode.text, True

        return "", bool(found)

    detector = cv2.QRCodeDetector() if zxingcpp is None else None

    def opencv_read(gray):
        """Fallback decoder when ZXing-C++ is not installed."""

        text, points, _ = detector.detectAndDecode(gray)

        return text or "", points is not None

    decode = zxing_read if zxingcpp is not None else opencv_read

    while time.time() < deadline:
        try:
            frame = picam.capture_array()

            # Decoded at the camera's own resolution. "RGB888"
            # delivers BGR byte order, which cv2 expects.
            gray = (
                frame if frame.ndim == 2
                else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            )

            text, qr_visible = decode(gray)

            # A washed-out phone screen: stretch the contrast and
            # give the decoder one more look at the same frame.
            if not text:
                text, seen_again = decode(cv2.equalizeHist(gray))
                qr_visible = qr_visible or seen_again

            if qr_visible:
                result["qr_seen"] = (
                    int(result.get("qr_seen", 0)) + 1)

            # Preview for the manager dialog, written atomically.
            ok, buffer = cv2.imencode(
                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])

            if ok:
                Path(PREVIEW_PATH + ".tmp").write_bytes(buffer.tobytes())
                os.replace(PREVIEW_PATH + ".tmp", PREVIEW_PATH)

            result["frames"] = int(result.get("frames", 0)) + 1
            write_result()

        except Exception:
            continue

        if text:
            result["payload"] = text.strip()
            break

finally:
    finish()
