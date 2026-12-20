"""Manager self-update, rollback and install layout."""

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from time import sleep

from . import autostart, config, execution, main, profiles
from .paths import APP_VERSION, LOGO_FILE, ROOT
from .storage import write_text_atomic
from .config import _manager_repo_api, manager_repo_url, settings
from .logs import _safe_set, log, notify


# ============================================================
# Manager self-update
# ============================================================

# Dashboard banner elements, filled by build_ui. The row carries
# two phases: UPDATE MANAGER while a newer release is out there,
# then CLOSE NOW once the download is on disk.
update_ui = {"row": None, "label": None, "button": None,
             "restart": None, "tag": None, "downloaded": None}

# Update-check failure streak: one log line per outage, not one
# per 15-minute poll.
_update_check_failed = False

def _version_tuple(text):
    """Sortable key for a release tag, or None for non-versions.

    'v0.1.2' -> ((0, 1, 2), (1,)); prerelease tags such as
    'v0.3.0-beta.2' or 'v0.3.0-rc1' sort below their final release
    and by their dotted suffix. Numeric suffix parts compare as
    numbers, so beta.10 follows beta.9.
    """

    match = re.fullmatch(
        r"v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?",
        (text or "").strip(),
    )

    if not match:
        return None

    numbers = tuple(int(part) for part in match.group(1).split("."))

    # Pad so v0.3 and v0.3.0 compare equal.
    numbers = numbers + (0,) * max(0, 3 - len(numbers))

    if not match.group(2):
        return (numbers, (1,))

    parts = []

    for piece in re.findall(r"\d+|[A-Za-z]+", match.group(2)):
        if piece.isdigit():
            parts.append((0, int(piece), ""))
        else:
            parts.append((1, 0, piece.lower()))

    return (numbers, (0, *parts))

def _is_prerelease(tag):
    """True for tags carrying a prerelease suffix (v1.2.0-beta.1)."""

    key = _version_tuple(tag)

    return bool(key) and key[1][0] == 0

def update_channel():
    """The manager's self-update channel: "stable" or "beta"."""

    return "beta" if settings.get("update_channel") == "beta" else "stable"

def _update_offer_valid(tag):
    """Whether tag is worth installing over the running build.

    Anything strictly newer qualifies. A rig that has left beta for
    stable while running a prerelease may also take the newest
    stable release even when it is older: that is the way back.
    """

    mine = _version_tuple(APP_VERSION)
    theirs = _version_tuple(tag)

    if not (mine and theirs):
        return False

    if theirs > mine:
        return True

    return (
        update_channel() == "stable"
        and _is_prerelease(APP_VERSION)
        and not _is_prerelease(tag)
    )

def _latest_release_tag(api):
    """Newest release tag on this rig's channel (raises on errors).

    Stable reads /releases/latest, which GitHub never points at a
    prerelease or draft. Beta lists recent releases and takes the
    highest version across prereleases and full releases alike, so
    a beta rig also moves on to a stable that supersedes the beta.
    """

    import urllib.request

    if update_channel() != "beta":
        request = urllib.request.Request(
            f"{api}/releases/latest",
            headers={"User-Agent": "openflight-manager"},
        )

        with urllib.request.urlopen(request, timeout=10) as response:
            return str(json.load(response).get("tag_name") or "")

    request = urllib.request.Request(
        f"{api}/releases?per_page=30",
        headers={"User-Agent": "openflight-manager"},
    )

    with urllib.request.urlopen(request, timeout=10) as response:
        releases = json.load(response)

    best_tag, best_key = "", None

    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or release.get("draft"):
            continue

        tag = str(release.get("tag_name") or "")
        key = _version_tuple(tag)

        if key and (best_key is None or key > best_key):
            best_tag, best_key = tag, key

    return best_tag

def _update_available():
    """Newest manager release tag, or None when nothing to do.

    Frozen builds only: the running version comes from the tag the
    CI baked in. Returns the tag when it is genuinely newer on this
    rig's channel (or the way back to stable, see
    _update_offer_valid), and None on same/older/unknown (a failed
    check must not nag or block the operator).
    """

    if not APP_VERSION:
        return None

    try:
        api = _manager_repo_api()

        if not api:
            # A non-GitHub mirror in the dev settings: no releases
            # API to poll, so stay quiet rather than fail forever.
            return None

        tag = _latest_release_tag(api)

    except Exception as error:
        # A permanently offline rig would log one of these every 15
        # minutes; only the first failure of a streak speaks, and a
        # later success resets it.
        global _update_check_failed

        if not _update_check_failed:
            log(f"Update check failed: {error}")
            _update_check_failed = True

        return None

    _update_check_failed = False

    if _update_offer_valid(tag):
        return tag

    return None

