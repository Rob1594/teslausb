"""Trips from the Pi's GPS logs, and the mileage log kept next to them.

TeslaUSB's gps-logger writes one CSV per drive (drive-YYYYmmdd-HHMMSS.csv,
UTC, ~10 rows a second) and archiveloop copies them to GPSLogs/ on the
archive. Every drive is logged, even when its video is encrypted or wasn't
archived, so these are the source for trip distances and the mileage log.

For each log this writes trips/<id>.json (route and speed, one sample a
second) and lists every trip in trips.json. Business marks and named places
are kept in mileage.json in a separate data folder (they are user data, not
something that can be rebuilt) and changed through a small JSON API that the
viewer's nginx proxies to.
"""

import csv
import glob
import json
import math
import os
import re
import threading
import time

TRIPS_VERSION = 2
STEP = 1.0                 # seconds between route samples
MPS_PER_MPH = 0.44704
IDLE_MPH = 2.0             # below this counts as stopped (gps-logger's own)
MIN_TRIP_M = 160.0         # shorter "trips" are GPS wander in a driveway
# A Pi left indoors logs "drives" from drift: a few mph, never far from where
# it sits. A real drive goes faster than this for a while and gets somewhere.
DRIVE_MPH = 10.0
MIN_DRIVE_SECS = 20.0
MIN_EXTENT_M = 300.0
MAX_JUMP_MPS = 80.0        # faster than this between fixes is a GPS jump
LOG_RE = re.compile(r"^drive-(\d{8})-(\d{6})\.csv$")


