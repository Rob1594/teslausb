"""Tests for run/teslausb-stats. Run with: python3 -m pytest tests/"""
import importlib.machinery
import importlib.util
import json
import os
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "teslausb-stats")


@pytest.fixture
def ts(tmp_path, monkeypatch):
    monkeypatch.setenv("TESLAUSB_ARCHIVE_STATUS", str(tmp_path / "status.json"))
    monkeypatch.setenv("TESLAUSB_ARCHIVE_LAST", str(tmp_path / "last.json"))
    monkeypatch.setenv("TESLAUSB_RSYNC_LOG", str(tmp_path / "rsynclog"))
    monkeypatch.setenv("TESLAUSB_CLIPS_ROOT", str(tmp_path / "TeslaCam"))
    monkeypatch.setenv("TESLAUSB_BACKINGFILES", str(tmp_path / "backingfiles"))
    loader = importlib.machinery.SourceFileLoader("teslausb_stats", SCRIPT)
    spec = importlib.util.spec_from_loader("teslausb_stats", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod._tmp = tmp_path
    return mod


@pytest.mark.parametrize("text,expected", [
    ("1,234,567", 1234567), ("21.76M", int(21.76 * 1024 ** 2)),
    ("1.5G", int(1.5 * 1024 ** 3)), ("512", 512), ("10.00MB", 10 * 1024 ** 2), ("junk", None)])
def test_parse_size(ts, text, expected):
    assert ts.parse_size(text) == expected


# Real output from `rsync -avhRL --info=progress2` (progress updates are
# separated by carriage returns, file names by newlines).
RSYNC_LOG = (
    "building file list ... done\n"
    "SavedClips/2026-11-28_15-50-17/2026-11-28_15-40-19-back.mp4\n"
    "          3.00M   4%   10.07MB/s    0:00:05\r"
    "         21.76M  36%   10.00MB/s    0:00:03  \r"
    "         60.00M 100%   10.07MB/s    0:00:05 (xfr#1, to-chk=0/3)\n")


def test_rsync_progress_takes_latest_line(ts):
    (ts._tmp / "rsynclog").write_text(RSYNC_LOG)
    p = ts.rsync_progress(str(ts._tmp / "rsynclog"))
    assert p["percent"] == 100 and p["files_done"] == 1


def test_rsync_progress_midway(ts):
    (ts._tmp / "rsynclog").write_text(RSYNC_LOG.rsplit("\r", 1)[0])
    p = ts.rsync_progress(str(ts._tmp / "rsynclog"))
    assert p["percent"] == 36 and p["files_done"] is None


def test_rsync_progress_keeps_last_file_count(ts):
    log = RSYNC_LOG + "next.mp4\n         70.00M  52%   9.00MB/s    0:00:04  \r"
    (ts._tmp / "rsynclog").write_text(log)
    p = ts.rsync_progress(str(ts._tmp / "rsynclog"))
    assert p["percent"] == 52 and p["files_done"] == 1


def test_archive_info_eta(ts):
    now = time.time()
    status = {"state": "archiving", "since": int(now - 100), "files_total": 276,
              "events_total": 6, "bytes_total": 1000 * 1024 ** 2}
    (ts._tmp / "status.json").write_text(json.dumps(status))
    (ts._tmp / "rsynclog").write_text(
        "         250.00M  25%   2.50MB/s    0:05:00 (xfr#69, to-chk=207/276)\r")
    info = ts.archive_info(now)
    assert info["percent"] == 25 and info["files_done"] == 69
    assert info["bytes_done"] == 250 * 1024 ** 2
    # 250 MB in 100 s -> 2.5 MB/s average; 750 MB left -> 300 s
    assert 295 <= info["eta_seconds"] <= 305


def test_archive_info_ignores_stale_rsync_log(ts):
    (ts._tmp / "rsynclog").write_text("  60.00M 100%  10MB/s  0:00:05 (xfr#9, to-chk=0/9)\n")
    old = time.time() - 3600
    os.utime(str(ts._tmp / "rsynclog"), (old, old))
    (ts._tmp / "status.json").write_text(json.dumps(
        {"state": "archiving", "since": int(time.time()), "files_total": 5, "bytes_total": 10}))
    info = ts.archive_info()
    assert info["percent"] == 0 and info["files_done"] == 0


def test_archive_info_idle_includes_last_run(ts):
    (ts._tmp / "status.json").write_text(json.dumps({"state": "home_idle", "since": 1}))
    (ts._tmp / "last.json").write_text(json.dumps(
        {"finished": 2, "seconds": 107, "files_total": 9, "files_archived": 9, "success": True}))
    info = ts.archive_info()
    assert info["state"] == "home_idle" and info["last"]["files_archived"] == 9


def test_clip_stats_counts_and_skips_dangling(ts, tmp_path):
    snap = tmp_path / "snap"
    (snap).mkdir()
    (snap / "a.mp4").write_bytes(b"x" * 1000)
    (snap / "b.mp4").write_bytes(b"x" * 500)
    saved = tmp_path / "TeslaCam" / "SavedClips" / "2026-11-28_10-00-00"
    enc = tmp_path / "TeslaCam" / "EncryptedClips" / "SentryClips" / "2026-11-28_13-40-31"
    recent = tmp_path / "TeslaCam" / "RecentClips" / "2026-11-28"
    for d in (saved, enc, recent):
        d.mkdir(parents=True)
    os.symlink(str(snap / "a.mp4"), str(saved / "a.mp4"))
    os.symlink(str(snap / "b.mp4"), str(enc / "b.mp4"))
    os.symlink(str(snap / "a.mp4"), str(recent / "a.mp4"))
    os.symlink(str(snap / "gone.mp4"), str(recent / "gone.mp4"))
    res = ts.clip_stats(cache=str(tmp_path / "cache.json"))
    by = {f["folder"]: f for f in res["folders"]}
    assert by["SavedClips"] == {"folder": "SavedClips", "label": "Saved", "files": 1,
                                "events": 1, "bytes": 1000}
    assert by["EncryptedClips/SentryClips"]["bytes"] == 500
    assert by["RecentClips"]["files"] == 1 and by["RecentClips"]["events"] is None


def test_collect_runs_without_pi_hardware(ts):
    data = ts.collect()
    assert set(data) == {"time", "archive", "system", "storage", "network", "clips", "gps", "sense",
                         "remote_sync"}
    json.dumps(data)


def test_archive_info_counts_bytes_already_archived(ts):
    """After a reboot mid-archive rsync restarts its own percent at 0, but
    files already on the archive should count as done."""
    now = time.time()
    gib = 1024 ** 3
    (ts._tmp / "status.json").write_text(json.dumps(
        {"state": "archiving", "since": int(now - 100), "files_total": 276,
         "events_total": 6, "bytes_total": 9 * gib, "bytes_already": 5 * gib}))
    (ts._tmp / "rsynclog").write_text("        1.00G  11%   10.0MB/s    0:13:00  \r")
    info = ts.archive_info(now)
    assert info["bytes_done"] == 6 * gib and info["percent"] == 66
    # 1 GiB this run in 100 s; 3 GiB left -> 300 s
    assert 295 <= info["eta_seconds"] <= 305


def test_gps_absent_when_no_logger(ts, monkeypatch):
    monkeypatch.setattr(ts, "GPS_STATUS", str(ts._tmp / "nope.json"))
    monkeypatch.setattr(ts, "GPS_RUNS", str(ts._tmp / "nope-runs.json"))
    assert ts.gps_info() is None


def test_gps_best_and_recent_runs(ts, monkeypatch):
    status = ts._tmp / "gps.json"
    runs = ts._tmp / "runs.json"
    now = 1796000000
    status.write_text(json.dumps({"time": now - 2, "fix": True, "sats": 9, "hdop": 0.9,
                                  "mph": 0.0, "rate_hz": 10, "logging": False}))
    runs.write_text(json.dumps([
        {"start_utc": "2026-11-29T17:00:00.000Z", "times": {"0-30": 1.9, "0-60": 4.2}, "peak_mph": 64},
        {"start_utc": "2026-11-29T17:05:00.000Z", "times": {"0-30": 1.7, "0-60": 4.4}, "peak_mph": 70},
        {"start_utc": "bad", "times": {}},
    ]))
    monkeypatch.setattr(ts, "GPS_STATUS", str(status))
    monkeypatch.setattr(ts, "GPS_RUNS", str(runs))
    g = ts.gps_info(now)
    assert g["running"] and g["fix"] and g["sats"] == 9
    assert g["best"]["0-60"]["secs"] == 4.2 and g["best"]["0-30"]["secs"] == 1.7
    assert [r["peak_mph"] for r in g["recent"]] == [70, 64]
    # stale status file: logger not running
    g = ts.gps_info(now + 60)
    assert not g["running"] and not g["fix"] and g["sats"] is None


def test_sense_absent_and_present(ts, monkeypatch):
    for name in ("SENSE_STATUS", "SENSE_LAST_DRIVE", "CABIN_ENV", "SENSE_RUN_PEAKS", "DRIVE_MARKS"):
        monkeypatch.setattr(ts, name, str(ts._tmp / ("missing-" + name)))
    assert ts.sense_info() is None
    now = 1796000000
    status = ts._tmp / "sense.json"
    status.write_text(json.dumps({"time": now - 1, "calibrated": True, "has_gravity": True,
                                  "learning": 1.0, "logging": False, "lon_g": 0.1, "lat_g": -0.2,
                                  "env": {"temp_c": 30.1}}))
    last = ts._tmp / "last.json"
    last.write_text(json.dumps({"peaks": {"launch": 0.6}, "gg": [[0.1, 0.0]] * 2000}))
    monkeypatch.setattr(ts, "SENSE_STATUS", str(status))
    monkeypatch.setattr(ts, "SENSE_LAST_DRIVE", str(last))
    m = ts.sense_info(now)
    assert m["running"] and m["calibrated"] and m["env"]["temp_c"] == 30.1
    assert len(m["last_drive"]["gg"]) <= 1000 and m["marks"] == 0
    assert not ts.sense_info(now + 60)["running"]


def test_gps_recent_runs_get_peak_g(ts, monkeypatch):
    now = 1796000000
    status = ts._tmp / "gps.json"
    status.write_text(json.dumps({"time": now, "fix": True}))
    runs = ts._tmp / "runs.json"
    runs.write_text(json.dumps([{"start": 123.5, "times": {"0-60": 4.0}, "peak_mph": 62}]))
    peaks = ts._tmp / "peaks.json"
    peaks.write_text(json.dumps({"123.5": 0.81}))
    monkeypatch.setattr(ts, "GPS_STATUS", str(status))
    monkeypatch.setattr(ts, "GPS_RUNS", str(runs))
    monkeypatch.setattr(ts, "SENSE_RUN_PEAKS", str(peaks))
    assert ts.gps_info(now)["recent"][0]["peak_g"] == 0.81


def test_remote_sync_info(ts, monkeypatch):
    status = ts._tmp / "remote_sync.json"
    last = ts._tmp / "remote_sync_last.json"
    monkeypatch.setattr(ts, "REMOTE_SYNC_STATUS", str(status))
    monkeypatch.setattr(ts, "REMOTE_SYNC_LAST", str(last))
    assert ts.remote_sync_info() is None
    status.write_text('{"state": "off", "message": "Off.", "pending": 0, "time": 1000}')
    assert ts.remote_sync_info(now=1010) is None
    status.write_text('{"state": "waiting", "message": "Not reachable.", "pending": 2, "time": 1000}')
    last.write_text('{"time": 900, "files": 3, "bytes": 1234}')
    info = ts.remote_sync_info(now=1010)
    assert info["state"] == "waiting" and info["pending"] == 2
    assert info["last_upload"] == 900 and info["last_files"] == 3
    assert ts.remote_sync_info(now=1000 + 3600)["state"] == "stopped"
