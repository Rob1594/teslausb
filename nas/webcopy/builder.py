#!/usr/bin/env python3
"""Build streaming-friendly "web copies" of archived TeslaCam events.

Runs on the archive server (a TrueNAS custom app), next to the clips that
TeslaUSB archives. For every Saved/Sentry event folder it makes ONE video with
all six cameras in a 3x2 grid, written for streaming (index at the front,
clean 24 fps timestamps), plus a thumbnail and a meta.json. index.json lists
every finished copy for the viewer page.

The archive itself is never modified: mount it read-only. Web copies go to a
separate folder and can be deleted and rebuilt at any time.

Environment:
  WEBCOPY_SOURCE    archive root (default /media)
  WEBCOPY_OUTPUT    where copies go (default /web/copies)
  WEBCOPY_INTERVAL  seconds between scans (default 600)
  WEBCOPY_QUIET     seconds an event must be unchanged before building (600)
  WEBCOPY_TILE      size of each camera tile, WxH (default 800x518)
  WEBCOPY_CRF       x264 quality, lower is better (default 24)
  WEBCOPY_PRESET    x264 preset (default veryfast)
  WEBCOPY_FOLDERS   comma list of top-level folders to scan
                    (default SavedClips,SentryClips,RecentClips)
  WEBCOPY_GEOCODE   "nominatim" (default) names where everyday drives start
                    and end using OpenStreetMap's Nominatim; "off" to skip
  WEBCOPY_GPS       comma list of folders under the archive holding the Pi's
                    GPS drive logs (default GPSLogs); see trips.py
  WEBCOPY_DATA      folder for the mileage log (business marks, places);
                    default /web/data, or WEBCOPY_OUTPUT/.data if missing
  WEBCOPY_API_PORT  port for the mileage API the viewer saves through
                    (default 8081, 0 to turn it off)

Telemetry: clips recorded while driving carry Tesla's per-frame telemetry
(speed, gear, pedals, steering, blinkers, Autopilot, GPS, acceleration). It
is read with teslacam_sei.py (a copy of run/teslacam-sei) and saved next to
each copy as telemetry.json for the viewer's HUD and map. RecentClips minutes
recorded while parked are left out of drives.

Sense HAT: when a copy overlaps a Pi GPS log with a Sense HAT log next to it,
its g-forces and turn rate are lined up with the video and saved as
sense.json (see sense.py) for the viewer's sensor panel.
"""

import datetime
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trips as trips_mod  # noqa: E402
import sense as sense_mod  # noqa: E402
import clips as clips_mod  # noqa: E402

BUILD_VERSION = 1
TELEMETRY_VERSION = 2   # telemetry + preview clip; bump to redo them
TELEMETRY_STEP = 0.25     # seconds between HUD samples
G = 9.80665

CAMERAS = ["left_pillar", "front", "right_pillar",
           "left_repeater", "back", "right_repeater"]
CAMERA_LABELS = {
    "left_pillar": "Left pillar", "front": "Front",
    "right_pillar": "Right pillar", "left_repeater": "Left repeater",
    "back": "Back", "right_repeater": "Right repeater",
}
CLIP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})-(" + "|".join(CAMERAS) + r")\.mp4$")
STAMP_FMT = "%Y-%m-%d_%H-%M-%S"
# A gap longer than this between segments starts a separate copy. Saved and
# Sentry events are one copy; RecentClips days split into drives.
SPLIT_GAP = 300.0
FPS = "24000/1001"
MAX_FAILURES = 3

SOURCE = os.environ.get("WEBCOPY_SOURCE", "/media")
OUTPUT = os.environ.get("WEBCOPY_OUTPUT", "/web/copies")


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    sys.stdout.flush()


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def parse_tile(value):
    m = re.match(r"^(\d+)x(\d+)$", value or "")
    if not m:
        return (800, 518)
    w, h = int(m.group(1)), int(m.group(2))
    return (w - w % 2, h - h % 2)


# ---------------------------------------------------------------- planning

