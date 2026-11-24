# OpenFlight Control Center

A kiosk-style management interface for [OpenFlight](https://github.com/open-flight/openflight) simulations, built for the Raspberry Pi.

![OpenFlight Control Center](photos/Screenshot%202026-11-23%20085824.png)

It installs, launches and monitors the OpenFlight launch monitor through OpenFlight's own `start-kiosk.sh` wrapper — with a touch-friendly "instrument panel" theme matched to the OpenFlight web UI. Everything runs on-device; a phone is only needed if you want to transfer settings wirelessly.

## The five tabs

| Tab | What it does |
| --- | --- |
| **Dashboard** | One big START button, the exact configuration the next launch will use, and the installed branch/commit |
| **Install** | Clone and update OpenFlight from GitHub (fast-forward only), plus dependency setup and full interactive hardware setup |
| **Hardware** | Read-only checks: OPS243 firmware and rolling-buffer mode, Geekworm UPS battery state, OV9281 camera driver |
| **Settings** | OPS243 serial port (with scan), trigger mode, IWR6843, Bluetooth LE, and **every OpenFlight CLI flag**, grouped by subsystem |
| **Logs** | Live app output with error parsing — failures pop up as on-screen alerts you have to dismiss |

## Install

### Option A — prebuilt binary with the desktop launcher

1. Open the file browser for this project (`[file server]/files/Openflight-Manager`)
2. Download **`openflight-manager.desktop`** from the page header and put it on your desktop
3. Tap it once — it downloads the app into `~/.openflight`, marks it executable and starts it
4. Every later launch just runs it

### Option B — from source

```bash
cd ~/Desktop/Openflight-Manager
python -m venv .venv
.venv/bin/activate
pip install -r requirements.txt
python app.py
```

### Option C — build your own binary

A GitHub Actions workflow (`.github/workflows/build-rpi.yml`) builds the **arm64 binary** on every `v*` tag push or manual run, using the free public ARM runner. Attach the release asset to the file server or download it from the run's artifacts. You can also build on the Pi directly:

```bash
pip install -r requirements.txt pyinstaller
python -m PyInstaller --onefile --name openflight-manager \
  --collect-all webview --collect-all serial --collect-all segno \
  --collect-all nicegui \
  --add-data "$(python -c 'import nicegui, os; print(os.path.dirname(nicegui.__file__) + os.pathsep + "nicegui")')" \
  app.py
```

## How running works

**START** launches `scripts/start-kiosk.sh` from the OpenFlight install via `bash`. The script prepares dependencies with `uv`, starts `openflight-server`, and manages the kiosk browser. **OpenFlight stops itself** (from its own UI, or systemd on the Pi) — the manager never kills it; the Dashboard status follows the process and the Logs tab streams its output.

While OpenFlight runs, the manager **minimizes itself** and comes back when OpenFlight exits.

## Ports

| Port | Used by | Where to change |
| --- | --- | --- |
| **8081** | Control Center (this manager) | Settings → Control Center port (restart to apply) |
| **8080** | OpenFlight kiosk UI | Settings → Kiosk wrapper → `--web-port` |
| **8082** | Startup splash | auto (kiosk port + 1) or `--startup-splash-port` |

## Settings

Everything on the Settings tab **autosaves** once you stop touching the form — there is no save button. Unset/blank fields fall back to OpenFlight's own defaults; anything you type is stored explicitly and never resurrects a default after a restart.

- **Serial port scan**: USB + on-board UARTs, including `/dev/ttyAMA0` and `/dev/serial0` aliases
- **Bluetooth LE** (`--ble`): first-class switch; launching through the wrapper auto-installs its dependency extra
- **Advanced flags**: every OpenFlight server flag, grouped like the official docs
- **Export/Import**: file-based JSON, load and save settings between rigs
- **QR transfer**: SHOW SETTINGS QR to photograph; SCAN QR FROM CAMERA to read a QR shown on another rig's screen — with a change confirmation listing exactly what would be applied before it commits

## Hardware checks (Hardware tab, read-only)

- **OPS243**: firmware version, internal-trigger compatibility, rolling-buffer (GC) vs CW mode
- **Battery**: Geekworm X1202/X1206 fuel gauge + AC-detect
- **Camera**: patched `ov9282` kernel module installed/loaded and libcamera sensor binding
- **IWR6843**: mmWave CLI handshake on `ttyUSB*`

The **LOAD DEFAULT SETTINGS** button resets everything to rig defaults, probes the connected hardware (battery, OPS, camera, IWR) and enables only what actually answers — backing up your current configuration first.

## Directory layout

```
OpenFlight-Manager/
  app.py              main application (single file)
  requirements.txt    manager dependencies
  LICENSE             AGPL-3.0

~/.openflight/        runtime data
  source/             OpenFlight git checkout (Install tab)
  config/             settings.json
  logs/               manager.log
  backups/            settings backups & exports
```

## RPi 5 notes

The app sets `GDK_BACKEND=x11` and the `WEBKIT_DISABLE_*` environment fixes itself before GTK loads. The theme switch uses the same `openflight.theme` localStorage key as the OpenFlight kiosk UI, so both follow one light/dark choice per browser.

## License

GNU Affero General Public License v3.0 — see [LICENSE](LICENSE). If you offer this manager over a network, AGPL-3.0 requires you to make the modified source available to its users.
