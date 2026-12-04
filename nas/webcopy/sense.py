"""Sense HAT readings lined up with a web copy's video.

The Pi's Sense HAT logger writes drive-<stamp>-imu.csv next to each GPS log
(about 12 rows a second, Pi clock). For a web copy of a drive, this picks the
IMU samples recorded during the footage and writes them on the video's own
time axis (sense.json), so the viewer can chart them under the video.

Lining up the clocks: the Pi log is converted to GPS time (trips.pi_offset).
Tesla names each clip after the second it starts, and the frames inside are
spread evenly over the clip, so each minute of footage can be off by up to a
second. Tesla's own accelerometer is in the clip telemetry, so the forward g
of both sensors is cross-correlated: once for the whole copy, then per clip
(around that), which puts each clip within about a tenth of a second.
"""

import bisect
import csv
import math
import os
import time

import trips as trips_mod

SENSE_VERSION = 3
GRID = 0.05            # s, resolution of the alignment search
SMOOTH = 0.3           # s, moving average applied before correlating
COARSE_SPAN = 8.0      # s, whole-copy search either side of the clocks
PIECE_SPAN = 1.2       # s, per-clip search either side of the whole-copy shift
MIN_CORR = 0.6
MIN_PAIRS = 80
BUMP_WINDOW = 0.25     # s either side: a bump is up-and-down within this
BUMP_MIN = 0.4         # g, peak to peak, to count as a bump
BUMP_APART = 10.0      # s between listed bumps
BUMPS_KEPT = 10


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def read_imu_rows(path):
    """[(pi_time, lon_g, lat_g, vert_g, gyro(x,y,z), accel(x,y,z), mark)]"""
    out = []
    try:
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                t = _f(row.get("epoch"))
                lon, lat = _f(row.get("lon_g")), _f(row.get("lat_g"))
                if t is None or lon is None or lat is None:
                    continue
                acc = tuple(_f(row.get(k)) or 0.0 for k in ("ax", "ay", "az"))
                gyro = tuple(_f(row.get(k)) or 0.0 for k in ("gx", "gy", "gz"))
                out.append((t, lon, lat, _f(row.get("vert_g")) or 0.0, gyro, acc,
                            bool((row.get("mark") or "").strip())))
    except (OSError, csv.Error):
        return []
    out.sort(key=lambda r: r[0])
    return out


def yaw_rates(rows):
    """Turn rate about the car's vertical axis, deg/s, + = turning left
    (checked against GPS heading).
    Up is the average of the accelerometer over the drive (gravity), and the
    gyro's own bias (its median, since a car mostly goes straight) is removed."""
    if not rows:
        return []
    sx = sum(r[5][0] for r in rows)
    sy = sum(r[5][1] for r in rows)
    sz = sum(r[5][2] for r in rows)
    n = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
    up = (sx / n, sy / n, sz / n)
    yaw = [r[4][0] * up[0] + r[4][1] * up[1] + r[4][2] * up[2] for r in rows]
    med = sorted(yaw)[len(yaw) // 2]
    return [y - med for y in yaw]


def zone_ok():
    """False when TZ names a zone the system has no data for: the C library
    then quietly uses UTC and every clip would be hours off."""
    tz = os.environ.get("TZ", "")
    if not tz or tz.startswith(":") or tz.upper() in ("UTC", "GMT", "UTC0") or "/" not in tz:
        return True
    return os.path.exists(os.path.join("/usr/share/zoneinfo", tz))


def local_epoch(text):
    """'2026-12-03T17:54:30' in the server's time zone (TZ) -> epoch."""
    return time.mktime(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))


class Grid(object):
    """A signal resampled every GRID seconds (None in gaps), smoothed."""

    def __init__(self, times, values, smooth=SMOOTH, max_gap=0.4):
        self.t0 = times[0] if times else 0.0
        count = int((times[-1] - self.t0) / GRID) + 1 if times else 0
        raw = [None] * count
        j = 0
        for k in range(count):
            t = self.t0 + k * GRID
            while j + 1 < len(times) and times[j + 1] <= t:
                j += 1
            if j + 1 < len(times) and times[j] <= t and times[j + 1] - times[j] <= max_gap:
                f = (t - times[j]) / (times[j + 1] - times[j])
                raw[k] = values[j] + f * (values[j + 1] - values[j])
        half = max(0, int(round(smooth / GRID / 2)))
        self.v = []
        for k in range(count):
            win = [x for x in raw[max(0, k - half):k + half + 1] if x is not None]
            self.v.append(sum(win) / len(win) if raw[k] is not None and win else None)

    def at(self, t):
        k = int(round((t - self.t0) / GRID))
        return self.v[k] if 0 <= k < len(self.v) else None


