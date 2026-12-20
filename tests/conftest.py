"""Shared test setup.

app.py creates ~/.openflight and reads settings at import time, so
HOME points at a throwaway folder before anything imports it. Tests
never touch the real rig's settings, logs or profiles.
"""

import copy
import os
import sys
import tempfile
from pathlib import Path

import pytest

_HOME = tempfile.mkdtemp(prefix="openflight-test-home-")
os.environ["HOME"] = _HOME
# Keep the GTK/Qt environment tweaks at import time out of the way.
os.environ.pop("DISPLAY", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as manager  # noqa: E402


@pytest.fixture
def app_module():
    """The app module with fresh default settings for each test."""

    saved = manager.settings
    manager.settings = copy.deepcopy(manager.DEFAULT_SETTINGS)

    try:
        yield manager
    finally:
        manager.settings = saved
