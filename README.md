# OpenFlight Control Center

**[⬇ DOWNLOAD OPENFLIGHT MANAGER](https://github.com/Toylerrr/OpenFlight-Manager/raw/main/openflight-manager.desktop)**

A touch-friendly management interface for the [OpenFlight](https://github.com/open-flight/openflight) golf launch monitor, designed for Raspberry Pi.

![OpenFlight Control Center](photos/Screenshot%202026-11-23%20085824.png)

## Getting Started

1. Download **openflight-manager.desktop** using the link above.
2. Save it to your Raspberry Pi.
3. Right-click the file and select **Allow Launching** (or mark it executable).
4. Double-click to launch.

The manager automatically downloads the latest release on first launch. No manual installation required.

## Features

| Tab | Features |
|---|---|
| **Dashboard** | Start OpenFlight, see the active profile (Saved or Edited), swap profiles, and see the key settings at a glance; tap a tile to open its Settings section |
| **Sessions** | Browse OpenFlight session logs: shot table, trends, shot details and high-speed camera replays |
| **Install** | Install and update OpenFlight directly from GitHub |
| **Hardware** | Under Settings: check OPS243, IWR6843, camera and battery status |
| **Settings** | Configure radar, triggers, Bluetooth, and OpenFlight options |
| **Logs** | View live output and troubleshoot errors (hidden by default; turn on **Show Logs tab** under Settings → Developer) |

### Additional Features

- **Settings Transfer:** Export/import settings or transfer them between devices using QR codes.
- **Autostart:** Automatically launch the manager when the Raspberry Pi starts.
- **Automatic Updates:** Get notified when a newer manager release is available.
- **Beta Channel:** Turn on **Get beta updates** under Settings → Developer to receive beta builds; turn it off to go back to the latest stable release.
- **Touchscreen Friendly:** Designed for on-device operation.
- **Hardware Detection:** Automatically detect connected hardware when loading default settings.

## How It Works

The Control Center manages OpenFlight through its official `start-kiosk.sh` launcher.

When OpenFlight starts, the manager minimizes itself and returns when OpenFlight closes. OpenFlight remains responsible for its own processes.

Everything runs locally on the Raspberry Pi. An internet connection is only needed for downloads and updates.

## Releasing

Push a `vX.Y.Z` tag to build and publish a stable release that every manager is offered.

Push a tag with a prerelease suffix, such as `v0.3.0-beta.1`, to publish a **beta**. It is published as a GitHub prerelease and never becomes "latest", so only managers with **Get beta updates** turned on are offered it. Beta rigs also move on to any stable release that is newer than their beta.

## Requirements

- Raspberry Pi 5 (recommended)
- Raspberry Pi OS with desktop environment
- Chromium browser
- Internet connection for initial download and updates
- Compatible OpenFlight hardware

## License

[GNU Affero General Public License v3.0](LICENSE)