def _corr(pairs):
    n = float(len(pairs))
    if n < MIN_PAIRS:
        return None
    mx = sum(a for a, _ in pairs) / n
    my = sum(b for _, b in pairs) / n
    sxy = sum((a - mx) * (b - my) for a, b in pairs)
    sxx = sum((a - mx) ** 2 for a, _ in pairs)
    syy = sum((b - my) ** 2 for _, b in pairs)
    if sxx <= 1e-9 or syy <= 1e-9:
        return None
    return sxy / math.sqrt(sxx * syy)


def best_shift(samples, grid, lo, hi, step=GRID):
    """samples: [(epoch by the video's clock, Tesla forward g)]. The shift s
    (seconds) that makes grid.at(epoch + s) match best, and its correlation."""
    best = (None, None)
    k = int(math.floor(lo / step))
    while k * step <= hi + 1e-9:
        s = k * step
        pairs = []
        for e, g in samples:
            v = grid.at(e + s)
            if v is not None:
                pairs.append((g, v))
        c = _corr(pairs)
        if c is not None and (best[1] is None or c > best[1]):
            best = (s, c)
        k += 1
    return best


def _tesla_samples(timeline, tel):
    """Per clip: [(epoch, forward g)] while moving, from telemetry.json."""
    out = []
    t, gy, spd = tel.get("t") or [], tel.get("gy") or [], tel.get("spd") or []
    i = 0
    for piece in timeline:
        start = local_epoch(piece["start"])
        end = piece["offset"] + piece["duration"]
        rows = []
        while i < len(t) and t[i] < end:
            if t[i] >= piece["offset"] and spd[i] > 0.5:
                rows.append((start + t[i] - piece["offset"], gy[i]))
            i += 1
        out.append(rows)
    return out


def align(timeline, tel, imu_t, imu_lon):
    """(whole-copy shift, its correlation, [per-clip shift]) where a shift is
    seconds to add to the video's clock to get the IMU's (GPS) time. None if
    the sensors can't be lined up (too little driving to compare)."""
    per = _tesla_samples(timeline, tel)
    every = [x for rows in per for x in rows]
    if len(every) < MIN_PAIRS or len(imu_t) < MIN_PAIRS:
        return None
    grid = Grid(imu_t, imu_lon)
    coarse, c = best_shift(every[::2], grid, -COARSE_SPAN, COARSE_SPAN, step=0.2)
    if coarse is None or c < MIN_CORR - 0.1:
        return None
    shift, c = best_shift(every, grid, coarse - 0.3, coarse + 0.3)
    if shift is None or c < MIN_CORR:
        return None
    pieces = []
    for rows in per:
        s = None
        if len(rows) >= MIN_PAIRS and _spread([g for _, g in rows]) >= 0.03:
            ps, pc = best_shift(rows, grid, shift - PIECE_SPAN, shift + PIECE_SPAN)
            if ps is not None and pc >= MIN_CORR:
                s = ps
        pieces.append(s)
    return shift, c, _fill(pieces, shift)


def _spread(values):
    if len(values) < 2:
        return 0.0
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / len(values))


def _fill(shifts, default):
    """Clips that couldn't be lined up on their own take their neighbours'
    shift (the nearer one), else the whole-copy shift."""
    out = list(shifts)
    for i, s in enumerate(shifts):
        if s is not None:
            continue
        near = None
        for d in range(1, len(shifts)):
            for j in (i - d, i + d):
                if 0 <= j < len(shifts) and shifts[j] is not None:
                    near = shifts[j]
                    break
            if near is not None:
                break
        out[i] = default if near is None else near
    return [round(s, 2) for s in out]


