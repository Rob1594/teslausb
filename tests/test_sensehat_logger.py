"""Tests for run/sensehat-logger. Run with: python3 -m pytest tests/"""
import csv
import importlib.machinery
import importlib.util
import json
import math
import os
import random
import struct
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "sensehat-logger")


@pytest.fixture
def sh(tmp_path, monkeypatch):
    for var, name in [("SENSE_LOG_DIR", "GPSLogs"), ("SENSE_STATUS_FILE", "status.json"), ("SENSE_LIVE_FILE", "live.json"),
                      ("SENSE_CALIB_FILE", "calib.json"), ("SENSE_ENV_FILE", "env.json"),
                      ("SENSE_LAST_DRIVE_FILE", "last_drive.json"),
                      ("SENSE_RUN_PEAKS_FILE", "run_peaks.json"),
                      ("SENSE_MARKS_FILE", "marks.json"), ("SENSE_SETTINGS_FILE", "settings.json"),
                      ("GPS_STATUS_FILE", "gps_status.json")]:
        monkeypatch.setenv(var, str(tmp_path / name))
    loader = importlib.machinery.SourceFileLoader("sensehat_logger", SCRIPT)
    spec = importlib.util.spec_from_loader("sensehat_logger", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod._tmp = tmp_path
    return mod


# A Pi mounted on its side and turned: sensor = R * car.
# Car frame: x forward, y left, z up.
def rot(v):
    # rotate 90 deg about car x (sensor y = car up), then 30 deg about sensor z
    x, y, z = v
    x, y, z = x, -z, y
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    return (c * x - s * y, s * x + c * y, z)


def car_to_sensor(lon, lat, vert=0.0):
    # The Sense HAT's accelerometer frame is mirrored (left-handed): flip the
    # lateral axis before the rotation, like the real chip.
    return rot((lon, -lat, 1.0 + vert))


def test_orientation_learns_mount_from_launch(sh):
    o = sh.Orientation()
    assert o.car(car_to_sensor(0.3, 0)) == (None, None, None)
    o.set_gravity(car_to_sensor(0, 0))
    lon, lat, vert = o.car(car_to_sensor(0, 0))
    assert lon is None and abs(vert) < 1e-6
    for _ in range(120):
        o.learn(car_to_sensor(0.35, 0.0), +1)
    assert o.calibrated
    lon, lat, vert = o.car(car_to_sensor(0.5, -0.2, 0.05))
    assert lon == pytest.approx(0.5, abs=1e-6)
    assert lat == pytest.approx(-0.2, abs=1e-6)
    assert vert == pytest.approx(0.05, abs=1e-6)


def test_orientation_learns_from_braking_too(sh):
    o = sh.Orientation()
    o.set_gravity(car_to_sensor(0, 0))
    for _ in range(120):
        o.learn(car_to_sensor(-0.4, 0.0), -1)
    lon, lat, _ = o.car(car_to_sensor(0.6, 0.3))
    assert lon == pytest.approx(0.6, abs=1e-6) and lat == pytest.approx(0.3, abs=1e-6)


def test_mount_moved_resets_forward_but_slope_does_not(sh):
    o = sh.Orientation()
    o.set_gravity(car_to_sensor(0, 0))
    for _ in range(120):
        o.learn(car_to_sensor(0.35, 0.0), +1)
    # parked nose-up on an 8 degree ramp: gravity tilts back in the car frame
    t = math.radians(8)
    assert o.set_gravity(rot((-math.sin(t), 0, math.cos(t)))) is False
    assert o.fwd is not None
    # Pi knocked over: gravity now along car's old forward axis
    assert o.set_gravity(rot((1.0, 0, 0))) is True
    assert o.fwd is None and not o.calibrated


def test_orientation_round_trips_through_json(sh):
    o = sh.Orientation()
    o.set_gravity(car_to_sensor(0, 0))
    for _ in range(120):
        o.learn(car_to_sensor(0.35, 0.0), +1)
    o2 = sh.Orientation(json.loads(json.dumps(o.to_dict())))
    assert o2.calibrated
    assert o2.car(car_to_sensor(0.2, 0.1))[0] == pytest.approx(0.2, abs=1e-6)


def test_still_detector(sh):
    d = sh.StillDetector()
    rng = random.Random(1)
    for _ in range(30):
        d.feed((0.01 * rng.random(), 0, 1.0), (0.5, 0.2, 0.1))
    assert d.still
    for _ in range(30):
        d.feed((0.1 * rng.random(), 0.05 * rng.random(), 1.0 + 0.1 * rng.random()), (2, 4, 1))
    assert not d.still


def test_peaks(sh):
    p = sh.Peaks()
    for lon, lat in [(0.6, 0.0), (-0.9, 0.1), (0.0, 0.8), (0.1, -0.7), (None, None)]:
        p.feed(lon, lat)
    assert p.rounded() == {"launch": 0.6, "brake": 0.9, "left": 0.8, "right": 0.7, "total": 0.91}


def test_hts221_conversion(sh):
    # H0 20 %RH at -1000, H1 80 %RH at +1000; T0 10 C at -500, T1 40 C at +500
    def le(v):
        return list(struct.pack("<h", v))
    calib = [40, 160, 80, 320 & 0xFF, 0, (320 >> 8) << 2] + le(-1000) + [0, 0] + le(1000) + le(-500) + le(500)
    hum, temp = sh.hts221_convert(calib, 0, 0)
    assert hum == pytest.approx(50.0) and temp == pytest.approx(25.0)


def test_lps25h_conversion(sh):
    raw = int(1013.25 * 4096)
    p, t = sh.lps25h_convert([raw & 0xFF, (raw >> 8) & 0xFF, raw >> 16], 480 * -20)
    assert p == pytest.approx(1013.25, abs=0.001) and t == pytest.approx(22.5)


def test_frame_layout_and_rotation(sh):
    px = sh.blank()
    px[0][1] = (31, 0, 5)
    data = sh.frame_bytes(px)
    assert len(data) == 192
    assert data[1] == 31 and data[8 + 1] == 0 and data[16 + 1] == 5
    # rotate 90 clockwise: (row 0, col 1) -> (row 1, col 7)
    data = sh.frame_bytes(px, 90)
    assert data[24 + 7] == 31 and data[1] == 0


def test_draw_number(sh):
    px = sh.draw_number(3.6, 31)
    lit = set((r, c) for r in range(8) for c in range(8) if px[r][c] != (0, 0, 0))
    assert (5, 3) in lit                                  # decimal point
    assert {(1, 0), (1, 1), (1, 2), (3, 1), (5, 2)} <= lit  # the "3"
    assert {(1, 5), (2, 5), (3, 6), (4, 7), (5, 5)} <= lit  # the "6"
    assert not any(c == 4 for _, c in lit)                 # gap column


def test_gball_moves_with_felt_force(sh):
    def ball(lon, lat):
        px = sh.draw_gball(lon, lat, 31)
        hits = [(r, c) for r in range(8) for c in range(8) if px[r][c][0] or px[r][c][1]]
        return hits[0]
    assert ball(0.0, 0.0) in [(4, 4), (3, 3), (4, 3), (3, 4)]
    assert ball(0.5, 0.0)[0] == 6      # accelerating: pushed back (down)
    assert ball(-0.5, 0.0)[0] == 2     # braking: thrown forward (up)
    assert ball(0.0, 0.5)[1] == 6      # left turn: you're pushed right
    assert ball(0.0, -0.5)[1] == 2     # right turn: pushed left


def test_joystick_mapping(sh):
    assert sh.joystick_keys(0b01000) == {"press"}
    assert sh.joystick_keys(0b00100) == {"up"}
    assert sh.joystick_keys(0b00100, rotation=90) == {"right"}
    assert sh.joystick_keys(0) == set()


def test_run_peak(sh):
    hist = [(100.0 + i * 0.04, g) for i, g in enumerate([0.0] * 10 + [0.5, 0.92, 0.88, 0.7] + [0.2] * 300)]
    run = {"start": 100.3, "times": {"0-30": 1.5, "0-60": 3.5}}
    assert sh.run_peak(hist, run) == 0.92
    assert sh.run_peak(hist, {"start": 500.0, "times": {"0-30": 1.0}}) is None


class FakeHat(object):
    def __init__(self):
        self.frames = []
        self.joy = 0

    def show(self, px, rotation=0):
        self.frames.append(px)

    def joystick(self):
        return self.joy

    def environment(self):
        return {"temp_c": 31.0, "humidity": 30.0, "pressure_hpa": 1015.0, "temp_lps_c": 33.0}


def drive_sequence(sh, logger, t0):
    """Parked 5 s, launch, cruise with bumps, brake, then parked 6 min.
    Fed at the ~24 Hz averaged rate, no GPS."""
    rng = random.Random(2)
    step = 1 / 24.0

    def feed(lon, lat, noisy, secs, yaw=0.0):
        n = int(secs * 24)
        for _ in range(n):
            a = car_to_sensor(lon, lat, (rng.random() - 0.5) * 0.15 if noisy else 0.0)
            g = (0.3, 0.2, yaw + ((rng.random() - 0.5) * 4 if noisy else 0.0))
            logger.on_averaged(a, g, feed.t)
            feed.t += step
    feed.t = t0
    feed(0, 0, False, 5)
    feed(0.45, 0, True, 3)            # launch
    feed(0.05, 0, True, 40)           # cruise
    feed(0.0, 0.6, True, 3, yaw=1.0)  # left-hand bend
    feed(-0.7, 0, True, 2)            # brake
    feed(0, 0, False, 360)            # parked
    return feed.t


def test_logger_learns_logs_and_summarises_a_drive_without_gps(sh):
    logger = sh.Logger(FakeHat())
    t0 = 1796000000.0
    for _ in range(2):
        t0 = drive_sequence(sh, logger, t0)
    assert logger.orient.calibrated
    summary = json.load(open(str(sh._tmp / "last_drive.json")))
    peaks = summary["peaks"]
    assert peaks["launch"] == pytest.approx(0.45, abs=0.1)
    assert peaks["brake"] == pytest.approx(0.7, abs=0.1)
    assert peaks["left"] == pytest.approx(0.6, abs=0.1)
    assert len(summary["gg"]) > 100
    files = sorted(os.listdir(str(sh._tmp / "GPSLogs")))
    assert len(files) == 2 and all(f.endswith("-imu.csv") for f in files)
    with open(str(sh._tmp / "GPSLogs" / files[-1])) as f:
        rows = list(csv.DictReader(f))
    assert rows and rows[0]["lon_g"] != ""


def test_logger_writes_in_the_background(sh):
    sh.BACKGROUND = sh.Background()
    try:
        logger = sh.Logger(FakeHat())
        drive_sequence(sh, logger, 1796000000.0)
        sh.BACKGROUND.wait()
    finally:
        sh.BACKGROUND = None
    files = sorted(os.listdir(str(sh._tmp / "GPSLogs")))
    assert len(files) == 1 and files[0].endswith("-imu.csv")
    with open(str(sh._tmp / "GPSLogs" / files[0])) as f:
        rows = list(csv.DictReader(f))
    assert len(rows) > 1000 and rows[0]["epoch"]


def test_logger_follows_gps_drive_name(sh):
    logger = sh.Logger(FakeHat())
    import time as _t
    logger.gps = {"time": _t.time(), "present": True, "fix": True, "logging": True,
                  "mph": 30.0, "drive": "drive-20261129-170000.csv.part"}
    logger.update_drive(_t.time())
    assert os.path.basename(logger.drive["path"]) == "drive-20261129-170000-imu.csv.part"
    logger.gps["logging"] = False
    logger.update_drive(_t.time())
    assert logger.drive is None
    assert os.listdir(str(sh._tmp / "GPSLogs")) == ["drive-20261129-170000-imu.csv"]


def test_drive_started_without_gps_takes_the_gps_name_later(sh):
    logger = sh.Logger(FakeHat())
    import time as _t
    now = _t.time()
    logger.gps = {"time": now, "present": True, "fix": True, "logging": True,
                  "mph": 30.0, "drive": None}
    logger.update_drive(now)                 # no GPS file yet: its own name
    first = logger.drive["path"]
    logger.gps["drive"] = "drive-20261205-023827.csv.part"
    logger.update_drive(now + 1)
    assert os.path.basename(logger.drive["path"]) == "drive-20261205-023827-imu.csv.part"
    assert not os.path.exists(first)
    logger.gps["logging"] = False
    logger.update_drive(now + 2)
    assert "drive-20261205-023827-imu.csv" in os.listdir(str(sh._tmp / "GPSLogs"))


def test_joystick_marks_and_modes(sh):
    hat = FakeHat()
    logger = sh.Logger(hat)
    hat.joy = 0b01000          # press
    logger.poll_joystick(100.0)
    hat.joy = 0
    logger.poll_joystick(100.1)
    hat.joy = 0b00010          # right
    logger.poll_joystick(100.2)
    hat.joy = 0
    logger.poll_joystick(100.3)
    hat.joy = 0b00100          # up
    logger.poll_joystick(100.4)
    marks = json.load(open(str(sh._tmp / "marks.json")))
    assert len(marks) == 1 and logger.mark_pending
    settings = json.load(open(str(sh._tmp / "settings.json")))
    assert settings == {"mode": "run", "brightness": 3}
    # the press flashes the display
    assert logger.render(100.2)[0][0] != (0, 0, 0)


def test_gball_target_visible_and_amber_before_calibration(sh):
    px = sh.draw_gball(None, None, 4)
    assert px[3][3][2] >= 2 and px[4][4][2] >= 2          # centre square, dimmest level
    px = sh.draw_gball(0.0, 0.5, 31, calibrated=False)
    lit = [px[r][c] for r in range(8) for c in range(8) if px[r][c][0] > 0]
    assert lit and lit[0][0] > lit[0][1] > 0                  # amber, not green


def test_live_file_before_and_after_learning(sh):
    logger = sh.Logger(FakeHat())
    t = 1796000000.0
    for i in range(30):
        logger.on_averaged(car_to_sensor(0, 0), (0.1, 0.1, 0.1), t + i / 24.0)
    logger.on_averaged(car_to_sensor(0.3, 0.0), (0.1, 0.1, 0.1), t + 2)
    logger.write_live(t + 2)
    live = json.load(open(str(sh._tmp / "live.json")))
    assert live["has_gravity"] and live["lon_g"] is None
    assert live["tilt_xy"] is not None and abs(live["total_g"] - math.sqrt(1 + 0.09)) < 0.01
    assert "pitch_deg" in live and "heading_deg" not in live
    for _ in range(120):
        logger.orient.learn(car_to_sensor(0.35, 0.0), +1)
    logger.mag = (20.0, -5.0, 40.0)
    logger.on_averaged(car_to_sensor(0.3, 0.0), (0.1, 0.1, 0.1), t + 3)
    logger.write_live(t + 3)
    live = json.load(open(str(sh._tmp / "live.json")))
    assert live["lon_g"] == pytest.approx(0.3, abs=0.01) and 0 <= live["heading_deg"] < 360


def test_web_commands(sh, monkeypatch):
    cmd = sh._tmp / "cmd.json"
    monkeypatch.setattr(sh, "CMD_FILE", str(cmd))
    logger = sh.Logger(FakeHat())
    assert logger.handle_command(1.0) is None
    cmd.write_text(json.dumps({"action": "set", "mode": "status", "brightness": 4}))
    assert logger.handle_command(1.0) == "set" and not cmd.exists()
    assert logger.settings["mode"] == "status" and logger.settings["brightness"] == 4
    cmd.write_text(json.dumps({"action": "set", "mode": "disco", "brightness": 99}))
    logger.handle_command(2.0)
    assert logger.settings == {"mode": "status", "brightness": 4}
    cmd.write_text(json.dumps({"action": "test"}))
    logger.handle_command(3.0)
    assert logger.render(4.0) != logger.render(4.6)      # pattern moves
    logger.orient.set_gravity(car_to_sensor(0, 0))
    cmd.write_text(json.dumps({"action": "reset_mount"}))
    logger.handle_command(10.0)
    assert logger.orient.up is None
    assert json.load(open(str(sh._tmp / "calib.json")))["up"] is None


def test_serve_waits_quietly_without_a_hat(sh, monkeypatch):
    def no_hat():
        raise OSError("[Errno 2] No such file or directory: '/dev/i2c-1'")
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "time", lambda: clock[0])
    naps = []

    def nap(s):
        naps.append(s)
        clock[0] += s
    problem = sh.serve(make_hat=no_hat, sleep=nap, forever=False)
    assert problem.startswith("no Sense HAT found")
    status = json.load(open(str(sh._tmp / "status.json")))
    assert status["present"] is False and "i2c-1" in status["error"]
    assert sum(naps) == 30.0 and max(naps) <= 5.0


