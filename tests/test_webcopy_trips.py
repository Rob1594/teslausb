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
    (src / "GPSLogs" / "drive-20260102-100000-runs.json").write_text(
        json.dumps([{"start": 1767348001.0, "times": {"0-30": 3.1}, "peak_mph": 45}]))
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
    assert first["runs"][0]["times"] == {"0-30": 3.1}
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
