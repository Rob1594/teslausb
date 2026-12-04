"""Short clips to share: cut from Tesla's original files on request.

The viewer asks for a range of a web copy (up to a minute), which cameras,
and whether to burn in an overlay (clock, speed, g-force). One worker
thread cuts the range from the original per-camera files with ffmpeg and
writes a small MP4 to <copies>/shared/, which the web server already serves.
Clips are kept for KEEP_DAYS and listed for the viewer's Shared clips list.

The overlay is an ASS subtitle track generated here and burned in by libass:
text for the time and speed, and vector shapes for the g-ball, so no image
library is needed. It uses the copy's telemetry (Tesla's SEI data) and, when
the copy has one, its Sense HAT data for the g-ball.
"""

import hashlib
import json
import os
import re
import subprocess
import threading
import time

MAX_SECONDS = 60.0
KEEP_DAYS = 30
QUEUE_MAX = 4
VIEWS = ("front", "grid", "pip")
VIEW_NAMES = {"front": "front", "grid": "all cameras", "pip": "front + rear"}
CAMERAS = ["left_pillar", "front", "right_pillar",
           "left_repeater", "back", "right_repeater"]
LABELS = {"left_pillar": "Left pillar", "front": "Front", "right_pillar": "Right pillar",
          "left_repeater": "Left repeater", "back": "Back", "right_repeater": "Right repeater"}
FPS = "30000/1001"
WIDE = 1280             # single camera and front + rear
GRID_TILE = (640, 414)  # 3 x 2 -> 1920 x 828
MAXRATE = "2800k"       # ~21 MB a minute at most: fits a text message
MPH = 2.23694
G_RANGE = 0.8           # g at the edge of the overlay's g-ball


class Invalid(ValueError):
    pass


def _num(body, key):
    try:
        v = float(body.get(key))
    except (TypeError, ValueError):
        raise Invalid("%s must be a number" % key)
    if v != v or v in (float("inf"), float("-inf")):
        raise Invalid("%s must be a number" % key)
    return v


def _load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _local(text):
    return time.mktime(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))


def clock_text(epoch, seconds=True):
    lt = time.localtime(epoch)
    h = lt.tm_hour % 12 or 12
    s = ("%d:%02d:%02d" % (h, lt.tm_min, lt.tm_sec)) if seconds else ("%d:%02d" % (h, lt.tm_min))
    return s + (" PM" if lt.tm_hour >= 12 else " AM")


def pieces_for(timeline, start, end):
    """[(piece, from, to)] in each piece's own seconds, covering [start, end]."""
    out = []
    for p in timeline:
        a, b = p["offset"], p["offset"] + p["duration"]
        lo, hi = max(start, a), min(end, b)
        if hi - lo > 0.04:
            out.append((p, lo - a, hi - a))
    return out


def output_size(view):
    if view == "grid":
        return GRID_TILE[0] * 3, GRID_TILE[1] * 2
    return WIDE, int(round(WIDE * 0.648 / 2)) * 2      # Tesla's 1448x938 shape


