"""Tests for run/gps-logger. Run with: python3 -m pytest tests/"""
import csv
import importlib.machinery
import importlib.util
import json
import os
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "gps-logger")


@pytest.fixture
def gl(tmp_path, monkeypatch):
    monkeypatch.setenv("GPS_LOG_DIR", str(tmp_path / "GPSLogs"))
    monkeypatch.setenv("GPS_STATUS_FILE", str(tmp_path / "status.json"))
    monkeypatch.setenv("GPS_RUNS_FILE", str(tmp_path / "runs.json"))
    loader = importlib.machinery.SourceFileLoader("gps_logger", SCRIPT)
    spec = importlib.util.spec_from_loader("gps_logger", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod._tmp = tmp_path
    return mod


def nmea(gl, body):
    return gl.pmtk(body).strip()


def test_pmtk_checksums_match_datasheet(gl):
    # Values from the MediaTek PMTK command reference
    assert gl.pmtk("PMTK220,100") == "$PMTK220,100*2F\r\n"
    assert gl.pmtk("PMTK251,115200") == "$PMTK251,115200*1F\r\n"


def test_parse_rmc_with_fix(gl):
    line = nmea(gl, "GNRMC,173012.200,A,4051.1234,N,07410.5678,W,52.13,87.5,291126,,,A")
    msg = gl.parse_sentence(line)
    assert msg["type"] == "RMC" and msg["valid"]
    assert msg["lat"] == pytest.approx(40.852057, abs=1e-6)
    assert msg["lon"] == pytest.approx(-74.176130, abs=1e-6)
    assert msg["knots"] == 52.13
    assert gl.iso_utc(msg["epoch"]) == "2026-11-29T17:30:12.200Z"


def test_parse_rejects_bad_checksum_and_no_date(gl):
    good = nmea(gl, "GNRMC,173012.200,A,4051.1234,N,07410.5678,W,0.0,0.0,291126,,,A")
    assert gl.parse_sentence(good[:-2] + "00") is None
    # Cold start: module reports 1980 until it has the almanac
    cold = gl.parse_sentence("$GNRMC,235959.094,V,,,,,0.00,0.00,050180,,,N*53")
    assert cold["type"] == "RMC" and not cold["valid"] and cold["epoch"] is None


def test_parse_gga(gl):
    msg = gl.parse_sentence(nmea(gl, "GNGGA,173012.200,4051.1234,N,07410.5678,W,1,09,0.92,61.3,M,-34.2,M,,"))
    assert msg == {"type": "GGA", "time": "173012.200", "quality": 1,
                   "sats": 9, "hdop": 0.92, "alt_m": 61.3}


def launch(start=1000.0, rate=10, accel_mph_per_s=17.0, top=110.0, still_secs=2.0):
    """Standstill, then constant acceleration to `top`, then hold speed."""
    t, out = start, []
    step = 1.0 / rate
    for _ in range(int(still_secs * rate)):
        out.append((t, 0.1))
        t += step
    mph = 0.0
    while mph < top:
        mph = min(top, mph + accel_mph_per_s * step)
        out.append((t, mph))
        t += step
    for _ in range(rate * 2):
        out.append((t, top))
        t += step
    return out


def feed_all(detector, samples):
    done = []
    for epoch, mph in samples:
        r = detector.feed(epoch, mph)
        if r:
            done.append(r)
    r = detector.flush()
    if r:
        done.append(r)
    return done


def test_run_times_are_interpolated(gl):
    runs = feed_all(gl.RunDetector(), launch(accel_mph_per_s=17.0))
    assert len(runs) == 1
    times = runs[0]["times"]
    # 60/17 = 3.53 s from the last standstill fix
    assert times["0-60"] == pytest.approx(60 / 17.0, abs=0.06)
    assert times["0-30"] == pytest.approx(30 / 17.0, abs=0.06)
    assert times["0-100"] == pytest.approx(100 / 17.0, abs=0.06)


def test_run_without_reaching_60_keeps_partial_times(gl):
    samples = launch(top=45.0)
    # then lift off
    t = samples[-1][0]
    samples += [(t + 0.1 * i, 45.0 - i) for i in range(1, 10)]
    runs = feed_all(gl.RunDetector(), samples)
    assert len(runs) == 1
    assert "0-30" in runs[0]["times"] and "0-60" not in runs[0]["times"]
    assert runs[0]["peak_mph"] == 45.0


def test_creeping_is_not_a_run(gl):
    samples = [(1000 + i * 0.1, 0.1) for i in range(20)]
    samples += [(1002 + i * 0.1, min(8.0, i * 0.5)) for i in range(60)]
    samples += [(1008 + i * 0.1, 0.1) for i in range(10)]
    assert feed_all(gl.RunDetector(), samples) == []


def test_rolling_start_is_not_timed(gl):
    samples = [(1000 + i * 0.1, 20 + i * 1.5) for i in range(40)]
    assert feed_all(gl.RunDetector(), samples) == []


def test_two_launches_after_stopping(gl):
    first = launch(start=1000.0, top=65.0)
    t = first[-1][0] + 0.1
    brake = [(t + i * 0.1, max(0.0, 65.0 - i * 3.0)) for i in range(30)]
    second = launch(start=brake[-1][0] + 0.1, top=65.0, accel_mph_per_s=20.0)
    runs = feed_all(gl.RunDetector(), first + brake + second)
    assert len(runs) == 2
    assert runs[1]["times"]["0-60"] < runs[0]["times"]["0-60"]


def test_easing_off_mid_run_ends_it(gl):
    # Launch to 44 mph, cruise 3 s, then speed up again to 61: not a 0-60.
    samples = launch(top=44.0)[:-15]
    t = samples[-1][0]
    samples += [(t + 0.1 * i, 44.0) for i in range(1, 30)]
    t = samples[-1][0]
    samples += [(t + 0.1 * i, min(61.0, 44.0 + i * 0.8)) for i in range(1, 40)]
    runs = feed_all(gl.RunDetector(), samples)
    assert len(runs) == 1
    assert "0-30" in runs[0]["times"] and "0-60" not in runs[0]["times"]


def test_no_time_across_missing_fixes(gl):
    samples = [s for s in launch(accel_mph_per_s=15.0) if not (1004.0 < s[0] < 1012.0)]
    runs = feed_all(gl.RunDetector(), samples)
    assert len(runs) == 1
    assert "0-30" in runs[0]["times"] and "0-60" not in runs[0]["times"]


def test_creeping_up_to_the_line_restarts_the_clock(gl):
    samples = [(1000 + i * 0.1, 0.1) for i in range(20)]               # stopped
    samples += [(1002 + i * 0.1, 0.6 + i * 0.05) for i in range(20)]   # creep 2 s
    t, mph = samples[-1]
    while mph < 65:
        t += 0.1
        mph += 2.0                                                      # 20 mph/s
        samples.append((t, mph))
    runs = feed_all(gl.RunDetector(), samples)
    assert len(runs) == 1
    # timed from the last creeping fix (1.55 mph), not from the first movement
    assert runs[0]["times"]["0-60"] == pytest.approx((60 - 1.55) / 20.0, abs=0.12)


def row(gl, epoch, mph, lat=40.0, lon=-74.0):
    return {"time_utc": gl.iso_utc(epoch), "epoch": "%.2f" % epoch, "lat": lat,
            "lon": lon, "mph": mph, "course": 0.0, "alt_m": "", "sats": "",
            "hdop": "", "fix": ""}


def test_drive_log_opens_on_movement_and_closes_after_stop(gl):
    log_dir = str(gl._tmp / "GPSLogs")
    drive = gl.DriveLog(log_dir)
    start = 1796000000.0
    drive.feed(row(gl, start, 1.0))
    assert not drive.active
    drive.feed(row(gl, start + 1, 6.0))
    assert not drive.active                    # could still be GPS drift
    drive.feed(row(gl, start + 2, 12.0))
    assert drive.active and drive.path.endswith(".csv.part")
    drive.add_run({"times": {"0-60": 4.1}})
    for i in range(400):                       # parked for 400 s at 1 Hz
        drive.feed(row(gl, start + 2 + i, 0.0))
    assert not drive.active
    files = sorted(os.listdir(log_dir))
    assert len(files) == 2
    csv_name = [f for f in files if f.endswith(".csv")][0]
    assert csv_name.startswith("drive-") and not csv_name.endswith(".part")
    with open(os.path.join(log_dir, csv_name)) as f:
        rows = list(csv.DictReader(f))
    # The log starts at the standstill before the car pulled away.
    assert [r["mph"] for r in rows[:3]] == ["1.0", "6.0", "12.0"] and len(rows) > 300
    runs = json.load(open(os.path.join(log_dir, csv_name[:-4] + "-runs.json")))
    assert runs[0]["times"]["0-60"] == 4.1


def test_drive_log_writes_in_the_background_without_waiting(gl, monkeypatch):
    log_dir = str(gl._tmp / "GPSLogs")
    drive = gl.DriveLog(log_dir, background=True)
    gate = __import__("threading").Event()
    real_row = drive.io.row

    def slow_row(r):            # the SD card stalls...
        gate.wait(5)
        real_row(r)
    monkeypatch.setattr(drive.io, "row", slow_row)
    start = 1796000000.0
    t0 = time.time()
    for i, mph in enumerate([1.0, 6.0, 12.0] + [30.0] * 50 + [0.0] * 400):
        drive.feed(row(gl, start + i, mph))     # ...but feeding doesn't wait
    assert time.time() - t0 < 1.0
    assert not drive.active
    gate.set()
    drive.io.wait()
    files = sorted(os.listdir(log_dir))
    assert len(files) == 1 and files[0].endswith(".csv")
    with open(os.path.join(log_dir, files[0])) as f:
        assert len(list(csv.DictReader(f))) > 300      # through the stop that ended it


def test_leftover_part_files_are_finished(gl):
    log_dir = gl._tmp / "GPSLogs"
    log_dir.mkdir()
    (log_dir / "drive-20261129-170000.csv.part").write_text("time_utc\n")
    gl.finish_leftovers(str(log_dir))
    assert os.listdir(str(log_dir)) == ["drive-20261129-170000.csv"]


def test_record_run_keeps_last_50(gl):
    for i in range(60):
        gl.record_run({"start": i, "times": {"0-60": 4.0}}, "/x/drive-a.csv.part")
    runs = json.load(open(str(gl._tmp / "runs.json")))
    assert len(runs) == 50 and runs[-1]["start"] == 59
    assert runs[0]["drive"] == "drive-a.csv"


def test_analyze_matches_live_detection(gl):
    path = str(gl._tmp / "drive-test.csv")
    with open(path, "w") as f:
        w = csv.DictWriter(f, fieldnames=gl.CSV_FIELDS)
        w.writeheader()
        for epoch, mph in launch(start=1796000000.0):
            w.writerow(row(gl, epoch, mph))
    runs = gl.analyze([path])
    assert len(runs) == 1 and runs[0]["drive"] == "drive-test.csv"
    assert runs[0]["times"]["0-60"] == pytest.approx(60 / 17.0, abs=0.06)


def test_candidate_devices(gl, monkeypatch):
    present = {"/dev/serial/by-id/usb-Silicon_Labs_GPS-if00-port0", "/dev/serial0"}
    monkeypatch.setattr(gl.glob, "glob", lambda pat: sorted(p for p in present if p.startswith(pat.rstrip("*"))))
    monkeypatch.setattr(gl.os.path, "exists", lambda p: p in present)
    assert gl.candidate_devices("auto") == ["/dev/serial/by-id/usb-Silicon_Labs_GPS-if00-port0", "/dev/serial0"]
    assert gl.candidate_devices("usb") == ["/dev/serial/by-id/usb-Silicon_Labs_GPS-if00-port0"]
    assert gl.candidate_devices("/dev/ttyAMA0") == ["/dev/ttyAMA0"]
    present.discard("/dev/serial/by-id/usb-Silicon_Labs_GPS-if00-port0")
    assert gl.candidate_devices("auto") == ["/dev/serial0"]


def test_parse_gsv_gsa_and_antenna(gl):
    gsv = gl.parse_sentence(nmea(gl, "GPGSV,2,1,07,01,40,083,46,02,17,308,41,12,07,344,39,14,22,228,"))
    assert gsv["type"] == "GSV" and gsv["system"] == "GPS" and gsv["in_view"] == 7
    assert gsv["sats"][0] == {"prn": 1, "elev": 40, "az": 83, "snr": 46}
    assert gsv["sats"][3]["snr"] is None             # in view, not tracked yet
    gsa = gl.parse_sentence(nmea(gl, "GPGSA,A,3,01,02,12,,,,,,,,,,1.8,1.0,1.5"))
    assert gsa["used"] == [1, 2, 12] and gsa["mode"] == 3
    assert gl.parse_sentence("$PGTOP,11,3*6F")["antenna"] == "external"


def test_sky_view_groups_multi_part_gsv(gl):
    sky = gl.SkyView()
    for body in ["GPGSV,2,1,05,01,40,083,46,02,17,308,41,12,07,344,39,14,22,228,30",
                 "GPGSV,2,2,05,25,60,120,44",
                 "GLGSV,1,1,02,70,30,045,35,71,10,200,",
                 "GPGSA,A,3,01,25,,,,,,,,,,,1.8,1.0,1.5"]:
        sky.feed(gl.parse_sentence(nmea(gl, body)), now=100.0)
    sky.feed(gl.parse_sentence("$PGTOP,11,2*6E"), now=100.0)
    snap = sky.snapshot(101.0, {"fix": True, "hdop": 1.0, "sats": 2}, 10)
    assert len(snap["sats"]) == 7 and snap["antenna"] == "internal"
    assert snap["sats"][0]["prn"] == 1 and snap["sats"][0]["used"]
    assert [s["system"] for s in snap["sats"]].count("GLONASS") == 2
    # stale groups drop out
    assert sky.snapshot(200.0, {"fix": False, "hdop": None, "sats": 0}, 10)["sats"] == []


def test_parked_gps_drift_opens_no_drive(gl):
    """A Pi indoors: speed readings of 5-7 mph that never go anywhere."""
    drive = gl.DriveLog(str(gl._tmp / "GPSLogs"))
    start = 1796000000.0
    for i in range(36000):                     # an hour at 10 Hz
        mph = 6.5 if (i // 40) % 5 == 0 else 1.5
        wobble = 0.0002 * ((i // 300) % 3)     # ~20 m of wander
        drive.feed(row(gl, start + i * 0.1, mph, 40.0 + wobble, -74.0 + wobble))
    assert not drive.active
    assert not os.path.isdir(str(gl._tmp / "GPSLogs")) or not os.listdir(str(gl._tmp / "GPSLogs"))
    assert len(drive.pending) <= 601           # the buffer stays bounded


def test_slow_drive_opens_once_it_gets_somewhere(gl):
    """Creeping out of a car park under 10 mph still counts after 100 m."""
    drive = gl.DriveLog(str(gl._tmp / "GPSLogs"))
    start = 1796000000.0
    drive.feed(row(gl, start, 0.0))
    lat = 40.0
    for i in range(1, 200):
        lat += 7.0 * 0.44704 / 111195.0        # 7 mph north, 1 Hz
        drive.feed(row(gl, start + i, 7.0, lat))
        if drive.active:
            break
    # 100 m at 7 mph is about 32 s
    assert drive.active and 28 <= i <= 36
    drive.close()
    name = [f for f in os.listdir(str(gl._tmp / "GPSLogs")) if f.endswith(".csv")][0]
    with open(os.path.join(str(gl._tmp / "GPSLogs"), name)) as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["mph"] == "0.0" and len(rows) == i + 1


def test_median(gl):
    assert gl.median([]) == 0.0
    assert gl.median([3, 1, 2]) == 2
    assert gl.median([4, 1, 2, 3]) == 2.5


def test_drive_log_keeps_rx_and_first_row(gl):
    drive = gl.DriveLog(str(gl._tmp / "GPSLogs"))
    start = 1796000000.0
    for i, mph in enumerate([0.0, 12.0, 15.0]):
        r = row(gl, start + i, mph)
        r["rx"] = "%.3f" % (start + i + 0.8)
        drive.feed(r)
    assert drive.active and float(drive.first["rx"]) == pytest.approx(start + 0.8)
    path = drive.path
    drive.close()
    with open(path[:-len(".part")]) as f:
        rows = list(csv.DictReader(f))
    assert "rx" in rows[0] and rows[0]["rx"] == "%.3f" % (start + 0.8)


def test_position_jump_without_speed_opens_no_drive(gl):
    """Indoors with a poor fix the position can jump ~700 m while the speed
    reads under 5 mph: not a drive."""
    drive = gl.DriveLog(str(gl._tmp / "GPSLogs"))
    start = 1796000000.0
    for i in range(6000):                      # ten minutes at 10 Hz
        mph = 5.2 if i % 50 == 0 else 0.4
        lat = 40.0 + (0.0066 if 3000 <= i < 3100 else 0.0)   # a 730 m jump
        drive.feed(row(gl, start + i * 0.1, mph, lat))
    assert not drive.active
