import datetime
import importlib.util
import json
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "webcopy_builder", os.path.join(HERE, "..", "nas", "webcopy", "builder.py"))
wb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wb)


def names(stamps, cams=None):
    cams = cams or wb.CAMERAS
    return ["%s-%s.mp4" % (s, c) for s in stamps for c in cams]


def test_group_segments_ignores_other_files():
    segs = wb.group_segments(names(["2026-01-02_10-01-00", "2026-01-02_10-00-00"])
                             + ["event.json", "thumb.png", "event.mp4",
                                "2026-01-02_10-00-00-front.mp4.part"])
    assert [s["stamp"] for s in segs] == ["2026-01-02_10-00-00", "2026-01-02_10-01-00"]
    assert set(segs[0]["files"]) == set(wb.CAMERAS)


def test_split_runs_on_long_gap():
    segs = wb.group_segments(names([
        "2026-01-02_10-00-00", "2026-01-02_10-01-00",
        "2026-01-02_10-03-21",          # 81 s gap: same copy
        "2026-01-02_11-00-00"]))        # long gap: new copy
    runs = wb.split_runs(segs)
    assert [len(r) for r in runs] == [3, 1]


def test_plan_timeline_trims_overlap_and_skips_gaps():
    segs = wb.group_segments(names([
        "2026-01-02_10-00-00", "2026-01-02_10-00-41", "2026-01-02_10-03-00"]))
    durs = {"2026-01-02_10-00-00": 59.8, "2026-01-02_10-00-41": 59.9,
            "2026-01-02_10-03-00": 30.0}
    tl = wb.plan_timeline(segs, durs)
    assert [p["duration"] for p in tl] == [41.0, 59.9, 30.0]
    assert [p["offset"] for p in tl] == [0.0, 41.0, 100.9]
    clock = wb.wall_clock(tl, 101.9)
    assert clock == datetime.datetime(2026, 1, 2, 10, 3, 1)
    assert wb.wall_clock(tl, 500) is None


def test_plan_timeline_drops_unplayable_segment():
    segs = wb.group_segments(names(["2026-01-02_10-00-00", "2026-01-02_10-01-00"]))
    tl = wb.plan_timeline(segs, {"2026-01-02_10-00-00": 0.0,
                                 "2026-01-02_10-01-00": 60.0})
    assert len(tl) == 1 and tl[0]["offset"] == 0.0


def test_video_position_clamps_into_gaps():
    tl = [{"start": "2026-01-02T10:00:00", "offset": 0.0, "duration": 60.0},
          {"start": "2026-01-02T10:05:00", "offset": 60.0, "duration": 60.0}]
    assert wb.video_position(tl, datetime.datetime(2026, 1, 2, 10, 0, 30)) == 30.0
    assert wb.video_position(tl, datetime.datetime(2026, 1, 2, 10, 3, 0)) == 60.0
    assert wb.video_position(tl, datetime.datetime(2026, 1, 2, 12, 0, 0)) == 120.0


def test_mosaic_filter_layout():
    f = wb.mosaic_filter(dict((c, i) for i, c in enumerate(wb.CAMERAS)), (800, 518))
    assert f.count("scale=800:518") == 6
    assert "xstack=inputs=6:layout=0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0" in f


def test_event_info_tolerates_bad_values():
    info = wb.event_info({"timestamp": "2026-01-02T10:00:30", "city": "Springfield",
                          "est_lat": "40.1", "est_lon": "nope", "reason": "x"})
    assert info["trigger"] == datetime.datetime(2026, 1, 2, 10, 0, 30)
    assert info["lat"] == 40.1 and info["lon"] is None


def test_copy_id_is_safe():
    assert wb.copy_id("SentryClips", "2026-01-02_10-00-00", 0, 1) == \
        "sentry-2026-01-02_10-00-00"
    assert wb.copy_id("RecentClips", "2026 01/x", 1, 2) == "recent-2026_01_x-2"


