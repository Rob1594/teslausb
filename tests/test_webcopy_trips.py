import http.client
import json
import math
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "nas", "webcopy"))
import trips  # noqa: E402

FIELDS = "time_utc,epoch,lat,lon,mph,course,alt_m,sats,hdop,fix"
# Made-up place; one degree of latitude is ~111 km.
LAT0, LON0 = 40.0, -75.0


def write_log(path, rows):
    with open(path, "w") as f:
        f.write(FIELDS + "\n")
        for epoch, lat, lon, mph in rows:
            f.write("x,%.2f,%.7f,%.7f,%.2f,90.0,10,9,0.9,1\n" % (epoch, lat, lon, mph))


def drive(t0, seconds, mph, hz=10, idle_tail=0, start_lat=LAT0):
    """Straight north at a steady speed, then `idle_tail` seconds stopped."""
    rows = []
    lat = start_lat
    step = 1.0 / hz
    for i in range(int(seconds * hz)):
        lat += mph * trips.MPS_PER_MPH * step / 111195.0
        rows.append((t0 + i * step, lat, LON0, mph))
    end = rows[-1][0]
    for i in range(int(idle_tail * hz)):
        rows.append((end + (i + 1) * step, lat + 0.000003 * (i % 3), LON0, 0.2))
    return rows


def test_read_log_skips_rows_without_fix(tmp_path):
    p = tmp_path / "drive-20260102-100000.csv"
    p.write_text(FIELDS + "\n"
                 "x,100.0,40.0,-75.0,10,90,1,9,1,1\n"
                 "x,100.1,0,0,10,90,1,0,99,0\n"
                 "x,bad,40.0,-75.0,10,90,1,9,1,1\n"
                 "x,99.9,40.0,-75.0,8,90,1,9,1,1\n")
    rows = trips.read_log(str(p))
    assert [r[0] for r in rows] == [99.9, 100.0]


def test_trim_idle_drops_the_five_minute_tail():
    rows = drive(1000.0, 60, 30, idle_tail=300)
    kept = trips.trim_idle(rows)
    assert kept[-1][0] - rows[0][0] < 71
    assert trips.trim_idle([(0, LAT0, LON0, 0.5, None)]) == []


def test_distance_ignores_jitter_and_jumps():
    rows = [(r[0], r[1], r[2], r[3], None) for r in drive(0.0, 120, 30, hz=10)]
    expected = 30 * trips.MPS_PER_MPH * 120
    assert abs(trips.measure(rows) - expected) / expected < 0.01
    still = [(i * 0.1, LAT0 + (i % 2) * 0.00003, LON0, 0.2, None) for i in range(600)]
    assert trips.measure(still) == 0.0
    jump = rows[:10] + [(rows[10][0], rows[10][1] + 1.0, LON0, 30.0, None)] + rows[11:20]
    assert trips.measure(jump) < 30 * trips.MPS_PER_MPH * 3


def test_resample_one_sample_a_second():
    rows = [(r[0], r[1], r[2], r[3], 90.0) for r in drive(500.0, 10, 20, hz=10)]
    cols = trips.resample(rows)
    assert cols["t"] == [float(i) for i in range(10)]
    assert abs(cols["spd"][0] - 20 * trips.MPS_PER_MPH) < 0.01


class FakeGeocoder(object):
    def place(self, lat, lon):
        return "North" if lat > LAT0 + 0.01 else "South"


