"""
OpenFlight Control Center: entry point.

Run from source with `python app.py`, or build the PyInstaller binary
from this file. The code lives in the openflight_manager package.
"""

from openflight_manager.main import main

if __name__ == "__main__":
    # Required in frozen (PyInstaller) builds: each multiprocessing
    # spawn child re-executes this script unless freeze_support()
    # routes it to its target, so native-mode window children would
    # boot the whole server again (seen as repeated build stamps in
    # manager.log and as port-bind failures).
    import multiprocessing
    multiprocessing.freeze_support()
    main()
