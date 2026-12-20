"""Running child processes with the right environment."""

import asyncio
import os
import subprocess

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

async def run_command(command, cwd=None, timeout=300):
    """Execute a command asynchronously."""

    command = [str(arg) for arg in command]

    log("$ " + " ".join(command))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            command,
            cwd=cwd or ROOT,
            env=child_environment(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )

        output = result.stdout or ""

        for line in output.splitlines():
            log(line)

        if result.returncode != 0:
            log(f"Command failed: exit code {result.returncode}")

        return result.returncode == 0, output.splitlines()

    except subprocess.TimeoutExpired:
        log("Command timed out.")
        return False, []

    except Exception as error:
        log(f"Command error: {error}")
        return False, []