def test_serve_backs_off_and_finds_the_hat_later(sh, monkeypatch):
    attempts = []

    class Gone(Exception):
        pass

    class Hat(object):
        def init_imu(self):
            raise OSError("LSM9DS1 not found at 0x6a")

    def make_hat():
        attempts.append(time.time())
        if len(attempts) == 3:
            raise Gone()
        return Hat()

    clock = [1000.0]
    monkeypatch.setattr(sh.time, "time", lambda: clock[0])
    naps = []

    def nap(s):
        naps.append(s)
        clock[0] += s
    with pytest.raises(Gone):
        sh.serve(make_hat=make_hat, sleep=nap)
    # waited 30 s, then 60 s, between the three tries
    assert attempts == [1000.0, 1030.0, 1090.0]


def test_run_peak_uses_the_pi_clock(sh):
    """GPS run times are GPS time; g history is Pi time. start_rx bridges
    them even when the Pi clock is seconds out."""
    history = [(2000.0 + i * 0.05, 0.1) for i in range(400)]
    history[100] = (history[100][0], 0.85)          # the launch, Pi time 2005.0
    run = {"start": 1990.0, "start_rx": 2004.5, "times": {"0-60": 3.5}}
    assert sh.run_peak(history, run) == 0.85
    assert sh.run_peak(history, {"start": 1990.0, "times": {"0-60": 3.5}}) is None
