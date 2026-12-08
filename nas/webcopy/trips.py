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

import bisect
import calendar
import csv
import glob
import json
import math
import os
import re
import threading
import time

TRIPS_VERSION = 7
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
    """[(epoch, lat, lon, mph, course, rx)] for rows with a fix, in time
    order. epoch is GPS time; rx is the Pi's clock when the fix arrived
    (None in logs from before gps-logger wrote it)."""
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
            rows.append((epoch, lat, lon, max(0.0, mph), _float(row.get("course")),
                         _float(row.get("rx"))))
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
    # keep a few seconds of standstill before pulling away: a launch is timed
    # from it
    moving = first
    while first > 0 and rows[moving][0] - rows[first - 1][0] <= 3.0:
        first -= 1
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
    for epoch, lat, lon, mph, course in (r[:5] for r in rows):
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


# ---------------------------------------------------------------- g-forces
#
# The Sense HAT logger writes drive-<same stamp>-imu.csv next to the GPS log:
# ~24 rows a second, stamped with the Pi's clock, with lon_g (+ speeding up,
# - braking) and lat_g (+ turning left) once it has learned how it's mounted.

IMU_SMOOTH = 6             # samples (~0.25 s) averaged against bumps
LAUNCH_G = 0.08            # forward g that marks the car starting to move


def read_imu(path):
    """[(pi_time, lon_g, lat_g)], or [] if there's no usable IMU log."""
    out = []
    try:
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                t = _float(row.get("epoch"))
                lon, lat = _float(row.get("lon_g")), _float(row.get("lat_g"))
                if t is not None and lon is not None and lat is not None:
                    out.append((t, lon, lat))
    except (OSError, csv.Error):
        return []
    out.sort(key=lambda r: r[0])
    return out


