"""OPS243 rolling buffer wizard (native serial dialogue)."""

import asyncio
import subprocess
import threading
from time import monotonic, sleep

from nicegui import ui

from . import execution, serial_ports
from .config import settings
from .logs import log, notify


# ============================================================
# OPS243 rolling buffer wizard (native serial dialogue)
# ============================================================
#
# An interactive wizard that talks to the OPS243 directly over its
# own serial connection (pyserial is bundled); no OpenFlight
# installation, venv or script is involved. It implements the
# OmniPreSense workaround for the OPS243-A HOST_INT mode-switch bug:
#
#   1. PI, GC, PA, S=rate, S#pre, PA - enter rolling buffer mode
#   2. A! - save to the radar's persistent memory
#   3. Operator power cycles the board (physical step)
#   4. Verify via G? that the board boots in rolling buffer mode
#   5. Trigger test: wait for HOST_INT dumps and verify I/Q data
#
# Command sequences, timings and dump-end detection mirror the
# OpenFlight OPS243 driver (single source of truth upstream).

_OPS_BAUDS = (230400, 19200, 115200, 57600, 9600)
_OPS_SEGMENT_MS = 128 / 30000 * 1000  # ~4.27 ms per buffer segment at 30 ksps

_OPS_UART_HINT = (
    "For the J3 UART wiring: TX/RX are crossed (OPS J3 pin 7 to Pi "
    "RXD0, Pi TXD0 to OPS J3 pin 6), 5V and ground on J3 pins 9/10, "
    "the OPS USB cable must be unplugged, and the Linux serial "
    "console disabled on that port."
)

ops_wizard = {
    "serial": None,
    "port": "",
    "baud": 0,
    "cancel": None,
    "dialog": None,
    "steps": None,
    "status_label": None,
}

def _ops_candidates():
    """Serial ports to try: the configured one first, then USB/UART."""

    ports = []

    configured = (settings.get("ops_port") or "").strip()

    if configured:
        ports.append(configured)

    try:
        discovered = sorted(serial_ports.list_serial_ports())

        ports += [
            device for device, _label in discovered
            if any(tag in device for tag in
                   ("USB", "ACM", "AMA", "serial0"))
        ]

    except Exception:
        pass

    for fallback in ("/dev/ttyUSB0", "/dev/ttyACM0", "/dev/serial0",
                     "/dev/ttyAMA0"):
        if fallback not in ports:
            ports.append(fallback)

    return ports

def _ops_reply(ser, cmd, quiet_s=0.35):
    """Send a command, return the reply read until the line goes quiet."""

    ser.reset_input_buffer()
    ser.write((cmd + "\r").encode("ascii"))
    ser.flush()

    chunks = []
    end = monotonic() + quiet_s

    while monotonic() < end:
        waiting = ser.in_waiting

        if waiting:
            chunks.append(
                ser.read(waiting).decode("ascii", errors="replace")
            )
            end = monotonic() + 0.2

        sleep(0.01)

    return "".join(chunks)

def _ops_probe_firmware(ser):
    """Firmware version string if the radar answers ?V, else None."""

    import json as _json

    reply = _ops_reply(ser, "?V", quiet_s=1.0)

    for line in reply.splitlines():
        line = line.strip()

        if not line.startswith("{"):
            continue

        try:
            data = _json.loads(line)
        except _json.JSONDecodeError:
            continue

        if isinstance(data, dict) and "Version" in data:
            return str(data["Version"])

    return None

def _ops_connect(on_progress=None):
    """Open a radar connection, probing ports and bauds.

    on_progress(text) narrates every attempt into the popup, so the
    probing period is never silent. Returns (serial, port, baud,
    firmware) or raises ConnectionError.
    """

    import serial as _serial

    def progress(text):
        if on_progress is not None:
            on_progress(text)

    for port in _ops_candidates():
        for baud in _OPS_BAUDS:
            progress(f"Trying {port} at {baud} baud...")

            try:
                ser = _serial.Serial(
                    port=port,
                    baudrate=baud,
                    timeout=0.3,
                    write_timeout=1.0,
                )

            except (OSError, _serial.SerialException) as error:
                progress(f"{port}: cannot open ({error})")
                continue

            progress(f"{port} @ {baud}: probing for a radar...")

            try:
                firmware = _ops_probe_firmware(ser)

            except Exception:
                firmware = None

            if firmware:
                progress(f"Radar found: {port} @ {baud} baud.")
                return ser, port, baud, firmware

            ser.close()

    raise ConnectionError(
        "No OPS243 answered on any port at any baud. "
        + _OPS_UART_HINT
    )