def _float(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def haversine(a_lat, a_lon, b_lat, b_lon):
    r = 6371008.8
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def read_log(path):
    """[(epoch, lat, lon, mph, course)] for rows with a fix, in time order."""
    rows = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            epoch = _float(row.get("epoch"))
            lat, lon = _float(row.get("lat")), _float(row.get("lon"))
            if epoch is None or lat is None or lon is None:
                continue
            if row.get("fix", "1") in ("", "0") or (lat == 0 and lon == 0):
                continue
            if abs(lat) > 90 or abs(lon) > 180:
                continue
            mph = _float(row.get("mph")) or 0.0
            rows.append((epoch, lat, lon, max(0.0, mph), _float(row.get("course"))))
    rows.sort(key=lambda r: r[0])
    return rows


def trim_idle(rows):
    """Drop the stopped tail: the logger keeps writing for five minutes
    after the car stops, to tell a red light from the end of a drive."""
    last = -1
    for i, r in enumerate(rows):
        if r[3] >= IDLE_MPH:
            last = i
    if last < 0:
        return []
    first = 0
    while first < last and rows[first][3] < IDLE_MPH:
        first += 1
    end = last
    while end + 1 < len(rows) and rows[end + 1][0] - rows[last][0] <= 10.0:
        end += 1
    return rows[first:end + 1]


def resample(rows, step=STEP):
    """Columnar track, one sample per `step` seconds (the last fix in each
    slot). Time is seconds from the first fix; gaps stay gaps."""
    cols = {"t": [], "spd": [], "lat": [], "lon": [], "hdg": []}
    if not rows:
        return cols
    t0 = rows[0][0]
    slot = None
    for epoch, lat, lon, mph, course in rows:
        s = int((epoch - t0) / step)
        if s == slot:
            for k in cols:
                cols[k].pop()
        slot = s
        cols["t"].append(round(s * step, 2))
        cols["spd"].append(round(mph * MPS_PER_MPH, 2))
        cols["lat"].append(round(lat, 6))
        cols["lon"].append(round(lon, 6))
        cols["hdg"].append(None if course is None else round(course, 1))
    return cols


def measure(rows):
    """Distance in metres, skipping jitter while stopped and GPS jumps."""
    dist = 0.0
    prev = None
    for r in rows:
        if prev is not None:
            dt = r[0] - prev[0]
            if 0 < dt <= 5.0 and (r[3] >= 1.0 or prev[3] >= 1.0):
                d = haversine(prev[1], prev[2], r[1], r[2])
                if d <= MAX_JUMP_MPS * dt:
                    dist += d
        prev = r
    return dist


def drift_only(rows):
    """True if the log never really moved: under DRIVE_MPH for all but a few
    seconds, or never more than MIN_EXTENT_M across."""
    fast = 0.0
    for a, b in zip(rows, rows[1:]):
        if b[3] >= DRIVE_MPH:
            fast += min(b[0] - a[0], 1.0)
    lats = [r[1] for r in rows]
    lons = [r[2] for r in rows]
    extent = haversine(min(lats), min(lons), max(lats), max(lons))
    return fast < MIN_DRIVE_SECS or extent < MIN_EXTENT_M


def summarize(rows, cols):
    moving = [r[3] for r in rows if r[3] >= IDLE_MPH]
    lats = cols["lat"]
    lons = cols["lon"]
    return {
        "start_epoch": round(rows[0][0], 1),
        "end_epoch": round(rows[-1][0], 1),
        "duration": round(rows[-1][0] - rows[0][0], 1),
        "distance_m": round(measure(rows)),
        "max_speed": round(max(r[3] for r in rows) * MPS_PER_MPH, 2),
        "avg_speed": round(sum(moving) / len(moving) * MPS_PER_MPH, 2) if moving else 0.0,
        "start_pos": [round(rows[0][1], 5), round(rows[0][2], 5)],
        "end_pos": [round(rows[-1][1], 5), round(rows[-1][2], 5)],
        "bbox": [min(lats), min(lons), max(lats), max(lons)],
    }


def _signature(path):
    st = os.stat(path)
    return "%d:%d:%d" % (st.st_size, int(st.st_mtime), TRIPS_VERSION)


def _load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


def overlap(a, b):
    """Share of the shorter trip that the two trips have in common."""
    lo = max(a["start_epoch"], b["start_epoch"])
    hi = min(a["end_epoch"], b["end_epoch"])
    shorter = min(a["duration"], b["duration"]) or 1.0
    return max(0.0, hi - lo) / shorter


def dedupe(trips):
    """Two Pis in the car log the same drive: keep the denser log."""
    trips = sorted(trips, key=lambda t: -t.get("points", 0))
    kept = []
    for t in trips:
        if any(overlap(t, k) > 0.5 for k in kept):
            continue
        kept.append(t)
    kept.sort(key=lambda t: t["start_epoch"], reverse=True)
    return kept


class TripIndex(object):
    """Turns GPS logs into trips/<id>.json and trips.json."""

    def __init__(self, source, dirs, output, geocoder=None, log=None):
        self.source = source
        self.dirs = dirs
        self.output = output
        self.dir = os.path.join(output, "trips")
        self.geocoder = geocoder
        self.log = log or (lambda msg: None)

    def logs(self):
        for d in self.dirs:
            for path in sorted(glob.glob(os.path.join(self.source, d, "drive-*.csv"))):
                m = LOG_RE.match(os.path.basename(path))
                if m:
                    yield d, path, "gps-%s-%s" % m.groups()

    def trip(self, folder, path, tid, old):
        sig = _signature(path)
        if old and old.get("signature") == sig:
            return old
        rows = trim_idle(read_log(path))
        info = {"id": tid, "signature": sig, "source": folder,
                "log": os.path.relpath(path, self.source)}
        if len(rows) < 2:
            info["skip"] = "no movement"
            return info
        if drift_only(rows):
            info["skip"] = "GPS drift, not a drive"
            return info
        cols = resample(rows)
        info.update(summarize(rows, cols))
        info["points"] = len(rows)
        if info["distance_m"] < MIN_TRIP_M:
            info["skip"] = "too short"
            return info
        runs = _load_json(path[:-len(".csv")] + "-runs.json", [])
        if isinstance(runs, list) and runs:
            info["runs"] = [{"start": r.get("start"), "times": r.get("times", {}),
                             "peak_mph": r.get("peak_mph")}
                            for r in runs if isinstance(r, dict)]
        if self.geocoder:
            info["city"] = self.geocoder.place(*info["start_pos"])
            info["end_city"] = self.geocoder.place(*info["end_pos"])
        os.makedirs(self.dir, exist_ok=True)
        _write_json(os.path.join(self.dir, tid + ".json"), cols)
        info["track"] = "trips/%s.json" % tid
        return info

    def scan(self):
        index_path = os.path.join(self.output, "trips.json")
        cache_path = os.path.join(self.output, ".work", "trips-cache.json")
        cache = _load_json(cache_path, {})
        seen = {}
        for folder, path, tid in self.logs():
            try:
                seen[tid] = self.trip(folder, path, tid, cache.get(tid))
            except (OSError, ValueError, csv.Error) as e:
                self.log("trip %s: %s" % (tid, e))
        trips = dedupe([t for t in seen.values() if "skip" not in t])
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        _write_json(cache_path, seen)
        _write_json(index_path, {"generated": int(time.time()), "trips": trips})
        return trips


# ---------------------------------------------------------------- mileage log

MAX_TEXT = 200
MAX_PLACES = 200
MAX_MARKS = 50000
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


class Invalid(ValueError):
    pass


def _text(value, field):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Invalid("%s must be text" % field)
    value = " ".join(value.split())
    if len(value) > MAX_TEXT:
        raise Invalid("%s is too long" % field)
    return value


def _coord(value, limit, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or abs(value) > limit:
        raise Invalid("%s is not a coordinate" % field)
    return round(float(value), 6)


class MileageStore(object):
    """Business marks per trip and named places, in one JSON file."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def read(self):
        data = _load_json(self.path, {})
        if not isinstance(data, dict):
            data = {}
        data.setdefault("trips", {})
        data.setdefault("places", [])
        return data

    def _save(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        data["updated"] = int(time.time())
        _write_json(self.path, data)

    def mark(self, body):
        tid = body.get("id")
        if not isinstance(tid, str) or not ID_RE.match(tid):
            raise Invalid("unknown trip")
        with self.lock:
            data = self.read()
            entry = dict(data["trips"].get(tid, {}))
            if "business" in body:
                if body["business"] is not None and not isinstance(body["business"], bool):
                    raise Invalid("business must be true, false or null")
                if body["business"] is None:
                    entry.pop("business", None)
                else:
                    entry["business"] = body["business"]
            for field in ("purpose", "note"):
                if field in body:
                    value = _text(body[field], field)
                    if value:
                        entry[field] = value
                    else:
                        entry.pop(field, None)
            if entry:
                if tid not in data["trips"] and len(data["trips"]) >= MAX_MARKS:
                    raise Invalid("too many trips")
                data["trips"][tid] = entry
            else:
                data["trips"].pop(tid, None)
            self._save(data)
            return data

    def add_place(self, body):
        name = _text(body.get("name"), "name")
        if not name:
            raise Invalid("name the place")
        radius = body.get("radius", 150)
        if isinstance(radius, bool) or not isinstance(radius, (int, float)) \
                or not 25 <= radius <= 2000:
            raise Invalid("radius must be 25 to 2000 metres")
        business = body.get("business", False)
        if not isinstance(business, bool):
            raise Invalid("business must be true or false")
        place = {"name": name,
                 "lat": _coord(body.get("lat"), 90, "lat"),
                 "lon": _coord(body.get("lon"), 180, "lon"),
                 "radius": int(radius), "business": business}
        with self.lock:
            data = self.read()
            places = [p for p in data["places"] if isinstance(p, dict)]
            pid = body.get("id")
            if pid is not None:
                if not isinstance(pid, str) or not ID_RE.match(pid):
                    raise Invalid("unknown place")
                if not any(p.get("id") == pid for p in places):
                    raise Invalid("unknown place")
                place["id"] = pid
                places = [place if p.get("id") == pid else p for p in places]
            else:
                if len(places) >= MAX_PLACES:
                    raise Invalid("too many places")
                place["id"] = "p%d" % int(time.time() * 1000)
                places.append(place)
            data["places"] = places
            self._save(data)
            return data

    def remove_place(self, body):
        pid = body.get("id")
        if not isinstance(pid, str) or not ID_RE.match(pid):
            raise Invalid("unknown place")
        with self.lock:
            data = self.read()
            data["places"] = [p for p in data["places"]
                              if isinstance(p, dict) and p.get("id") != pid]
            self._save(data)
            return data


def make_handler(store):
    """http.server handler for /api/mileage (GET) and its POST actions.
    Writes need JSON and the X-Requested-With header the viewer sends, so a
    page on another site can't change the log through a visitor's browser."""
    from http.server import BaseHTTPRequestHandler

    actions = {"/api/mileage/trip": store.mark,
               "/api/mileage/place": store.add_place,
               "/api/mileage/place/remove": store.remove_place}

    class Handler(BaseHTTPRequestHandler):
        server_version = "teslacam-web"
        sys_version = ""

        def _send(self, code, data):
            body = json.dumps(data, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split("?")[0] != "/api/mileage":
                return self._send(404, {"error": "not found"})
            self._send(200, store.read())

        def do_POST(self):
            action = actions.get(self.path.split("?")[0])
            if not action:
                return self._send(404, {"error": "not found"})
            if self.headers.get("X-Requested-With") != "teslacam-web" or \
                    not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 < length <= 8192:
                return self._send(400, {"error": "bad request"})
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise Invalid("send a JSON object")
                self._send(200, action(body))
            except Invalid as e:
                self._send(400, {"error": str(e)})
            except (ValueError, UnicodeDecodeError):
                self._send(400, {"error": "bad JSON"})
            except OSError:
                self._send(500, {"error": "couldn't save"})

        def log_message(self, fmt, *args):
            pass

    return Handler


def serve(store, port, log=None):
    """Run the API in a background thread."""
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(store))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if log:
        log("mileage API on port %d, data in %s" % (port, store.path))
    return server