def _remove_path(path):
    """Remove a file or a folder, quietly.

    Onefile installs keep the previous binary as a plain file, which
    shutil.rmtree(ignore_errors=True) silently leaves behind.
    """

    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass

def _fetch_release_checksum(url):
    """The SHA-256 hex digest published at url (raises on failure).

    The file is sha256sum's own output ("<hex>  <name>"); only the
    first field is used.
    """

    import urllib.request

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "openflight-manager"},
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read(4096).decode("ascii", "replace")
    except Exception as error:
        raise OSError(
            f"No checksum published for this release ({error}); "
            "not installing."
        ) from error

    field = (text.split() or [""])[0].lower()

    if not re.fullmatch(r"[0-9a-f]{64}", field):
        raise OSError("The release's checksum file is not a SHA-256 "
                      "digest; not installing.")

    return field

def _looks_runnable(path):
    """Whether path is an executable ELF file, or a onedir folder
    holding one."""

    path = Path(path)

    if path.is_dir():
        path = path / "openflight-manager"

    try:
        with path.open("rb") as handle:
            magic = handle.read(4)
    except OSError:
        return False

    return magic == b"\x7fELF" and os.access(path, os.X_OK)

# Update rollback
#
# After a self-update the previous build is kept as
# ~/.openflight/openflight-manager.prev and UPDATE_PENDING_FILE
# records the new tag and how many times it has been launched.
# Every launcher (desktop entry, menu entry, boot unit) runs
# ROLLBACK_SCRIPT before the manager: the first launch is the new
# build's try; if it is launched again and the new build never
# confirmed a clean start, the script swaps .prev back in and
# leaves ROLLED_BACK_FILE for the restored build to report.
UPDATE_PENDING_FILE = ROOT / "update-pending"
ROLLED_BACK_FILE = ROOT / "update-rolled-back"
ROLLBACK_SCRIPT = ROOT / "rollback-check.sh"
PREVIOUS_BINARY = ROOT / "openflight-manager.prev"

# Seconds a new build must keep serving (or the first page it
# serves) before its update counts as good.
UPDATE_CONFIRM_SECONDS = 20.0

ROLLBACK_SCRIPT_TEXT = """\
#!/bin/sh
# Written by OpenFlight Manager. Runs before every launch: when a
# self-update's new build was launched before and never reported a
# clean start, put the previous build back.
T="$HOME/.openflight"
P="$T/update-pending"
BIN="$T/openflight-manager"
PREV="$T/openflight-manager.prev"
[ -f "$P" ] || exit 0
if ! [ -e "$PREV" ]; then rm -f "$P"; exit 0; fi
n=$(sed -n 1p "$P"); tag=$(sed -n 2p "$P")
case "$n" in ''|*[!0-9]*) n=0;; esac
n=$((n + 1))
if [ "$n" -lt 2 ]; then
    printf '%s\\n%s\\n' "$n" "$tag" > "$P"
    exit 0
fi
rm -rf "$BIN.failed"
mv -f "$BIN" "$BIN.failed" 2>/dev/null
if mv -f "$PREV" "$BIN"; then
    printf '%s\\n' "$tag" > "$T/update-rolled-back"
    rm -f "$P"
    mkdir -p "$T/logs"
    echo "[rollback] $tag did not start; restored the previous build" >> "$T/logs/manager.log"
else
    mv -f "$BIN.failed" "$BIN" 2>/dev/null
fi
exit 0
"""

def write_rollback_script():
    """Install ROLLBACK_SCRIPT (best effort; launchers skip it when
    it is missing)."""

    try:
        if not ROLLBACK_SCRIPT.exists() \
                or ROLLBACK_SCRIPT.read_text(encoding="utf-8") \
                != ROLLBACK_SCRIPT_TEXT:
            write_text_atomic(ROLLBACK_SCRIPT, ROLLBACK_SCRIPT_TEXT,
                              backup=False)

        ROLLBACK_SCRIPT.chmod(0o755)

    except OSError as error:
        log(f"Could not write the rollback check: {error}")

