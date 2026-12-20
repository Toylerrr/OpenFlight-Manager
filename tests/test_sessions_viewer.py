"""The Sessions tab's file routes must never leave the log folder."""

import json

from openflight_manager import sessions_viewer as viewer


def _make_session(root, name="session_20261201_120000_home.jsonl"):
    log = root / name
    log.write_text(json.dumps({"type": "session_start"}) + "\n")
    return log


def test_resolve_file_serves_only_known_types_inside_root(tmp_path):
    _make_session(tmp_path)
    (tmp_path / "secret.txt").write_text("x")
    outside = tmp_path.parent / "outside.jsonl"
    outside.write_text("{}")

    resolve = viewer.resolve_file

    assert resolve(tmp_path, "session_20261201_120000_home.jsonl")
    assert resolve(tmp_path, "secret.txt") is None
    assert resolve(tmp_path, "../outside.jsonl") is None
    assert resolve(tmp_path, str(outside)) is None
    assert resolve(tmp_path, "a\x00b.jsonl") is None
    assert resolve(tmp_path, "") is None
    assert resolve(tmp_path, "missing.jsonl") is None


def test_delete_session_removes_log_and_captures_only(tmp_path):
    log = _make_session(tmp_path)
    capture = tmp_path / "home" / "camera" / "camera_20261201_120001_000_001"
    capture.mkdir(parents=True)
    (capture / "frames.npz").write_bytes(b"")
    keep = tmp_path / "keep"
    keep.mkdir()

    deleted, removed, skipped = viewer.delete_session(
        tmp_path,
        log.name,
        [capture.relative_to(tmp_path).as_posix(), "keep", "../x"],
    )

    assert deleted and removed == 1
    assert skipped == ["keep", "../x"]
    assert not log.exists() and not capture.exists() and keep.exists()


def test_delete_session_refuses_non_session_files(tmp_path):
    other = tmp_path / "notes.jsonl"
    other.write_text("{}")

    try:
        viewer.delete_session(tmp_path, "notes.jsonl", [])
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("deleted a non-session file")

    assert other.exists()


def test_build_index_lists_sessions_and_cameras(tmp_path):
    _make_session(tmp_path)
    capture = tmp_path / "home" / "camera" / "camera_20261201_120001_000_001"
    capture.mkdir(parents=True)
    (capture / "replay.mp4").write_bytes(b"")
    (tmp_path / "terminal_logs").mkdir()
    _make_session(tmp_path / "terminal_logs", "session_x.jsonl")

    index = viewer.build_index(tmp_path)

    assert index["exists"]
    assert [s["name"] for s in index["sessions"]] == [
        "session_20261201_120000_home.jsonl",
    ]
    assert index["cameras"][0]["files"] == ["replay.mp4"]


def test_build_index_missing_root(tmp_path):
    index = viewer.build_index(tmp_path / "none")

    assert index["exists"] is False and index["sessions"] == []
