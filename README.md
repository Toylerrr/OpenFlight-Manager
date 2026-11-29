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

The rig can install itself. Download
[`openflight-manager.desktop`](https://github.com/Toylerrr/OpenFlight-Manager/raw/main/openflight-manager.desktop)
into `~/.local/share/applications/` (a browser fetch lands in
`~/Downloads`; `mv` it over) and the first launch downloads the
newest release's binary — plus the app icon — into the rig's home;
every launch afterwards runs the cached copy. Nothing else is
installed on the rig. The full entry, for copy-paste instead of
download:

```
[Desktop Entry]
Type=Application
Name=OpenFlight Manager
Comment=Downloads (once) and starts the OpenFlight Control Center
Exec=/bin/sh -c 'TARGET="$HOME/.openflight/openflight-manager"; LOG="$HOME/.openflight/logs"; BASE="https://github.com/Toylerrr/OpenFlight-Manager"; URL="$BASE/releases/latest/download/openflight-manager"; ICON="$BASE/raw/main/photos/manager-logo.png"; mkdir -p "$HOME/.openflight" "$LOG"; if ! [ -x "$TARGET" ]; then echo "[$(date +%%T)] downloading $URL" >> "$LOG/desktop.log"; curl -fsSL "$URL" -o "$TARGET.part" && chmod +x "$TARGET.part" && mv -f "$TARGET.part" "$TARGET" || { notify-send -u critical "OpenFlight" "Download failed - see $LOG/desktop.log" || true; echo "[$(date +%%T)] download from $URL failed" >> "$LOG/desktop.log"; exit 1; }; mkdir -p "$HOME/.local/share/icons/hicolor/256x256/apps"; curl -fsSL "$ICON" -o "$HOME/.local/share/icons/hicolor/256x256/apps/openflight-manager.png" || true; echo "[$(date +%%T)] downloaded $(stat -c %%s "$TARGET") bytes from $URL" >> "$LOG/desktop.log"; fi; exec "$TARGET"'
TryExec=curl
Terminal=false
Icon=openflight-manager
Categories=Utility;Electronics;
StartupNotify=true
X-GNOME-UsesNotifications=true
```

Adjust per rig by editing `BASE=` inside `Exec=`:

- If the rig's file manager shows an open/execute prompt for the
  `.desktop` (typical for a copy left on the desktop), one-time:
  `chmod +x <file>` and
  `gio set <file> metadata::trusted true` — launchers installed in
  `~/.local/share/applications/` never prompt.
- URLs resolve against the repository's `main` branch and the
  **newest release**: `releases/latest/download/…` re-fetches the
  binary when the cached copy is deleted, so updating the rig after
  a new release is to delete
  `~/.openflight/openflight-manager`.
- This works from an unauthenticated curl only while the repository
  is **public**; otherwise point `BASE=` at a mirror or extract the
  release tarball manually.
- First launch logs its progress to `logs/desktop.log` and shows a
  critical notification on failure.
- **Self-update**: a release binary identifies itself by tag and
  checks `releases/latest` shortly after the kiosk opens (then
  every 15 minutes); when a newer release exists, the Dashboard
  shows an **UPDATE MANAGER** button that downloads it, replaces
  the cached binary in place and restarts — chromium's page
  reconnects to the new server. Source runs stay on the build
  stamp and are never auto-updated.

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