def sense_track(timeline, tel, sources):
    """Columns for sense.json, or None.

    sources: [(gps_rows, imu_rows)] for the Pi logs that overlap the copy
    (trips.read_log rows and read_imu_rows)."""
    imu = []
    for rows, imu_rows in sources:
        off = trips_mod.pi_offset(rows) or 0.0
        yaw = yaw_rates(imu_rows)
        # older logs have left and right swapped (see trips.lateral_sign)
        side = trips_mod.lateral_sign(rows, trips_mod.smooth_imu(
            [(r[0] - off, r[1], r[2]) for r in imu_rows]))
        for r, y in zip(imu_rows, yaw):
            imu.append((r[0] - off, r[1], r[2] * side, r[3], y, r[6]))
    if not imu or not timeline:
        return None
    imu.sort(key=lambda r: r[0])
    found = align(timeline, tel, [r[0] for r in imu], [r[1] for r in imu])
    synced = found is not None
    shift, corr, shifts = found if synced else (0.0, None, [0.0] * len(timeline))
    cols = {"t": [], "lg": [], "cg": [], "vg": [], "yaw": []}
    marks = []
    times = [r[0] for r in imu]
    for piece, s in zip(timeline, shifts):
        start = local_epoch(piece["start"]) + s
        end = start + piece["duration"]
        k = bisect.bisect_left(times, start)
        while k < len(imu) and imu[k][0] < end:
            r = imu[k]
            vt = round(piece["offset"] + r[0] - start, 2)
            cols["t"].append(vt)
            cols["lg"].append(round(r[1], 3))
            cols["cg"].append(round(r[2], 3))
            cols["vg"].append(round(r[3], 3))
            cols["yaw"].append(round(r[4], 1))
            if r[5]:
                marks.append(vt)
            k += 1
    if len(cols["t"]) < MIN_PAIRS:
        return None
    cols["marks"] = marks
    cols["bumps"] = find_bumps(cols, tel)
    cols["sync"] = {"synced": synced, "shift": round(shift, 2),
                    "corr": None if corr is None else round(corr, 2),
                    "clips": shifts}
    return cols


def find_bumps(cols, tel=None):
    """The biggest jolts in the drive: [{t, g, mph, lat, lon}], biggest
    first. Ranked by the vertical g's swing (peak to peak) within half a
    second, which a real bump has and a single glitchy reading doesn't;
    g is the largest vertical g in that window."""
    t, vg = cols["t"], cols["vg"]
    swing = []
    lo = hi = 0
    for i in range(len(t)):
        while t[lo] < t[i] - BUMP_WINDOW:
            lo += 1
        while hi + 1 < len(t) and t[hi + 1] <= t[i] + BUMP_WINDOW:
            hi += 1
        if hi - lo >= 2:
            win = vg[lo:hi + 1]
            mid = sorted(win)[len(win) // 2]
            # a jolt moves at least two readings; one wild reading is a glitch
            if sum(1 for v in win if abs(v - mid) > 0.12) >= 2:
                swing.append((max(win) - min(win), i, max(abs(v) for v in win)))
    swing.sort(reverse=True)
    picked = []
    for size, i, peak in swing:
        if size < BUMP_MIN or len(picked) >= BUMPS_KEPT:
            break
        if all(abs(t[i] - t[j]) >= BUMP_APART for _, j, _ in picked):
            picked.append((size, i, peak))
    out = []
    for size, i, peak in picked:
        b = {"t": t[i], "g": round(peak, 2), "swing": round(size, 2)}
        if tel and tel.get("t"):
            k = bisect.bisect_left(tel["t"], t[i])
            k = min(k, len(tel["t"]) - 1)
            if abs(tel["t"][k] - t[i]) <= 1.0:
                b["mph"] = round(tel["spd"][k] * 2.23694)
                if tel.get("lat") and tel["lat"][k] is not None:
                    b["lat"], b["lon"] = tel["lat"][k], tel["lon"][k]
        out.append(b)
    return out


def overlapping(trips, start, end):
    """Trips (trips.json entries) with an IMU log overlapping [start, end]."""
    return [t for t in trips
            if t.get("imu") and t.get("log")
            and t.get("start_epoch", 0) - 120 < end and t.get("end_epoch", 0) + 120 > start]


def copy_span(timeline):
    if not timeline:
        return None
    first, last = timeline[0], timeline[-1]
    return local_epoch(first["start"]), local_epoch(last["start"]) + last["duration"]