def parse_stamp(stamp):
    return datetime.datetime.strptime(stamp, STAMP_FMT)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def group_segments(names):
    """Clip file names -> sorted [{"stamp", "start", "files": {cam: name}}]."""
    segs = {}
    for name in names:
        m = CLIP_RE.match(name)
        if not m:
            continue
        stamp, cam = m.group(1), m.group(2)
        try:
            start = parse_stamp(stamp)
        except ValueError:
            continue
        seg = segs.setdefault(stamp, {"stamp": stamp, "start": start, "files": {}})
        seg["files"][cam] = name
    return sorted(segs.values(), key=lambda s: s["start"])


def split_runs(segments, gap=SPLIT_GAP):
    """Split segments wherever the camera was off for longer than `gap`.

    Uses 60 s as the nominal clip length, since durations aren't known yet.
    """
    runs = []
    for seg in segments:
        if runs:
            prev = runs[-1][-1]
            if (seg["start"] - prev["start"]).total_seconds() - 60 > gap:
                runs.append([seg])
                continue
            runs[-1].append(seg)
        else:
            runs.append([seg])
    return runs


def plan_timeline(segments, durations):
    """Decide how much of each segment to use.

    Tesla sometimes starts a new file before the previous one ends, so a
    segment is cut where the next one starts. Gaps are left out of the video;
    the timeline records where each piece sits so the viewer can show the
    real clock time.
    """
    out = []
    offset = 0.0
    for i, seg in enumerate(segments):
        dur = durations.get(seg["stamp"]) or 0.0
        if i + 1 < len(segments):
            until_next = (segments[i + 1]["start"] - seg["start"]).total_seconds()
            if 1.0 <= until_next < dur:
                dur = until_next
        if dur < 0.5:
            continue
        out.append({"stamp": seg["stamp"], "start": iso(seg["start"]),
                    "offset": round(offset, 3), "duration": round(dur, 3),
                    "clip": round(durations.get(seg["stamp"]) or dur, 3)})
        offset += dur
    return out


def wall_clock(timeline, t):
    """Video position (s) -> datetime of the footage, or None."""
    for piece in timeline:
        if piece["offset"] <= t < piece["offset"] + piece["duration"] + 0.001:
            return parse_iso(piece["start"]) + datetime.timedelta(
                seconds=t - piece["offset"])
    return None


def video_position(timeline, when):
    """Datetime -> video position (s), clamped into the nearest piece."""
    best = None
    for piece in timeline:
        start = parse_iso(piece["start"])
        rel = (when - start).total_seconds()
        if 0 <= rel <= piece["duration"]:
            return piece["offset"] + rel
        if rel < 0 and best is None:
            best = piece["offset"]
    if best is not None:
        return best
    if timeline:
        last = timeline[-1]
        return last["offset"] + last["duration"]
    return 0.0


def parse_iso(text):
    return datetime.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")


def mosaic_filter(present, tile):
    """filter_complex for a 3x2 grid. `present` maps camera -> input index;
    missing cameras are fed by a black colour source with that index."""
    w, h = tile
    parts = []
    for slot, cam in enumerate(CAMERAS):
        idx = present[cam]
        parts.append(
            "[%d:v]setpts=PTS-STARTPTS,fps=%s,scale=%d:%d:flags=bilinear,"
            "setsar=1[v%d]" % (idx, FPS, w, h, slot))
    parts.append(
        "[v0][v1][v2][v3][v4][v5]xstack=inputs=6:"
        "layout=0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0[out]")
    return ";".join(parts)


def signature(folder, names):
    h = hashlib.sha1()
    for name in sorted(names):
        try:
            st = os.stat(os.path.join(folder, name))
        except OSError:
            continue
        h.update(("%s:%d:%d\n" % (name, st.st_size, int(st.st_mtime))).encode())
    h.update(("v%d" % BUILD_VERSION).encode())
    return h.hexdigest()[:16]


def read_event_json(folder):
    try:
        with open(os.path.join(folder, "event.json"), "rb") as f:
            raw = f.read(65536)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def event_info(data):
    def num(key):
        try:
            return float(data.get(key))
        except (TypeError, ValueError):
            return None
    trigger = None
    if data.get("timestamp"):
        try:
            trigger = parse_iso(str(data["timestamp"]))
        except ValueError:
            trigger = None
    return {
        "city": str(data.get("city") or ""),
        "street": str(data.get("street") or ""),
        "lat": num("est_lat"),
        "lon": num("est_lon"),
        "reason": str(data.get("reason") or ""),
        "trigger": trigger,
    }


