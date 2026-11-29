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
    assert set(data) == {"time", "archive", "system", "storage", "network", "clips"}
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
