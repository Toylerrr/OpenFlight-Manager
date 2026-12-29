"""Installing and updating the OpenFlight checkout."""

import asyncio
import re
import shutil
import subprocess
from datetime import datetime

from nicegui import ui

from . import dashboard, execution, openflight, shared
from .paths import BACKUPS, ROOT, SETTINGS_FILE, SOURCE
from .config import openflight_repo_url, save_settings, settings
from .shared import install_version_widgets
from .logs import _safe_set, log, notify


# ============================================================
# Installation
# ============================================================

# Upstream freshness state shared across page rebuilds.
_openflight_update = {"available": False, "remote": "", "local": ""}

async def check_openflight_update():
    """Compare the installed OpenFlight HEAD with its upstream branch.

    Uses git ls-remote — refs only, no objects — so the poll is
    a couple of packets. The result is stated in the Install tab's
    version panel; a flip to "available" also raises one toast.
    """

    global _openflight_update

    if not openflight.is_installed():
        _openflight_update = {"available": False, "remote": "",
                              "local": ""}
        _safe_set(install_version_widgets.get("update"), "")
        return

    branch = (settings.get("branch") or "main").strip() or "main"

    try:
        remote_probe = await asyncio.to_thread(
            subprocess.run,
            [
                "git",
                "ls-remote",
                openflight_repo_url(),
                f"refs/heads/{branch}",
            ],
            cwd=SOURCE,
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )

        remote = remote_probe.stdout.split()[0] \
            if remote_probe.stdout.split() else ""

        local_probe = await asyncio.to_thread(
            subprocess.run,
            ["git", "rev-parse", "HEAD"],
            cwd=SOURCE,
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

        local = local_probe.stdout.strip()

    except Exception:
        # Offline or transient git trouble: keep the last known
        # state rather than flashing the panel on every failure.
        return

    if not remote or not local:
        return

    available = remote != local

    if available and not _openflight_update["available"]:
        notify(
            f"OpenFlight has an update available ({remote[:7]}). "
            "Tap UPDATE on the Install tab.",
            type="warning",
            timeout=0,
            close_button="Dismiss",
        )

    _openflight_update = {
        "available": available,
        "remote": remote,
        "local": local,
    }

    label_text = (
        f"Update available: origin/{branch} is at "
        f"{remote[:7]}; you are on {local[:7]} — tap UPDATE above."
        if available
        else ""
    )

    _safe_set(install_version_widgets.get("update"), label_text)

async def install_openflight():
    """Clone OpenFlight from GitHub, with a download progress screen."""

    if shared.cloning:
        return

    if openflight.is_installed():
        log("OpenFlight is already installed.")
        dashboard.refresh_status()
        return

    if SOURCE.exists() and any(SOURCE.iterdir()):
        log("Installation directory is not empty.")
        notify(
            "Installation directory is not empty.",
            type="negative",
        )
        return

    branch = shared.branch_input.value or "main"

    settings["branch"] = branch
    save_settings()

    log(f"Installing OpenFlight branch: {branch}")

    if SOURCE.exists():
        SOURCE.rmdir()

    shared.cloning = True

    stage = {"text": "Connecting to GitHub..."}

    # Same family as the deps-deploy modal: the download takes
    # minutes and the operator should see it is moving.
    install_modal = ui.dialog().props("persistent").style(
        "width: min(90vw, 480px)"
    )

    with install_modal, ui.card().classes("of-qr-card"):
        with ui.row().classes("w-full justify-center"):
            ui.spinner("dots", size="lg")

        ui.label("Downloading OpenFlight").classes(
            "of-section text-subtitle1 font-bold"
        )

        status = ui.label(stage["text"]).classes(
            "text-caption"
        )

        progress_label = ui.label("").classes(
            "text-caption opacity-60"
        )

        ui.label(
            "The repository is several hundred MB. Please leave "
            "this window open."
        ).classes("text-caption opacity-60")

    install_modal.open()

    _CLONE_STAGES = (
        ("enumerating objects", "Preparing the download..."),
        ("counting objects", "Preparing the download..."),
        ("compressing objects", "Preparing the download..."),
        ("resolving deltas", "Verifying the download..."),
        ("updating files", "Placing the files on the rig..."),
        ("checking out files", "Placing the files on the rig..."),
    )

    def clone_stage(line):
        """Map one git progress line to a human stage, or None."""

        lowered = (line or "").lower()

        for marker, stage_text in _CLONE_STAGES:
            if marker in lowered:
                return stage_text

        return None

    # --progress: git suppresses progress on a pipe unless told,
    # and stderr is merged into stdout, so every "Receiving
    # objects: NN%" tick reaches the stream below.
    command = [
        "git",
        "clone",
        "--branch",
        branch,
        "--single-branch",
        "--progress",
        openflight_repo_url(),
        str(SOURCE),
    ]

    success = False

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=ROOT,
            env=execution.child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
        )

        while True:
            raw = await process.stdout.readline()

            if not raw:
                break

            # Progress updates arrive on \r boundaries; git also
            # emits plain lines, so split both ways.
            text = raw.decode(errors="replace").replace(
                "\r", "\n"
            )

            for line in text.splitlines():
                line = line.strip()

                if not line:
                    continue

                log(line)

                match = re.search(
                    r"Receiving objects:\s+(\d+)%", line
                )

                if match:
                    _safe_set(
                        status,
                        "Downloading the repository...",
                    )

                    _safe_set(
                        progress_label,
                        f"{match.group(1)}% downloaded",
                    )

                    continue

                if match := re.search(
                    r"Updating files:\s+(\d+)%", line
                ):
                    _safe_set(
                        progress_label,
                        f"{match.group(1)}% of the files placed",
                    )

                stage_text = clone_stage(line)

                if stage_text:
                    _safe_set(status, stage_text)

        success = (await process.wait()) == 0

    except Exception as error:
        log(f"Could not run git clone: {error}")

    install_modal.close()

    shared.cloning = False

    if success:
        log("OpenFlight installed successfully.")

        info = await asyncio.to_thread(openflight.git_info)

        log(f"Installed branch: {info['branch']}")
        log(f"Installed commit: {info['commit']}")

        notify(
            "OpenFlight installed successfully.",
            type="positive",
        )
    else:
        log("OpenFlight installation failed.")

        notify(
            "Installation failed. Check logs.",
            type="negative",
        )

    dashboard.refresh_status()