def _arm_update_rollback(tag):
    """Record a fresh update so a failed first start rolls back."""

    write_rollback_script()

    try:
        write_text_atomic(UPDATE_PENDING_FILE, f"0\n{tag}\n",
                          backup=False)
        log(f"Kept the previous build until {tag} starts cleanly.")

    except OSError as error:
        # Without the marker there is nothing to roll back to on
        # purpose: drop .prev rather than keep 100+ MB around.
        log(f"Could not arm the update rollback: {error}")
        _remove_path(PREVIOUS_BINARY)

def _pending_update_tag():
    try:
        lines = UPDATE_PENDING_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    return lines[1].strip() if len(lines) > 1 else ""

_update_confirm_lock = threading.Lock()

def confirm_update_started(reason):
    """The new build is up: drop the rollback copy and marker."""

    with _update_confirm_lock:
        tag = _pending_update_tag()

        if tag is None or tag != (APP_VERSION or ""):
            return

        UPDATE_PENDING_FILE.unlink(missing_ok=True)
        _remove_path(PREVIOUS_BINARY)

        log(f"Update to {tag} confirmed ({reason}); removed the "
            "previous build.")

# Shown once on the first page (see inject_client_scripts).
_startup_notes = []

def startup_notes():
    """Messages for the operator from this start's recovery checks."""

    notes = list(_startup_notes)

    if config.settings_recovery_note:
        notes.insert(0, config.settings_recovery_note)

    return notes

def note_update_startup():
    """Called early in main(): report a rollback, and start the
    clock that confirms a pending update."""

    try:
        failed = ROLLED_BACK_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        failed = None

    if failed is not None:
        ROLLED_BACK_FILE.unlink(missing_ok=True)

        text = (f"The update to {failed or 'the new version'} did not "
                "start, so the previous version was restored.")

        log(text)
        _startup_notes.append(text)

    # Keep the script current on every start, so launchers that
    # call it always find it.
    if getattr(sys, "frozen", False):
        write_rollback_script()

    tag = _pending_update_tag()

    if tag is None:
        return

    if tag != (APP_VERSION or ""):
        log(f"Update to {tag} is pending, but this is "
            f"{APP_VERSION or 'a source run'}; leaving it.")
        return

    log(f"Update to {tag}: first start; confirming in "
        f"{UPDATE_CONFIRM_SECONDS:g} s.")

    timer = threading.Timer(
        UPDATE_CONFIRM_SECONDS,
        confirm_update_started,
        args=("kept running",),
    )
    timer.daemon = True
    timer.start()

def _download_manager_update(tag):
    """Install the release's package over the current install.

    The release package is a tarball whose top level is always an
    entry named "openflight-manager": the onefile binary today, or
    an application folder in a onedir build. It is downloaded and
    unpacked into a staging folder, then swapped into
    ~/.openflight/ with renames: the running process keeps its old
    inode through the swap, so a failure never leaves a broken
    install.

    Returns True on success.
    """

    ball = None
    stage = None

    try:
        target_exe = Path(sys.executable).resolve()

        # New-style installs run from inside the application folder;
        # legacy onefile installs are the bare file next to it.
        if target_exe.parent.name == "openflight-manager":
            app_dir = target_exe.parent
        else:
            app_dir = target_exe.parent / "openflight-manager"

        base = app_dir.parent
        ball = base / "update.tar.gz"
        stage = base / ".update-stage"
        prev = base / "openflight-manager.prev"

        url = (
            f"{manager_repo_url()}/releases/download/{tag}"
            "/openflight-manager-linux-arm64.tar.gz"
        )

        import hashlib
        import urllib.request

        # The release publishes the tarball's SHA-256 next to it
        # (see the CI Package step). A release without one, or a
        # download that does not match it, is never installed.
        expected = _fetch_release_checksum(url + ".sha256")
        digest = hashlib.sha256()

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "openflight-manager"},
        )

        size = 0

        with urllib.request.urlopen(request, timeout=60) as response, \
                ball.open("wb") as out:
            while True:
                chunk = response.read(1 << 16)

                if not chunk:
                    break

                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)

                if size and size % (16 << 20) < (1 << 16):
                    log(f"Manager update download: {size} bytes...")

        if digest.hexdigest() != expected:
            raise OSError(
                f"Checksum mismatch for {tag}: expected {expected}, "
                f"got {digest.hexdigest()}. Not installing."
            )

        log(f"Manager update {tag}: checksum OK ({expected[:12]}...).")

        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)

        tar_exit = subprocess.run(
            ["tar", "-xzf", str(ball), "-C", str(stage)],
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=300,
        ).returncode

        staged = stage / "openflight-manager"

        if tar_exit != 0 or not staged.exists():
            raise OSError(f"Package extraction failed (tar exit {tar_exit})")

        if not _looks_runnable(staged):
            raise OSError("The downloaded package holds no runnable "
                          "openflight-manager; not installing.")

        _remove_path(prev)

        if app_dir.exists():
            shutil.move(str(app_dir), str(prev))

        shutil.move(str(staged), str(app_dir))

        shutil.rmtree(stage, ignore_errors=True)

        # The previous build stays as .prev until the new one has
        # started once (note_update_startup). The launchers run
        # rollback-check.sh first, which puts .prev back when the
        # new build never got that far.
        if app_dir == INSTALLED_BINARY and prev.exists():
            _arm_update_rollback(tag)
        else:
            _remove_path(prev)

        ball.unlink(missing_ok=True)

        log(f"Manager update installed: {app_dir} "
            f"({size} bytes downloaded).")

        _refresh_installed_launcher()

        return True

    except Exception as error:
        log(f"Manager update failed: {error}")

        try:
            if ball is not None:
                ball.unlink(missing_ok=True)
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            pass

        return False