def copy_id(kind, folder_name, run_index, run_count):
    base = "%s-%s" % (kind.replace("Clips", "").lower(), folder_name)
    if run_count > 1:
        base += "-%d" % (run_index + 1)
    return re.sub(r"[^A-Za-z0-9_.-]", "_", base)


# ---------------------------------------------------------------- telemetry

def load_sei():
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "teslacam_sei.py"),
                 os.path.join(here, "..", "..", "run", "teslacam-sei")):
        if os.path.isfile(path):
            loader = importlib.machinery.SourceFileLoader("teslacam_sei", path)
            spec = importlib.util.spec_from_loader("teslacam_sei", loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            return mod
    return None


SEI = load_sei()
TELEMETRY_CAMERAS = ["front", "back", "left_repeater", "right_repeater",
                     "left_pillar", "right_pillar"]


def clip_frames(folder, files):
    """Telemetry frames for one minute, from the first camera that has them."""
    if SEI is None:
        return []
    for cam in TELEMETRY_CAMERAS:
        name = files.get(cam)
        if name:
            try:
                frames = SEI.read_frames(os.path.join(folder, name))
            except (IOError, OSError):
                frames = []
            if frames:
                return frames
    return []


def segment_is_driving(folder, files):
    if SEI is None:
        return True
    name = files.get("front") or sorted(files.values())[0]
    return SEI.is_driving(os.path.join(folder, name))


def _r(value, digits):
    return None if value is None else round(value, digits)


def sample_telemetry(timeline, frames_by_stamp, step=TELEMETRY_STEP):
    """Columnar telemetry on the copy's own time axis.

    Frames are spread evenly over each clip's length, then sampled every
    `step` seconds. Tesla's axes: Y is backward/forward (negated here so
    that speeding up is positive), X is left/right (right positive).
    """
    cols = dict((k, []) for k in ("t", "spd", "gear", "acc", "brk", "steer",
                                  "bl", "br", "ap", "lat", "lon", "hdg",
                                  "gx", "gy"))
    for piece in timeline:
        frames = frames_by_stamp.get(piece["stamp"]) or []
        if not frames:
            continue
        n = len(frames)
        clip = piece.get("clip") or piece["duration"]
        rel = 0.0
        while rel < piece["duration"] - 1e-6:
            f = frames[min(n - 1, int(rel * n / clip))]
            lat, lon = f.get("lat"), f.get("lon")
            if not lat or not lon or abs(lat) > 90 or abs(lon) > 180:
                lat = lon = None
            cols["t"].append(round(piece["offset"] + rel, 2))
            cols["spd"].append(round(f.get("speed", 0.0), 2))
            cols["gear"].append(int(f.get("gear", 0)))
            cols["acc"].append(round(f.get("accel_pedal", 0.0)))
            cols["brk"].append(1 if f.get("brake") else 0)
            cols["steer"].append(round(f.get("steering", 0.0), 1))
            cols["bl"].append(1 if f.get("blink_left") else 0)
            cols["br"].append(1 if f.get("blink_right") else 0)
            cols["ap"].append(int(f.get("autopilot", 0)))
            cols["lat"].append(_r(lat, 6))
            cols["lon"].append(_r(lon, 6))
            cols["hdg"].append(_r(f.get("heading"), 1))
            cols["gx"].append(round((f.get("ax") or 0.0) / G, 3))
            cols["gy"].append(round(-(f.get("ay") or 0.0) / G, 3))
            rel += step
    return cols


def haversine(a_lat, a_lon, b_lat, b_lon):
    r = 6371008.8
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def _smooth(values, window):
    out = []
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= window:
            total -= values[i - window]
        out.append(total / min(i + 1, window))
    return out


def summarize(cols, step=TELEMETRY_STEP):
    t = cols["t"]
    if not t:
        return {"has_telemetry": False}
    dist = 0.0
    last = None
    points = []
    for i in range(len(t)):
        lat, lon = cols["lat"][i], cols["lon"][i]
        if lat is None:
            continue
        points.append((lat, lon))
        if last is not None and t[i] - t[last[0]] <= 2.0:
            d = haversine(last[1], last[2], lat, lon)
            if d < 80 * (t[i] - t[last[0]] + step):   # drop GPS jumps
                dist += d
        last = (i, lat, lon)
    moving = [v for v in cols["spd"] if v > 1.0]
    window = max(1, int(round(1.0 / step)))
    gx = _smooth(cols["gx"], window)
    gy = _smooth(cols["gy"], window)
    out = {
        "has_telemetry": True,
        "distance_m": round(dist),
        "max_speed": round(max(cols["spd"]), 2),
        "avg_speed": round(sum(moving) / len(moving), 2) if moving else 0.0,
        "max_lat_g": round(max(abs(v) for v in gx), 2),
        "max_accel_g": round(max(0.0, max(gy)), 2),
        "max_brake_g": round(max(0.0, -min(gy)), 2),
        "autopilot_share": round(sum(1 for v in cols["ap"] if v) / len(t), 2),
    }
    if points:
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        out["start_pos"] = list(points[0])
        out["end_pos"] = list(points[-1])
        out["bbox"] = [min(lats), min(lons), max(lats), max(lons)]
    return out


class Geocoder(object):
    """Town names for drive start/end points via Nominatim (cached, 1/s)."""

    def __init__(self, cache_path, enabled):
        self.cache_path = cache_path
        self.enabled = enabled
        self.cache = load_json(cache_path, {})
        self.last = 0.0

    def place(self, lat, lon):
        if lat is None or lon is None:
            return ""
        key = "%.3f,%.3f" % (lat, lon)
        if key in self.cache:
            return self.cache[key]
        if not self.enabled:
            return ""
        wait = 1.1 - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        self.last = time.time()
        url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"format": "jsonv2", "lat": "%.4f" % lat, "lon": "%.4f" % lon,
             "zoom": 14, "addressdetails": 1})
        req = urllib.request.Request(url, headers={
            "User-Agent": "teslausb-webcopy/1 (personal dashcam archive)",
            "Accept-Language": "en"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8"))
        except Exception:
            return ""
        addr = data.get("address", {}) if isinstance(data, dict) else {}
        name = ""
        for k in ("city", "town", "village", "hamlet", "suburb", "municipality",
                  "county"):
            if addr.get(k):
                name = addr[k]
                break
        self.cache[key] = name
        try:
            write_json(self.cache_path, self.cache)
        except OSError:
            pass
        return name


# ---------------------------------------------------------------- ffmpeg

def ffprobe_duration(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "format=duration", "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        return float(out.stdout.decode().strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def encode_piece(folder, seg, duration, tile, out_path, crf, preset):
    present = {}
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    n = 0
    usable = seg.get("usable", {})
    for cam in CAMERAS:
        name = usable.get(cam)
        if name:
            args += ["-i", os.path.join(folder, name)]
        else:
            args += ["-f", "lavfi", "-i",
                     "color=c=black:s=%dx%d:r=%s" % (tile[0], tile[1], FPS)]
        present[cam] = n
        n += 1
    args += ["-filter_complex", mosaic_filter(present, tile),
             "-map", "[out]", "-t", "%.3f" % duration, "-an",
             "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
             "-g", "48", "-pix_fmt", "yuv420p", out_path]
    res = subprocess.run(args, stdout=subprocess.DEVNULL,
                         stderr=subprocess.PIPE, timeout=1800)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", "replace")[-400:])


def concat_pieces(pieces, out_path):
    list_path = out_path + ".txt"
    with open(list_path, "w") as f:
        for p in pieces:
            f.write("file '%s'\n" % p.replace("'", "'\\''"))
    res = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", list_path, "-c", "copy", "-movflags", "+faststart",
         "-f", "mp4", out_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800)
    os.unlink(list_path)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", "replace")[-400:])


def make_preview(folder, out_path):
    """Tesla's 10 s event.mp4 (MPEG-4 Part 2, which browsers can't play) as a
    small H.264 clip for hover previews."""
    src = os.path.join(folder, "event.mp4")
    if not os.path.isfile(src):
        return False
    tmp = out_path + ".part"
    res = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-an",
         "-vf", "scale=320:-2", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "28", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
         "-f", "mp4", tmp],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    if res.returncode != 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    os.replace(tmp, out_path)
    return True


def make_thumb(folder, video_path, at, tile, out_path):
    src = os.path.join(folder, "thumb.png")
    if os.path.isfile(src):
        res = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src,
             "-vf", "scale=320:-2", "-q:v", "4", out_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if res.returncode == 0:
            return
    # No Tesla thumbnail: take the front tile from the copy.
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", "%.2f" % at,
         "-i", video_path, "-frames:v", "1",
         "-vf", "crop=%d:%d:%d:0,scale=320:-2" % (tile[0], tile[1], tile[0]),
         "-q:v", "4", out_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


# ---------------------------------------------------------------- scanning

def discover(source, folders):
    """Yield (kind, folder_path, folder_name, clip_names) for each folder
    that holds camera clips. Encrypted clips are counted, not built."""
    for kind in folders:
        top = os.path.join(source, kind)
        try:
            entries = sorted(os.listdir(top), reverse=True)
        except OSError:
            continue
        for name in entries:
            path = os.path.join(top, name)
            if not os.path.isdir(path):
                continue
            try:
                clips = [n for n in os.listdir(path) if CLIP_RE.match(n)]
            except OSError:
                continue
            if clips:
                yield kind, path, name, clips


def count_encrypted(source):
    total = 0
    for kind in ("SavedClips", "SentryClips", "RecentClips"):
        top = os.path.join(source, "EncryptedClips", kind)
        try:
            total += sum(1 for n in os.listdir(top)
                         if os.path.isdir(os.path.join(top, n)))
        except OSError:
            pass
    return total


def newest_mtime(folder, names):
    newest = 0.0
    for n in names:
        try:
            newest = max(newest, os.stat(os.path.join(folder, n)).st_mtime)
        except OSError:
            pass
    return newest


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


class Builder(object):
    def __init__(self, source, output):
        self.source = source
        self.output = output
        self.tile = parse_tile(os.environ.get("WEBCOPY_TILE", "800x518"))
        self.crf = env_int("WEBCOPY_CRF", 24)
        self.preset = os.environ.get("WEBCOPY_PRESET", "veryfast")
        self.quiet = env_int("WEBCOPY_QUIET", 600)
        self.folders = [f.strip() for f in os.environ.get(
            "WEBCOPY_FOLDERS", "SavedClips,SentryClips,RecentClips").split(",")
            if f.strip()]
        self.status = {"state": "starting", "errors": []}
        self.work = os.path.join(output, ".work")
        self.geocoder = Geocoder(
            os.path.join(self.work, "geocode.json"),
            os.environ.get("WEBCOPY_GEOCODE", "nominatim") != "off")
        self.driving = {}      # (path, size, mtime) -> bool
        gps = [d.strip().strip("/") for d in os.environ.get(
            "WEBCOPY_GPS", "GPSLogs").split(",") if d.strip()]
        self.trips = trips_mod.TripIndex(source, gps, output, self.geocoder, log)

    def set_status(self, **kw):
        self.status.update(kw)
        self.status["updated"] = int(time.time())
        try:
            write_json(os.path.join(self.output, "status.json"), self.status)
        except OSError:
            pass

    def note_error(self, cid, msg):
        errs = self.status.get("errors", [])
        errs.append({"id": cid, "time": int(time.time()), "message": msg[-300:]})
        self.status["errors"] = errs[-20:]
        log("error %s: %s" % (cid, msg.strip()[-300:]))

    def jobs(self):
        """All copies the archive calls for, newest first."""
        out = []
        for kind, path, name, clips in discover(self.source, self.folders):
            segments = group_segments(clips)
            if kind == "RecentClips":
                # Everyday drives: leave out minutes recorded while parked.
                segments = [s for s in segments if self.was_driving(path, s)]
                if not segments:
                    continue
            runs = split_runs(segments)
            for i, run in enumerate(runs):
                names = [f for s in run for f in s["files"].values()]
                for extra in ("event.json", "thumb.png"):
                    if os.path.exists(os.path.join(path, extra)):
                        names.append(extra)
                # Drives are named by their first minute so the name stays the
                # same when later drives that day are archived.
                cid = ("recent-%s" % run[0]["stamp"] if kind == "RecentClips"
                       else copy_id(kind, name, i, len(runs)))
                out.append({
                    "id": cid,
                    "kind": kind, "folder": path, "folder_name": name,
                    "segments": run, "names": names,
                    "start": run[0]["start"],
                })
        out.sort(key=lambda j: j["start"], reverse=True)
        return out

    def was_driving(self, folder, seg):
        name = seg["files"].get("front") or sorted(seg["files"].values())[0]
        full = os.path.join(folder, name)
        try:
            st = os.stat(full)
        except OSError:
            return False
        key = (full, st.st_size, int(st.st_mtime))
        if key not in self.driving:
            self.driving[key] = segment_is_driving(folder, seg["files"])
        return self.driving[key]

    def add_telemetry(self, job, meta):
        """Write telemetry.json and the drive summary for a built copy."""
        dest = os.path.join(self.output, job["id"])
        by_stamp = dict((s["stamp"], s) for s in job["segments"])
        frames = {}
        for piece in meta.get("timeline", []):
            seg = by_stamp.get(piece["stamp"])
            if seg:
                frames[piece["stamp"]] = clip_frames(job["folder"], seg["files"])
        cols = sample_telemetry(meta.get("timeline", []), frames)
        summary = summarize(cols)
        if summary["has_telemetry"]:
            write_json(os.path.join(dest, "telemetry.json"), cols)
            meta["telemetry"] = "%s/telemetry.json" % job["id"]
        else:
            meta.pop("telemetry", None)
        meta.update(summary)
        if meta.get("kind") == "recent" and summary.get("start_pos"):
            meta["city"] = meta.get("city") or self.geocoder.place(*summary["start_pos"])
            meta["end_city"] = self.geocoder.place(*summary["end_pos"])
        if meta.get("lat") is None and summary.get("start_pos"):
            meta["lat"], meta["lon"] = summary["start_pos"]
        preview = os.path.join(dest, "preview.mp4")
        if make_preview(job["folder"], preview):
            meta["preview"] = "%s/preview.mp4" % job["id"]
        else:
            meta.pop("preview", None)
        meta["telemetry_version"] = TELEMETRY_VERSION
        write_json(os.path.join(dest, "meta.json"), meta)
        return meta

    def is_current(self, job, sig):
        meta = load_json(os.path.join(self.output, job["id"], "meta.json"), None)
        return bool(meta and meta.get("signature") == sig
                    and os.path.isfile(os.path.join(self.output, job["id"], "web.mp4")))

    def failures(self, job, sig):
        f = load_json(os.path.join(self.work, job["id"] + ".failed.json"), {})
        return f.get("count", 0) if f.get("signature") == sig else 0

    def record_failure(self, job, sig):
        os.makedirs(self.work, exist_ok=True)
        path = os.path.join(self.work, job["id"] + ".failed.json")
        f = load_json(path, {})
        count = f.get("count", 0) + 1 if f.get("signature") == sig else 1
        write_json(path, {"signature": sig, "count": count})

    def build(self, job, sig, position, queued):
        folder = job["folder"]
        cid = job["id"]
        tmpdir = os.path.join(self.work, cid)
        shutil.rmtree(tmpdir, ignore_errors=True)
        os.makedirs(tmpdir)
        try:
            durations = {}
            missing = 0
            for seg in job["segments"]:
                usable = {}
                lengths = {}
                for cam, name in seg["files"].items():
                    d = ffprobe_duration(os.path.join(folder, name))
                    if d >= 1.0:
                        usable[cam] = name
                        lengths[cam] = d
                missing += len(CAMERAS) - len(usable)
                seg["usable"] = usable
                # The front camera sets the length; otherwise the longest one.
                durations[seg["stamp"]] = lengths.get(
                    "front", max(lengths.values()) if lengths else 0.0)
            timeline = plan_timeline(job["segments"], durations)
            if not timeline:
                raise RuntimeError("no playable clips")
            by_stamp = dict((s["stamp"], s) for s in job["segments"])
            pieces = []
            for n, piece in enumerate(timeline):
                self.set_status(state="building", current=cid,
                                piece=n + 1, pieces=len(timeline),
                                position=position, queued=queued)
                out = os.path.join(tmpdir, "p%04d.mp4" % n)
                encode_piece(folder, by_stamp[piece["stamp"]], piece["duration"],
                             self.tile, out, self.crf, self.preset)
                pieces.append(out)
            dest = os.path.join(self.output, cid)
            os.makedirs(dest, exist_ok=True)
            video_tmp = os.path.join(dest, "web.mp4.part")
            concat_pieces(pieces, video_tmp)

            info = event_info(read_event_json(folder))
            trigger = info.pop("trigger")
            total = timeline[-1]["offset"] + timeline[-1]["duration"]
            trigger_at = video_position(timeline, trigger) if trigger else None
            thumb_at = min(max((trigger_at or 1.0) - 1.0, 0.5), max(total - 0.5, 0))
            make_thumb(folder, video_tmp, thumb_at, self.tile,
                       os.path.join(dest, "thumb.jpg"))
            os.replace(video_tmp, os.path.join(dest, "web.mp4"))
            last = timeline[-1]
            meta = {
                "id": cid,
                "kind": {"SavedClips": "saved", "SentryClips": "sentry",
                         "RecentClips": "recent"}.get(job["kind"], job["kind"]),
                "folder": "%s/%s" % (job["kind"], job["folder_name"]),
                "start": timeline[0]["start"],
                "end": iso(parse_iso(last["start"]) + datetime.timedelta(
                    seconds=last["duration"])),
                "duration": round(total, 2),
                "trigger": iso(trigger) if trigger else None,
                "trigger_at": round(trigger_at, 2) if trigger_at is not None else None,
                "timeline": timeline,
                "missing_cameras": missing,
                "layout": {"cols": 3, "rows": 2, "cameras": CAMERAS,
                           "labels": [CAMERA_LABELS[c] for c in CAMERAS],
                           "tile": list(self.tile)},
                "video": "%s/web.mp4" % cid,
                "thumb": "%s/thumb.jpg" % cid,
                "size": os.path.getsize(os.path.join(dest, "web.mp4")),
                "built": int(time.time()),
                "version": BUILD_VERSION,
                "signature": sig,
            }
            meta.update(info)
            write_json(os.path.join(dest, "meta.json"), meta)
            return meta
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def prune_drives(self, jobs_by_id):
        """Remove web copies of drives whose clips are gone from the archive
        (everyday drives are only kept for a while). Event copies stay."""
        try:
            names = os.listdir(self.output)
        except OSError:
            return
        for name in names:
            if not name.startswith("recent-") or name in jobs_by_id:
                continue
            path = os.path.join(self.output, name)
            meta = load_json(os.path.join(path, "meta.json"), None)
            if meta and meta.get("kind") == "recent":
                shutil.rmtree(path, ignore_errors=True)
                log("removed web copy %s (drive no longer in the archive)" % name)

    def write_index(self, jobs_by_id):
        events = []
        for cid in sorted(jobs_by_id):
            meta = load_json(os.path.join(self.output, cid, "meta.json"), None)
            if meta and os.path.isfile(os.path.join(self.output, cid, "web.mp4")):
                events.append(meta)
        events.sort(key=lambda m: m.get("start", ""), reverse=True)
        write_json(os.path.join(self.output, "index.json"), {
            "generated": int(time.time()),
            "events": events,
            "encrypted": count_encrypted(self.source),
        })
        return len(events)

    def add_sense(self, cids):
        """sense.json for copies that overlap a trip with a Sense HAT log.
        Redone when the copy or one of its trips changes."""
        if not sense_mod.zone_ok():
            self.note_error("sense", "no time zone data for TZ=%s (install tzdata); "
                            "Sense HAT data can't be lined up" % os.environ.get("TZ"))
            return
        index = load_json(os.path.join(self.output, "trips.json"), {})
        trips = index.get("trips") or []
        for cid in cids:
            dest = os.path.join(self.output, cid)
            meta = load_json(os.path.join(dest, "meta.json"), None)
            if not meta or not meta.get("telemetry") or not meta.get("timeline"):
                continue
            try:
                start, end = sense_mod.copy_span(meta["timeline"])
                found = sense_mod.overlapping(trips, start, end)
                sig = hashlib.sha1(json.dumps(
                    [sense_mod.SENSE_VERSION, meta.get("signature"),
                     sorted((t["id"], t.get("signature")) for t in found)]).encode()).hexdigest()[:16]
                if meta.get("sense_sig") == sig:
                    continue
                cols = None
                if found:
                    tel = load_json(os.path.join(self.output, meta["telemetry"]), {})
                    sources = []
                    for t in found:
                        path = os.path.join(self.source, t["log"])
                        sources.append((trips_mod.read_log(path),
                                        sense_mod.read_imu_rows(path[:-len(".csv")] + "-imu.csv")))
                    cols = sense_mod.sense_track(meta["timeline"], tel, sources)
                if cols:
                    write_json(os.path.join(dest, "sense.json"), cols)
                    meta["sense"] = "%s/sense.json" % cid
                    meta["sense_sync"] = cols["sync"]["synced"]
                    log("sense data for %s (%d samples, %s)" % (
                        cid, len(cols["t"]), "synced %+.2fs" % cols["sync"]["shift"]
                        if cols["sync"]["synced"] else "clocks only"))
                else:
                    meta.pop("sense", None)
                    meta.pop("sense_sync", None)
                    try:
                        os.remove(os.path.join(dest, "sense.json"))
                    except OSError:
                        pass
                meta["sense_sig"] = sig
                write_json(os.path.join(dest, "meta.json"), meta)
            except Exception as e:  # sensor data must never stop the video builds
                self.note_error(cid, "sense: %s" % e)

    def scan_trips(self):
        try:
            found = self.trips.scan()
            self.status["trips"] = len(found)
        except Exception as e:  # trips must never stop the video builds
            self.note_error("trips", str(e))

    def run_once(self):
        os.makedirs(self.work, exist_ok=True)
        jobs = self.jobs()
        by_id = dict((j["id"], j) for j in jobs)
        todo = []
        waiting = 0
        now = time.time()
        for job in jobs:
            sig = signature(job["folder"], job["names"])
            if self.is_current(job, sig):
                meta = load_json(os.path.join(self.output, job["id"], "meta.json"), {})
                if meta.get("telemetry_version") != TELEMETRY_VERSION:
                    try:
                        self.add_telemetry(job, meta)
                    except Exception as e:
                        self.note_error(job["id"], "telemetry: %s" % e)
                continue
            if self.failures(job, sig) >= MAX_FAILURES:
                continue
            if now - newest_mtime(job["folder"], job["names"]) < self.quiet:
                waiting += 1
                continue
            todo.append((job, sig))
        self.prune_drives(by_id)
        self.scan_trips()
        self.add_sense(sorted(by_id))
        self.write_index(by_id)
        built = 0
        for n, (job, sig) in enumerate(todo):
            log("building %s (%d segments)" % (job["id"], len(job["segments"])))
            started = time.time()
            try:
                meta = self.build(job, sig, n + 1, len(todo))
                try:
                    meta = self.add_telemetry(job, meta)
                except Exception as e:
                    self.note_error(job["id"], "telemetry: %s" % e)
                self.add_sense([job["id"]])
                meta = load_json(os.path.join(self.output, job["id"], "meta.json"), meta)
                built += 1
                log("built %s: %.0fs of video in %.0fs, %.1f MB" % (
                    job["id"], meta["duration"], time.time() - started,
                    meta["size"] / 1e6))
            except Exception as e:  # keep going with the other events
                self.record_failure(job, sig)
                self.note_error(job["id"], str(e))
            self.write_index(by_id)
        ready = self.write_index(by_id)
        self.set_status(state="idle", current=None, piece=None, pieces=None,
                        position=None, queued=0, waiting=waiting,
                        ready=ready, total=len(jobs), last_scan=int(time.time()))
        return built


def main():
    try:
        os.nice(10)
    except OSError:
        pass
    builder = Builder(SOURCE, OUTPUT)
    interval = env_int("WEBCOPY_INTERVAL", 600)
    port = env_int("WEBCOPY_API_PORT", 8081)
    if port:
        data = os.environ.get("WEBCOPY_DATA", "/web/data")
        if not os.path.isdir(data) or not os.access(data, os.W_OK):
            data = os.path.join(OUTPUT, ".data")
        try:
            trips_mod.serve(trips_mod.MileageStore(os.path.join(data, "mileage.json")),
                            port, log, clips=clips_mod.ClipMaker(SOURCE, OUTPUT, log))
        except OSError as e:
            log("mileage API not started: %s" % e)
    log("web copies: %s -> %s, tile %dx%d, crf %d" % (
        SOURCE, OUTPUT, builder.tile[0], builder.tile[1], builder.crf))
    once = "--once" in sys.argv
    while True:
        try:
            builder.run_once()
        except Exception as e:
            builder.note_error("scan", str(e))
            builder.set_status(state="error")
        if once:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
