"""Tests for run/wifi-manager (wpa_supplicant backend + CGI layer).
Run with: python3 -m pytest tests/test_wifi_manager.py"""
import importlib.machinery
import importlib.util
import io
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "run", "wifi-manager")

SAMPLE = """ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=US

network={
    ssid="Home-5G"
    psk="example-pass-1"
    priority=20
}

network={
    ssid="Extender-2G"
    psk="example-pass-2"
    priority=10
}

network={
    ssid="Home"
    psk="example-pass-1"
    priority=1
}
"""


@pytest.fixture
def wm(tmp_path, monkeypatch):
    conf = tmp_path / "wpa_supplicant.conf"
    conf.write_text(SAMPLE)
    setup = tmp_path / "setup.conf"
    setup.write_text("export SSID='x'\n")
    monkeypatch.setenv("WIFI_MANAGER_WPA_CONF", str(conf))
    monkeypatch.setenv("WIFI_MANAGER_SETUP_CONF", str(setup))
    monkeypatch.setenv("WIFI_MANAGER_BACKEND", "wpa")
    monkeypatch.setenv("WIFI_MANAGER_NO_REMOUNT", "1")
    loader = importlib.machinery.SourceFileLoader("wifi_manager", SCRIPT)
    spec = importlib.util.spec_from_loader("wifi_manager", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "current_connection", lambda: None)
    mod._conf, mod._setup = conf, setup
    return mod


def cgi_call(wm, monkeypatch, capsys, method="POST", user="admin",
             ctype="application/json", xrw="teslausb", body=None):
    data = json.dumps(body) if body is not None else ""
    monkeypatch.setattr(sys, "stdin", io.StringIO(data))
    wm.cgi(method, user, ctype, xrw)
    out = capsys.readouterr().out
    head, _, payload = out.partition("\r\n\r\n")
    return head.split("\r\n")[0], json.loads(payload)


def test_psk_matches_80211i_test_vector(wm):
    assert wm.derive_psk("IEEE", "password") == \
        "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"


def test_list_sorted_by_priority_no_passwords(wm):
    payload = wm.list_payload(wm.WpaBackend())
    assert [n["ssid"] for n in payload["networks"]] == ["Home-5G", "Extender-2G", "Home"]
    assert "example-pass" not in json.dumps(payload)


def test_update_priority_keeps_password_and_header(wm):
    wm.WpaBackend().set("Home", 30)
    text = wm._conf.read_text()
    assert text.startswith("ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev\n"
                           "update_config=1\ncountry=US\n")
    block = text.split('ssid="Home"')[1].split("}")[0]
    assert "priority=30" in block and 'psk="example-pass-1"' in block
    assert os.stat(wm._conf).st_mode & 0o777 == 0o600


def test_add_network_stores_hashed_psk(wm):
    wm.WpaBackend().set("Garage AP", 50, "supersecret1")
    text = wm._conf.read_text()
    assert "supersecret1" not in text
    assert 'ssid="Garage AP"' in text
    assert "psk=" + wm.derive_psk("Garage AP", "supersecret1") in text
    assert wm.WpaBackend().list()[-1] == {"ssid": "Garage AP", "priority": 50}


def test_add_requires_password(wm):
    with pytest.raises(wm.UserError):
        wm.WpaBackend().set("New Net", 5)


def test_unicode_ssid_written_as_hex(wm):
    wm.WpaBackend().set('Café "5G"', 5, "password123")
    text = wm._conf.read_text()
    assert 'Café "5G"'.encode().hex() in text
    assert any(n["ssid"] == 'Café "5G"' for n in wm.WpaBackend().list())


def test_remove_and_refuse_last(wm):
    b = wm.WpaBackend()
    b.remove("Extender-2G")
    b.remove("Home")
    with pytest.raises(wm.UserError):
        b.remove("Home-5G")
    assert [n["ssid"] for n in b.list()] == ["Home-5G"]


@pytest.mark.parametrize("psk", ["short", "x" * 64, "tab\tinside", "ünïcode-pass"])
def test_bad_passwords_rejected(wm, psk):
    with pytest.raises(wm.UserError):
        wm.validate_psk(psk)


@pytest.mark.parametrize("ssid", ["", "a" * 33, "bad\nname"])
def test_bad_ssids_rejected(wm, ssid):
    with pytest.raises(wm.UserError):
        wm.validate_ssid(ssid)


def test_cgi_get_reports_can_edit(wm, monkeypatch, capsys):
    status, p = cgi_call(wm, monkeypatch, capsys, method="GET", user="")
    assert status == "Status: 200 OK"
    assert p["can_edit"] is False and len(p["networks"]) == 3


def test_cgi_write_requires_login(wm, monkeypatch, capsys):
    status, p = cgi_call(wm, monkeypatch, capsys, user="",
                         body={"action": "set", "ssid": "Home", "priority": 99})
    assert status.startswith("Status: 403") and "WEB_USERNAME" in p["error"]
    assert "priority=1\n" in wm._conf.read_text()


def test_cgi_allow_no_auth_opt_in(wm, monkeypatch, capsys):
    wm._setup.write_text("export WIFI_SETTINGS_ALLOW_NO_AUTH=true\n")
    status, _ = cgi_call(wm, monkeypatch, capsys, user="",
                         body={"action": "set", "ssid": "Home", "priority": 99})
    assert status == "Status: 200 OK"


@pytest.mark.parametrize("ctype,xrw", [("application/x-www-form-urlencoded", "teslausb"),
                                       ("application/json", ""),
                                       ("text/plain", "teslausb")])
def test_cgi_rejects_cross_site_shapes(wm, monkeypatch, capsys, ctype, xrw):
    status, _ = cgi_call(wm, monkeypatch, capsys, ctype=ctype, xrw=xrw,
                         body={"action": "remove", "ssid": "Home"})
    assert status.startswith("Status: 403")
    assert 'ssid="Home"' in wm._conf.read_text()


def test_cgi_set_and_remove(wm, monkeypatch, capsys):
    status, p = cgi_call(wm, monkeypatch, capsys,
                         body={"action": "set", "ssid": "Garage AP",
                               "priority": 50, "psk": "supersecret1"})
    assert status == "Status: 200 OK"
    assert p["networks"][0] == {"ssid": "Garage AP", "priority": 50}
    status, p = cgi_call(wm, monkeypatch, capsys,
                         body={"action": "remove", "ssid": "Garage AP"})
    assert status == "Status: 200 OK"
    assert all(n["ssid"] != "Garage AP" for n in p["networks"])


def test_cgi_validation_error(wm, monkeypatch, capsys):
    status, p = cgi_call(wm, monkeypatch, capsys,
                         body={"action": "set", "ssid": "X", "priority": 5000})
    assert status.startswith("Status: 400") and "Priority" in p["error"]


def test_nm_split_handles_escapes(wm):
    assert wm.nm_split(r"My\:Net:abc-123:802-11-wireless") == \
        ["My:Net", "abc-123", "802-11-wireless"]