LAUNCHER_DESKTOP = """\
[Desktop Entry]
Type=Application
Name=OpenFlight Manager
Comment=Downloads (once) and starts the OpenFlight Control Center
Exec=/bin/sh -c 'T="$HOME/.openflight"; LOG="$T/logs"; BASE="https://github.com/Toylerrr/OpenFlight-Manager"; URL="$BASE/releases/latest/download/openflight-manager"; ICON="$BASE/raw/main/photos/manager-logo.png"; BIN="$T/openflight-manager"; mkdir -p "$T" "$LOG"; if ! [ -x "$BIN" ]; then echo "[$(date +%%T)] downloading $URL" >> "$LOG/desktop.log"; a=0; until curl -fsSL "$URL" -o "$T/part" && [ -s "$T/part" ]; do a=$((a+1)); if [ "$a" -ge 3 ]; then notify-send -u critical "OpenFlight" "Download failed - see $LOG/desktop.log" || true; echo "[$(date +%%T)] download from $URL failed after 3 attempts" >> "$LOG/desktop.log"; rm -f "$T/part"; exit 1; fi; echo "[$(date +%%T)] download attempt $a failed; retrying in 5 s" >> "$LOG/desktop.log"; sleep 5; done; chmod +x "$T/part" && mv -f "$T/part" "$BIN" || { echo "[$(date +%%T)] install step failed" >> "$LOG/desktop.log"; exit 1; }; mkdir -p "$HOME/.local/share/icons/hicolor/256x256/apps"; curl -fsSL "$ICON" -o "$HOME/.local/share/icons/hicolor/256x256/apps/openflight-manager.png" || true; echo "[$(date +%%T)] installed from $URL" >> "$LOG/desktop.log"; fi; [ -x "$T/rollback-check.sh" ] && "$T/rollback-check.sh"; exec "$BIN"'
TryExec=curl
Terminal=false
Icon=openflight-manager
Categories=Utility;Electronics;
StartupNotify=true
X-GNOME-UsesNotifications=true
"""

def _refresh_installed_launcher():
    """Keep copied launchers in step with the current install layout.

    The manager installs as the bare onefile binary
    ~/.openflight/openflight-manager. Copies of the launcher in the
    applications menu and on the desktop are rewritten with the
    current Exec shape (LAUNCHER_DESKTOP mirrors the repository's
    openflight-manager.desktop).
    """

    home = Path.home()

    candidates = [
        home / ".local/share/applications"
        / "openflight-manager.desktop",

        home / "Desktop" / "openflight-manager.desktop",
    ]

    for path in candidates:
        try:
            if not path.exists():
                continue

            path.write_text(
                LAUNCHER_DESKTOP, encoding="utf-8", newline="\n"
            )
            path.chmod(0o755)
            log(f"Launcher refreshed: {path}")

        except OSError as error:
            log(f"Could not refresh {path}: {error}")

    # The autostart unit carries the same Exec path; refresh it and
    # reload the user manager so the next boot executes the current
    # install.
    unit = home / ".config/systemd/user" / autostart.AUTOSTART_SERVICE

    try:
        if unit.exists():
            unit.write_text(
                autostart.MANAGER_UNIT, encoding="utf-8", newline="\n"
            )

            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                env=execution.child_environment(),
                capture_output=True,
                text=True,
                timeout=10,
            )

            log("Autostart unit refreshed.")

    except OSError as error:
        log(f"Could not refresh the autostart unit: {error}")