def _ops_mode(ser):
    """The current OperationMode string from G?."""

    import json as _json

    reply = _ops_reply(ser, "G?", quiet_s=1.0)

    for line in reply.splitlines():
        line = line.strip()

        if not line.startswith("{"):
            continue

        try:
            data = _json.loads(line)
        except _json.JSONDecodeError:
            continue

        if isinstance(data, dict) and "OperationMode" in data:
            return str(data["OperationMode"])

    return ""

def _ops_wait_trigger(ser, timeout, cancel_event):
    """Native HOST_INT wait: returns the raw dump string ("" on timeout).

    Marker-based like the upstream driver: idle bytes are discarded
    until a {"sample_time"/"trigger_time" marker appears; once the
    dump is in flight the deadline extends by a baud-scaled grace and
    the capture is complete when ]} closes after the last "Q".
    """

    markers = (b'{"sample_time"', b'{"trigger_time"')
    response = bytearray()
    idle = bytearray()
    capture_started = False
    grace = max(8.0, 45000.0 / max(1.0, ser.baudrate / 10.0) + 2.0)

    start = monotonic()
    deadline = start + timeout
    last_data = None

    while monotonic() < deadline:
        if cancel_event.is_set() and not capture_started:
            return ""

        try:
            waiting = ser.in_waiting

        except Exception:
            break

        if waiting:
            chunk = ser.read(waiting)

            if not capture_started:
                idle += chunk

                offsets = [idle.find(marker) for marker in markers]
                offsets = [offset for offset in offsets if offset >= 0]

                if not offsets:
                    idle = idle[-64:]
                    sleep(0.01)
                    continue

                capture_started = True
                last_data = monotonic()
                deadline = max(deadline, last_data + grace)

            response += chunk

            # (deadline was already extended at first byte)

            full = response.decode("ascii", errors="ignore")
            q_index = full.rfind('"Q"')

            if q_index >= 0 and "]}'" not in full[:0] and (
                "]}," in full[q_index:]
                or "])}" in full[q_index:]
                or full[q_index:].rstrip().endswith("]")
            ):
                break

        sleep(0.02)

    if not capture_started:
        return ""

    return response.decode("ascii", errors="ignore")

def _ops_arm(ser, pre_trigger):
    """(Re)arm after setup or a capture: PA, S#n, PA."""

    ser.reset_input_buffer()
    ser.write(b"PA")
    sleep(0.1)
    ser.write(f"S#{pre_trigger}\r".encode("ascii"))
    ser.flush()
    sleep(0.1)
    ser.write(b"PA")
    sleep(0.2)
    ser.reset_input_buffer()

def _ops_close():
    ser = ops_wizard.get("serial")

    if ser is not None:
        try:
            ser.close()
        except Exception:
            pass

    ops_wizard["serial"] = None

_OPS_TONE_COLORS = {
    "good": "#4ade80",
    "warn": "#fbbf24",
    "busy": "#60a5fa",
}

def _ops_status(message, tone=None):
    """Narrate a wizard step in the popup AND the Logs tab.

    tone: "good"/"warn"/"busy" recolors the popup status line so the
    operator can tell at a glance whether the state is a verdict or
    work in progress.
    """

    status_label = ops_wizard["status_label"]

    if status_label is not None:
        try:
            with status_label.client:
                status_label.set_text(message)
                color = _OPS_TONE_COLORS.get(tone if tone else "")
                status_label.style(
                    "white-space: pre-wrap; width: 100%;"
                    + (f" color: {color};" if color else "")
                )

        except Exception:
            pass

    log(message)

