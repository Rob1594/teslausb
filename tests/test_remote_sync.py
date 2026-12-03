"""Tests for run/remote-sync. Run with: python3 -m pytest tests/

mount, umount, mountpoint and the reachability check are stubbed: "mounting"
just marks the mount point, so rsync copies into a plain directory.
"""
import json
import os
import stat
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "remote-sync")

HOME = "192.0.2.5"
VPN = "100.64.0.9"

FSTAB = (
    "proc /proc proc defaults 0 0\n"
    "//192.0.2.5/Tesla\\040Cam /mnt/archive cifs rw,noauto,credentials=/root/.creds,"
    "iocharset=utf8,file_mode=0777,dir_mode=0777,vers=3.0,sec=ntlmssp 0\n"
)


def write_exe(path, body):
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mnt = tmp_path / "mnt"
    calls = tmp_path / "calls.log"
    write_exe(bin_dir / "mount", 'echo "mount $*" >> %s\n'
              '[ -e %s/fail_mount ] && exit 32\n'
              'touch %s/.mounted\n' % (calls, tmp_path, mnt))
    write_exe(bin_dir / "umount", 'echo "umount $*" >> %s\nrm -f %s/.mounted\n' % (calls, mnt))
    write_exe(bin_dir / "mountpoint", '[ -e %s/.mounted ]\n' % mnt)
    reachable = tmp_path / "reachable"
    reachable.write_text("")
    write_exe(bin_dir / "reach", 'grep -qx "$1" %s\n' % reachable)
    src = tmp_path / "GPSLogs"
    src.mkdir()
    (tmp_path / "fstab").write_text(FSTAB)
    conf = tmp_path / "setup.conf"
    conf.write_text("ARCHIVE_SYSTEM=cifs\nARCHIVE_SERVER=%s\nREMOTE_SYNC=logs\n"
                    "REMOTE_ARCHIVE_SERVER=%s\n" % (HOME, VPN))
    e = dict(os.environ)
    e.update({
        "PATH": "%s:%s" % (bin_dir, os.environ["PATH"]),
        "REMOTE_SYNC_CONF": str(conf),
        "REMOTE_SYNC_SRC": str(src),
        "REMOTE_SYNC_DONE": str(tmp_path / "done.txt"),
        "REMOTE_SYNC_STATUS": str(tmp_path / "status.json"),
        "REMOTE_SYNC_LAST": str(tmp_path / "last.json"),
        "TESLAUSB_ARCHIVE_STATUS": str(tmp_path / "archive_status.json"),
        "REMOTE_SYNC_MOUNT": str(mnt),
        "REMOTE_SYNC_FSTAB": str(tmp_path / "fstab"),
        "REMOTE_SYNC_REACHABLE": str(bin_dir / "reach"),
        "REMOTE_SYNC_LOCK": str(tmp_path / "lock"),
        "REMOTE_SYNC_LOG": str(tmp_path / "remote-sync.log"),
    })

    class Env(object):
        pass
    o = Env()
    o.env, o.tmp, o.src, o.mnt, o.calls, o.conf = e, tmp_path, src, mnt, calls, conf

    def reach(*hosts):
        reachable.write_text("".join(h + "\n" for h in hosts))
    o.reach = reach

    def run():
        subprocess.check_call(["bash", SCRIPT, "once"], env=e, stdout=subprocess.DEVNULL)
        return json.loads((tmp_path / "status.json").read_text())
    o.run = run

    def uploaded():
        d = mnt / "GPSLogs"
        return sorted(os.listdir(str(d))) if d.exists() else []
    o.uploaded = uploaded
    return o


def add_log(env, name, text="t,lat,lon\n1,2,3\n"):
    (env.src / name).write_text(text)


def test_uploads_finished_logs_over_vpn(env):
    add_log(env, "drive-20260101-120000.csv")
    add_log(env, "drive-20260101-120000-imu.csv")
    add_log(env, "drive-20260101-130000.csv.part")
    env.reach(VPN)
    status = env.run()
    assert status["state"] == "idle"
    assert env.uploaded() == ["drive-20260101-120000-imu.csv", "drive-20260101-120000.csv"]
    # Copied, not moved: archiveloop moves them at home.
    assert sorted(os.listdir(str(env.src))) == [
        "drive-20260101-120000-imu.csv", "drive-20260101-120000.csv",
        "drive-20260101-130000.csv.part"]
    mount = env.calls.read_text().splitlines()[0]
    assert "//%s/Tesla Cam" % VPN in mount
    assert "noauto" not in mount and "credentials=/root/.creds" in mount
    assert not (env.mnt / ".mounted").exists()
    last = json.loads((env.tmp / "last.json").read_text())
    assert last["files"] == 2 and last["bytes"] > 0


def test_only_new_logs_next_time(env):
    add_log(env, "drive-a.csv")
    env.reach(VPN)
    env.run()
    env.calls.write_text("")
    status = env.run()
    assert status["state"] == "idle"
    assert env.calls.read_text() == ""   # nothing new: doesn't even mount
    add_log(env, "drive-b.csv")
    env.run()
    assert env.uploaded() == ["drive-a.csv", "drive-b.csv"]
    assert "mount" in env.calls.read_text()


def test_forgets_logs_archived_at_home(env):
    add_log(env, "drive-a.csv")
    add_log(env, "drive-b.csv")
    env.reach(VPN)
    env.run()
    os.remove(str(env.src / "drive-a.csv"))
    env.run()
    done = (env.tmp / "done.txt").read_text()
    assert "drive-a.csv" not in done and "drive-b.csv" in done


def test_at_home_leaves_it_to_archiveloop(env):
    add_log(env, "drive-a.csv")
    env.reach(HOME, VPN)
    status = env.run()
    assert status["state"] == "home" and status["pending"] == 1
    assert env.uploaded() == []


def test_waits_while_home_archive_runs(env):
    add_log(env, "drive-a.csv")
    (env.tmp / "archive_status.json").write_text('{"state": "archiving", "since": 1}')
    env.reach(VPN)
    assert env.run()["state"] == "home"
    assert env.uploaded() == []


def test_waits_for_vpn(env):
    add_log(env, "drive-a.csv")
    status = env.run()
    assert status["state"] == "waiting" and status["pending"] == 1
    assert not env.calls.exists()


def test_mount_failure_retries_later(env):
    add_log(env, "drive-a.csv")
    env.reach(VPN)
    (env.tmp / "fail_mount").write_text("")
    status = env.run()
    assert status["state"] == "error" and status["pending"] == 1
    os.remove(str(env.tmp / "fail_mount"))
    assert env.run()["state"] == "idle"
    assert env.uploaded() == ["drive-a.csv"]


def test_off_without_settings(env):
    env.conf.write_text("ARCHIVE_SYSTEM=cifs\nARCHIVE_SERVER=%s\n" % HOME)
    add_log(env, "drive-a.csv")
    env.reach(VPN)
    assert env.run()["state"] == "off"
    assert env.uploaded() == []


def test_nothing_to_do(env):
    env.reach(VPN)
    status = env.run()
    assert status["state"] == "idle" and status["pending"] == 0
