# TeslaUSB (Rob1594 fork): notes for working on this repo

Fork of marcone/teslausb. Work happens on the `encrypted-clips-and-wifi-settings`
branch; Pis install from it via `REPO=Rob1594` / `BRANCH=...` in their setup config.

## What runs where

TeslaUSB turns a Raspberry Pi into the car's USB drive. The car writes dashcam
files into a disk image (`/backingfiles/cam_disk.bin`) exposed over USB gadget mode;
the Pi snapshots that image and archives clips to a server when it's on Wi-Fi.

| Repo path | Installed to | Role |
|---|---|---|
| `setup/pi/setup-teslausb` | `/root/bin/` | Installer / `upgrade` command. Reads `/root/teslausb_setup_variables.conf` |
| `setup/pi/configure.sh` | (setup only) | `install_archive_scripts` copies `run/*` scripts into `/root/bin` |
| `run/archiveloop` | `/root/bin/` | Main loop (systemd `teslausb`): wait for home → snapshot → archive → wait to leave. Log: `/mutable/archiveloop.log` |
| `run/make_snapshot.sh` | `/root/bin/` | Snapshots the cam image, links clips into `/mutable/TeslaCam/{RecentClips,SavedClips,SentryClips,EncryptedClips/...}`. `relink-encrypted` mode is a one-time catch-up |
| `run/<module>_archive/archive-clips.sh` | `/root/bin/` | Copies the file list with rsync. CIFS/NFS use `--partial --append-verify` so interrupted copies resume |
| `run/wifi-manager` | `/root/bin/` | Python. Wi-Fi networks for the web UI (wpa_supplicant and NetworkManager) |
| `run/teslausb-stats` | `/root/bin/` | Python. JSON for the Dashboard: archive progress/ETA, system, storage, Wi-Fi, clip sizes |
| `run/gps-logger` | `/root/bin/` | Python, `gps-logger.service` when `GPS_LOGGER=true`. USB GPS or GPS HAT on the UART: drive CSVs in `/mutable/GPSLogs`, 0-30/60/100 timing, clock from GPS. Status `/tmp/gps_status.json` |
| `run/sensehat-logger` | `/root/bin/` | Python, `sensehat-logger.service` when `SENSE_HAT=true`. Sense HAT over I2C (smbus): g-forces with self-learned mount orientation (`-imu.csv` per drive), cabin env, LED matrix, joystick. Status `/tmp/sense_status.json` |
| `run/remote-sync` | `/root/bin/` | Bash, `remote-sync.service` when `REMOTE_SYNC=logs`. Away from home, copies finished `/mutable/GPSLogs` files to the archive share at `REMOTE_ARCHIVE_SERVER` (VPN address) every 5 min. Clips still wait for home; archiveloop moves the logs at home as before. Status `/tmp/remote_sync.json`, log `/mutable/remote-sync.log` |
| `run/netbird-setup` | `/root/bin/` | `install` (NetBird, state in `/mutable/var/lib/netbird`; run by setup when `NETBIRD=true`), `join` (asks for the setup key, never on the command line), `status` |
| `run/teslausb-tools` | `/root/bin/` | Python. Tools tab backend (`cgi-bin/tools.sh`): restart services, update from REPO/BRANCH on GitHub (no reboot), redacted support bundle, shutdown, Sense HAT commands (`/tmp/sense_cmd.json`). Changes need web login or `TOOLS_ALLOW_NO_AUTH=true` |
| `teslausb-www/html/` | `/var/www/html/` | Web UI. `index.html` is one big page; tabs are radio buttons `#tab1..#tab9` (tab9 = Dashboard, default) |
| `nas/webcopy/` | archive server (TrueNAS custom app `teslacam-web`, port 5001) | Not on the Pi. `builder.py` makes one 6-camera grid MP4 per archived event from the read-only archive; `viewer/` plays them. `trips.py` turns Pi GPS logs into trips and runs the mileage-log API (`viewer/trips.html`). See its README |
| `hardware/case/` | (3D printed) | OpenSCAD + STLs: Pi 4 + Sense HAT case and Adafruit USB GPS box for the car Pi. See its README |
| `teslausb-www/html/cgi-bin/*.sh` | `/var/www/html/cgi-bin/` | CGI via nginx + fcgiwrap, run as `www-data`, which has passwordless sudo |