def _ops_wizard_rebuild(builder):
    steps = ops_wizard.get("steps")

    if steps is None:
        return

    with steps:
        steps.clear()

    with steps:
        builder()

def _ops_rebuild_with_buttons(button_defs):
    """Rebuild the wizard's step area with a fresh button list."""

    def builder():
        ui.label("").classes("h-2")

        for label_text, icon, handler in button_defs:
            ui.button(
                label_text, icon=icon,
                on_click=lambda **_kw: handler(),
            ).classes("of-md-btn w-full")

    _ops_wizard_rebuild(builder)

def _buffer_server_guard(action):
    """Refuse radar work while the OpenFlight server owns the port.

    Returns "busy" when the server process is present. Callers
    surface this inside the wizard dialog (visible, with a retry
    button) rather than as a lone toast.
    """

    try:
        check = subprocess.run(
            ["pgrep", "-f", "openflight-server"],
            env=execution.child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=5,
        )

    except Exception:
        return None

    return "busy" if check.returncode == 0 else None

async def start_ops_wizard():
    """Open the rolling buffer wizard dialog."""

    ops_wizard["cancel"] = threading.Event()
    ops_wizard["serial"] = None
    ops_wizard["port"] = ""
    ops_wizard["baud"] = 0

    dialog = ui.dialog().props("persistent").style(
        "width: min(94vw, 560px)"
    )

    with dialog, ui.card().classes("of-qr-card"):
        ui.label("OPS243 Rolling Buffer Wizard").classes(
            "of-section text-subtitle1 font-bold"
        )

        ui.label(
            "Fixes the OPS243-A HOST_INT bug: rolling buffer mode is "
            "configured and saved to the radar's persistent memory, "
            "the board is power cycled by hand, and triggers are "
            "verified. Talks to the radar directly over serial."
        ).classes("text-caption opacity-60")

        steps = ui.column().classes("w-full")

        status_label = ui.label("Starting...").classes(
            "text-caption of-footer"
        ).style("white-space: pre-wrap; width: 100%;")

        with ui.row().classes("w-full justify-end"):
            ui.button(
                "CLOSE",
                icon="close",
                on_click=_ops_close_button,
            ).props("flat")

    dialog.open()

    ops_wizard["dialog"] = dialog
    ops_wizard["steps"] = steps
    ops_wizard["status_label"] = status_label

    ops_wizard_intro()

def _ops_close_button():
    cancel = ops_wizard.get("cancel")

    if cancel is not None:
        cancel.set()

    _ops_close()

    dialog = ops_wizard.get("dialog")

    if dialog is not None:
        try:
            dialog.close()
        except Exception:
            pass

def ops_wizard_intro():
    """Step 0: look for the radar."""

    async def on_connect():
        busy = _buffer_server_guard("configure the radar")

        if busy:
            _ops_status(
                "OpenFlight is running and owns the radar. Stop it, "
                "wait a few seconds for it to exit, then press CHECK "
                "AGAIN."
            )

            _ops_rebuild_with_buttons([
                ("CHECK AGAIN", "refresh", on_connect),
            ])
            return

        _ops_status("Looking for the radar (ports x bauds)...")

        try:
            ser, port, baud, firmware = await asyncio.to_thread(
                _ops_connect,
                lambda text: _ops_status(text, "busy"),
            )

        except ConnectionError as error:
            _ops_status(str(error))

            _ops_rebuild_with_buttons([
                ("RETRY", "refresh", lambda: ops_wizard_intro()),
            ])
            return

        except Exception as error:
            _ops_status(f"Connect failed: {error!r}")

            _ops_rebuild_with_buttons([
                ("RETRY", "refresh", lambda: ops_wizard_intro()),
            ])
            return

        cancel = ops_wizard.get("cancel")

        if cancel is not None and cancel.is_set():
            _ops_close()
            return

        ops_wizard["serial"] = ser
        ops_wizard["port"] = port
        ops_wizard["baud"] = baud

        mode = await asyncio.to_thread(_ops_mode, ser)

        lowered = mode.lower()
        already_buffering = (
            "continuous" in lowered or "rolling" in lowered
        )

        if already_buffering:
            _ops_status(
                "GOOD TO GO: the radar is already in rolling buffer "
                f"mode ({port} @ {baud} baud, firmware {firmware}). "
                "RUN TRIGGER TEST - clap near the sensor or swing a "
                "club to fire the hardware trigger.",
                "good",
            )
            _ops_rebuild_with_buttons([
                ("RUN TRIGGER TEST", "graphic_eq",
                 lambda: asyncio.ensure_future(ops_step_test())),
                ("RECONFIGURE AND SAVE", "save",
                 lambda: asyncio.ensure_future(ops_step_configure())),
            ])

        else:
            _ops_status(
                f"Connected: {port} @ {baud} baud, firmware ",
                f"{firmware}. Mode: {mode or 'unknown'} - the radar "
                "needs CONFIGURE AND SAVE below (one flash save, "
                "then a power cycle).",
                "warn",
            )

            _ops_rebuild_with_buttons([
                ("CONFIGURE AND SAVE", "save",
                 lambda: asyncio.ensure_future(ops_step_configure())),
            ])

    _ops_rebuild_with_buttons([
        ("BEGIN", "play_arrow",
         lambda: asyncio.ensure_future(on_connect())),
    ])

