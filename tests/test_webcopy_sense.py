"""Tests for nas/webcopy/sense.py (Sense HAT data lined up with web copies)."""
import math
import os
import random
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "nas", "webcopy"))
import sense  # noqa: E402
import trips  # noqa: E402


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def forward_g(t):
    """A made-up drive: speeding up and braking at irregular moments."""
    return 0.3 * math.sin(t / 3.1) * math.sin(t / 7.3) + 0.15 * math.sin(t / 1.3)


T0 = 1767225600.0   # 2026-01-01 00:00:00 UTC


def copy_with(clip_errors, clip_len=60.0, step=0.25):
    """A web copy of len(clip_errors) clips. Each clip's file name is the
    second it started, but its footage really starts clip_errors[i] seconds
    later (as Tesla's names are truncated). Returns (timeline, telemetry)."""
    timeline, tel = [], {"t": [], "gy": [], "spd": []}
    for i, err in enumerate(clip_errors):
        named = T0 + i * clip_len
        timeline.append({"stamp": "s%d" % i, "offset": i * clip_len, "duration": clip_len,
                         "start": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(named))})
        rel = 0.0
        while rel < clip_len - 1e-6:
            tel["t"].append(round(i * clip_len + rel, 2))
            tel["gy"].append(forward_g(named + err + rel))
            tel["spd"].append(10.0)
            rel += step
    return timeline, tel


def imu_rows(t_from, t_to, hz=12.0, noise=0.02, lat_sign=1, seed=1):
    rng = random.Random(seed)
    rows, t = [], t_from
    while t < t_to:
        lon = forward_g(t) + rng.gauss(0, noise)
        lat = lat_sign * 0.2 * math.sin(t / 5.0)
        rows.append((t, lon, lat, 0.01, (0.0, 0.0, 10.0 * math.sin(t / 5.0)), (0.0, 0.0, 1.0),
                     abs(t - (t_from + 95.0)) < 0.5 / hz))
        t += 1.0 / hz
    return rows


def gps_rows(t_from, t_to, offset=0.0):
    # rx = when the Pi got each fix; offset is the Pi clock minus GPS time
    return [(t_from + i * 0.1, 40.0, -75.0, 30.0, 0.0, t_from + i * 0.1 + offset)
            for i in range(int((t_to - t_from) * 10))]


def test_lines_up_each_clip():
    errors = [0.5, 0.0, 0.95, 0.45, 0.1]
    timeline, tel = copy_with(errors)
    imu = imu_rows(T0 - 30, T0 + 330)
    found = sense.align(timeline, tel, [r[0] for r in imu], [r[1] for r in imu])
    assert found is not None
    shift, corr, clips = found
    assert corr > 0.9
    for got, want in zip(clips, errors):
        assert got == pytest.approx(want, abs=0.1)


def test_track_is_on_the_video_clock_and_keeps_marks():
    errors = [0.6, 0.6, 0.1]
    timeline, tel = copy_with(errors)
    # The Pi's clock runs 0.4 s ahead of GPS; its log is stamped with it.
    pi_ahead = 0.4
    imu = [(r[0] + pi_ahead,) + r[1:] for r in imu_rows(T0 - 30, T0 + 210)]
    cols = sense.sense_track(timeline, tel, [(gps_rows(T0 - 30, T0 + 210, pi_ahead), imu)])
    assert cols["sync"]["synced"]
    assert cols["t"] == sorted(cols["t"]) and 0 <= cols["t"][0] < 0.2
    assert cols["t"][-1] <= 180.0
    # At video time vt in clip i, the IMU shows what happened at
    # named start + error + (vt - offset).
    for k in range(0, len(cols["t"]), 97):
        vt = cols["t"][k]
        i = min(2, int(vt // 60))
        real = T0 + i * 60 + errors[i] + (vt - i * 60)
        assert cols["lg"][k] == pytest.approx(forward_g(real), abs=0.1)
    # the joystick mark 95 s into the IMU log (T0 + 65 GPS time) -> clip 1
    assert len(cols["marks"]) == 1
    assert cols["marks"][0] == pytest.approx(65 - errors[1], abs=0.15)


def test_yaw_is_turn_rate_about_up_without_bias():
    rows = [(i, 0, 0, 0, (0.0, 0.0, 3.0 + (20.0 if 40 <= i < 50 else 0.0)), (0.0, 0.0, 1.0), False)
            for i in range(100)]
    yaw = sense.yaw_rates(rows)
    assert yaw[0] == pytest.approx(0.0) and yaw[45] == pytest.approx(20.0)


def test_no_sync_without_driving_falls_back_to_clocks():
    timeline, tel = copy_with([0.0, 0.0])
    tel["spd"] = [0.0] * len(tel["spd"])      # parked: nothing to compare
    imu = imu_rows(T0 - 10, T0 + 130)
    cols = sense.sense_track(timeline, tel, [(gps_rows(T0 - 10, T0 + 130), imu)])
    assert cols is not None and not cols["sync"]["synced"]
    assert cols["t"][0] == pytest.approx(0.0, abs=0.1)


def test_overlapping_trips():
    found = sense.overlapping([
        {"id": "a", "imu": "synced", "log": "x.csv", "start_epoch": 100, "end_epoch": 200},
        {"id": "b", "log": "y.csv", "start_epoch": 100, "end_epoch": 200},
        {"id": "c", "imu": "synced", "log": "z.csv", "start_epoch": 900, "end_epoch": 950},
    ], 150, 300)
    assert [t["id"] for t in found] == ["a"]


def test_lateral_sign_from_gps_course():
    # A drive turning right (course increasing) every so often.
    rows, course = [], 0.0
    for i in range(3000):
        t = T0 + i * 0.1
        rate = 15.0 * math.sin(t / 6.0)          # deg/s, + = right
        course = (course + rate * 0.1) % 360
        rows.append((t, 40.0, -75.0, 30.0, course, None))
    right = [(T0 + i * 0.1, 0.0, -0.3 * math.sin((T0 + i * 0.1) / 6.0)) for i in range(3000)]
    assert trips.lateral_sign(rows, right) == 1                       # + left: fine
    assert trips.lateral_sign(rows, [(t, a, -b) for t, a, b in right]) == -1   # swapped


def test_zone_ok(monkeypatch, tmp_path):
    monkeypatch.setenv("TZ", "UTC")
    assert sense.zone_ok()
    monkeypatch.setenv("TZ", "Nowhere/Made_Up_City")
    assert not sense.zone_ok()


def test_bumps_are_real_jolts_biggest_first():
    t = [i / 12.0 for i in range(12 * 120)]
    vg = [0.02 * math.sin(x * 7) for x in t]
    for at, size in ((30.0, 0.5), (31.0, 0.3), (80.0, 0.35)):     # 31 s is too close to 30
        k = int(at * 12)
        vg[k - 1], vg[k], vg[k + 1] = -size * 0.6, size, -size * 0.5
    vg[int(100 * 12)] = 0.9            # one glitchy reading: no up-and-down around it
    vg[int(100 * 12) + 1] = 0.0
    tel = {"t": [x * 0.25 for x in range(480)], "spd": [13.4] * 480,
           "lat": [40.0] * 480, "lon": [-75.0] * 480}
    bumps = sense.find_bumps({"t": t, "vg": vg}, tel)
    assert [round(b["t"]) for b in bumps[:2]] == [30, 80]
    assert bumps[0]["g"] == pytest.approx(0.5, abs=0.01) and bumps[0]["mph"] == 30
    assert all(abs(b["t"] - 31) > 0.5 for b in bumps)
