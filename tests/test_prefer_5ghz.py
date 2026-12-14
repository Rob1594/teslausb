"""prefer_5ghz in run/archiveloop, with wpa_cli, ip and the archive check stubbed."""
import os
import re
import stat
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
LOOP = os.path.join(HERE, "..", "run", "archiveloop")

SCAN = ("bssid / frequency / signal level / flags / ssid\n"
        "aa:aa:aa:aa:aa:01\t2462\t-60\t[WPA2-PSK-CCMP][ESS]\tHome-2G\n"
        "aa:aa:aa:aa:aa:02\t5200\t-66\t[WPA2-PSK-CCMP][ESS]\tHome-5G\n"
        "bb:bb:bb:bb:bb:01\t5745\t-50\t[WPA2-PSK-CCMP][ESS]\tNeighbour\n"
        "aa:aa:aa:aa:aa:03\t5200\t-80\t[WPA2-PSK-CCMP][ESS]\tOther-5G\n")
SAVED = ("network id / ssid / bssid / flags\n"
         "0\tHome-5G\tany\t\n1\tHome-2G\tany\t[CURRENT]\n2\tOther-5G\tany\t\n")


PARTIAL = ("bssid / frequency / signal level / flags / ssid\n"
           "aa:aa:aa:aa:aa:01\t2462\t-80\t[WPA2-PSK-CCMP][ESS]\tHome-2G\n")


def run(tmp_path, freq="2462", reachable_after_switch=True, partial_scans=0, scan=None, locked=False, args=""):
    src = open(LOOP).read()
    func = "\n".join(re.search(r"(function %s \(\) \{.*?\n\})\n" % name, src, re.S).group(1)
                     for name in ("prefer_5ghz_now", "wifi_switching", "prefer_5ghz"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.write_text("old")
    (tmp_path / "calls").write_text("")
    (tmp_path / "scans").write_text("")
    wpa = bin_dir / "wpa_cli"
    wpa.write_text("""#!/bin/bash
shift 2
echo "$*" >> %(t)s/calls
case "$1" in
  status) if [ "$(cat %(t)s/state)" = old ]; then printf 'id=1\\nfreq=%(freq)s\\nwpa_state=COMPLETED\\n';
          else printf 'id=0\\nfreq=5200\\nwpa_state=COMPLETED\\n'; fi ;;
  scan) echo x >> %(t)s/scans ;;
  scan_results) if [ "$(wc -l < %(t)s/scans)" -le %(partial)d ]; then printf '%(part)s'; else printf '%(scan)s'; fi ;;
  list_networks) printf '%(saved)s' ;;
  select_network) [ "$2" = 0 ] && echo new > %(t)s/state || echo old > %(t)s/state ;;
esac
""" % {"t": tmp_path, "freq": freq, "partial": partial_scans,
       "part": PARTIAL.replace("\t", "\\t").replace("\n", "\\n"),
       "scan": (scan or SCAN).replace("\t", "\\t").replace("\n", "\\n"),
       "saved": SAVED.replace("\t", "\\t").replace("\n", "\\n")})
    (bin_dir / "ip").write_text("#!/bin/bash\necho 'inet 192.0.2.9/24'\n")
    (bin_dir / "sleep").write_text("#!/bin/bash\n")
    for f in ("wpa_cli", "ip", "sleep"):
        p = bin_dir / f
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    script = """
set -eu
log () { echo "LOG: $*"; }
WIFI_SWITCH_FLAG=%s/switching
archive_is_reachable () { [ -e "$WIFI_SWITCH_FLAG" ] && echo flag >> %s/calls; [ "$(cat %s/state)" = old ] || [ %s = yes ]; }
%s
%s
prefer_5ghz %s
[ ! -e "$WIFI_SWITCH_FLAG" ] || echo "FLAG LEFT"
""" % (tmp_path, tmp_path, tmp_path, "yes" if reachable_after_switch else "no", func,
       "exec 9> $WIFI_SWITCH_FLAG.lock; flock 9" if locked else "", args)
    env = dict(os.environ, PATH="%s:%s" % (bin_dir, os.environ["PATH"]))
    out = subprocess.check_output(["bash", "-c", script], env=env).decode()
    return out, (tmp_path / "calls").read_text().splitlines(), state.read_text().strip()


def test_moves_to_the_strongest_saved_5ghz_network(tmp_path):
    out, calls, state = run(tmp_path)
    assert "moving Wi-Fi to 5 GHz: Home-5G (-66 dBm" in out and "on 5 GHz now" in out
    assert "select_network 0" in calls and "enable_network all" in calls
    pin = calls.index("set_network 0 bssid aa:aa:aa:aa:aa:02")
    assert pin < calls.index("select_network 0") < calls.index("set_network 0 bssid any")
    assert state == "new"


def test_goes_back_if_the_archive_is_not_reachable(tmp_path):
    out, calls, state = run(tmp_path, reachable_after_switch=False)
    assert "going back" in out
    assert calls.index("select_network 0") < calls.index("select_network 1")
    assert state == "old"


def test_leaves_5ghz_alone(tmp_path):
    out, calls, state = run(tmp_path, freq="5200")
    assert out == "" and calls == ["status"]


def test_rescans_when_a_scan_misses_the_5ghz_networks(tmp_path):
    out, calls, state = run(tmp_path, partial_scans=2)
    assert calls.count("scan") == 3
    assert "moving Wi-Fi to 5 GHz: Home-5G (-66 dBm" in out and state == "new"


def test_gives_up_after_three_scans(tmp_path):
    out, calls, state = run(tmp_path, partial_scans=9)
    assert calls.count("scan") == 3 and "select_network 0" not in calls
    assert "no saved 5 GHz network in range" in out and state == "old"


def test_flags_the_switch_so_archiving_rides_it_out(tmp_path):
    out, calls, state = run(tmp_path)
    assert "flag" in calls and "FLAG LEFT" not in out and state == "new"


def test_one_at_a_time(tmp_path):
    out, calls, state = run(tmp_path, locked=True)
    assert calls == [] and state == "old"


def test_watcher_check_scans_once_and_stays_quiet(tmp_path):
    out, calls, state = run(tmp_path, partial_scans=9, args="1 quiet")
    assert calls.count("scan") == 1 and out == "" and state == "old"
