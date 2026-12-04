# Web copies of archived dashcam events

TeslaCam clips are six separate camera files per minute, written by the car
with the file index at the end. Players that load all six at once stall at
every minute boundary, especially over a VPN. This app runs on the archive
server and makes one streaming-friendly video per Saved/Sentry event, with
all six cameras in a 3x2 grid, plus a small viewer page for them.

- `builder.py` scans the archive (mounted read-only) every 10 minutes. For
  each event it re-encodes the cameras into one H.264 grid video (24 fps,
  index at the front), trims overlapping minutes, records the real clock
  time of every part, and writes `copies/<event>/web.mp4`, `thumb.jpg` and
  `meta.json`, then `copies/index.json` and `copies/status.json`.
  An event is built once its files have been unchanged for 10 minutes, so
  an archive still copying isn't caught half-way. Changed events are rebuilt.
- `viewer/` is a static page: events by day, filters, one player, click a
  camera (or press 1-6) to zoom it, 0 or Esc for all cameras, space to
  play, arrows to skip 5 s or change event. Sentry and Saved events start
  10 seconds before the moment that triggered them.
- `nginx.conf` serves the viewer and the copies, read-only.
- `compose.yaml` runs both (TrueNAS: Apps > Install via YAML).

Clips recorded while driving carry Tesla's own telemetry (speed, gear,
pedals, steering, blinkers, Autopilot, GPS, acceleration). The builder reads
it with `teslacam_sei.py` (copy `run/teslacam-sei` next to `builder.py` when
deploying) and saves `telemetry.json`, which the viewer uses for the HUD over
the video, the route map (OpenStreetMap tiles) and the drive stats.
Everyday drives come from RecentClips when the Pi archives them
(`ARCHIVE_RECENTCLIPS=drives`); minutes recorded while parked are left out.
Their start and end towns are looked up once with OpenStreetMap's Nominatim
(`WEBCOPY_GEOCODE=off` to skip).

Encrypted clips (firmware 2026.20+) can't be read here and are only counted.
The originals are never changed; the copies folder can be deleted at any time
and will be rebuilt.

`prune-drives.sh ARCHIVE_ROOT [DAYS]` deletes everyday drives (RecentClips
day folders) older than DAYS (default 90) from the archive; run it daily from
cron. Saved and Sentry events are never touched, and the builder removes the
web copies of pruned drives on its next scan.

## Sense HAT under the video

When a drive's web copy overlaps a GPS log with a Sense HAT log next to it,
the builder writes `sense.json` (`sense.py`): every Sense HAT reading during
the footage, on the video's own clock. The viewer shows it under the video:
forward and sideways g, bumps and turn rate as a strip chart centred on the
current moment (10 s, 30 s or 2 min wide; click to jump, drag to scrub), a
g-g ball with a 3-second trail, joystick marks you can jump to, and Tesla's
own accelerometer dashed alongside for comparison. The drive's ten biggest
bumps (the largest up-and-down jolts, at least 10 s apart; a single wild
reading doesn't count) are listed with their speed and time, and marked on
the route map, the chart and the seek bar along with the joystick marks.
The g-ball over the video uses the Sense HAT by default (it reads more often
than Tesla's telemetry), or the car's sensor.

Tesla names each clip after the second it starts, so a clip's footage can
be up to a second off its name. The builder lines the two sensors up by
cross-correlating their forward g, first for the whole copy and then clip
by clip, which gets each clip to about a tenth of a second.

Tesla names clips in local time, so the builder needs the car's time zone:
`TZ` in `compose.yaml`, with `tzdata` installed (the compose file does both).
Without the zone data the builder skips the Sense HAT step and says so in its
status rather than lining things up hours off.

Left and right: Sense HAT logs written before the logger's fix for the
accelerometer's mirrored axes have them swapped. `trips.lateral_sign` checks
each log against the GPS course and corrects it, so old and new logs agree.

## Share clips

**Share clip** under the video picks a range around the current moment
(15 s before to 10 s after, up to a minute) with buttons to move either end,
the cameras (front, all six, front with the rear camera inset, or the camera
you're zoomed into) and an optional overlay with the speed, clock and a
g-ball (Sense HAT when the drive has it, else the car's sensor). The
builder's API (`clips.py`, one clip at a time) cuts it from Tesla's original
files, not the web copy, with H.264 capped at about 2.8 Mbit/s so a minute
is roughly 20 MB and sends in a text message. Clips land in
`copies/shared/`, are listed under "Clips you've made" and are deleted
after 30 days. On a phone, **Share…** opens the share sheet (Messages,
AirDrop); elsewhere **Download**. The overlay is an ASS subtitle file burned
in by libass, so the builder installs `font-dejavu`. No location is put in
the file. The viewer still has no login: keep it on the LAN or VPN.

## Trips and mileage log

`trips.html` lists every drive by month: route, speed graph, miles, time,
top and average speed, and launch times. Trips come from the GPS logs that
TeslaUSB's `gps-logger` writes and archives to `GPSLogs/` (set
`WEBCOPY_GPS` for more folders; a drive logged by two Pis is counted once),
so drives with encrypted or unarchived video are included. Drives with
only Tesla telemetry (from the web copies) fill in where no GPS log exists.

When the Pi has a Sense HAT, its g-force log (`drive-…-imu.csv`) is lined
up with the GPS log: the GPS logger records the Pi's clock next to each fix
(`rx`), and the builder fine-tunes the match by comparing the accelerometer
with the change in GPS speed. The route can then be coloured by g-force,
with the hardest braking, cornering and acceleration marked, and a g-force
strip runs under the speed graph. From the 10 Hz GPS speed each trip also
gets its launches (0-30, 0-60 with and without 1-ft rollout, 0-100, quarter
mile and trap speed, timed from the moment the accelerometer feels the car
move) and its 60-0 stops (time and distance), with the month's bests in the
list.

Each trip can be marked as business with a purpose and a note, and the end
of a trip can be saved as a named place (a business place makes trips to or
from it count as business automatically). "Export month" and "Export year"
download a CSV for a mileage log. Marks and places are kept in
`mileage.json` in the DATA folder, separate from the copies, and saved
through a small API in the builder (`trips.py`, port 8081, proxied by nginx
at `/api/`; changes need JSON and an `X-Requested-With: teslacam-web`
header). Back up the DATA folder.

There is no login: keep port 5001 on the home network or a private VPN.
Anyone who can open the page can change the mileage log.

Tests: `python3 -m pytest tests/test_webcopy_builder.py
tests/test_webcopy_trips.py tests/test_webcopy_sense.py tests/test_webcopy_clips.py` (the builder's end-to-end test needs ffmpeg).