# ============================================================
# Updating
# ============================================================

# Setup runs `npm install`, which rewrites this tracked file on the
# rig. Git then refuses every update that also changes it.
_NPM_LOCK_FILE = "ui/package-lock.json"
_NPM_PACKAGE_FILE = "ui/package.json"


async def _changed_from_head(path):
    """Whether a tracked file differs from the checked-out commit."""

    # `git diff --quiet` exits 1 for changes; other codes are errors.
    result = await asyncio.to_thread(
        subprocess.run,
        ["git", "diff", "--quiet", "HEAD", "--", path],
        cwd=SOURCE,
        env=execution.child_environment(),
        capture_output=True,
        check=False,
    )
    return result.returncode == 1


async def discard_npm_lock_changes():
    """Restore the lock file npm rewrote, so git can update it.

    If package.json was edited too, someone changed the packages by
    hand. Both files are then left alone.
    """

    if not await _changed_from_head(_NPM_LOCK_FILE):
        return

    if await _changed_from_head(_NPM_PACKAGE_FILE):
        log(f"Keeping {_NPM_LOCK_FILE}: {_NPM_PACKAGE_FILE} was "
            "edited too.")
        return

    log(f"Restoring {_NPM_LOCK_FILE}, which npm changed during setup.")
    await execution.run_command(
        ["git", "checkout", "HEAD", "--", _NPM_LOCK_FILE],
        cwd=SOURCE,
    )


