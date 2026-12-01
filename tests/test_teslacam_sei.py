import importlib.machinery
import importlib.util
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader(
    "teslacam_sei", os.path.join(HERE, "..", "run", "teslacam-sei"))
_spec = importlib.util.spec_from_loader("teslacam_sei", _loader)
sei = importlib.util.module_from_spec(_spec)
_loader.exec_module(sei)


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def proto(gear=1, speed=20.0, lat=40.5, lon=-74.25, brake=True):
    out = varint(1 << 3) + varint(1)
    if gear:
        out += varint(2 << 3) + varint(gear)
    out += varint((4 << 3) | 5) + struct.pack("<f", speed)
    out += varint(9 << 3) + varint(1 if brake else 0)
    out += varint((11 << 3) | 1) + struct.pack("<d", lat)
    out += varint((12 << 3) | 1) + struct.pack("<d", lon)
    out += varint((14 << 3) | 1) + struct.pack("<d", 0.5)
    return out


def emulate(data):
    out = bytearray()
    zeros = 0
    for b in bytearray(data):
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def nal(body):
    return struct.pack(">I", len(body)) + body


def sei_nal(payload):
    body = b"\x06\x05" + bytes([len(payload) + 4]) + b"\x42\x42\x42\x69" + \
        emulate(payload) + b"\x80"
    return nal(body)


def mp4(nals):
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x00\x00"
    data = b"".join(nals)
    return ftyp + struct.pack(">I4s", 8 + len(data), b"mdat") + data


def slice_nal():
    return nal(b"\x65\x88" + b"\x00" * 30)


def test_decode_reads_fields_and_defaults():
    frame = sei.decode(proto(gear=0, speed=0.0, brake=False))
    assert frame["gear"] == 0 and frame["speed"] == 0.0 and frame["brake"] is False
    frame = sei.decode(proto())
    assert frame["gear"] == 1 and abs(frame["speed"] - 20.0) < 1e-6
    assert frame["brake"] is True and frame["lat"] == 40.5 and frame["lon"] == -74.25
    assert frame["ax"] == 0.5


def test_read_frames_and_emulation_bytes(tmp_path):
    # lat with zero bytes in it exercises emulation-prevention stripping
    clip = tmp_path / "2026-01-02_10-00-00-front.mp4"
    clip.write_bytes(mp4([sei_nal(proto(lat=0.0)), slice_nal(),
                          sei_nal(proto(speed=25.0)), slice_nal()]))
    frames = sei.read_frames(str(clip))
    assert len(frames) == 2
    assert frames[0]["lat"] == 0.0 and abs(frames[1]["speed"] - 25.0) < 1e-6


def test_is_driving(tmp_path):
    parked = tmp_path / "parked.mp4"
    parked.write_bytes(mp4([slice_nal(), slice_nal()]))
    stopped = tmp_path / "stopped.mp4"
    stopped.write_bytes(mp4([sei_nal(proto(gear=0, speed=0.0))]))
    moving = tmp_path / "moving.mp4"
    moving.write_bytes(mp4([sei_nal(proto(gear=1, speed=12.0))]))
    assert not sei.is_driving(str(parked))
    assert not sei.is_driving(str(stopped))
    assert sei.is_driving(str(moving))
    assert not sei.is_driving(str(tmp_path / "missing.mp4"))


def test_drive_filter_keeps_driving_minutes(tmp_path):
    root = tmp_path / "TeslaCam"
    day = root / "RecentClips" / "2026-01-02"
    day.mkdir(parents=True)
    driving = mp4([sei_nal(proto())])
    parked = mp4([slice_nal()])
    lines = []
    for stamp, data in (("2026-01-02_10-00-00", driving), ("2026-01-02_11-00-00", parked)):
        for cam in ("front", "back"):
            (day / ("%s-%s.mp4" % (stamp, cam))).write_bytes(data)
            lines.append("RecentClips/2026-01-02/%s-%s.mp4\n" % (stamp, cam))
    lines.append("SentryClips/2026-01-02_11-05-00/2026-01-02_11-00-00-front.mp4\n")
    lines.append("EncryptedClips/RecentClips/2026-01-02/2026-01-02_12-00-00-front.mp4\n")
    cache = tmp_path / "cache.txt"
    out = sei.drive_filter(str(root), str(cache), lines)
    assert out == [
        "RecentClips/2026-01-02/2026-01-02_10-00-00-front.mp4",
        "RecentClips/2026-01-02/2026-01-02_10-00-00-back.mp4",
        "SentryClips/2026-01-02_11-05-00/2026-01-02_11-00-00-front.mp4",
        "EncryptedClips/RecentClips/2026-01-02/2026-01-02_12-00-00-front.mp4",
    ]
    assert "2026-01-02_11-00-00 0" in cache.read_text()
    # Cached verdicts are used without reading the clip again.
    (day / "2026-01-02_10-00-00-front.mp4").write_bytes(parked)
    assert sei.drive_filter(str(root), str(cache), lines) == out
