"""
OpenFlight Control Center
Native NiceGUI management interface.

Installation:
    ~/.openflight/
        source/
        config/
        logs/
        backups/

app.py at the repository root is the entry point; the code lives in
the modules of this package.
"""

import os
import sys

if sys.platform.startswith("linux") and "DISPLAY" in os.environ:
    # RPi 5: the native (pywebview/WebKitGTK) window is unstable on
    # the Pi's video stack unless X11 is forced and the DMABUF
    # renderer / compositor are disabled. Must be set before GTK
    # loads, i.e. before any module of this package imports nicegui.
    os.environ["GDK_BACKEND"] = "x11"
    os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
    os.environ["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    # Same for the Qt (frozen-build) backend: on Wayland-only Pi
    # desktops EGL is unavailable there and the QtWebEngine window
    # renders nothing (QRhi/QQuickWidget errors). xcb reaches the
    # desktop through XWayland.
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