async def ops_step_configure():
    """Step 1: send the mode sequence, persist with A!."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    flags = settings.get("flags") or {}

    pre_trigger = max(
        0, min(32, int(flags.get("sound_pre_trigger") or 12))
    )
    sample_rate = int(flags.get("sample_rate") or 30)

    sequence = [
        ("PI", "Reset to idle"),
        ("GC", "Enter rolling buffer mode"),
        ("PA", "Activate sampling"),
        (f"S={sample_rate}", f"Sample rate {sample_rate} ksps"),
        (f"S#{pre_trigger}", f"Trigger split S#{pre_trigger} "
         f"(~{pre_trigger * _OPS_SEGMENT_MS:.1f} ms pre-trigger)"),
        ("PA", "Re-activate sampling"),
    ]

    total = len(sequence)

    for index, (cmd, label) in enumerate(sequence, 1):
        _ops_status(f"[{index}/{total}] {label}...", "busy")

        reply = await asyncio.to_thread(_ops_reply, ser, cmd)

        evidence = reply.strip().splitlines()[-1:] or ["(no reply)"]
        log(f"[OPS] {cmd}: {evidence[0][:120]}")

    _ops_status("[*] Saving to persistent memory (A!)...")
    await asyncio.to_thread(_ops_reply, ser, "A!", quiet_s=0.6)

    _ops_status(
        "SAVED to the radar's persistent memory.\n\n"
        "POWER CYCLE the radar now:\n"
        "- GPIO wiring: pull the 5V jumper on OPS J3 pin 9 for 3 s, "
        "reconnect (leave TX/RX and ground connected).\n"
        "- USB wiring: unplug the USB cable for 3 s, replug.\n\n"
        "Then tap CONTINUE and restore power - the wizard will "
        "confirm whether the board came back in rolling buffer "
        "mode."
    )

    _ops_rebuild_with_buttons([
        ("POWER CYCLED - CONTINUE", "restart_alt",
         lambda: asyncio.ensure_future(ops_step_verify())),
    ])

async def ops_step_verify():
    """Step 3: confirm the board boots in rolling buffer mode."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    _ops_status("Verifying the radar's mode after the power cycle...")

    try:
        firmware = await asyncio.to_thread(_ops_probe_firmware, ser)

    except Exception:
        firmware = None

    if not firmware:
        _ops_status(
            "No reply from the radar after the power cycle - is the "
            "USB cable back in (USB wiring) or the 5V jumper seated "
            "(GPIO wiring)? Tap VERIFY again once power is restored."
        )

        _ops_rebuild_with_buttons([
            ("VERIFY", "help",
             lambda: asyncio.ensure_future(ops_step_verify())),
        ])
        return

    mode = await asyncio.to_thread(_ops_mode, ser)
    lowered = mode.lower()
    good = "continuous" in lowered or "rolling" in lowered

    if good:
        result_text = f"Mode: {mode} - rolling buffer active."
    else:
        result_text = (
            f"Mode: {mode or 'unknown'} - the board did NOT come up "
            "in rolling buffer mode. Run CONFIGURE AND SAVE again, "
            "then power cycle."
        )

    _ops_status(
        f"Connected: {ops_wizard['port']} @ {ops_wizard['baud']} baud, "
        f"firmware {firmware}. {result_text}"
   ,
        "good" if good else "warn",
    )

    if good:
        _ops_rebuild_with_buttons([
            ("RUN TRIGGER TEST", "graphic_eq",
             lambda: asyncio.ensure_future(ops_step_test())),
        ])
    else:
        _ops_rebuild_with_buttons([
            ("CONFIGURE AND SAVE AGAIN", "save",
             lambda: asyncio.ensure_future(ops_step_configure())),
        ])