def test_parse_tile_rounds_to_even():
    assert wb.parse_tile("801x519") == (800, 518)
    assert wb.parse_tile("junk") == (800, 518)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_build_end_to_end(tmp_path, monkeypatch):
    src = tmp_path / "media"
    out = tmp_path / "copies"
    event = src / "SentryClips" / "2026-01-02_10-00-10"
    event.mkdir(parents=True)
    # Two 3 s segments that overlap by 1 s; the second has no back camera.
    for stamp, cams in (("2026-01-02_10-00-00", wb.CAMERAS),
                        ("2026-01-02_10-00-02",
                         [c for c in wb.CAMERAS if c != "back"])):
        for cam in cams:
            subprocess.check_call(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 "testsrc=size=96x62:rate=24:duration=3", "-pix_fmt", "yuv420p",
                 str(event / ("%s-%s.mp4" % (stamp, cam)))])
    (event / "event.json").write_text(json.dumps({
        "timestamp": "2026-01-02T10:00:03", "city": "Springfield",
        "est_lat": "40.0", "est_lon": "-74.0", "reason": "sentry_aware_object_detection"}))
    monkeypatch.setenv("WEBCOPY_TILE", "64x42")
    monkeypatch.setenv("WEBCOPY_QUIET", "0")
    b = wb.Builder(str(src), str(out))
    assert b.run_once() == 1
    index = json.loads((out / "index.json").read_text())
    assert len(index["events"]) == 1
    meta = index["events"][0]
    assert meta["kind"] == "sentry" and meta["city"] == "Springfield"
    assert meta["missing_cameras"] == 1
    assert [p["duration"] for p in meta["timeline"]] == [2.0, 3.0]
    assert meta["trigger_at"] == 3.0
    video = out / meta["video"]
    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
         "-show_entries", "format=duration", "-of", "json", str(video)])
    info = json.loads(probe)
    assert info["streams"][0]["width"] == 192 and info["streams"][0]["height"] == 84
    assert abs(float(info["format"]["duration"]) - 5.0) < 0.2
    data = video.read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")      # streams from the start
    assert (out / meta["thumb"]).exists()
    # Unchanged archive: nothing to rebuild.
    assert wb.Builder(str(src), str(out)).run_once() == 0
    status = json.loads((out / "status.json").read_text())
    assert status["state"] == "idle" and status["ready"] == 1


def test_sample_telemetry_axes_and_summary():
    tl = [{"stamp": "a", "start": "2026-01-02T10:00:00", "offset": 0.0,
           "duration": 2.0, "clip": 2.0}]
    frames = []
    for i in range(8):     # 4 fps for 2 s, heading east at ~10 m/s
        frames.append({"gear": 1, "speed": 10.0, "accel_pedal": 30.0,
                       "steering": 5.0, "blink_left": i < 4, "blink_right": False,
                       "brake": False, "autopilot": 2, "lat": 40.0,
                       "lon": -74.0 + i * 0.0000294, "heading": 90.0,
                       "ax": 2.0, "ay": -4.9})
    cols = wb.sample_telemetry(tl, {"a": frames})
    assert len(cols["t"]) == 8 and cols["t"][-1] == 1.75
    assert cols["gx"][0] == round(2.0 / wb.G, 3)          # right is positive
    assert cols["gy"][0] == round(4.9 / wb.G, 3)          # speeding up is positive
    assert cols["bl"][:4] == [1, 1, 1, 1] and cols["bl"][4] == 0
    s = wb.summarize(cols)
    assert s["has_telemetry"] and 15 < s["distance_m"] < 20
    assert s["max_speed"] == 10.0 and s["autopilot_share"] == 1.0
    assert s["start_pos"] == [40.0, -74.0] and s["max_accel_g"] > 0.4


def test_summarize_without_telemetry():
    assert wb.summarize(wb.sample_telemetry([], {})) == {"has_telemetry": False}


def test_recent_clips_keep_only_driving_minutes(tmp_path):
    import test_teslacam_sei as t
    day = tmp_path / "media" / "RecentClips" / "2026-01-02"
    day.mkdir(parents=True)
    driving = t.mp4([t.sei_nal(t.proto())])
    parked = t.mp4([t.slice_nal()])
    for stamp, data in (("2026-01-02_10-00-00", driving), ("2026-01-02_10-01-00", driving),
                        ("2026-01-02_10-02-00", parked), ("2026-01-02_12-00-00", driving)):
        for cam in wb.CAMERAS:
            (day / ("%s-%s.mp4" % (stamp, cam))).write_bytes(data)
    b = wb.Builder(str(tmp_path / "media"), str(tmp_path / "out"))
    jobs = b.jobs()
    assert [j["id"] for j in jobs] == ["recent-2026-01-02_12-00-00",
                                       "recent-2026-01-02_10-00-00"]
    assert [s["stamp"] for s in jobs[1]["segments"]] == [
        "2026-01-02_10-00-00", "2026-01-02_10-01-00"]


def test_prune_drives_only_removes_orphaned_drive_copies(tmp_path):
    out = tmp_path / "out"
    for cid, kind in (("recent-2026-01-02_10-00-00", "recent"),
                      ("recent-2026-01-03_10-00-00", "recent"),
                      ("sentry-2026-01-02_10-00-00", "sentry")):
        (out / cid).mkdir(parents=True)
        (out / cid / "meta.json").write_text(json.dumps({"kind": kind}))
    b = wb.Builder(str(tmp_path / "media"), str(out))
    b.prune_drives({"recent-2026-01-03_10-00-00": {}})
    assert sorted(os.listdir(out)) == ["recent-2026-01-03_10-00-00",
                                       "sentry-2026-01-02_10-00-00"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_make_preview_converts_tesla_event_clip(tmp_path):
    subprocess.check_call(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                           "testsrc=size=640x416:rate=6:duration=2", "-c:v", "mpeg4",
                           str(tmp_path / "event.mp4")])
    out = tmp_path / "preview.mp4"
    assert wb.make_preview(str(tmp_path), str(out))
    probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                     "stream=codec_name,width", "-of", "csv=p=0", str(out)])
    assert probe.decode().strip() == "h264,320"
    assert not wb.make_preview(str(tmp_path / "nope"), str(out))
