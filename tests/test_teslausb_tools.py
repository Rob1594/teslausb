"""Tests for run/teslausb-tools. Run with: python3 -m pytest tests/"""
import importlib.machinery
import importlib.util
import io
import json
import os
import tarfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "teslausb-tools")

CONF = """export ARCHIVE_SYSTEM=cifs
export ARCHIVE_SERVER=192.0.2.5
export SHARE_PASSWORD='example-share-pass'
export SSID='Example-Net'
export WIFIPASS='example-wifi-pass'
export WEB_PASSWORD="example-web-pass"
export TESLA_BLE_VIN=EXAMPLEVIN0000000
export REPO=ExampleUser
export BRANCH=example-branch
"""


@pytest.fixture
def tt(tmp_path, monkeypatch):
    conf = tmp_path / "setup.conf"
    conf.write_text(CONF)
    monkeypatch.setenv("TOOLS_SETUP_CONF", str(conf))
    monkeypatch.setenv("TOOLS_VERSION_FILE", str(tmp_path / "version.json"))
    monkeypatch.setenv("TOOLS_UPDATE_STATUS", str(tmp_path / "update.json"))
    monkeypatch.setenv("SENSE_CMD_FILE", str(tmp_path / "sense_cmd.json"))
    monkeypatch.setenv("TOOLS_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("TOOLS_WWW_DIR", str(tmp_path / "www"))
    loader = importlib.machinery.SourceFileLoader("teslausb_tools", SCRIPT)
    spec = importlib.util.spec_from_loader("teslausb_tools", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod._tmp = tmp_path
    monkeypatch.setattr(mod, "service_state", lambda unit: {"active": "active", "enabled": "enabled"})
    return mod


class Out(object):
    def __init__(self):
        self.buffer = io.BytesIO()
        self.text = io.StringIO()

    def write(self, s):
        self.text.write(s)

    def flush(self):
        pass


def call(tt, monkeypatch, method="POST", user="rob", ctype="application/json",
         xrw="teslausb", body=None):
    out = Out()
    monkeypatch.setattr(tt.sys, "stdout", out)
    tt.cgi(method, user, ctype, xrw, json.dumps(body or {}))
    head, _, payload = out.text.getvalue().partition("\r\n\r\n")
    return head.splitlines()[0], (json.loads(payload) if payload else None), out


def test_setup_var(tt):
    assert tt.setup_var("SHARE_PASSWORD") == "example-share-pass"
    assert tt.setup_var("WEB_PASSWORD") == "example-web-pass"
    assert tt.setup_var("NOPE") is None


def test_redaction_removes_secrets_keeps_the_rest(tt):
    out = tt.redact_text(CONF + 'network={\n\tssid="Example-Net"\n\tpsk="example-wifi-pass"\n}\n')
    for secret in ("example-share-pass", "example-wifi-pass", "example-web-pass", "EXAMPLEVIN"):
        assert secret not in out
    assert "export ARCHIVE_SERVER=192.0.2.5" in out and "Example-Net" in out
    assert "export WIFIPASS=<redacted>" in out and "\tpsk=<redacted>" in out


def test_changes_need_header_json_and_login(tt, monkeypatch):
    st, body, _ = call(tt, monkeypatch, xrw="", body={"action": "restart", "service": "gps"})
    assert st == "Status: 403 Forbidden"
    st, _, _ = call(tt, monkeypatch, ctype="text/plain", body={"action": "restart", "service": "gps"})
    assert st == "Status: 403 Forbidden"
    st, body, _ = call(tt, monkeypatch, user="", body={"action": "restart", "service": "gps"})
    assert st == "Status: 403 Forbidden" and "web login" in body["error"]
    st, _, _ = call(tt, monkeypatch, method="DELETE")
    assert st == "Status: 405 Method Not Allowed"


def test_get_status_reports_can_edit(tt, monkeypatch):
    monkeypatch.setattr(tt, "run", lambda cmd, timeout=15: "")
    st, body, _ = call(tt, monkeypatch, method="GET", user="")
    assert st == "Status: 200 OK" and body["can_edit"] is False
    assert body["version"]["repo"] == "ExampleUser" and set(body["services"]) == {"archive", "gps", "sense", "remote"}


def test_restart_only_known_services(tt, monkeypatch):
    calls = []
    monkeypatch.setattr(tt, "run", lambda cmd, timeout=15: calls.append(cmd) or "")
    st, body, _ = call(tt, monkeypatch, body={"action": "restart", "service": "ssh"})
    assert st == "Status: 400 Bad Request" and not calls
    st, body, _ = call(tt, monkeypatch, body={"action": "restart", "service": "gps"})
    assert st == "Status: 200 OK" and calls == [["systemctl", "restart", "gps-logger"]]


def test_sense_commands_validated_and_queued(tt, monkeypatch):
    st, body, _ = call(tt, monkeypatch, body={"action": "sense", "sense": "set", "mode": "rave"})
    assert st == "Status: 400 Bad Request"
    st, body, _ = call(tt, monkeypatch, body={"action": "sense", "sense": "set", "brightness": 9})
    assert st == "Status: 400 Bad Request"
    st, body, _ = call(tt, monkeypatch, body={"action": "sense", "sense": "set", "mode": "off", "brightness": 1})
    assert st == "Status: 200 OK"
    cmd = json.load(open(str(tt._tmp / "sense_cmd.json")))
    assert cmd["action"] == "set" and cmd["mode"] == "off" and cmd["brightness"] == 1
    call(tt, monkeypatch, body={"action": "sense", "sense": "reset_mount"})
    assert json.load(open(str(tt._tmp / "sense_cmd.json")))["action"] == "reset_mount"


def test_install_tree_copies_installed_and_new_scripts_only(tt):
    src = tt._tmp / "src"
    (src / "run" / "cifs_archive").mkdir(parents=True)
    (src / "run" / "nfs_archive").mkdir(parents=True)
    (src / "setup" / "pi").mkdir(parents=True)
    (src / "teslausb-www" / "html" / "cgi-bin").mkdir(parents=True)
    for name in ("archiveloop", "gps-logger", "not-installed-upstream-tool"):
        (src / "run" / name).write_text("new " + name)
    (src / "run" / "cifs_archive" / "archive-clips.sh").write_text("new cifs")
    (src / "run" / "cifs_archive" / "verify-and-configure-archive.sh").write_text("x")
    (src / "run" / "nfs_archive" / "archive-clips.sh").write_text("new nfs")
    (src / "setup" / "pi" / "envsetup.sh").write_text("new env")
    (src / "teslausb-www" / "html" / "index.html").write_text("<html>")
    (src / "teslausb-www" / "html" / "cgi-bin" / "tools.sh").write_text("#!/bin/bash")
    bin_dir = tt._tmp / "bin"
    bin_dir.mkdir()
    for name in ("archiveloop", "archive-clips.sh", "envsetup.sh"):
        (bin_dir / name).write_text("old")
    www = tt._tmp / "www"
    www.mkdir()
    copied = tt.install_tree(str(src), str(bin_dir), str(www), "cifs")
    assert (bin_dir / "archiveloop").read_text() == "new archiveloop"
    assert (bin_dir / "gps-logger").read_text() == "new gps-logger"           # new fork script
    assert (bin_dir / "archive-clips.sh").read_text() == "new cifs"          # right module
    assert not (bin_dir / "not-installed-upstream-tool").exists()
    assert not (bin_dir / "verify-and-configure-archive.sh").exists()
    assert os.access(str(bin_dir / "archiveloop"), os.X_OK)
    assert (www / "cgi-bin" / "tools.sh").exists() and "web UI" in copied


def test_bundle_is_redacted(tt, monkeypatch):
    monkeypatch.setattr(tt, "run", lambda cmd, timeout=15: "ok\n")
    name, data = tt.bundle_bytes()
    assert name.endswith(".tgz")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        conf = [n for n in names if n.endswith("teslausb_setup_variables.conf")][0]
        text = tar.extractfile(conf).read().decode()
    assert "example-share-pass" not in text and "ARCHIVE_SYSTEM=cifs" in text
    assert any(n.endswith("README.txt") for n in names)


def test_update_already_running_is_refused(tt, monkeypatch):
    import time
    (tt._tmp / "update.json").write_text(json.dumps({"state": "running", "time": time.time()}))
    st, body, _ = call(tt, monkeypatch, body={"action": "update"})
    assert st == "Status: 400 Bad Request" and "already" in body["error"]


def test_update_restarts_archiving_only_when_idle(tt, monkeypatch):
    calls = []
    monkeypatch.setattr(tt, "latest_commit", lambda r, b: {"sha": "a" * 40, "date": "2026-01-01T00:00:00Z", "message": "m"})
    monkeypatch.setattr(tt, "install_tree", lambda *a, **k: ["x"])

    def fake_run(cmd, timeout=15):
        calls.append(cmd)
        if cmd[:2] == ["curl", "-fsSL"] and "-o" in cmd:
            open(cmd[cmd.index("-o") + 1], "wb").write(b"0" * 2000)
        return ""
    monkeypatch.setattr(tt, "run", fake_run)
    monkeypatch.setattr(tt, "ARCHIVE_STATUS", str(tt._tmp / "archive.json"))
    monkeypatch.setattr(tt, "WORK_DIR", str(tt._tmp / "work"))
    (tt._tmp / "archive.json").write_text(json.dumps({"state": "home_idle"}))
    assert tt.do_update() == 0
    assert ["systemctl", "restart", "teslausb"] in calls
    assert calls.index(["systemctl", "restart", "teslausb"]) < calls.index(["mount", "-o", "remount,ro", "/"])
    calls.clear()
    (tt._tmp / "archive.json").write_text(json.dumps({"state": "archiving"}))
    assert tt.do_update() == 0
    assert ["systemctl", "restart", "teslausb"] not in calls
    assert "archive is running" in json.load(open(str(tt._tmp / "update.json")))["note"]


def test_service_state_parsing(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOLS_SETUP_CONF", str(tmp_path / "none.conf"))
    loader = importlib.machinery.SourceFileLoader("tt2", SCRIPT)
    spec = importlib.util.spec_from_loader("tt2", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    replies = {"is-active": "inactive\n(exit 3)\n",
               "is-enabled": "Failed to get unit file state for x.service: No such file\n(exit 1)\n"}
    monkeypatch.setattr(mod, "run", lambda cmd, timeout=15: replies[cmd[1]])
    assert mod.service_state("x") == {"active": "inactive", "enabled": "not-installed"}
    replies.update({"is-active": "active\n", "is-enabled": "enabled\n"})
    assert mod.service_state("x") == {"active": "active", "enabled": "enabled"}


def test_install_tree_installs_scripts_the_new_version_adds(tt):
    src = tt._tmp / "src"
    (src / "run").mkdir(parents=True)
    (src / "run" / "teslausb-tools").write_text(
        'X = 1\nNEW_BIN_SCRIPTS = ("gps-logger",\n                   "brand-new-tool")\n')
    (src / "run" / "brand-new-tool").write_text("new tool")
    (src / "run" / "some-upstream-tool").write_text("x")
    bin_dir = tt._tmp / "bin"
    bin_dir.mkdir()
    tt.install_tree(str(src), str(bin_dir), str(tt._tmp / "nowww"))
    assert (bin_dir / "brand-new-tool").read_text() == "new tool"
    assert not (bin_dir / "some-upstream-tool").exists()


def test_install_tree_leaves_unchanged_scripts_alone(tt):
    src = tt._tmp / "src2"
    (src / "run").mkdir(parents=True)
    (src / "run" / "archiveloop").write_text("same")
    (src / "run" / "gps-logger").write_text("new")
    bin_dir = tt._tmp / "bin2"
    bin_dir.mkdir()
    (bin_dir / "archiveloop").write_text("same")
    (bin_dir / "gps-logger").write_text("old")
    before = os.stat(str(bin_dir / "archiveloop")).st_ino
    copied = tt.install_tree(str(src), str(bin_dir), str(tt._tmp / "nowww"))
    assert copied == ["gps-logger"]
    assert os.stat(str(bin_dir / "archiveloop")).st_ino == before