async def ops_step_test():
    """Step 4: live trigger test loop with a per-trigger readout."""

    ser = ops_wizard["serial"]

    if ser is None:
        return

    flags = settings.get("flags") or {}

    pre_trigger = max(
        0, min(32, int(flags.get("sound_pre_trigger") or 12))
    )

    cancel_event = threading.Event()

    old_cancel = ops_wizard["cancel"]

    if old_cancel is not None:
        old_cancel.set()

    ops_wizard["cancel"] = cancel_event

    pre_ms = pre_trigger * _OPS_SEGMENT_MS

    _ops_status(
        f"Armed (S#{pre_trigger}, ~{pre_ms:.1f} ms pre-trigger). "
        "Waiting for the first trigger..."
    )

    await asyncio.to_thread(_ops_arm, ser, pre_trigger)

    def on_stop():
        cancel_event.set()

    steps = ops_wizard.get("steps")

    if steps is not None:
        with steps:
            steps.clear()

        with steps:
            ui.button(
                "STOP TEST",
                icon="stop",
                on_click=on_stop,
            ).props("color=negative").classes("of-md-btn w-full")

    counts = {"triggers": 0, "valid": 0}

    while not cancel_event.is_set():
        _ops_status(
            f"Waiting for trigger... ({counts['triggers']} so far, "
            f"{counts['valid']} with valid I/Q)"
        )

        response = await asyncio.to_thread(
            _ops_wait_trigger, ser, 30.0, cancel_event
        )

        if cancel_event.is_set() and not response:
            break

        if not response:
            _ops_status(
                "No trigger received in 30 s. Make a sound near the "
                "sensor - or run CONFIGURE AND SAVE again (and power "
                "cycle) if this keeps happening."
            )
            continue

        counts["triggers"] += 1

        i_present = '"I"' in response and '"Q"' in response
        samples = 0

        if i_present:
            import re as _re

            match = _re.search(r'"I"\s*:\s*\[([^\]]*)', response)

            if match:
                samples = len(
                    [n for n in match.group(1).split(",") if n.strip()]
                )

        ok = bool(i_present and samples > 100)

        if ok:
            counts["valid"] += 1

        _ops_status(
            f"TRIGGER {counts['triggers']}: {len(response)} bytes, "
            f"I/Q {'present' if i_present else 'MISSING'}, "
            f"{samples} I samples. Re-arming (S#{pre_trigger})..."
        )

        await asyncio.to_thread(_ops_arm, ser, pre_trigger)

    _ops_close()

    summary = (
        f"Wizard finished. Triggers: {counts['triggers']}, "
        f"valid I/Q captures: {counts['valid']}. SETUP is only "
        "needed again when the sample rate or pre-trigger changes."
    )

    _ops_status(summary, "good")

    notify(
        "Rolling buffer wizard finished: "
        f"{counts['valid']}/{counts['triggers']} captures verified.",
        type="positive",
        timeout=6,
    )

    _ops_rebuild_with_buttons([
        ("RUN AGAIN", "refresh",
         lambda: start_ops_wizard()),
    ])