Runtime state files: `/tmp/archive_status.json` (current state, written by
`set_archive_state` in archiveloop), `/mutable/archive_last.json` (last run),
`/tmp/rsynclog` (rsync `--info=progress2`, parsed for progress).

## Constraints that bite

- **Root filesystem is read-only.** Use `/root/bin/remountfs_rw` before writing to
  `/`, `/root`, `/etc`, `/var/www`. `/mutable` and `/backingfiles` are always writable.
- **Python must run on 3.5+** (the Buster image). No f-strings, walrus, `text=`
  in subprocess, etc. CI checks this with `vermin`.
- **Bash scripts run with `-eu`.** Guard anything that can fail (`|| true`).
  `./check.sh` (shellcheck) must stay clean. Upstream CI runs it.
- **`log` comes from archiveloop.** Scripts run by hand need a fallback (see the top
  of `make_snapshot.sh`).
- **Web UI security:** the web login is optional (`WEB_USERNAME`/`WEB_PASSWORD`),
  and nginx passes `REMOTE_USER` to CGI. Anything that changes settings must require
  it and only accept JSON + `X-Requested-With: teslausb` (see `wifi-manager cgi`).
  Never return passwords. Build DOM text with `textContent`, or `esc()` for HTML strings.
- **This repo is public.** Never put real SSIDs, passwords, IPs or VINs in code,
  tests or commit messages. Tests use made-up values.

## Testing

```
python3 -m pytest tests/          # wifi-manager + teslausb-stats unit tests
./check.sh                        # shellcheck (needs shellcheck installed)
vermin -t=3.5- --no-tips run/wifi-manager run/teslausb-stats
```
GitHub Actions runs all three on every push (`.github/workflows/`).
For UI changes, serve `teslausb-www/html` locally with a stub for the CGI endpoints
and check it in a headless browser at desktop (1280px) and phone (390px) widths.

## Deploying to a Pi

- Quick (scripts + web UI only, seconds): `tools/dev-deploy.sh -i KEY [--restart] pi@HOST`.
  Use `--dry-run` first to see what it'll install. `--restart` restarts archiveloop,
  interrupting an archive (it resumes).
- Full (packages, config, nginx): on the Pi, `sudo /root/bin/setup-teslausb upgrade`.
  Takes 10-15 minutes and reboots.

Verify after deploying: Dashboard loads, `sudo /root/bin/teslausb-stats | head`,
and the Archiveloop log shows no errors.

## Test Pi

`teslausb-test` (Pi 4, on the desk) is the sandbox: deploy here first. It has
the Adafruit GPS HAT on the UART (`GPS_LOGGER=true`, external antenna) and
`SENSE_HAT=false`. The car Pi (`teslausb-pi4`) has the Adafruit USB GPS
(`GPS_DEVICE=usb`) and the Sense HAT (`SENSE_HAT=true`); ask before changing it.
Keep the Sense HAT's I2C bus at the default 100 kHz (400 kHz glitches).

## Car / Tesla specifics

- Firmware 2026.20+ can encrypt dashcam clips. They land in
  `TeslaCam/EncryptedClips/{RecentClips,SavedClips,SentryClips}` (same layout as
  unencrypted, plus a `-README_en.txt`). They're archived as-is. Decryption needs
  the owner's Tesla account (dashcam.tesla.com, or TeslaCamPlayer on the NAS).
- Each saved/sentry event folder has per-camera `.mp4`s plus `event.json`
  (timestamp, city, GPS) and `thumb.png`.
