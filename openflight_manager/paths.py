"""Filesystem locations, build identity and the bundled logo."""

import sys
from datetime import datetime
from pathlib import Path


# ============================================================
# Paths
# ============================================================

ROOT = Path.home() / ".openflight"
SOURCE = ROOT / "source"
CONFIG = ROOT / "config"
LOGS = ROOT / "logs"
BACKUPS = ROOT / "backups"
PROFILES_DIR = ROOT / "profiles"

SETTINGS_FILE = CONFIG / "settings.json"
LOG_FILE = LOGS / "manager.log"

# The repository checkout when running from source: the folder
# holding app.py, photos/ and this package.
REPO_DIR = Path(__file__).resolve().parent.parent

# Build stamp: the newest modification time of the source files. It
# is logged at every startup and shown on the dashboard footer, so
# the log always reveals which revision a machine runs. Frozen
# (PyInstaller) builds have no source files: the running binary's
# own mtime is used instead.
try:
    if getattr(sys, "frozen", False):
        raise OSError("frozen build")

    APP_STAMP = datetime.fromtimestamp(max(
        source.stat().st_mtime
        for source in [
            REPO_DIR / "app.py",
            *Path(__file__).resolve().parent.glob("*.py"),
        ]
    )).strftime("%Y-%m-%d %H:%M")
except (OSError, ValueError):
    try:
        APP_STAMP = datetime.fromtimestamp(
            Path(sys.argv[0]).stat().st_mtime,
        ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        APP_STAMP = datetime.now().strftime("%Y-%m-%d %H:%M")

# Release tag: CI injects build_version.txt (GITHUB_REF_NAME) only
# into frozen builds, so a release binary knows what it is. Source
# runs have no file and keep the build stamp as their identity;
# they are also ineligible for the self-update path, which replaces
# the running frozen binary at its own path.
try:
    APP_VERSION = (
        Path(getattr(sys, "_MEIPASS", ".")) / "build_version.txt"
    ).read_text().strip() or None
except OSError:
    APP_VERSION = None

_MANAGER_REPO = "https://github.com/Toylerrr/OpenFlight-Manager"
_OPENFLIGHT_REPO_DEFAULT = "https://github.com/open-flight/openflight"
_MANAGER_REPO_DEFAULT = _MANAGER_REPO

for directory in (ROOT, CONFIG, LOGS, BACKUPS, PROFILES_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# ============================================================
# Logo (photos/manager-logo.png; bundled next to the frozen build)
# ============================================================

def _find_logo():
    """The logo PNG: bundled with PyInstaller, or in the checkout."""

    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))

    for candidate in (
        here / "manager-logo.png",
        REPO_DIR / "photos" / "manager-logo.png",
    ):
        if candidate.is_file():
            return candidate

    return None

LOGO_FILE = _find_logo()

# ============================================================
# Assets (CSS, JS and probe scripts kept as real files)
# ============================================================
#
# Shipped inside the package; the PyInstaller build adds the folder
# with --add-data so frozen builds find it at the same relative path.

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

def asset_text(name):
    """Contents of a file under openflight_manager/assets/."""

    return (ASSETS_DIR / name).read_text(encoding="utf-8")
