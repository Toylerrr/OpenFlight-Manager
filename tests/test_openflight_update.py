"""Updating a checkout whose lock file npm rewrote, with real git."""

import asyncio
import subprocess
from types import SimpleNamespace

import pytest

from openflight_manager import installer, openflight

LOCK = "ui/package-lock.json"
PACKAGE = "ui/package.json"


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
         *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(repo, text):
    for name in (LOCK, PACKAGE, "README.md"):
        (repo / name).write_text(f"{text}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", text)


@pytest.fixture
def rig(tmp_path, monkeypatch, fresh_settings):
    """A checkout one commit behind main, with a second branch `next`."""

    upstream = tmp_path / "upstream"
    (upstream / "ui").mkdir(parents=True)
    git(upstream, "init", "-b", "main")
    commit(upstream, "old")

    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", "--single-branch", str(upstream),
        str(checkout))

    commit(upstream, "new")
    git(upstream, "checkout", "-b", "next")
    commit(upstream, "next")

    monkeypatch.setattr(installer, "SOURCE", checkout)
    monkeypatch.setattr(openflight, "SOURCE", checkout)
    monkeypatch.setattr(installer, "SETTINGS_FILE", tmp_path / "none")
    monkeypatch.setattr(installer, "save_settings", lambda: None)
    monkeypatch.setattr(installer, "openflight_repo_url",
                        lambda: str(upstream))
    monkeypatch.setattr(installer, "notify", lambda *a, **k: None)
    monkeypatch.setattr(installer.dashboard, "refresh_status",
                        lambda: None)
    monkeypatch.setattr(openflight, "is_installed", lambda: True)
    monkeypatch.setattr(openflight, "is_running", lambda: False)

    def update(branch):
        monkeypatch.setattr(installer.shared, "branch_input",
                            SimpleNamespace(value=branch))
        asyncio.run(installer.update_openflight())

    return SimpleNamespace(path=checkout, update=update)


@pytest.mark.parametrize("branch, expected",
                         [("main", "new"), ("next", "next")])
def test_update_gets_past_npm_lock_changes(rig, branch, expected):
    (rig.path / LOCK).write_text("rewritten by npm\n")

    rig.update(branch)

    assert git(rig.path, "log", "-1", "--format=%s") == expected
    assert git(rig.path, "branch", "--show-current") == branch
    assert git(rig.path, "status", "--porcelain") == ""


@pytest.mark.parametrize("edited", [(LOCK, PACKAGE), ("README.md",)])
def test_update_keeps_hand_edits(rig, edited):
    for name in edited:
        (rig.path / name).write_text("mine\n")

    rig.update("main")

    assert git(rig.path, "log", "-1", "--format=%s") == "old"
    for name in edited:
        assert (rig.path / name).read_text() == "mine\n"
