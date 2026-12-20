"""Shared test setup.

openflight_manager creates ~/.openflight and reads settings at import time, so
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

from openflight_manager import config  # noqa: E402


@pytest.fixture
def fresh_settings():
    """Default settings for one test, restored afterwards.

    Modules share the one settings dict (from .config import
    settings), so it is reset in place rather than replaced.
    """

    saved = copy.deepcopy(config.settings)
    config.settings.clear()
    config.settings.update(copy.deepcopy(config.DEFAULT_SETTINGS))

    try:
        yield config.settings
    finally:
        config.settings.clear()
        config.settings.update(saved)
