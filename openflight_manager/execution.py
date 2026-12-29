"""Running child processes with the right environment."""

import asyncio
import codecs
import os
import re

from .paths import ROOT
from .logs import log


# ============================================================
# Command execution
# ============================================================

def child_environment(**overrides):
    """Environment for child processes, scrubbed of PyInstaller paths.

    A frozen onefile binary prefixes LD_LIBRARY_PATH and PATH with its
    extraction directory (/tmp/_MEIxxxx, carrying build-machine copies
    of libgcc_s etc.). Children inherit them and system binaries then
    resolve against the older bundled libraries — Pi OS chromium, for
    example, aborts with "libgcc_s.so.1: version 'GCC_14.0' not found"
    when the manager's START launches the kiosk. Strip every _MEI/pyi-
    path component, plus the manager's own venv, so children launch
    exactly as they would from source.
    """

    env = {}

    for key, value in os.environ.items():
        if key.startswith("VIRTUAL_ENV"):
            continue

        if "_MEI" in value or "pyi-" in value:
            parts = [
                part
                for part in value.split(os.pathsep)
                if part and "_MEI" not in part
                and "pyi-" not in part
            ]

            if not parts:
                continue

            value = os.pathsep.join(parts)

        env[key] = value

    env.update(overrides)

    return env

async def _output_lines(stream):
    """Yield a process's output one line at a time, as it arrives.

    Reads in chunks because progress output can go a long way without
    a newline, which StreamReader.readline() refuses past 64 KB.
    """

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""

    while chunk := await stream.read(65536):
        pending += decoder.decode(chunk)
        *lines, pending = re.split(r"\r\n|\r|\n", pending)

        for line in lines:
            yield line

    if pending:
        yield pending

async def run_command(command, cwd=None, timeout=300, on_line=None):
    """Execute a command asynchronously, logging its output live.

    on_line, when given, is called with each output line.
    """

    command = [str(arg) for arg in command]

    log("$ " + " ".join(command))

    process = None

    async def run():
        nonlocal process

        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd or ROOT,
            env=child_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
        )

        output = []

        async for line in _output_lines(process.stdout):
            output.append(line)
            log(line)

            if on_line:
                on_line(line)

        return await process.wait(), output

    try:
        returncode, output = await asyncio.wait_for(run(), timeout)

        if returncode != 0:
            log(f"Command failed: exit code {returncode}")

        return returncode == 0, output

    except asyncio.TimeoutError:
        log("Command timed out.")

        if process and process.returncode is None:
            process.kill()

        return False, []

    except Exception as error:
        log(f"Command error: {error}")

        if process and process.returncode is None:
            process.kill()

        return False, []
