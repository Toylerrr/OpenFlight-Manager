"""Crash-safe file writes with a .bak fallback."""

import json
import os
import threading
from pathlib import Path


# Crash-safe file writes
#
# The rig runs on an SD card and often on a battery, so a power
# cut can land in the middle of a save. A plain write_text then
# leaves a truncated file, and the next start silently fell back
# to defaults. Writes now go to a temporary file in the same
# folder, are flushed to disk, and replace the target in one
# rename; the previous version is kept as <name>.bak and reads
# fall back to it when the main file is missing or unreadable.

_atomic_write_lock = threading.Lock()

def _fsync_directory(folder):
    """Persist a rename in folder (best effort; not all FS allow it)."""

    try:
        descriptor = os.open(str(folder), os.O_RDONLY)
    except OSError:
        return

    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)

def backup_path(path):
    """Where write_text_atomic keeps the previous version of path."""

    path = Path(path)
    return path.with_name(path.name + ".bak")

def write_text_atomic(path, text, backup=True):
    """Replace path with text so a power cut never leaves it torn.

    The new content is written to a unique temporary file next to
    path, fsynced, and renamed over path. With backup, the current
    file is first renamed to path.bak, so a crash between the two
    renames still leaves the last good version for
    read_json_with_backup. Raises OSError like write_text.
    """

    import tempfile

    path = Path(path)
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)

    descriptor, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".tmp", dir=str(folder),
    )

    try:
        with os.fdopen(descriptor, "w", encoding="utf-8",
                       newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary, 0o644)

        with _atomic_write_lock:
            if backup and path.is_file():
                os.replace(path, backup_path(path))

            os.replace(temporary, path)

        _fsync_directory(folder)

    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

def write_json_atomic(path, data, indent=2, backup=True):
    """write_text_atomic for a JSON document."""

    write_text_atomic(path, json.dumps(data, indent=indent), backup=backup)

def read_json_with_backup(path):
    """(data, source) for a JSON file written by write_json_atomic.

    source is "main" when path itself parsed, "backup" when path was
    missing or unreadable and path.bak was used instead, "damaged"
    when path was unreadable and no backup could be read, and None
    when neither exists (data is None for the last two). A damaged
    main file is kept as path.corrupt for troubleshooting, and the
    main file is rewritten from the backup when one was used.
    """

    path = Path(path)
    damaged = False

    try:
        return json.loads(path.read_text(encoding="utf-8")), "main"
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        damaged = True

    try:
        data = json.loads(backup_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None

    if damaged:
        try:
            os.replace(path, path.with_name(path.name + ".corrupt"))
        except OSError:
            pass

    if data is not None:
        # Heal the main file from the backup, so listings that look
        # for path (profiles) keep finding it.
        try:
            write_json_atomic(path, data, backup=False)
        except OSError:
            pass

    if data is None:
        return None, ("damaged" if damaged else None)

    return data, "backup"
