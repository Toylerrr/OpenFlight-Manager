# OpenFlight Control Center

A kiosk-style management interface for [OpenFlight](https://github.com/open-flight/openflight) simulations.

## Features

- **Dashboard**: Launch the OpenFlight kiosk and monitor its status
- **Install**: One-click installation and updating of OpenFlight from GitHub
- **Hardware**: Read-only checks — OPS243 firmware and rolling-buffer mode,
  Geekworm UPS battery state, and the OV9281/OV9282 camera driver
- **Settings**: Configure hardware (OPS243, IWR6843), trigger modes, additional arguments, and the full OpenFlight CLI flag set
- **Logs**: Real-time view of application output
- **Theme**: Light/dark switch in the header, persisted in the same
  `openflight.theme` key the OpenFlight kiosk UI uses

## Prerequisites

- Python 3.9+
- Git

## Installation

1. Clone this repository to your desired location:
   ```bash
   cd C:\Users\Tyler\Desktop\OpenFlight Manager
   ```

2. Create and activate a virtual environment:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   ```

3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

4. Run the application:
   ```bash
   python app.py
   ```

The application will start in native desktop mode with a window.

## Usage

### Starting OpenFlight

1. Go to the **Dashboard** tab
2. Click **START** button
3. Wait for "OpenFlight started" message in logs
4. The kiosk launches on http://127.0.0.1:8080 (or your configured port)

START runs `scripts/start-kiosk.sh` from the OpenFlight install via
`bash`. The script prepares dependencies with `uv`, starts the OpenFlight
server, and manages the kiosk browser.

### Stopping OpenFlight

The manager does not stop OpenFlight — OpenFlight manages its own
shutdown (from its own UI; on the Pi, the systemd service also stops
it on shutdown or `sudo systemctl stop openflight`). The Dashboard
status light follows the process: when OpenFlight exits, the manager
shows **STOPPED** again.

### Installing OpenFlight

1. Go to **Install** tab
2. Configure Git branch if desired (default: main)
3. Click **INSTALL** to clone OpenFlight repository
4. Click **RUN SETUP (DEPS)** — it runs
   `scripts/setup/setup.sh --deps-only`, which installs all Python
   (uv/pip), Node, and UI-build dependencies without any prompts
5. For the one-time hardware walkthrough (OPS243 flash config, K-LD7
   rules, battery, BLE, systemd auto-start), click
   **FULL SETUP (INTERACTIVE)** — it opens `scripts/setup/setup.sh` in
   its own terminal window with the OPS243 port prefilled. Answer the
   prompts there; `sudo` may ask for a password.
6. After installation, you can Start from Dashboard

### Updating OpenFlight

From **Install** tab:
- **UPDATE** pulls latest changes from GitHub
- Settings are automatically backed up before updating
- Local source modifications will NOT be overwritten (uses `git pull --ff-only`)

## Configuration

### Settings Tab Options

#### OPS243 Radar
- **Serial port**: Leave blank for auto-detection, or specify port like `COM3`
- **Trigger mode**: `sound` (default), `speed`, or `hardware`

#### IWR6843 Angle Radar
- Enable/disable IWR6843 support
- Various technical parameters available via command-line arguments

#### Bluetooth
- **Advertise shots over Bluetooth LE**: broadcast completed shots to the
  OpenFlight mobile app. Launching through `start-kiosk.sh` also installs the
  `ble` dependency extra automatically when this is enabled.

#### Server Settings
- **Control Center port**: Default **8081** — OpenFlight's kiosk UI owns
  8080 by default, so the manager sits alongside it. (Applies after a
  restart.)
- **Mock mode**: Run without radar hardware for testing

#### Additional Arguments
Example: `--debug --radar-log`

### Advanced Flags (OpenFlight CLI)

The **Settings** tab includes every OpenFlight server flag, grouped by
subsystem (kiosk wrapper, server & web, trigger & capture, OPS243, IWR6843,
inclinometer, ballistics & spin, swing speed, camera, logging, simulators &
power, and the deprecated K-LD7).

- Leave a field blank (or unchecked) to use the OpenFlight default
- Only explicitly set flags are passed to the launcher
- Kiosk-wrapper flags (`--startup-splash`, `--startup-splash-port`,
  `--buffer-split`) are consumed by `start-kiosk.sh`; everything else is
  forwarded verbatim to `openflight-server`
- The OPS243 serial port is passed as the wrapper's `--ops-port`, which
  the script forwards as the server's `--port`

The active flags are summarized on the **Dashboard** under
"Current configuration".

## Directory Structure

```
OpenFlight Manager/
├── app.py              # Main application
├── pyproject.toml      # Project configuration
├── requirements.txt    # Python dependencies
├── README.md           # This file
└── .venv/              # Virtual environment (created after installation)

~/.openflight/         # User data directory
├── source/            # OpenFlight source code
├── config/            # Application configuration
│   └── settings.json  # Saved settings
├── logs/              # Application log files
└── backups/           # Settings backup copies
```

## Troubleshooting

### Cannot start OpenFlight
- Ensure OpenFlight is installed (check **Install** tab)
- Check logs for error messages
- Verify you have permissions to run Python subprocesses

### Port already in use
- The Control Center runs on **8081**, the OpenFlight kiosk on **8080**
- Change either port in **Settings** (Control Center port applies after a
  restart; the kiosk's `--web-port` lives in the Kiosk wrapper flag group)
- Or stop the process holding the port

### Cannot install dependencies
- Ensure `bash`, `uv`, `python3`, and `npm` are on PATH on the target machine
- Re-run **RUN SETUP (DEPENDENCIES)** and check the Logs tab for the failing step
- Run `scripts/setup/setup.sh --deps-only` in a terminal once for a full error view

## License

Licensed under the **GNU Affero General Public License v3.0** — see the
[LICENSE](LICENSE) file for the full text. If you modify this manager and
offer it over a network (e.g. run it for others on a server), AGPL-3.0
requires you to make the modified source available to those users.

## Credits

Based on the OpenFlight project by its contributors. This management interface simplifies launching and managing OpenFlight simulations.