def smooth_imu(imu, n=IMU_SMOOTH):
    if len(imu) < n:
        return list(imu)
    out = []
    lon_sum = sum(r[1] for r in imu[:n])
    lat_sum = sum(r[2] for r in imu[:n])
    for i in range(n - 1, len(imu)):
        if i >= n:
            lon_sum += imu[i][1] - imu[i - n][1]
            lat_sum += imu[i][2] - imu[i - n][2]
        mid = imu[i - n // 2][0]
        out.append((mid, lon_sum / n, lat_sum / n))
    return out


def pi_offset(rows):
    """Pi clock minus GPS time, from the rx column (median); None without."""
    d = sorted(r[5] - r[0] for r in rows if len(r) > 5 and r[5] is not None)
    return d[len(d) // 2] if d else None


def imu_in_gps_time(imu, offset):
    off = offset or 0.0
    return [(t - off, lon, lat) for t, lon, lat in imu]


def refine_shift(rows, imu, span=0.6, step=0.01):
    """Seconds to subtract from IMU times so its forward g lines up with the
    change in GPS speed. Corrects what the rx offset can't see: the delay
    between a GPS fix and its arrival, and the receiver's own speed lag
    (aligning to the speed signal makes launch timing consistent with it).
    0 if the drive has too little braking or acceleration to tell."""
    acc = []
    for a, b in zip(rows, rows[1:]):
        dt = b[0] - a[0]
        if 0.05 <= dt <= 0.2 and max(a[3], b[3]) >= IDLE_MPH:
            acc.append(((a[0] + b[0]) / 2.0, (b[3] - a[3]) * MPS_PER_MPH / 9.80665 / dt))
    # smooth GPS accel over ~0.5 s
    sm = []
    for i in range(2, len(acc) - 2):
        if acc[i + 2][0] - acc[i - 2][0] <= 0.6:
            sm.append((acc[i][0], sum(v for _, v in acc[i - 2:i + 3]) / 5.0))
    strong = [x for x in sm if abs(x[1]) >= 0.1]
    if len(strong) < 30 or len(imu) < 100:
        return 0.0
    times = [r[0] for r in imu]

    def imu_at(t):
        lo, hi = 0, len(times) - 1
        if t <= times[0] or t >= times[-1]:
            return None
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if times[mid] <= t:
                lo = mid
            else:
                hi = mid
        if times[hi] - times[lo] > 0.2:
            return None
        f = (t - times[lo]) / (times[hi] - times[lo])
        return imu[lo][1] + f * (imu[hi][1] - imu[lo][1])
    best, best_c = 0.0, -1.0
    k = -int(round(span / step))
    while k <= int(round(span / step)):
        shift = k * step
        pairs = [(v, imu_at(t + shift)) for t, v in strong]
        pairs = [(x, y) for x, y in pairs if y is not None]
        if len(pairs) >= 30:
            n = float(len(pairs))
            mx = sum(x for x, _ in pairs) / n
            my = sum(y for _, y in pairs) / n
            sxy = sum((x - mx) * (y - my) for x, y in pairs)
            sxx = sum((x - mx) ** 2 for x, _ in pairs)
            syy = sum((y - my) ** 2 for _, y in pairs)
            c = sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else -1.0
            if c > best_c:
                best, best_c = shift, c
        k += 1
    return best if best_c >= 0.6 else 0.0


def lateral_sign(rows, imu):
    """-1 if this log's lat_g is + for right turns, else 1.

    Sense HAT logs from before the logger's fix for the mirrored
    accelerometer axes have left and right swapped. The GPS course says which
    way the car was turning, so check against it rather than trusting dates.
    imu: smoothed, in GPS time."""
    turns = []
    for a, b in zip(rows[::10], rows[10::10]):   # ~1 s apart
        dt = b[0] - a[0]
        if 0.5 <= dt <= 2.0 and min(a[3], b[3]) >= DRIVE_MPH \
                and a[4] is not None and b[4] is not None:
            turns.append(((a[0] + b[0]) / 2.0, ((b[4] - a[4] + 540.0) % 360.0 - 180.0) / dt))
    if len(turns) < 60 or len(imu) < 100:
        return 1
    times = [r[0] for r in imu]
    pairs = []
    for t, rate in turns:
        i = bisect.bisect_left(times, t)
        if 0 < i < len(times) and times[i] - times[i - 1] <= 0.3:
            pairs.append((rate, imu[i][2]))   # rate: + clockwise (right turn)
    if len(pairs) < 60:
        return 1
    n = float(len(pairs))
    mx = sum(a for a, _ in pairs) / n
    my = sum(b for _, b in pairs) / n
    sxy = sum((a - mx) * (b - my) for a, b in pairs)
    sxx = sum((a - mx) ** 2 for a, _ in pairs)
    syy = sum((b - my) ** 2 for _, b in pairs)
    if sxx <= 0 or syy <= 0:
        return 1
    return -1 if sxy / math.sqrt(sxx * syy) > 0.2 else 1


def add_g_columns(cols, t0, imu, step=STEP):
    """Per route sample, the strongest forward/back (lg) and sideways (cg)
    g in that second. imu is smoothed and in GPS time."""
    lg, cg = {}, {}
    for t, lon, lat in imu:
        slot = int(math.floor((t - t0) / step))
        if slot < 0:
            continue
        if abs(lon) > abs(lg.get(slot, 0.0)):
            lg[slot] = lon
        if abs(lat) > abs(cg.get(slot, 0.0)):
            cg[slot] = lat
    cols["lg"] = []
    cols["cg"] = []
    for t in cols["t"]:
        slot = int(round(t / step))
        cols["lg"].append(round(lg[slot], 3) if slot in lg else None)
        cols["cg"].append(round(cg[slot], 3) if slot in cg else None)


def _nearest(rows, t):
    lo, hi = 0, len(rows) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if rows[mid][0] < t:
            lo = mid + 1
        else:
            hi = mid
    if lo > 0 and abs(rows[lo - 1][0] - t) < abs(rows[lo][0] - t):
        lo -= 1
    return rows[lo]


def g_moments(rows, imu):
    """Peak g figures and where they happened (imu smoothed, GPS time)."""
    t0, t1 = rows[0][0], rows[-1][0]
    inside = [r for r in imu if t0 <= r[0] <= t1]
    if len(inside) < 50:
        return None

    def moment(r, value):
        g = _nearest(rows, r[0])
        return {"t": round(r[0] - t0, 1), "g": round(value, 2),
                "pos": [round(g[1], 5), round(g[2], 5)], "mph": round(g[3])}
    accel = max(inside, key=lambda r: r[1])
    brake = min(inside, key=lambda r: r[1])
    corner = max(inside, key=lambda r: abs(r[2]))
    return {
        "max_accel_g": round(max(0.0, accel[1]), 2),
        "max_brake_g": round(max(0.0, -brake[1]), 2),
        "max_lat_g": round(abs(corner[2]), 2),
        "moments": {"accel": moment(accel, accel[1]),
                    "brake": moment(brake, -brake[1]),
                    "corner": dict(moment(corner, abs(corner[2])),
                                   side="left" if corner[2] > 0 else "right")},
    }


# ---------------------------------------------------------------- performance
#
# From the 10 Hz GPS speed: 0-30/60/100 mph, the quarter mile, and 60-0 stops.
# With an IMU log the launch is timed from the moment the car starts moving
# (the accelerometer sees it within ~40 ms) rather than from the last GPS
# fix at a standstill, which can be up to a tenth of a second early.

STILL_MPH = 0.5
LIFT_MPH = 3.0
RUN_SECS = 30.0           # like gps-logger's RUN_MAX_SECS
BRISK_0_30 = 5.0         # slower than this from a stop is just pulling away
FIRM_STOP_SECS = 7.0      # a slower 60-0 is rolling up to a light (< ~0.4 g)
QUARTER_M = 402.336
ROLLOUT_M = 0.3048         # drag strips start the clock after the first foot
TARGETS = (30, 60, 100)
# No road car changes speed faster than this; a bigger jump between two fixes
# is a GPS glitch (a dropout to 0 mph and back), and the run is thrown out.
MAX_STEP_G = 1.6


def _step_g(a, b):
    dt = b[0] - a[0]
    return abs(b[3] - a[3]) * MPS_PER_MPH / 9.80665 / dt if dt > 0 else 0.0


def _cross(a, b, target):
    """Time at which speed crosses target between rows a and b."""
    if b[3] == a[3]:
        return b[0]
    return a[0] + (target - a[3]) / (b[3] - a[3]) * (b[0] - a[0])


def _launch_start(rows, i_still, raw):
    """GPS-time start of a launch: where the unsmoothed IMU first pulls
    forward for good near the last standstill fix, or that fix itself."""
    t_still = rows[i_still][0]
    if raw:
        window = [r for r in raw if t_still - 1.5 <= r[0] <= t_still + 2.0]
        for k in range(1, len(window) - 4):
            if all(window[k + j][1] >= LAUNCH_G for j in range(5)):
                # halfway between the last sample before the pull and the first in it
                return (window[k - 1][0] + window[k][0]) / 2.0, "imu"
    return t_still, "gps"


GAP_SECS = 0.5      # a launch ends at a gap this long in the fixes
STALL_SECS = 1.0    # no 0-X times once the speed stopped climbing this long


def launches(rows, imu=None, raw=None):
    out = []
    i = 0
    n = len(rows)
    while i < n - 1:
        if rows[i][3] >= STILL_MPH or rows[i + 1][3] < STILL_MPH:
            i += 1
            continue
        # rows[i] is the last standstill fix before moving off
        t0, timing = _launch_start(rows, i, raw)
        times, peak, dist = {}, 0.0, 0.0
        peak_at = t0
        stalled = False
        quarter = rollout = None
        glitch = False
        j = i + 1
        while j < n:
            a, b = rows[j - 1], rows[j]
            dt = b[0] - a[0]
            if dt <= 0 or dt > GAP_SECS:
                break                       # missing fixes: no guessing across
            if _step_g(a, b) > MAX_STEP_G:
                glitch = True
                break
            step = (a[3] + b[3]) / 2.0 * MPS_PER_MPH * dt
            if rollout is None and dist + step >= ROLLOUT_M:
                rollout = a[0] + (ROLLOUT_M - dist) / step * dt if step else b[0]
            if quarter is None and dist + step >= QUARTER_M:
                at = a[0] + (QUARTER_M - dist) / step * dt if step else b[0]
                quarter = {"secs": round(at - t0, 2), "mph": round(b[3], 1)}
            dist += step
            if peak >= 3.0 and b[0] - peak_at > STALL_SECS:
                stalled = True              # eased off: later targets aren't one pull
            for target in TARGETS:
                key = "0-%d" % target
                if key not in times and a[3] < target <= b[3] and not stalled:
                    times[key] = round(_cross(a, b, target) - t0, 2)
            if b[3] > peak + 0.2:
                peak_at = b[0]
            peak = max(peak, b[3])
            if b[3] < peak - LIFT_MPH or b[0] - t0 > RUN_SECS:
                break
            j += 1
        if "0-30" in times and times["0-30"] <= BRISK_0_30 and not glitch:
            run = {"t": round(t0 - rows[0][0], 1), "times": times,
                   "peak_mph": round(peak, 1), "timing": timing}
            if "0-60" in times and rollout is not None:
                run["rollout_0_60"] = round(times["0-60"] - (rollout - t0), 2)
            if quarter:
                run["quarter"] = quarter
            if imu:
                pull = [r[1] for r in imu if t0 <= r[0] <= t0 + times.get("0-60", times["0-30"])]
                if pull:
                    run["peak_g"] = round(max(pull), 2)
            out.append(run)
        i = max(j, i + 1)
    return out


def stops(rows, imu=None, from_mph=60):
    """Stops from at least from_mph to a standstill without easing off the
    brake: time and distance from crossing from_mph."""
    out = []
    n = len(rows)
    i = 1
    while i < n:
        a, b = rows[i - 1], rows[i]
        if not (a[3] >= from_mph > b[3]) or _step_g(a, b) > MAX_STEP_G:
            i += 1
            continue
        t_start = _cross(a, b, from_mph)
        dist = (from_mph + b[3]) / 2.0 * MPS_PER_MPH * (b[0] - t_start)
        low = b[3]
        j = i + 1
        done = None
        while j < n:
            p, q = rows[j - 1], rows[j]
            dt = q[0] - p[0]
            if dt <= 0 or dt > 1.0 or q[3] > low + 1.0 or q[0] - t_start > 20.0 \
                    or _step_g(p, q) > MAX_STEP_G:
                break
            if q[3] < STILL_MPH:
                t_end = _cross(p, q, STILL_MPH) if p[3] > STILL_MPH else q[0]
                dist += (p[3] + STILL_MPH) / 2.0 * MPS_PER_MPH * (t_end - p[0])
                done = t_end
                break
            dist += (p[3] + q[3]) / 2.0 * MPS_PER_MPH * dt
            low = min(low, q[3])
            j += 1
        if done is not None and done - t_start <= FIRM_STOP_SECS:
            stop = {"t": round(t_start - rows[0][0], 1), "from_mph": from_mph,
                    "secs": round(done - t_start, 2), "feet": round(dist / 0.3048)}
            if imu:
                pull = [r[1] for r in imu if t_start <= r[0] <= done]
                if pull:
                    stop["peak_g"] = round(-min(pull), 2)
            out.append(stop)
        i = max(j, i + 1)
    return out


IMU_NAME_SLACK = 120   # s between a GPS log's name and its IMU log's


def imu_path(path):
    """The Sense HAT log for a GPS log: drive-<stamp>-imu.csv with the same
    stamp, or failing that one started within IMU_NAME_SLACK seconds of it
    (the two loggers can start a drive's files a little apart)."""
    same = path[:-len(".csv")] + "-imu.csv"
    if os.path.exists(same):
        return same
    m = re.match(r"^drive-(\d{8}-\d{6})\.csv$", os.path.basename(path))
    if not m:
        return same
    try:
        mine = calendar.timegm(time.strptime(m.group(1), "%Y%m%d-%H%M%S"))
    except ValueError:
        return same
    best = None
    for cand in glob.glob(os.path.join(os.path.dirname(path), "drive-*-imu.csv")):
        c = re.match(r"^drive-(\d{8}-\d{6})-imu\.csv$", os.path.basename(cand))
        if not c:
            continue
        gap = abs(calendar.timegm(time.strptime(c.group(1), "%Y%m%d-%H%M%S")) - mine)
        if gap <= IMU_NAME_SLACK and (best is None or gap < best[0]):
            best = (gap, cand)
    return best[1] if best else same


def _signature(path):
    st = os.stat(path)
    sig = "%d:%d:%d" % (st.st_size, int(st.st_mtime), TRIPS_VERSION)
    imu = imu_path(path)
    if os.path.exists(imu):
        st = os.stat(imu)
        sig += ":imu%d:%d" % (st.st_size, int(st.st_mtime))
    return sig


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
        imu = read_imu(imu_path(path))
        g = raw = None
        if imu:
            offset = pi_offset(rows)
            raw = imu_in_gps_time(imu, offset)
            g = smooth_imu(raw)
            shift = refine_shift(rows, g)
            side = lateral_sign(rows, g)
            if shift or side < 0:
                raw = [(t - shift, lon, lat * side) for t, lon, lat in raw]
                g = [(t - shift, lon, lat * side) for t, lon, lat in g]
            moments = g_moments(rows, g)
            if moments:
                add_g_columns(cols, rows[0][0], g)
                info.update(moments)
                info["imu"] = "synced" if offset is not None else "approximate"
                info["imu_shift"] = round(shift, 2)
            else:
                g = raw = None
        found = launches(rows, g, raw)
        if found:
            # the quickest few: every green light is a "launch" too
            found.sort(key=lambda r: r["times"].get("0-60", 99) + r["times"]["0-30"] / 100.0)
            info["launches"] = found[:5]
        braking = stops(rows, g)
        if braking:
            info["stops"] = sorted(braking, key=lambda r: r["feet"])[:5]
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


def make_handler(store, clips=None):
    """http.server handler for /api/mileage (GET) and its POST actions, and
    (with clips, a clips.ClipMaker) the share-clip API: GET /api/clips,
    GET /api/clip/<job>, POST /api/clip.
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
            path = self.path.split("?")[0]
            if clips is not None and path == "/api/clips":
                return self._send(200, clips.listing())
            if clips is not None and path.startswith("/api/clip/"):
                try:
                    return self._send(200, clips.status(path[len("/api/clip/"):]))
                except ValueError as e:
                    return self._send(404, {"error": str(e)})
            if path != "/api/mileage":
                return self._send(404, {"error": "not found"})
            self._send(200, store.read())

        def do_POST(self):
            path = self.path.split("?")[0]
            action = actions.get(path)
            if clips is not None and path == "/api/clip":
                action = clips.request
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
            except ValueError as e:
                if type(e).__name__ == "Invalid":     # clips.Invalid
                    return self._send(400, {"error": str(e)})
                self._send(400, {"error": "bad JSON"})
            except OSError:
                self._send(500, {"error": "couldn't save"})

        def log_message(self, fmt, *args):
            pass

    return Handler


def serve(store, port, log=None, clips=None):
    """Run the API in a background thread."""
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(store, clips))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if log:
        log("mileage API on port %d, data in %s" % (port, store.path))
    return server
