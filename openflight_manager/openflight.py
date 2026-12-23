"""OpenFlight checkout detection, git info and branches."""

import subprocess

from . import execution, shared
from .paths import ROOT, SOURCE
from .config import openflight_repo_url


# ============================================================
# OpenFlight detection
# ============================================================

def is_installed():
    return (SOURCE / ".git").is_dir()

def is_running():
    return shared.process is not None and shared.process.poll() is None

# ============================================================
# Git information
# ============================================================

def git_info():
    """Get the actual installed Git version."""

    info = {
        "installed": False,
        "branch": "Not installed",
        "commit": "",
        "short_commit": "",
        "tag": "None",
        "date": "",
        "subject": "",
        "modified": False,
        "status": "Not installed",
    }

    if not is_installed():
        return info

    def git(*args):
        result = subprocess.run(
            ["git", *args],
            cwd=SOURCE,
            env=execution.child_environment(),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

        return result.stdout.strip()

    try:
        info["installed"] = True

        info["branch"] = (
            git("branch", "--show-current")
            or "Detached HEAD"
        )

        info["commit"] = git(
            "rev-parse", "HEAD"
        )

        info["short_commit"] = git(
            "rev-parse", "--short", "HEAD"
        )

        info["date"] = git(
            "show", "-s", "--format=%cI", "HEAD"
        )

        info["subject"] = git(
            "show", "-s", "--format=%s", "HEAD"
        )

        try:
            info["tag"] = git(
                "describe",
                "--tags",
                "--exact-match",
                "HEAD",
            )
        except Exception:
            info["tag"] = "No matching tag"

        info["modified"] = bool(
            git("status", "--porcelain")
        )

        info["status"] = (
            "Modified"
            if info["modified"]
            else "Clean"
        )

    except Exception as error:
        info["branch"] = f"Git error: {error}"
        info["status"] = "Unable to read Git information"

    return info

# ============================================================
# Git branch discovery
# ============================================================

async def list_remote_branches(url):
    """Branch names of a repository (main first), None if unreachable."""

    success, output = await execution.run_command(
        ["git", "ls-remote", "--heads", url], cwd=ROOT, timeout=30,
    )

    if not success:
        return None

    branches = {
        parts[1][len("refs/heads/"):]
        for parts in (line.split() for line in output)
        if len(parts) == 2 and parts[1].startswith("refs/heads/")
    }

    return sorted(
        branches, key=lambda name: (name != "main", name.lower()),
    ) or None

async def get_git_branches():
    """Retrieve available remote branches."""

    success, output = await execution.run_command(
        [
            "git",
            "ls-remote",
            "--heads",
            openflight_repo_url(),
        ],
        cwd=ROOT,
        timeout=30,
    )

    if not success:
        return ["main"]

    branches = []

    for line in output:
        parts = line.split()

        if len(parts) == 2:
            ref = parts[1]

            if ref.startswith("refs/heads/"):
                branches.append(
                    ref[len("refs/heads/"):]
                )

    return sorted(
        set(branches),
        key=lambda name: (
            name != "main",
            name.lower(),
        ),
    ) or ["main"]
