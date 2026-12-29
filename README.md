# OpenFlight Control Center

**[⬇ DOWNLOAD OPENFLIGHT MANAGER](https://github.com/Toylerrr/OpenFlight-Manager/raw/main/openflight-manager.desktop)**

A touch-friendly management interface for the [OpenFlight](https://github.com/open-flight/openflight) golf launch monitor, designed for Raspberry Pi.

> [!WARNING]
> **Built with AI.** Much of this project's code and documentation was written with AI assistance. It may contain mistakes. The Manager installs packages, changes system settings and can reboot your Pi, so back up anything important and use it at your own risk.

![OpenFlight Control Center dashboard](docs/screenshots/dashboard.png)

*Screenshots show v0.7.0 at the 7-inch rig display's 800×480 size, with sample data.*

## Getting Started

1. Download **openflight-manager.desktop** using the link above.
2. Save it to your Raspberry Pi.
3. Right-click the file and select **Allow Launching** (or mark it executable).
4. Double-click to launch.

The manager automatically downloads the latest release on first launch. No manual installation required.

### Self-install

On first run the manager sets itself up so it starts the same way every time:

- It copies its binary to `~/.openflight/openflight-manager` if it is not already there.
- It creates a launcher on the Desktop and in the applications menu if either is missing.
- If **Start the Control Center on boot** is on (Settings → Startup), it points the autostart entry at the installed copy.

### Setup wizard

On a new install (no OpenFlight yet) the **Setup wizard** is the first thing that opens, on every start until it is finished. Closing it with the X never finishes it. **Finish** only unlocks once the OPS243 is confirmed in rolling buffer mode and, on rigs with the camera, the high-speed driver is confirmed loaded; NEXT on those two steps stays locked until their check passes. Reopen it any time from the Install tab.

When a step changes something that only applies after a reboot (serial or I2C fixes, the camera driver, the battery setup), its **NEXT** becomes **REBOOT TO CONTINUE**. The reboot is never forced, but the wizard does not move on without it. Before rebooting it turns on **Start the Control Center on boot**, so after the reboot the Control Center comes back and the wizard resumes at the same step.

1. **System check:** Node.js 22.12 or later, `swig`, `liblgpio-dev`, `python3-dev`, serial login console off, serial hardware on and I2C on. VNC is shown too but is optional, with its own **TURN ON VNC** button. **FIX ALL** runs the same commands as the written install guide (NodeSource, `apt`, `raspi-config`). If `sudo` needs a password, the Manager asks for it. **BYPASS INITIAL INSTALL** (with an "I know what I'm doing" confirm) turns the wizard off for rigs set up by hand.
2. **Install OpenFlight:** use the main OpenFlight repository or enter another one, then pick the branch from a list of every branch on it.
3. **Install dependencies** (Run Setup).
4. **Your hardware:** the OPS243 is required; say whether the rig has the high-speed camera, a Geekworm UPS battery, an IWR6843 and an LIS3DH inclinometer (which needs the IWR6843). The steps below for hardware you don't have are skipped, and the matching launch settings are turned on or off.
5. **Rolling buffer** wizard for the OPS243.
6. **Camera:** install the high-speed driver, then check it.
7. **Battery:** Geekworm UPS setup and check.
8. **IWR6843:** check that the radar answers.
9. **Inclinometer:** wiring reminder, read the LIS3DH, calibrate its zero offset against a level reading of the floor and save the IWR6843 antenna tilt.
10. **Finish** and reboot so serial, I2C and driver changes take effect.

| System check | Your hardware |
|---|---|
| ![Setup wizard system check](docs/screenshots/setup-wizard.png) | ![Setup wizard hardware step](docs/screenshots/setup-wizard-hardware.png) |

## Features

| Tab | What it does |
|---|---|
| **Dashboard** | Start OpenFlight, see which profile is active, swap profiles and see the key settings at a glance |
| **Sessions** | Browse session logs with a shot table, trends, shot details and high-speed camera replays |
| **Install** | Install and update OpenFlight directly from GitHub |
| **Settings** | Profiles, radar, IWR6843, camera, hardware checks, advanced flags, backup and startup, in one page with a section rail |
| **Logs** | Live output for troubleshooting. Hidden by default; turn on **Show Logs tab** under Settings → Developer |

### Dashboard

The profile card shows the active profile and a badge:

- **Saved:** the settings match the profile.
- **Edited:** something changed in Settings after the profile was applied.
- **Custom:** no profile has been applied.
- **Deleted:** the profile file is gone.

**Swap** switches to another profile after a confirm step that lists every change.

On rigs with a Geekworm UPS, the header shows the battery level on every tab.

The tiles summarise the trigger, radars, camera, ballistics, Bluetooth, session location and launch flags. Tap a tile to open its Settings section. The **Session** tile opens a quick picker for the session location instead, so you can switch between range, course and home without leaving the Dashboard.

**Enabled launch flags** at the bottom lists every flag passed to `start-kiosk.sh`, one per line.

| Swap profile | Session location | Launch flags |
|---|---|---|
| ![Swap profile](docs/screenshots/profile-swap.png) | ![Session location picker](docs/screenshots/session-location.png) | ![Enabled launch flags](docs/screenshots/dashboard-flags.png) |

### Show shots on a TV

Tap the **Cast** button in the header and pick a Chromecast, Google TV or TV with Google Cast built in. The TV shows "Waiting for session start" right away, switches to OpenFlight's display page when OpenFlight starts, and goes back to waiting when it closes. Tap the button again to stop. Closing the Control Center also ends the cast, after about two minutes.

- Pick the TV before pressing **START**: while OpenFlight runs, its own screen covers the Control Center.
- The TV and the Pi must be on the same network (not a guest network), and the TV needs an internet connection to load its cast app, [DashCast](https://github.com/madmod/dashcast). On the Pi's own hotspot without internet, casting does not work; open `http://10.42.0.1:8080/display` in a tablet's browser instead.
- Only shot data is sent, not video, so it costs the Pi very little.

### Sessions

The Sessions tab reads OpenFlight's session logs (`~/openflight_sessions`, or the `--log-dir` you set) and its high-speed camera captures.

- Each session has a shot-by-shot table, speed trends and per-shot details.
- **Delete** removes a session's log and its camera captures after an "are you sure" confirm.
- Shots with a capture can be replayed frame by frame. Controls cover play/pause, ±1 frame, jump to impact, speed (1× to 0.1×), loop, mirror and raw frames.
- On the 7-inch screen the video sits on the left and every control on the right, so nothing needs scrolling.

| Session list | Shot table | Shot replay |
|---|---|---|
| ![Session list](docs/screenshots/sessions-list.png) | ![Shot table](docs/screenshots/sessions-shots.png) | ![Shot replay](docs/screenshots/sessions-replay.png) |

### Install

Install, update or re-run OpenFlight's setup on any branch of the configured repository (Settings → Developer).

![Install](docs/screenshots/install.png)

### Settings

Settings uses a section rail on the left. Each section opens on its own page, and changes save automatically.

| Section | Contents |
|---|---|
| **System** | The landing page: close the Control Center, reboot or shut down the Pi (each confirmed); a Wi-Fi picker (scan, join, forget, on/off, via NetworkManager); a [hotspot](#hotspot) for places without Wi-Fi; brightness for every screen that allows it (Pi Touch Displays and other backlit DSI panels, plus HDMI monitors with DDC/CI when `ddcutil` is installed); and About this Pi (model, OS, IP, CPU temperature, power-supply warnings, storage, memory, uptime) |
| **Profiles** | Save, apply and delete profiles, and reset to defaults |
| **OPS243** | Radar port, trigger mode, IWR6843 on/off, Bluetooth LE, mock mode, trigger and radar flags |
| **IWR6843** | Angle radar and self-trigger flags |
| **Camera** | High-speed camera capture flags |
| **Inclinometer** | LIS3DH on/off and zero offset, read the sensor and calibrate |
| **Birdy** | Find and use a [Birdy](#birdy) side camera |
| **Hardware** | Checks for the OPS243, battery (UPS), camera driver and IWR6843, plus a camera exposure reset |
| **Advanced** | Every other OpenFlight flag, grouped, plus additional CLI arguments |
| **Backup & share** | Transfer settings by QR code, or export and import a JSON file |
| **Startup** | Start the Control Center on boot |
| **Developer** | Beta updates, Logs tab, repository URLs and cloud uploads |

| System | Profiles | OPS243 |
|---|---|---|
| ![System](docs/screenshots/settings-system.png) | ![Profiles](docs/screenshots/settings-profiles.png) | ![OPS243](docs/screenshots/settings-ops243.png) |

| Inclinometer | Hardware checks | Developer |
|---|---|---|
| ![Inclinometer](docs/screenshots/settings-inclinometer.png) | ![Hardware checks](docs/screenshots/settings-hardware.png) | ![Developer](docs/screenshots/settings-developer.png) |

### Hotspot

For places without Wi-Fi, such as a driving range, the Pi can make its own network with its built-in Wi-Fi. Tap **SET UP HOTSPOT** under Settings → System, then pick a name and password. **PASSWORD** shows them with a QR code that phones can scan to join.

- **Start when there's no Wi-Fi** starts the hotspot after about 30 seconds without a saved network (90 if the Pi is stuck trying to join one). A small system service does this at every start, even when the Manager is closed. While you pick a network in the Wi-Fi list, it waits three minutes.
- **TURN ON** and **BACK TO WI-FI** switch by hand. One Wi-Fi radio can't do both, so the Pi leaves your Wi-Fi while the hotspot is on.
- A hotspot that started by itself stops for a moment every 10 minutes while nothing is connected, to look for your saved Wi-Fi. One you turned on by hand stays on until you tap **BACK TO WI-FI** or restart.
- Every restart tries your saved Wi-Fi first, and a hotspot that fails to start hands the radio back to Wi-Fi. Saved networks are never changed.
- On the hotspot, the Pi's address is always `10.42.0.1`. There is no internet unless a network cable is plugged in.

**CHANGE** edits the name and password or removes the hotspot, including everything it installed: a NetworkManager profile, `openflight-hotspot.service`, `/etc/openflight-hotspot.conf` and `/usr/local/lib/openflight/hotspot-watch.sh`.

### Birdy

[OpenFlight Birdy](https://github.com/toylerrr/openflight-birdy) is a small wireless camera that sits beside the ball and reads putts. Put it on the same network as the Pi and tap **FIND BIRDY** under Settings → Birdy, or type its address.

| Birdy | Ball, aim and camera | Wi-Fi and device |
|---|---|---|
| ![Birdy](docs/screenshots/settings-birdy.png) | ![Birdy setup](docs/screenshots/settings-birdy-setup.png) | ![Birdy Wi-Fi and device](docs/screenshots/settings-birdy-device.png) |

- The section shows Birdy's live picture, what it is waiting for, and the speed, direction and estimated roll of the last putts.
- **SET UP BALL, AIM, CAMERA** has every control of Birdy's own web page: placement, light and focus checks, the aim line (with the printed marker or a sheet of paper), hole distance, green speed, brightness and picture rotation. You don't need to open Birdy's page.
- **LAST PUTT** draws the putt from overhead.
- **WI-FI & DEVICE** pairs with Birdy, then manages its Wi-Fi, updates, restart and shut down. This needs a Birdy with the device API; the other controls work with older ones too.
- **FIND BIRDY → NOT ON YOUR WI-FI YET?** sets up a new Birdy over its own Wi-Fi: this Pi joins it for about a minute, hands over your networks and comes back.
- A paired Birdy follows this Pi. When you turn on the hotspot or change its name or password, the Manager tells Birdy first. When you join another Wi-Fi from Settings → System, this Pi tries it first, goes back for a moment to send Birdy along, and returns, so a wrong password never strands Birdy. If its address changes, at home or on the hotspot, the Manager searches for it and recognizes it by its id, so it stays paired.
- The pairing key is in `~/.openflight/config/birdy-keys.json`, readable only by your user, and never in exports. Wi-Fi passwords go to Birdy encrypted, and only if it shows the certificate seen while pairing.
- Birdy's camera is only used while this section is open. It goes back to sleep by itself some time after you leave.
- Birdy also works on its own, from its own page, without the Manager or OpenFlight. Its putts are not sent to OpenFlight yet.
- Birdy can have any name on the network. The search listens for its announcement (`_birdy._tcp`) and looks on port 8080 of every address on the Pi's own networks (at most 254 per network). The address found stays with this rig and is not part of profiles.

### Profiles

A profile is a named snapshot of the shooting configuration: trigger, radars, camera and every launch flag. Profiles are stored in `~/.openflight/profiles/`.

Rig-specific settings stay with the rig and are never changed by a profile. These are the branch, ports, repository URLs, update channel and Logs tab.

### Beta channel

Turn on **Get beta updates** under Settings → Developer to be offered beta builds (`vX.Y.Z-beta.N` prereleases). Turn it off to go back to the latest stable release. Beta rigs also move on to any stable release that is newer than their beta.

### More

- **Settings transfer:** export and import settings, or move them between rigs with QR codes.
- **Automatic updates:** get notified when a newer manager release is available.
- **Safe updates:** every update is checked against the release's SHA-256 before it is installed. The previous version is kept until the new one has started once. If the new version fails to start, the next launch puts the previous one back and says so.
- **Power-cut safe settings:** settings, profiles and wizard progress are saved so a power cut mid-save can't damage them. The previous copy is kept as a `.bak`. If the main file is damaged, the manager restores from the backup and tells you on the next start.
- **Light and dark themes:** toggle from the top bar.
- **Touchscreen friendly:** built-in on-screen keyboard and touch scrolling, sized for the 7-inch display.
- **Hardware detection:** loading default settings probes the rig and adapts the hardware flags.

![Dashboard in the light theme](docs/screenshots/dashboard-light.png)

## How It Works

The Control Center manages OpenFlight through its official `start-kiosk.sh` launcher.

When OpenFlight starts, the manager gets out of the way and comes back when OpenFlight closes. Release builds close their browser window a few seconds after the start, which frees memory for OpenFlight; running from source minimizes the window instead. OpenFlight remains responsible for its own processes.

Everything runs locally on the Raspberry Pi. An internet connection is only needed for downloads and updates.

## Development

`app.py` is only the entry point. The code lives in the `openflight_manager` package:

| Module | What it holds |
| --- | --- |
| `paths`, `storage`, `config`, `flag_registry`, `shared`, `logs` | Base layer: locations, crash-safe writes, settings, the flag registry, shared state, logging |
| `page`, `tab_*` | The UI: `page.build_ui` builds the header and calls one builder per tab and settings section |
| `wizard` | The first-run `SetupWizard` |
| `installer`, `dependencies`, `self_update`, `autostart` | Installing and updating OpenFlight and the manager |
| `ops243`, `ops243_wizard`, `iwr6843`, `camera_driver`, `power`, `geekworm`, `system_checks`, `system_settings`, `hotspot`, `hotspot_ui`, `birdy`, `birdy_ui`, `birdy_setup`, `birdy_draw`, `birdy_admin`, `birdy_admin_ui` | Hardware checks, Pi system settings and the Birdy side camera |
| `launcher`, `profiles`, `transfer`, `cloud`, `cast`, `cast_ui`, `routes`, `main` | Running OpenFlight, profiles, import/export, cloud, casting to a TV, HTTP routes, startup |
| `assets/` | CSS, JavaScript and the probe scripts run inside OpenFlight's venv, plus the hotspot's setup and background scripts |

`photos/manager-logo.png` is the app icon. The release build bundles it and the desktop launcher downloads it from that exact path, so don't move or rename it.

Run the unit tests before pushing; CI runs the same suite, plus pyflakes, before it builds a release:

```bash
pip install -r requirements.txt pytest pyflakes
python -m pytest -q
python -m pyflakes app.py openflight_manager tests
```

The tests run against a throwaway home folder, so they never touch a rig's real settings.

## Releasing

Push a `vX.Y.Z` tag to build and publish a stable release that every manager is offered.

Push a tag with a prerelease suffix, such as `v0.3.0-beta.1`, to publish a **beta**. It is published as a GitHub prerelease and never becomes "latest", so only managers with **Get beta updates** turned on are offered it. Beta rigs also move on to any stable release that is newer than their beta.

The build publishes a `.sha256` file next to each release asset. Managers refuse to install a release that has none, so attach both files if you ever publish a release by hand.

## Requirements

- Raspberry Pi 5 (recommended)
- Raspberry Pi OS with desktop environment
- Chromium browser
- Internet connection for initial download and updates
- Compatible OpenFlight hardware

## License

[GNU Affero General Public License v3.0](LICENSE)