def test_scan_builds_trips_and_dedupes(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    for d in ("GPSLogs", "Spare/GPSLogs"):
        (src / d).mkdir(parents=True)
    # A 2-minute drive at 45 mph from the car Pi, the same drive from a spare
    # Pi at 1 Hz, a separate drive, and a driveway shuffle.
    write_log(str(src / "GPSLogs" / "drive-20260102-100000.csv"),
              drive(1767348000.0, 120, 45, idle_tail=300))
    write_log(str(src / "Spare/GPSLogs" / "drive-20260102-100001.csv"),
              drive(1767348001.0, 118, 45, hz=1))
    write_log(str(src / "GPSLogs" / "drive-20260102-120000.csv"),
              drive(1767355200.0, 60, 30))
    write_log(str(src / "GPSLogs" / "drive-20260102-130000.csv"),
              drive(1767358800.0, 5, 6))
    (src / "GPSLogs" / "drive-20260102-140000.csv.part").write_text(FIELDS + "\n")
    (src / "GPSLogs" / "drive-20260102-100000-imu.csv").write_text("epoch\n")
    idx = trips.TripIndex(str(src), ["GPSLogs", "Spare/GPSLogs"], str(out), FakeGeocoder())
    found = idx.scan()
    assert [t["id"] for t in found] == ["gps-20260102-120000", "gps-20260102-100000"]
    first = found[1]
    assert abs(first["distance_m"] - 45 * trips.MPS_PER_MPH * 120) < 30
    assert first["duration"] < 131 and first["city"] == "South" and first["end_city"] == "North"
    assert "launches" not in first and "imu" not in first   # rolling start, no IMU log
    track = json.loads((out / "trips" / "gps-20260102-100000.json").read_text())
    assert len(track["t"]) == len(track["lat"]) and track["t"][0] == 0.0
    index = json.loads((out / "trips.json").read_text())
    assert [t["id"] for t in index["trips"]] == [t["id"] for t in found]
    # Unchanged logs are read from the cache on the next scan.
    idx.geocoder = None
    again = idx.scan()
    assert again[1]["city"] == "South"


def test_mileage_store_marks_and_places(tmp_path):
    store = trips.MileageStore(str(tmp_path / "data" / "mileage.json"))
    data = store.mark({"id": "gps-20260102-100000", "business": True,
                       "purpose": "  Client   visit "})
    assert data["trips"]["gps-20260102-100000"] == {"business": True, "purpose": "Client visit"}
    data = store.mark({"id": "gps-20260102-100000", "business": None, "purpose": ""})
    assert "gps-20260102-100000" not in data["trips"]
    data = store.add_place({"name": "Office", "lat": LAT0, "lon": LON0, "business": True})
    pid = data["places"][0]["id"]
    data = store.add_place({"id": pid, "name": "Main office", "lat": LAT0, "lon": LON0,
                            "radius": 300})
    assert data["places"][0]["name"] == "Main office" and data["places"][0]["radius"] == 300
    assert store.remove_place({"id": pid})["places"] == []
    for bad in ({"id": "../x"}, {"id": "a", "business": "yes"},
                {"id": "a", "purpose": "x" * 201}):
        with pytest.raises(trips.Invalid):
            store.mark(bad)
    for bad in ({"name": "", "lat": 1, "lon": 1}, {"name": "A", "lat": 91, "lon": 1},
                {"name": "A", "lat": 1, "lon": 1, "radius": 5},
                {"name": "A", "lat": True, "lon": 1}, {"id": "nope", "name": "A", "lat": 1, "lon": 1}):
        with pytest.raises(trips.Invalid):
            store.add_place(bad)


def test_api_needs_json_and_header(tmp_path):
    store = trips.MileageStore(str(tmp_path / "mileage.json"))
    server = trips.serve(store, 0)
    port = server.server_address[1]
    try:
        def call(method, path, body=None, headers=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            data = json.loads(r.read().decode())
            c.close()
            return r.status, data
        good = {"Content-Type": "application/json", "X-Requested-With": "teslacam-web"}
        body = json.dumps({"id": "gps-1", "business": True})
        assert call("POST", "/api/mileage/trip", body,
                    {"Content-Type": "application/json"})[0] == 403
        assert call("POST", "/api/mileage/trip", body,
                    {"Content-Type": "text/plain", "X-Requested-With": "teslacam-web"})[0] == 403
        status, data = call("POST", "/api/mileage/trip", body, good)
        assert status == 200 and data["trips"]["gps-1"]["business"] is True
        assert call("POST", "/api/mileage/trip", "[1]", good)[0] == 400
        assert call("POST", "/api/mileage/trip", "{", good)[0] == 400
        assert call("POST", "/api/nope", body, good)[0] == 404
        status, data = call("GET", "/api/mileage")
        assert status == 200 and "gps-1" in data["trips"]
    finally:
        server.shutdown()


def test_indoor_drift_is_not_a_trip(tmp_path):
    """A Pi on a desk: speed readings around 5 mph, wandering ~100 m over
    half an hour. It adds up to real-looking distance but isn't a drive."""
    import random
    rnd = random.Random(7)
    rows, lat, lon = [], LAT0, LON0
    for i in range(18000):
        mph = 2.0 + 3.5 * abs(math.sin(i / 37.0)) + rnd.random()
        lat = LAT0 + 0.0004 * math.sin(i / 900.0) + rnd.uniform(-2e-6, 2e-6)
        lon = LON0 + 0.0005 * math.cos(i / 1300.0)
        rows.append((1767348000.0 + i * 0.1, lat, lon, mph))
    src, out = tmp_path / "src", tmp_path / "out"
    (src / "GPSLogs").mkdir(parents=True)
    write_log(str(src / "GPSLogs" / "drive-20260102-100000.csv"), rows)
    idx = trips.TripIndex(str(src), ["GPSLogs"], str(out))
    assert idx.scan() == []
    cache = json.loads((out / ".work" / "trips-cache.json").read_text())
    assert cache["gps-20260102-100000"]["skip"] == "GPS drift, not a drive"


G = 9.80665
ACCEL = 20.0                       # mph per second, ~0.91 g


def perf_drive(tmp_path, offset=0.8, with_imu=True, with_rx=True):
    """Standstill, a hard launch to 120 mph, cruise, a hard stop. GPS at
    10 Hz; IMU at 24 Hz stamped with a Pi clock `offset` s ahead of GPS."""
    t0 = 1767348000.0
    move = t0 + 3.05               # pulls away between two GPS fixes
    top, cruise = 120.0, 10.0
    t_top = move + top / ACCEL
    t_brake = t_top + cruise
    t_stopped = t_brake + top / ACCEL

    def mph_at(t):
        if t < move:
            return 0.0
        if t < t_top:
            return (t - move) * ACCEL
        if t < t_brake:
            return top
        return max(0.0, top - (t - t_brake) * ACCEL)

    def g_at(t):
        if move <= t < t_top:
            return ACCEL * 0.44704 / G
        if t_brake <= t < t_stopped:
            return -ACCEL * 0.44704 / G
        return 0.0
    gps = ["time_utc,epoch,lat,lon,mph,course,alt_m,sats,hdop,fix" + (",rx" if with_rx else "")]
    lat = LAT0
    t = t0
    while t < t_stopped + 20:
        mph = mph_at(t)
        lat += mph * 0.44704 * 0.1 / 111195.0
        line = "x,%.2f,%.7f,%.7f,%.3f,0,10,9,0.9,1" % (t, lat, LON0, mph)
        if with_rx:
            line += ",%.3f" % (t + offset + 0.05)
        gps.append(line)
        t += 0.1
    src = tmp_path / "src" / "GPSLogs"
    src.mkdir(parents=True)
    (src / "drive-20260102-100000.csv").write_text("\n".join(gps) + "\n")
    if with_imu:
        imu = ["epoch,ax,ay,az,gx,gy,gz,lon_g,lat_g,vert_g,mark"]
        t = t0
        while t < t_stopped + 20:
            corner = 0.4 if t_top + 2 <= t < t_top + 4 else 0.0
            imu.append("%.3f,0,0,1,0,0,0,%.3f,%.3f,0," % (t + offset, g_at(t), corner))
            t += 1 / 24.0
        (src / "drive-20260102-100000-imu.csv").write_text("\n".join(imu) + "\n")
    idx = trips.TripIndex(str(tmp_path / "src"), ["GPSLogs"], str(tmp_path / "out"))
    found = idx.scan()
    assert len(found) == 1
    return found[0], json.loads((tmp_path / "out" / "trips" / (found[0]["id"] + ".json")).read_text())


def test_launch_timed_from_the_accelerometer(tmp_path):
    trip, track = perf_drive(tmp_path)
    assert trip["imu"] == "synced"
    run = trip["launches"][0]
    assert run["timing"] == "imu"
    # 60 mph at 20 mph/s is 3.00 s after pulling away
    assert run["times"]["0-60"] == pytest.approx(3.0, abs=0.06)
    assert run["times"]["0-30"] == pytest.approx(1.5, abs=0.06)
    assert run["times"]["0-100"] == pytest.approx(5.0, abs=0.06)
    # the first foot takes sqrt(2 * 0.3048 / 8.94) = 0.26 s
    assert run["rollout_0_60"] == pytest.approx(3.0 - 0.261, abs=0.07)
    assert run["peak_g"] == pytest.approx(0.91, abs=0.02)


def test_launch_without_imu_uses_last_standstill_fix(tmp_path):
    trip, _ = perf_drive(tmp_path, with_imu=False)
    run = trip["launches"][0]
    assert run["timing"] == "gps"
    # the clock starts at the last 0 mph fix, 0.05 s before pulling away
    assert run["times"]["0-60"] == pytest.approx(3.05, abs=0.03)


def test_quarter_mile_and_trap_speed(tmp_path):
    # Constant 20 mph/s to 120 mph (6 s, 160.9 m), then 120 mph cruise:
    # the remaining 241.4 m at 53.6 m/s take 4.50 s more.
    trip, _ = perf_drive(tmp_path)
    q = trip["launches"][0]["quarter"]
    assert q["secs"] == pytest.approx(10.5, abs=0.08)
    assert q["mph"] == pytest.approx(120, abs=0.5)


def test_sixty_to_zero(tmp_path):
    trip, _ = perf_drive(tmp_path)
    stop = trip["stops"][0]
    # 60 mph = 26.82 m/s at 8.94 m/s^2: 3.0 s and 40.2 m (132 ft)
    assert stop["secs"] == pytest.approx(3.0, abs=0.08)
    assert stop["feet"] == pytest.approx(132, abs=3)
    assert stop["peak_g"] == pytest.approx(0.91, abs=0.02)


def test_g_columns_and_moments(tmp_path):
    trip, track = perf_drive(tmp_path)
    assert trip["max_accel_g"] == pytest.approx(0.91, abs=0.02)
    assert trip["max_brake_g"] == pytest.approx(0.91, abs=0.02)
    assert trip["max_lat_g"] == pytest.approx(0.4, abs=0.02)
    corner = trip["moments"]["corner"]
    assert corner["side"] == "left" and corner["mph"] == 120
    assert len(track["lg"]) == len(track["t"])
    assert max(v for v in track["lg"] if v is not None) == pytest.approx(0.91, abs=0.02)
    assert min(v for v in track["lg"] if v is not None) == pytest.approx(-0.91, abs=0.02)


def test_imu_without_rx_is_marked_approximate(tmp_path):
    trip, _ = perf_drive(tmp_path, offset=0.0, with_rx=False)
    assert trip["imu"] == "approximate"


def test_gps_dropouts_are_not_launches_or_stops():
    """Speed falling to 0 for one fix and back is a glitch, not a 0.05 s
    0-30 or a 4 ft stop from 60."""
    rows = []
    t = 1000.0
    for i in range(300):
        mph = 0.0 if i in (100, 101, 200) else 65.0
        rows.append((t + i * 0.1, LAT0, LON0, mph, None, None))
    assert trips.launches(rows) == []
    assert trips.stops(rows) == []


def test_coasting_to_a_light_is_not_a_stop():
    rows = [(1000.0 + i * 0.1, LAT0, LON0, max(0.0, 65.0 - i * 0.04), None, None)
            for i in range(1800)]          # 65 to 0 over ~16 s
    assert trips.stops(rows) == []


def test_imu_log_found_when_its_name_is_a_little_later(tmp_path):
    gps = tmp_path / "drive-20261205-023827.csv"
    gps.write_text("x")
    late = tmp_path / "drive-20261205-023848-imu.csv"
    late.write_text("x")
    (tmp_path / "drive-20261205-030000-imu.csv").write_text("x")    # another drive
    assert trips.imu_path(str(gps)) == str(late)
    same = tmp_path / "drive-20261205-023827-imu.csv"
    same.write_text("x")
    assert trips.imu_path(str(gps)) == str(same)
    assert trips.imu_path(str(tmp_path / "drive-20261205-050000.csv")).endswith("050000-imu.csv")


def test_launch_with_a_cruise_in_the_middle_is_no_0_60(tmp_path):
    # 0-44 mph at 20 mph/s, 3 s at 44, then on to 65: a 0-30, but no 0-60.
    t, mph, rows = 0.0, 0.0, []
    for _ in range(20):
        rows.append((t, 40.0, -74.0, 0.0, 0.0, t)); t += 0.1
    while mph < 44:
        mph = min(44.0, mph + 2.0); rows.append((t, 40.0, -74.0, mph, 0.0, t)); t += 0.1
    for _ in range(30):
        rows.append((t, 40.0, -74.0, 44.0, 0.0, t)); t += 0.1
    while mph < 65:
        mph = min(65.0, mph + 1.0); rows.append((t, 40.0, -74.0, mph, 0.0, t)); t += 0.1
    runs = trips.launches(rows)
    assert len(runs) == 1
    assert "0-30" in runs[0]["times"] and "0-60" not in runs[0]["times"]
