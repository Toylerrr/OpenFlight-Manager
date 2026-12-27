"""Manager log, toasts, and error popups from OpenFlight output."""

import re
from datetime import datetime
from time import monotonic

from nicegui import ui

from . import shared
from .paths import LOG_FILE
from .shared import log_lines


# How long plain toasts stay on the kiosk screen.
TOAST_SECONDS = 20

def notify(message, **kwargs):
    """Show a toast, kiosk-timed.

    Same signature as ui.notify, but plain toasts stay on screen
    for 20 seconds; timeout=0 (persist until dismissed) and
    already-long timeouts are preserved.
    """

    timeout = kwargs.get("timeout")

    if timeout is None:
        timeout = TOAST_SECONDS
    elif 0 < timeout < TOAST_SECONDS:
        timeout = TOAST_SECONDS

    # Quasar counts in milliseconds.
    kwargs["timeout"] = timeout * 1000

    ui.notify(message, **kwargs)

# ============================================================
# Logging
# ============================================================

def log(message):
    timestamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{timestamp}] {message}"

    log_lines.append(line)

    if len(log_lines) > 500:
        log_lines.pop(0)

    try:
        with LOG_FILE.open("a") as file:
            file.write(line + "\n")
    except Exception:
        pass

    _update_log_view()

# Diagnostics for the view-push pipeline: written straight to the
# manager log (bypassing a possibly-broken view push), dedupe-
# limited so the repeating timers cannot spam the file.
_diag_seen = set()

def _log_diag(message):
    if message in _diag_seen:
        return

    _diag_seen.add(message)

    if len(_diag_seen) > 64:
        _diag_seen.clear()

        _diag_seen.add(message)

    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] (diag) {message}"

    log_lines.append(line)

    try:
        with LOG_FILE.open("a") as file:
            file.write(line + "\n")
    except Exception:
        pass

def _safe_set(element, text):
    """Push text into an element inside its own client context.

    Only value-capable elements accept the right setter: labels
    have set_text; input-family elements (textarea, number,
    select, input) only have set_value. Picking whichever exists
    keeps this helper type-safe for any element.

    Everything is inside one try: reading `element.client`
    itself raises RuntimeError once the element's client has
    been deleted (e.g. a timer from an old webview connection
    still firing after the page rebuilt) — that must stay a
    quiet diagnostic, never a page-killing exception.
    """

    if element is None:
        return

    try:
        with element.client:
            setter = getattr(element, "set_text", None)

            if setter is None:
                setter = element.set_value

            setter(text)

    except RuntimeError as error:
        if "deleted" in str(error):
            _log_diag(
                "push skipped: the view's client was deleted "
                "(page rebuilt since); that view will not update"
            )

        else:
            _log_diag(f"push failed: {error!r}")

    except ValueError:
        _log_diag(
            "push skipped: the view's client was deleted "
            "(page rebuilt?); that view will not update"
        )

    except Exception as error:
        _log_diag(f"push failed: {error!r}")

def _update_log_view():
    """Push the current log lines into the Logs-tab textarea.

    NOTE: ui.textarea is a value element and has no set_text —
    that silent failure was the frozen Logs tab. The correct call
    is set_value, scheduled in the element's own client context.
    """

    view = shared.log_textarea

    if view is None:
        _log_diag("log view not built; nothing to push into")

        return

    text = "\n".join(log_lines[-500:])

    try:
        with view.client:
            view.set_value(text)

    except ValueError:
        _log_diag(
            "push skipped: the view's client was deleted "
            "(page rebuilt?); that view will not update"
        )

    except Exception as error:
        _log_diag(f"log push failed: {error!r}")

def clear_logs():
    log_lines.clear()

    try:
        LOG_FILE.write_text("")
    except Exception as error:
        _log_diag(f"could not clear log file: {error}")

    _log_diag("clear clicked; view push attempted")

    _update_log_view()

# ============================================================
# Log parsing
# ============================================================
#
# Popup notifications for error-looking OpenFlight process
# output, throttled so an error burst shows one toast instead
# of flooding the kiosk.

LOG_ERROR_RE = re.compile(
    r"traceback \(most recent call last\)"
    r"|\berror\b"
    r"|\bfatal\b"
    r"|\bexception\b"
    r"|\bfail(?:ed|ure)\b"
    # Exception names like FileNotFoundError / RuntimeError,
    # which carry no standalone "error" word boundary.
    r"|\b\w+(?:Error|Exception)\b",
    re.IGNORECASE,
)

ERROR_NOTIFY_COOLDOWN = 15.0
ERROR_NOTIFY_MAXCHARS = 140

# Lines known to be benign GPU/browser chatter (Electron's VA-API
# and Xlib probes fail on every Pi kiosk launch, fall back to
# software rendering, and never affect functionality). They match
# the error patterns but must not raise a toast.
BENIGN_NOISE_RE = re.compile(
    r"\bXlib:"
    r"|\bDRI2\b"
    r"|\blibva\b"
    r"|\bvaapi\b"
    r"|\bvaInitialize\b"
    r"|\bvaGetDriverNames\b",
    re.IGNORECASE,
)

last_error_popup = {"at": 0.0}

def maybe_notify_log_error(line):
    """Show a popup if a process-output line looks like an error."""

    text = line.strip()

    if not text or not LOG_ERROR_RE.search(text):
        return

    if BENIGN_NOISE_RE.search(text):
        return

    now = monotonic()

    if now - last_error_popup["at"] < ERROR_NOTIFY_COOLDOWN:
        return

    last_error_popup["at"] = now

    if len(text) > ERROR_NOTIFY_MAXCHARS:
        text = text[: ERROR_NOTIFY_MAXCHARS - 3] + "..."

    try:
        # timeout=0 keeps the toast up until dismissed, so a
        # failure is still on screen long after the error burst.
        notify(
            f"OpenFlight: {text}",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
    except Exception as error:
        # Never let a UI problem kill the process reader; the
        # popup will recover on the next non-throttled hit.
        log(f"Could not show error notification: {error}")
