"""Tests for nas/webcopy/clips.py (share clips cut from the originals)."""
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "nas", "webcopy"))
import clips  # noqa: E402

CAMS = clips.CAMERAS


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


TIMELINE = [
    {"stamp": "2026-01-01_12-00-00", "start": "2026-01-01T12:00:00", "offset": 0.0, "duration": 10.0},
    {"stamp": "2026-01-01_12-00-10", "start": "2026-01-01T12:00:10", "offset": 10.0, "duration": 10.0},
    {"stamp": "2026-01-01_12-00-20", "start": "2026-01-01T12:00:20", "offset": 20.0, "duration": 10.0},
]


def test_pieces_for_spans_clip_boundaries():
    got = clips.pieces_for(TIMELINE, 7.5, 21.0)
    assert [(p["stamp"][-2:], round(a, 2), round(b, 2)) for p, a, b in got] == [
        ("00", 7.5, 10.0), ("10", 0.0, 10.0), ("20", 0.0, 1.0)]


def test_ffmpeg_args_grid_seeks_each_file_and_fills_missing_cameras():
    present = set("/m/2026-01-01_12-00-%s-%s.mp4" % (s, c) for s in ("00", "10") for c in CAMS
                  if c != "back")
    args = clips.ffmpeg_args("/m", TIMELINE, 8.0, 12.0, "grid", None, "/o/x.mp4",
                             exists=lambda p: p in present)
    assert args.count("-i") == 12                       # 6 cameras x 2 clips
    i = args.index("/m/2026-01-01_12-00-00-front.mp4")
    assert args[i - 5:i - 1] == ["-ss", "8.000", "-t", "2.000"]
    assert sum(1 for a in args if a.startswith("color=c=black")) == 2   # back is missing
    graph = args[args.index("-filter_complex") + 1]
    assert "xstack=inputs=6" in graph and "subtitles" not in graph
    assert args[-1] == "/o/x.mp4" and "-map_metadata" in args


def test_ffmpeg_args_pip_and_overlay():
    args = clips.ffmpeg_args("/m", TIMELINE, 1.0, 4.0, "pip", "/o/.a:b.ass", "/o/x.mp4",
                             exists=lambda p: True)
    graph = args[args.index("-filter_complex") + 1]
    assert "[c_front][c_back]overlay" in graph
    assert "subtitles=filename='/o/.a\\:b.ass'" in graph


def test_overlay_has_speed_clock_and_dot():
    tel = {"t": [i * 0.25 for i in range(120)], "spd": [13.4112] * 120,
           "gx": [0.0] * 120, "gy": [0.4] * 120}
    ass = clips.overlay_ass("front", 5.0, 8.0, 1767268805.0, tel)
    assert "30 mph" in ass and "12:00:05 PM" in ass and "12:00:07 PM" in ass
    assert ass.count("\\1c&H3BA8F3&") == 12             # a g dot every 0.25 s
    assert "PlayResX: 1280" in ass


def make_source(root, seconds=10):
    folder = os.path.join(root, "media", "RecentClips", "2026-01-01")
    os.makedirs(folder)
    for p in TIMELINE[:2]:
        for cam in ("front", "back"):
            subprocess.check_call(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "testsrc=size=362x234:rate=30:duration=%d" % seconds,
                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                 os.path.join(folder, "%s-%s.mp4" % (p["stamp"], cam))])
    copies = os.path.join(root, "copies")
    os.makedirs(os.path.join(copies, "recent-1"))
    meta = {"id": "recent-1", "folder": "RecentClips/2026-01-01", "duration": 20.0,
            "timeline": TIMELINE[:2], "signature": "abc", "city": "Clifton",
            "telemetry": "recent-1/telemetry.json"}
    with open(os.path.join(copies, "recent-1", "meta.json"), "w") as f:
        json.dump(meta, f)
    with open(os.path.join(copies, "recent-1", "telemetry.json"), "w") as f:
        n = 80
        json.dump({"t": [i * 0.25 for i in range(n)], "spd": [20.0] * n,
                   "gx": [0.1] * n, "gy": [0.2] * n}, f)
    return os.path.join(root, "media"), copies


def wait(maker, job, secs=60):
    end = time.time() + secs
    while time.time() < end:
        st = maker.status(job)
        if st["state"] in ("done", "error"):
            return st
        time.sleep(0.2)
    raise AssertionError("clip took too long")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_makes_a_clip_across_two_files(tmp_path):
    source, copies = make_source(str(tmp_path))
    maker = clips.ClipMaker(source, copies)
    st = maker.request({"id": "recent-1", "start": 7, "end": 13, "view": "pip", "overlay": True})
    st = wait(maker, st["job"])
    assert st["state"] == "done", st
    path = os.path.join(copies, "shared", st["name"])
    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height",
         "-of", "json", path])
    info = json.loads(probe.decode())
    assert abs(float(info["format"]["duration"]) - 6.0) < 0.25
    assert info["streams"][0]["width"] == 1280
    assert st["url"] == "copies/shared/" + st["name"]
    # asking again returns the same clip without making it again
    again = maker.request({"id": "recent-1", "start": 7, "end": 13, "view": "pip", "overlay": True})
    assert again["state"] == "done" and again["name"] == st["name"]
    listing = maker.listing()
    assert [c["name"] for c in listing["clips"]] == [st["name"]]
    assert listing["clips"][0]["title"] == "Jan 1, 12:00 PM, front + rear, 6 s"
    assert not [n for n in os.listdir(os.path.join(copies, "shared")) if n.startswith(".")]


def test_rejects_bad_requests(tmp_path):
    copies = tmp_path / "copies"
    (copies / "recent-1").mkdir(parents=True)
    (copies / "recent-1" / "meta.json").write_text(json.dumps(
        {"id": "recent-1", "folder": "x", "duration": 200.0, "timeline": TIMELINE}))
    maker = clips.ClipMaker(str(tmp_path), str(copies))
    for body, msg in (({"id": "../etc", "start": 0, "end": 5, "view": "front"}, "unknown"),
                      ({"id": "recent-2", "start": 0, "end": 5, "view": "front"}, "unknown"),
                      ({"id": "recent-1", "start": 0, "end": 75, "view": "front"}, "up to 60"),
                      ({"id": "recent-1", "start": 5, "end": 5.5, "view": "front"}, "at least"),
                      ({"id": "recent-1", "start": "x", "end": 5, "view": "front"}, "number"),
                      ({"id": "recent-1", "start": 0, "end": 5, "view": "dash"}, "pick")):
        with pytest.raises(clips.Invalid) as e:
            maker.request(body)
        assert msg in str(e.value)


def test_prune_removes_old_clips(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    old, new, tmp = shared / "old.mp4", shared / "new.mp4", shared / ".abc.mp4"
    for p in (old, new, tmp):
        p.write_text("x")
    now = time.time()
    os.utime(str(old), (now - 40 * 86400, now - 40 * 86400))
    os.utime(str(tmp), (now - 7200, now - 7200))
    clips.ClipMaker(str(tmp_path), str(tmp_path)).prune(now)
    assert sorted(os.listdir(str(shared))) == ["new.mp4"]