def ffmpeg_args(src_folder, timeline, start, end, view, ass_path, out_path, exists=os.path.exists):
    """The ffmpeg command for a clip (pure, for testing)."""
    cams = {"grid": CAMERAS, "pip": ["front", "back"]}.get(view, [view])
    parts = pieces_for(timeline, start, end)
    if not parts:
        raise Invalid("that range has no footage")
    W, H = output_size(view)
    tile = GRID_TILE if view == "grid" else (W, H)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", "-nostats"]
    filters, n = [], 0
    for cam in cams:
        size = (W // 8 * 2, H // 8 * 2) if (view == "pip" and cam == "back") else tile
        labels = []
        for piece, a, b in parts:
            path = os.path.join(src_folder, "%s-%s.mp4" % (piece["stamp"], cam))
            if exists(path):
                args += ["-ss", "%.3f" % a, "-t", "%.3f" % (b - a), "-i", path]
            else:
                args += ["-f", "lavfi", "-t", "%.3f" % (b - a), "-i",
                         "color=c=black:s=%dx%d:r=%s" % (size[0], size[1], FPS)]
            filters.append("[%d:v]scale=%d:%d:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                           "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=%s,format=yuv420p[s%d]"
                           % (n, size[0], size[1], size[0], size[1], FPS, n))
            labels.append("[s%d]" % n)
            n += 1
        filters.append("%sconcat=n=%d:v=1:a=0[c_%s]" % ("".join(labels), len(labels), cam))
    if view == "grid":
        tw, th = GRID_TILE
        layout = "|".join("%d_%d" % ((i % 3) * tw, (i // 3) * th) for i in range(6))
        filters.append("%sxstack=inputs=6:layout=%s[v0]"
                       % ("".join("[c_%s]" % c for c in CAMERAS), layout))
    elif view == "pip":
        m = 16
        filters.append("[c_front][c_back]overlay=W-w-%d:%d[v0]" % (m, m))
    else:
        filters.append("[c_%s]null[v0]" % view)
    last = "[v0]"
    if ass_path:
        esc = ass_path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        filters.append("%ssubtitles=filename='%s'[v1]" % (last, esc))
        last = "[v1]"
    args += ["-filter_complex", ";".join(filters), "-map", last, "-an",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
             "-maxrate", MAXRATE, "-bufsize", "5600k", "-pix_fmt", "yuv420p",
             "-map_metadata", "-1", "-movflags", "+faststart", out_path]
    return args


# ---------------------------------------------------------------- overlay

def _ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return "%d:%02d:%05.2f" % (h, m, s)


def _sample(times, values, t):
    """Nearest value at t (or None if nothing within 0.5 s)."""
    import bisect
    if not times:
        return None
    i = bisect.bisect_left(times, t)
    best = None
    for j in (i - 1, i):
        if 0 <= j < len(times) and (best is None or abs(times[j] - t) < abs(times[best] - t)):
            best = j
    if best is None or abs(times[best] - t) > 0.5:
        return None
    return values[best]


def overlay_ass(view, start, end, wall_start, tel, sense=None, step=0.25):
    """ASS subtitles: a panel at the bottom left with the clock, speed and a
    g-ball. tel: telemetry.json columns; sense: sense.json columns or None.
    wall_start: epoch of the clip's first frame (for the clock)."""
    W, H = output_size(view)
    k = H / 720.0
    big, small = int(round(46 * k)), int(round(22 * k))
    pad = int(round(18 * k))
    r = int(round(44 * k))                      # g-ball radius
    px, py = pad, H - pad                       # panel's bottom-left corner
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: %d" % W, "PlayResY: %d" % H,
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # colours are &HAABBGGRR
        "Style: Big,DejaVu Sans,%d,&H00F3EEE9,&H00F3EEE9,&H80000000,&H80000000,1,0,0,0,100,100,0,0,1,%d,0,1,0,0,0,1"
        % (big, max(1, int(2 * k))),
        "Style: Small,DejaVu Sans,%d,&H00F3EEE9,&H00F3EEE9,&H80000000,&H80000000,0,0,0,0,100,100,0,0,1,%d,0,1,0,0,0,1"
        % (small, max(1, int(1.5 * k))),
        "Style: Shape,DejaVu Sans,10,&H00F3EEE9,&H00F3EEE9,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    dur = end - start
    span = (_ass_time(0), _ass_time(dur + 1))
    # backing panel, the g-ball's rings and cross (whole clip)
    panel_w = int(round(215 * k)) + 2 * r + 2 * pad
    panel_h = big + small + 3 * pad
    top = py - panel_h
    lines.append("Dialogue: 0,%s,%s,Shape,,0,0,0,,{\\pos(%d,%d)\\1c&H1B1611&\\1a&H38&\\bord0\\p1}"
                 "m 0 0 l %d 0 l %d %d l 0 %d{\\p0}" % (span + (px, top, panel_w, panel_w, panel_h, panel_h)))
    cx, cy = px + panel_w - pad - r, top + panel_h // 2

    def circle(rad):
        c = 0.5523 * rad
        return ("m %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d b %d %d %d %d %d %d"
                % (0, -rad, c, -rad, rad, -c, rad, 0, rad, c, c, rad, 0, rad,
                   -c, rad, -rad, c, -rad, 0, -rad, -c, -c, -rad, 0, -rad))

    for rad, alpha in ((r, "&H30&"), (r // 2, "&H90&")):
        lines.append("Dialogue: 1,%s,%s,Shape,,0,0,0,,{\\pos(%d,%d)\\1a&HFF&\\3c&HAAA5A0&\\3a%s\\bord%d\\p1}%s{\\p0}"
                     % (span + (cx, cy, alpha, max(1, int(1.5 * k)), circle(rad))))
    lines.append("Dialogue: 1,%s,%s,Shape,,0,0,0,,{\\pos(%d,%d)\\1c&H6A5E52&\\bord0\\p1}"
                 "m %d 0 l %d 0 l %d 1 l %d 1 m 0 %d l 1 %d l 1 %d l 0 %d{\\p0}"
                 % (span + (cx, cy, -r, r, r, -r, -r, -r, r, r)))
    # per-step text and dot
    tt, spd = tel.get("t") or [], tel.get("spd") or []
    gx, gy = tel.get("gx") or [], tel.get("gy") or []
    t = 0.0
    dot = max(3, int(round(6 * k)))
    while t < dur:
        vt = start + t
        a, b = _ass_time(t), _ass_time(min(dur + 1, t + step))
        v = _sample(tt, spd, vt)
        speed = "%d mph" % round(v * MPH) if v is not None else "– mph"
        lines.append("Dialogue: 3,%s,%s,Big,,0,0,0,,{\\an1\\pos(%d,%d)}%s"
                     % (a, b, px + pad, top + pad + big, speed))
        lines.append("Dialogue: 3,%s,%s,Small,,0,0,0,,{\\an1\\pos(%d,%d)\\1c&HD8D2CB&}%s"
                     % (a, b, px + pad, top + 2 * pad + big + small - int(4 * k),
                        clock_text(wall_start + t)))
        lon = lat = None
        if sense:
            lon = _sample(sense.get("t"), sense.get("lg"), vt)
            lat = _sample(sense.get("t"), sense.get("cg"), vt)
        if lon is None or lat is None:
            fx, fy = _sample(tt, gx, vt), _sample(tt, gy, vt)
            if fx is not None and fy is not None:
                lon, lat = fy, -fx          # car: gx + right; lat here + left
        if lon is not None and lat is not None:
            # felt force: speeding up pushes the dot back, a left turn pushes it right
            dx = max(-1.0, min(1.0, lat / G_RANGE)) * r
            dy = max(-1.0, min(1.0, lon / G_RANGE)) * r
            lines.append("Dialogue: 4,%s,%s,Shape,,0,0,0,,{\\pos(%d,%d)\\1c&H3BA8F3&\\bord0\\p1}%s{\\p0}"
                         % (a, b, int(cx + dx), int(cy + dy), circle(dot)))
            lines.append("Dialogue: 3,%s,%s,Small,,0,0,0,,{\\an2\\pos(%d,%d)\\1c&HAA998C&\\fs%d}%.2f g"
                         % (a, b, cx, cy + r + int(small * 0.95), int(small * 0.85),
                            (lon * lon + lat * lat) ** 0.5))
        t += step
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- jobs

class ClipMaker(object):
    """Queue and make share clips. request() and status() are called from
    the API's threads; one worker thread runs ffmpeg."""

    def __init__(self, source, copies, log=None, runner=subprocess.Popen):
        self.source = source
        self.copies = copies
        self.out = os.path.join(copies, "shared")
        self.log = log or (lambda m: None)
        self.runner = runner
        self.lock = threading.Lock()
        self.jobs = {}
        self.queue = []
        self.wake = threading.Event()
        self.thread = None

    # -- API
    def request(self, body):
        self.prune()
        cid = body.get("id")
        if not isinstance(cid, str) or not re.match(r"^[A-Za-z0-9_.-]{1,80}$", cid) or cid.startswith("."):
            raise Invalid("unknown clip")
        meta = _load(os.path.join(self.copies, cid, "meta.json"))
        if not meta or not meta.get("timeline"):
            raise Invalid("unknown clip")
        start, end = _num(body, "start"), _num(body, "end")
        dur = float(meta.get("duration") or 0)
        start, end = max(0.0, start), min(dur, end)
        if end - start < 1.0:
            raise Invalid("pick at least a second")
        if end - start > MAX_SECONDS + 0.01:
            raise Invalid("clips can be up to %d seconds" % MAX_SECONDS)
        view = body.get("view")
        if view not in VIEWS and view not in CAMERAS:
            raise Invalid("pick front, grid, pip or a camera")
        overlay = bool(body.get("overlay"))
        key = hashlib.sha1(json.dumps([cid, round(start, 2), round(end, 2), view, overlay,
                                       meta.get("signature")]).encode()).hexdigest()[:12]
        name = self._name(meta, start, view, key)
        with self.lock:
            job = self.jobs.get(key)
            if job and job["state"] in ("queued", "working"):
                return self._public(key, job)
            if os.path.exists(os.path.join(self.out, name)):
                job = {"state": "done", "name": name, "progress": 1.0}
                self.jobs[key] = job
                return self._public(key, job)
            if len(self.queue) >= QUEUE_MAX:
                raise Invalid("busy making other clips; try again in a minute")
            job = {"state": "queued", "name": name, "progress": 0.0, "id": cid,
                   "start": start, "end": end, "view": view, "overlay": overlay,
                   "made": None}
            self.jobs[key] = job
            self.queue.append(key)
        self._ensure_thread()
        self.wake.set()
        return self._public(key, job)

    def status(self, key):
        with self.lock:
            job = self.jobs.get(key)
            if not job:
                raise Invalid("no such clip")
            return self._public(key, job)

    def listing(self):
        self.prune()
        out = []
        try:
            names = os.listdir(self.out)
        except OSError:
            names = []
        for n in names:
            if not n.endswith(".mp4") or n.startswith("."):
                continue
            p = os.path.join(self.out, n)
            info = _load(p[:-4] + ".json", {}) or {}
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({"name": n, "url": "copies/shared/" + n, "size": st.st_size,
                        "made": int(st.st_mtime), "title": info.get("title", n),
                        "seconds": info.get("seconds")})
        out.sort(key=lambda c: -c["made"])
        return {"clips": out, "keep_days": KEEP_DAYS, "max_seconds": MAX_SECONDS}

    # -- internals
    def _public(self, key, job):
        out = {"job": key, "state": job["state"], "progress": round(job.get("progress", 0), 3)}
        if job["state"] == "done":
            out["url"] = "copies/shared/" + job["name"]
            out["name"] = job["name"]
            try:
                out["size"] = os.path.getsize(os.path.join(self.out, job["name"]))
            except OSError:
                pass
        if job.get("error"):
            out["error"] = job["error"]
        return out

    @staticmethod
    def _name(meta, start, view, key):
        first = _local(meta["timeline"][0]["start"]) if meta.get("timeline") else 0
        piece = pieces_for(meta["timeline"], start, start + 0.1)
        if piece:
            first = _local(piece[0][0]["start"]) + piece[0][1]
        stamp = time.strftime("%Y-%m-%d %H.%M.%S", time.localtime(first))
        return "Tesla %s %s %s.mp4" % (stamp, view.replace("_", "-"), key[:4])

    def _ensure_thread(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def _work(self):
        while True:
            self.wake.wait(60)
            self.wake.clear()
            while True:
                with self.lock:
                    if not self.queue:
                        break
                    key = self.queue.pop(0)
                    job = self.jobs[key]
                    job["state"] = "working"
                try:
                    self._make(key, job)
                    with self.lock:
                        job["state"] = "done"
                        job["progress"] = 1.0
                except Exception as e:  # report it to the viewer, keep the worker
                    self.log("share clip failed: %s" % e)
                    with self.lock:
                        job["state"] = "error"
                        job["error"] = "couldn't make the clip (%s)" % str(e)[:200]

    def _make(self, key, job):
        meta = _load(os.path.join(self.copies, job["id"], "meta.json"))
        start, end, view = job["start"], job["end"], job["view"]
        os.makedirs(self.out, exist_ok=True)
        tmp = os.path.join(self.out, ".%s.mp4" % key)
        ass = None
        if job["overlay"]:
            tel = _load(os.path.join(self.copies, meta.get("telemetry") or "-"), {}) or {}
            sense = _load(os.path.join(self.copies, meta["sense"]), None) if meta.get("sense") else None
            parts = pieces_for(meta["timeline"], start, end)
            wall = _local(parts[0][0]["start"]) + parts[0][1]
            ass = os.path.join(self.out, ".%s.ass" % key)
            with open(ass, "w") as f:
                f.write(overlay_ass(view, start, end, wall, tel, sense))
        args = ffmpeg_args(os.path.join(self.source, meta["folder"]), meta["timeline"],
                           start, end, view, ass, tmp)
        proc = self.runner(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        total = max(0.1, end - start)
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    done = int(line.split("=", 1)[1]) / 1e6
                except ValueError:
                    continue
                with self.lock:
                    job["progress"] = max(0.0, min(0.99, done / total))
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        rc = proc.wait()
        if ass:
            try:
                os.remove(ass)
            except OSError:
                pass
        if rc != 0 or not os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise RuntimeError((err.strip().splitlines() or ["ffmpeg failed"])[-1])
        final = os.path.join(self.out, job["name"])
        os.replace(tmp, final)
        parts = pieces_for(meta["timeline"], start, end)
        first = _local(parts[0][0]["start"]) + parts[0][1]
        lt = time.localtime(first)
        title = "%s %d, %s, %s, %d s" % (time.strftime("%b", lt), lt.tm_mday, clock_text(first, False),
                                        VIEW_NAMES.get(view) or LABELS.get(view, view), round(end - start))
        with open(final[:-4] + ".json", "w") as f:
            json.dump({"title": title, "id": job["id"], "start": start, "end": end,
                       "view": view, "overlay": job["overlay"], "seconds": round(end - start, 1)}, f)
        self.log("share clip %s (%d s, %s%s)" % (job["name"], round(end - start), view,
                                                 ", overlay" if job["overlay"] else ""))

    def prune(self, now=None):
        """Delete shared clips older than KEEP_DAYS, and leftovers of failed runs."""
        now = now or time.time()
        try:
            names = os.listdir(self.out)
        except OSError:
            return
        for n in names:
            p = os.path.join(self.out, n)
            try:
                age = now - os.path.getmtime(p)
            except OSError:
                continue
            if age > KEEP_DAYS * 86400 or (n.startswith(".") and age > 3600):
                try:
                    os.remove(p)
                except OSError:
                    pass