async def update_openflight():
    """Update OpenFlight using a safe Git fast-forward."""

    if not openflight.is_installed():
        notify(
            "Install OpenFlight first.",
            type="negative",
        )
        return

    if openflight.is_running():
        notify(
            "Stop OpenFlight before updating.",
            type="negative",
        )
        return

    branch = shared.branch_input.value or "main"

    settings["branch"] = branch
    save_settings()

    timestamp = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )

    if SETTINGS_FILE.exists():
        shutil.copy2(
            SETTINGS_FILE,
            BACKUPS / f"settings-{timestamp}.json",
        )

    log(f"Updating OpenFlight to branch: {branch}")

    # Honor the dev-configured repository on existing checkouts:
    # point the clone's origin at the Settings URL before fetching,
    # so UPDATE follows the configured repo rather than the one the
    # checkout was cloned from.
    await execution.run_command(
        ["git", "remote", "set-url", "origin", openflight_repo_url()],
        cwd=SOURCE,
    )

    # Installs clone with --single-branch, which limits the fetch
    # refspec to that one branch: without widening it, `git fetch`
    # never sees any other branch and a switch always failed.
    await execution.run_command(
        ["git", "config", "remote.origin.fetch",
         "+refs/heads/*:refs/remotes/origin/*"],
        cwd=SOURCE,
    )

    # Fetch remote branches and tags.
    success, _ = await execution.run_command(
        [
            "git",
            "fetch",
            "origin",
            "--prune",
            "--tags",
        ],
        cwd=SOURCE,
    )

    if not success:
        log("Git fetch failed.")
        notify("Could not reach the repository. Check logs.",
               type="negative")
        dashboard.refresh_status()
        return

    # Confirm selected branch exists remotely.
    success, _ = await execution.run_command(
        [
            "git",
            "show-ref",
            "--verify",
            f"refs/remotes/origin/{branch}",
        ],
        cwd=SOURCE,
    )

    if not success:
        log(f"Remote branch does not exist: {branch}")
        notify(f"Branch '{branch}' does not exist on the repository.",
               type="negative")
        dashboard.refresh_status()
        return

    await discard_npm_lock_changes()

    # Switch branches if necessary.
    current_branch = (
        await asyncio.to_thread(openflight.git_info)
    )["branch"]

    if current_branch != branch:
        local_exists = subprocess.run(
            [
                "git",
                "show-ref",
                "--verify",
                "--quiet",
                f"refs/heads/{branch}",
            ],
            cwd=SOURCE,
            env=execution.child_environment(),
            check=False,
        ).returncode == 0

        if local_exists:
            success, _ = await execution.run_command(
                ["git", "checkout", branch],
                cwd=SOURCE,
            )
        else:
            success, _ = await execution.run_command(
                [
                    "git",
                    "checkout",
                    "-b",
                    branch,
                    "--track",
                    f"origin/{branch}",
                ],
                cwd=SOURCE,
            )

        if not success:
            log("Could not switch branches.")
            notify(
                f"Could not switch to '{branch}': the checkout has local "
                "changes in the way. Check logs.",
                type="negative",
                timeout=0,
                close_button="Dismiss",
            )
            dashboard.refresh_status()
            return

        log(f"Switched branch: {current_branch} -> {branch}")

    # Fast-forward only. Never force-overwrite local commits.
    success, _ = await execution.run_command(
        [
            "git",
            "pull",
            "--ff-only",
            "origin",
            branch,
        ],
        cwd=SOURCE,
    )

    if success:
        info = await asyncio.to_thread(openflight.git_info)

        log("OpenFlight update completed.")
        log(f"Branch: {info['branch']}")
        log(f"Commit: {info['commit']}")
        log(f"Tag: {info['tag']}")

        if info["branch"] != branch:
            notify(
                f"Still on '{info['branch']}', not '{branch}'. "
                "Check logs.",
                type="negative",
            )
        elif current_branch != branch:
            # Each branch can pin different Python/Node packages.
            notify(
                f"Switched to {branch} ({info['short_commit']}). Run "
                "RUN SETUP (DEPS) so the dependencies match it.",
                type="positive",
                timeout=0,
                close_button="OK",
            )
        else:
            notify(
                f"Updated {branch} to {info['short_commit']}",
                type="positive",
            )
    else:
        log("Update failed or could not fast-forward.")

        notify(
            "Update failed. Check logs.",
            type="negative",
        )

    dashboard.refresh_status()
