# OpenFlight Control Center

A kiosk-style management interface for [OpenFlight](https://github.com/open-flight/openflight) Launch Monitor, built for the Raspberry Pi.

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

## How running works

**START** launches `scripts/start-kiosk.sh` from the OpenFlight install via `bash`. The script prepares dependencies with `uv`, starts `openflight-server`, and manages the kiosk browser. **OpenFlight stops itself** (from its own UI, or systemd on the Pi) — the manager never kills it; the Dashboard status follows the process and the Logs tab streams its output.

While OpenFlight runs, the manager **minimizes itself** and comes back when OpenFlight exits.

## Desktop launcher (download once, run anywhere)

The launcher performs a one-time download of the newest release's
binary into `~/.openflight/` (plus the app icon), caches it, and
every later launch runs that copy — nothing else is installed on
the rig. On the Pi it serves its kiosk in the rig's own chromium;
closing the window (or the on-screen close button) shuts everything
down.

**Download the launcher:**
[`openflight-manager.desktop`](https://github.com/Toylerrr/OpenFlight-Manager/raw/main/openflight-manager.desktop)

Then either:

- **Point and click**: save it to the desktop in the browser and set
  it executable with the file manager's menu (the "Allow launching"
  / executable checkbox entry; `.desktop` files prompt otherwise),
  or
- **Copy-paste one command** that downloads it, installs it into the
  applications menu and makes it executable in one go:

  ```bash
  mkdir -p ~/.local/share/applications && curl -fsSL "https://github.com/Toylerrr/OpenFlight-Manager/raw/main/openflight-manager.desktop" -o ~/.local/share/applications/openflight-manager.desktop && chmod +x ~/.local/share/applications/openflight-manager.desktop
  ```

Good to know:

- First launch logs to `logs/desktop.log` with a critical
  notification on failure. The download URL resolves to
  `releases/latest`, which needs the repository to be **public**
  (edit `BASE=` inside the launcher to point at a mirror otherwise).
- **Self-update**: a release binary checks `releases/latest`
  periodically and offers **UPDATE MANAGER** on the Dashboard when
  a newer release exists. The download lands in place; the banner
  then turns into **RESTART NOW** — tapping it closes the kiosk and
  restarts straight into the new release (a fresh kiosk opens on
  its own). The cached copy is kept current automatically, so the
  launcher's `latest` download only ever matters on first boot.
- **Autostart**: the Settings tab's startup switch installs a
  systemd user unit that starts the installed manager when the rig
  boots to its desktop.

The frozen binary has no GUI stack of its own: on the Pi it starts
as a server and opens its kiosk in the rig's own chromium
fullscreen; closing the browser (or the on-screen close button)
shuts everything down again.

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
- **Autostart** (bottom of the page): installs a systemd user unit so the installed manager starts with the desktop; toggle off removes it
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
  openflight-manager  the downloaded frozen binary (desktop launcher)
  source/             OpenFlight git checkout (Install tab)
  config/             settings.json
  logs/               manager.log
  backups/            settings backups & exports
```

## RPi 5 notes

The app sets `GDK_BACKEND=x11` and the `WEBKIT_DISABLE_*` environment fixes itself before GTK loads. The theme switch uses the same `openflight.theme` localStorage key as the OpenFlight kiosk UI, so both follow one light/dark choice per browser.

## License

GNU Affero General Public License v3.0 — see [LICENSE](LICENSE). If you offer this manager over a network, AGPL-3.0 requires you to make the modified source available to its users.