INSTALLED_BINARY = ROOT / "openflight-manager"

def install_binary_copy():
    """Copy the running frozen binary to ~/.openflight if none is there.

    The launcher and the boot autostart unit both start
    ~/.openflight/openflight-manager. Returns True when that file is
    in place afterwards.
    """

    if not getattr(sys, "frozen", False):
        return INSTALLED_BINARY.is_file()

    try:
        running = Path(sys.executable).resolve()

        if INSTALLED_BINARY.is_dir():
            log(f"Install check: {INSTALLED_BINARY} is a folder "
                "(old layout); leaving it alone.")
            return False

        if INSTALLED_BINARY.exists():
            return True

        part = ROOT / "openflight-manager.part"

        shutil.copy2(running, part)
        part.chmod(0o755)
        os.replace(part, INSTALLED_BINARY)

        log(f"Installed a copy of {running} at {INSTALLED_BINARY}.")

        return True

    except OSError as error:
        log(f"Install check: could not copy the binary: {error}")
        return False

def ensure_installed_layout():
    """Put the manager where its launcher and updater expect it.

    Frozen builds only. If the running binary was started from
    somewhere else (Downloads, a USB stick) and nothing is installed
    yet, it copies itself to ~/.openflight/openflight-manager. If no
    launcher exists, it writes one to the applications menu and the
    desktop. An existing install or launcher is never overwritten
    here: an older binary run from elsewhere must not replace a newer
    install.
    """

    if not getattr(sys, "frozen", False) \
            or not sys.platform.startswith("linux"):
        return

    home = Path.home()

    # 1. The binary, minus leftovers: the launcher's interrupted
    # download (~/.openflight/part) and a previous binary kept by
    # an older updater.
    stale_paths = [ROOT / "part"]

    # .prev is the rollback copy while an update is pending.
    if not UPDATE_PENDING_FILE.exists():
        stale_paths.append(PREVIOUS_BINARY)

    for stale in stale_paths:
        try:
            if stale.is_file() \
                    and datetime.now().timestamp() - stale.stat().st_mtime > 600:
                stale.unlink()
                log(f"Removed leftover {stale}.")
        except OSError:
            pass

    install_binary_copy()

    # 2. The autostart unit, if enabled earlier, runs the current
    # unit text (it always starts ~/.openflight/openflight-manager).
    unit = autostart.AUTOSTART_UNIT_DIR / autostart.AUTOSTART_SERVICE

    try:
        if unit.exists() and unit.read_text(encoding="utf-8") != autostart.MANAGER_UNIT:
            unit.write_text(autostart.MANAGER_UNIT, encoding="utf-8", newline="\n")

            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                env=execution.child_environment(),
                capture_output=True,
                timeout=10,
            )

            log("Autostart unit updated to the current layout.")

    except (OSError, subprocess.SubprocessError) as error:
        log(f"Install check: could not update the autostart unit: {error}")

    # Launchers written by an older build: bring them up to the
    # current Exec line (it runs the update rollback check).
    for path in (home / ".local/share/applications"
                 / "openflight-manager.desktop",
                 home / "Desktop" / "openflight-manager.desktop"):
        try:
            if path.is_file() \
                    and path.read_text(encoding="utf-8") != LAUNCHER_DESKTOP:
                _refresh_installed_launcher()
                break
        except OSError:
            pass

    # 3. The launcher, with its icon.
    menu = home / ".local/share/applications" / "openflight-manager.desktop"
    desktop_dir = home / "Desktop"

    # The desktop folder can be renamed or localised; ask XDG.
    try:
        found = subprocess.run(
            ["xdg-user-dir", "DESKTOP"],
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()

        if found and Path(found) != home and Path(found).is_dir():
            desktop_dir = Path(found)
    except (OSError, subprocess.SubprocessError):
        pass

    on_desktop = desktop_dir / "openflight-manager.desktop"

    # Each location is filled on its own: a menu entry from an
    # earlier install must not stop the desktop icon from appearing.
    targets = [
        path for path in (menu, on_desktop)
        if not path.exists()
        and (path is menu or desktop_dir.is_dir())
    ]

    if not targets:
        return

    icon = (
        home / ".local/share/icons/hicolor/256x256/apps"
        / "openflight-manager.png"
    )

    try:
        if not icon.exists() and LOGO_FILE is not None:
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(LOGO_FILE, icon)
    except OSError as error:
        log(f"Install check: could not write the launcher icon: {error}")

    for path in targets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(LAUNCHER_DESKTOP, encoding="utf-8", newline="\n")
            path.chmod(0o755)

            # Raspberry Pi OS's desktop asks before running an
            # untrusted launcher; mark ours trusted where gio exists.
            if path == on_desktop and shutil.which("gio"):
                subprocess.run(
                    ["gio", "set", str(path), "metadata::trusted", "true"],
                    env=execution.child_environment(),
                    capture_output=True,
                    timeout=10,
                )

            log(f"Created launcher: {path}")

        except (OSError, subprocess.SubprocessError) as error:
            log(f"Install check: could not create {path}: {error}")

async def run_manager_update():
    """Install the newer release and restart the manager into it."""

    if not getattr(sys, "frozen", False):
        notify(
            "Self-update applies to the installed manager build.",
            type="info",
            timeout=4,
        )
        return

    tag = update_ui.get("tag")

    if not tag:
        notify(
            "Checking for a newer release...",
            type="info",
            timeout=3,
        )

        tag = await asyncio.to_thread(_update_available)

    # Version guard: a banner can survive a restart in a reconnected
    # page's DOM and offer a version that is already running (seen
    # live after the v0.2.4 swap). Only a strictly newer release
    # may trigger the swap; anything else clears the banner.
    if not (tag and _update_offer_valid(str(tag))):
        update_ui["tag"] = None

        row = update_ui["row"]

        if row is not None:
            row.set_visibility(False)

        notify(
            "You are already up to date.",
            type="info",
            timeout=3,
        )
        return

    notify(
        f"Downloading {tag}...",
        type="info",
        timeout=30,
    )

    if not await asyncio.to_thread(_download_manager_update, tag):
        notify(
            "Update failed. Check logs.",
            type="negative",
            timeout=0,
            close_button="Dismiss",
        )
        return

    # Deliberately no live swap here: the running UI keeps serving,
    # the download lands in place, and the banner turns into
    # CLOSE NOW. Closing is an operator decision and a clean
    # exit; reopening the launcher runs the new build.
    update_ui["tag"] = None
    update_ui["downloaded"] = tag

    _safe_set(
        update_ui["label"],
        f"Updated to {tag} - close to run it.",
    )

    button = update_ui["button"]

    if button is not None:
        button.set_visibility(False)

    restart = update_ui["restart"]

    if restart is not None:
        restart.set_visibility(True)

    log(f"Manager updated to {tag}; close to run it.")

    notify(
        f"Manager updated to {tag}. Tap CLOSE NOW, then reopen from "
        "the launcher whenever you are ready.",
        type="positive",
        timeout=8,
    )

async def run_manager_close():
    """Close the Control Center after an update lands.

    The downloaded build is already on disk in place; the operator
    reopens the launcher and the updated binary runs. Closing is a
    plain, clean exit - no exec, no swap, nothing left racing.
    """

    if not getattr(sys, "frozen", False):
        notify(
            "Closing applies to the installed manager build.",
            type="info",
            timeout=4,
        )
        return

    tag = update_ui.get("downloaded") or ""

    try:
        profiles.flush_pending_settings()
    except Exception:
        pass

    log(f"Manager closing to run {tag or 'the updated build'}.")

    # Closing the tracked kiosk window is enough: the kiosk watcher
    # sees the browser die and exits the process - which is exactly
    # what is wanted here, unlike during an exec-based restart where
    # that hard exit outran the swap.
    pid = main.kiosk_browser_pid

    if pid is not None and main._pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

        return

    def stop():
        sleep(0.5)
        os._exit(0)

    threading.Thread(target=stop, daemon=True).start()

async def check_update():
    """Refresh the Dashboard's update banner (frozen builds only)."""

    if update_ui.get("downloaded"):
        # A downloaded update waits for the close; the CLOSE NOW
        # banner stays up regardless of what the release API says.
        return

    update_ui["tag"] = await asyncio.to_thread(_update_available)

    row = update_ui["row"]

    if row is None:
        return

    if update_ui["tag"]:
        tag = update_ui["tag"]

        if _version_tuple(tag) <= _version_tuple(APP_VERSION):
            text = f"Stable release available: {tag} (leaves beta)"
        elif _is_prerelease(tag):
            text = f"Beta update available: {tag}"
        else:
            text = f"Update available: {tag}"

        _safe_set(update_ui["label"], text)

        row.set_visibility(True)

    else:
        row.set_visibility(False)
