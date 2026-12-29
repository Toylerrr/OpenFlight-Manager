"""Setup progress: live command output and the steps read from it."""

import asyncio
import sys

import pytest

from openflight_manager import dependencies, execution


def run(code, **kwargs):
    return asyncio.run(
        execution.run_command([sys.executable, "-c", code], **kwargs))


def test_output_arrives_while_the_command_runs(tmp_path):
    # The command only finishes once its first line has been seen.
    seen = tmp_path / "seen"
    code = (
        "import pathlib, time\n"
        "print('first', flush=True)\n"
        f"while not pathlib.Path({str(seen)!r}).exists(): time.sleep(.01)\n"
        "print('second')"
    )

    ok, output = run(code, timeout=20, on_line=lambda _line: seen.touch())

    assert ok
    assert output == ["first", "second"]


def test_long_and_unterminated_output_is_kept():
    ok, output = run("print('x' * 200_000); print('a\\rb', end='')")

    assert ok
    assert output == ["x" * 200_000, "a", "b"]


def test_failure_and_timeout():
    assert run("print('oops'); raise SystemExit(3)") == (False, ["oops"])
    assert run("import time; time.sleep(30)", timeout=.5) == (False, [])
    assert asyncio.run(
        execution.run_command(["/no/such/program"])) == (False, [])


@pytest.mark.parametrize("line, step", [
    ("Installing FFmpeg for camera shot replay...", "Step 1 "),
    ("Installing uv (fast Python package manager)...", "Step 1 "),
    ("Creating Python virtual environment...", "Step 2 "),
    ("Installing Python dependencies...", "Step 2 "),
    ("Installing development dependencies...", "Step 3 "),
    ("Installing Node.js dependencies...", "Step 4 "),
    ("Building UI...", "Step 5 "),
    ("Running tests to verify installation...", "Step 6 "),
])
def test_setup_steps(line, step):
    stage = dependencies.setup_stage_from_log(
        f"\x1b[0;32m[OpenFlight]\x1b[0m {line}")
    assert stage.startswith(step)


@pytest.mark.parametrize("line, detail", [
    ("\x1b[0;32m[OpenFlight]\x1b[0m UI built ✓", "UI built ✓"),
    ("Downloading numpy (13.3MiB)", "Downloading numpy (13.3MiB)"),
    ("......s..F.   [ 42%]", "42% of tests done"),
    ("╔════╗", ""),
    ("", ""),
])
def test_setup_detail(line, detail):
    assert dependencies.setup_detail_from_log(line) == detail
