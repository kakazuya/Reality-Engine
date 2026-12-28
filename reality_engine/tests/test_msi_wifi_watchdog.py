"""Offline unit tests for MSI pre-login Wi-Fi recovery watchdog and task installer."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from reality_engine.scripts import msi_wifi_watchdog as wd  # noqa: E402
from reality_engine.scripts import patrol  # noqa: E402

T0 = 1_700_000_000
INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install_msi_wifi_watchdog_task.ps1"


def _write_cfg(tmp_path: Path, profiles=("HomeWiFi", "BackupWiFi"), **extra) -> Path:
    cfg = tmp_path / "config.json"
    data = {"approved_profiles": list(profiles), **extra}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def _wifi_probe(
    *,
    wlansvc_running=True,
    wlan_query_ok=True,
    scan_ok=True,
    scan_empty=None,
    profiles_query_ok=None,
    radio_state="on",
    connected=False,
    visible=(),
    saved=None,
    gateway="192.0.2.1",
):
    def probe(approved):
        approved_set = set(approved)
        vis_list = list(visible)
        vis_approved = [p for p in vis_list if p in approved_set]
        if scan_empty is None:
            is_empty = len(vis_list) == 0
        else:
            is_empty = bool(scan_empty)
        return {
            "wlansvc_running": wlansvc_running,
            "wlan_query_ok": wlan_query_ok,
            "scan_ok": scan_ok,
            "scan_empty": is_empty,
            "profiles_query_ok": (saved is not None) if profiles_query_ok is None else profiles_query_ok,
            "radio_state": radio_state,
            "connected": connected,
            "visible_approved_profiles": vis_approved,
            "saved_approved_profiles": [p for p in saved if p in approved_set] if saved is not None else None,
            "profile_visible": bool(vis_approved),
            "gateway": gateway,
        }
    return probe


def test_healthy_ethernet_never_touches_wifi(tmp_path):
    cfg = _write_cfg(tmp_path)
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = []
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": True, "gateway": "192.0.2.1"},
        probe_wifi_fn=lambda _a: calls.append("wifi") or {},
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
        start_wlansvc_fn=lambda: calls.append("wlansvc") or True,
        connect_profile_fn=lambda p: calls.append(("connect", p)) or True,
    )
    assert out["wrote_status"] is True and out["exit_code"] == 0
    assert calls == []
    rec = json.loads(status.read_text(encoding="utf-8"))
    assert rec["job"] == "msi-wifi-watch" and rec["machine"] == "MSI"
    assert rec["state"] == "working" and rec["watch_state"] == "healthy"
    assert rec["link_kind"] == "ethernet" and rec["action"] == "none"
    assert rec["gateway_ok"] is True and rec["tailscale_ok"] is True
    assert rec["consecutive_failures"] == 0 and rec["next_retry_at"] is None
    assert len(status.read_bytes()) <= wd.MAX_STATUS_BYTES
    assert patrol.check(patrol.tidy(rec))["job"] == "msi-wifi-watch"


def test_healthy_wifi_no_reconnect_and_no_disk_spam(tmp_path):
    cfg = _write_cfg(tmp_path)
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    connects = []
    kwargs = dict(
        config_path=cfg,
        state_path=state,
        status_path=status,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=True, visible=("HomeWiFi",)),
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
        start_wlansvc_fn=lambda: connects.append("wlansvc") or True,
        connect_profile_fn=lambda p: connects.append(p) or True,
    )
    first = wd.tick(now=T0, **kwargs)
    assert first["wrote_status"] is True and first["wrote_state"] is True
    assert first["status"]["link_kind"] == "wifi"
    assert first["status"]["watch_state"] == "healthy"
    # Subsequent healthy ticks within 30 minutes perform ZERO writes.
    second = wd.tick(now=T0 + 120, **kwargs)
    assert second["wrote_status"] is False and second["wrote_state"] is False
    # After 30 minutes, one heartbeat write occurs.
    third = wd.tick(now=T0 + 1800, **kwargs)
    assert third["wrote_status"] is True and third["wrote_state"] is True
    assert connects == []


def test_prelogin_disconnected_connects_approved_profile_only(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    connected = []
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(
            connected=False,
            visible=("EvilNeighborWiFi", "HomeWiFi"),
            saved=("EvilNeighborWiFi", "HomeWiFi"),
            gateway=None,
        ),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        start_wlansvc_fn=lambda: False,
        connect_profile_fn=lambda p: connected.append(p) or True,
    )
    assert connected == ["HomeWiFi"]
    assert out["status"]["action"] == "connect_approved"
    assert out["status"]["watch_state"] == "recovering"
    assert out["status"]["consecutive_failures"] == 1
    assert out["status"]["next_retry_at"] == wd.now_iso(T0 + 120)
    # No profile SSID leaked into public status file.
    assert "HomeWiFi" not in status.read_text(encoding="utf-8")
    assert "EvilNeighborWiFi" not in status.read_text(encoding="utf-8")


def test_missing_or_empty_allowlist_fails_closed(tmp_path):
    missing_cfg = tmp_path / "does_not_exist.json"
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    connects = []
    out = wd.tick(
        config_path=missing_cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("HomeWiFi",), saved=("HomeWiFi",)),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: connects.append(p) or True,
    )
    assert connects == []
    assert out["status"]["watch_state"] == "blocked_no_allowlist"
    assert out["status"]["state"] == "blocked"
    assert out["status"]["action"] == "blocked_no_allowlist"

    empty_cfg = _write_cfg(tmp_path, profiles=())
    out2 = wd.tick(
        config_path=empty_cfg,
        state_path=state,
        status_path=status,
        now=T0 + 120,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("HomeWiFi",), saved=("HomeWiFi",)),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: connects.append(p) or True,
    )
    assert connects == []
    assert out2["status"]["watch_state"] == "blocked_no_allowlist"


def test_unapproved_visible_network_never_connected(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    connects = []
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("RogueAP",), saved=("RogueAP",)),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: connects.append(p) or True,
    )
    assert connects == []
    assert out["status"]["action"] == "no_approved_profile_visible"


def test_exponential_backoff_cap_and_recovery_reset(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    attempts = []

    def run(ts, healthy=False):
        return wd.tick(
            config_path=cfg,
            state_path=state,
            status_path=status,
            now=ts,
            probe_ethernet_fn=lambda: {"up": False, "gateway": None},
            probe_wifi_fn=_wifi_probe(connected=healthy, visible=("HomeWiFi",), saved=("HomeWiFi",)),
            probe_gateway_fn=lambda _g: healthy,
            probe_tailscale_fn=lambda _t: healthy,
            connect_profile_fn=lambda p: attempts.append((ts, p)) or False,
        )

    r1 = run(T0)
    assert len(attempts) == 1 and r1["status"]["next_retry_at"] == wd.now_iso(T0 + 120)
    # Within 120s backoff -> skipped.
    r_skip = run(T0 + 60)
    assert len(attempts) == 1 and r_skip["status"]["action"] == "backoff_skip"
    # Subsequent backoff schedule: 120 -> 240 -> 480 -> 900 -> 900 cap.
    t = T0 + 120
    r2 = run(t)
    assert len(attempts) == 2 and r2["status"]["next_retry_at"] == wd.now_iso(t + 240)
    t += 240
    r3 = run(t)
    assert len(attempts) == 3 and r3["status"]["next_retry_at"] == wd.now_iso(t + 480)
    t += 480
    r4 = run(t)
    assert len(attempts) == 4 and r4["status"]["next_retry_at"] == wd.now_iso(t + 900)
    t += 900
    r5 = run(t)
    assert len(attempts) == 5 and r5["status"]["next_retry_at"] == wd.now_iso(t + 900)

    # Recovery resets failure count and backoff.
    rec = run(t + 60, healthy=True)
    assert rec["status"]["watch_state"] == "healthy"
    assert rec["status"]["consecutive_failures"] == 0
    assert rec["status"]["next_retry_at"] is None


def test_wlansvc_stopped_starts_service_bounded(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    started = []
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(wlansvc_running=False),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        start_wlansvc_fn=lambda: started.append("start") or True,
        connect_profile_fn=lambda _p: started.append("connect") or True,
    )
    assert started == ["start"]
    assert out["status"]["action"] == "start_wlansvc"
    assert out["status"]["consecutive_failures"] == 1


def test_corrupt_state_quarantined_and_recovered(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    state.write_text("{corrupt json", encoding="utf-8")
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": True, "gateway": "192.0.2.1"},
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    assert out["quarantined"] is True
    assert list(tmp_path.glob("state.json.broken-*"))
    assert json.loads(state.read_text(encoding="utf-8"))["version"] == wd.STATE_VERSION


def test_secrets_rejected_in_config_and_absent_from_status(tmp_path):
    bad_cfg = tmp_path / "config.json"
    bad_cfg.write_text(json.dumps({"approved_profiles": ["HomeWiFi"], "password": "secret"}), encoding="utf-8")
    cfg, err = wd.load_config(bad_cfg)
    assert cfg is None and err == "blocked_no_allowlist"
    with pytest.raises(ValueError):
        wd._build_status(
            now=T0,
            patrol_state="working",
            watch_state="healthy",
            radio_state="on",
            link_kind="wifi",
            profile_visible=True,
            gateway_ok=True,
            tailscale_ok=True,
            action="password=leak",
            consecutive_failures=0,
            next_retry_at=None,
        )


def test_installer_static_contract_and_checkonly(tmp_path):
    text = INSTALLER.read_text(encoding="utf-8")
    assert "NT AUTHORITY\\SYSTEM" in text
    assert "LogonType = 5" in text
    assert "RunLevel = 1" in text
    assert "Triggers.Create(8)" in text
    assert "PT2M" in text
    assert "Hidden = $true" in text
    assert "MultipleInstances = 2" in text
    assert "-CheckOnly" in text and "-Remove" in text
    assert "LogonType = 3" not in text

    if os.name != "nt":
        pytest.skip("Task Scheduler COM check runs on Windows")
    dummy_pyw = tmp_path / "pythonw.exe"
    dummy_pyw.write_bytes(b"")
    dummy_script = INSTALLER.parent / "msi_wifi_watchdog.py"
    proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(INSTALLER),
            "-Pythonw", str(dummy_pyw),
            "-Script", str(dummy_script),
            "-CheckOnly",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "definition ok" in proc.stdout


def _cp(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _fake_runner(monkeypatch, handlers):
    calls = []

    def fake_run(argv, timeout=15):
        calls.append(list(argv))
        key = " ".join(argv).lower()
        for prefix, resp in handlers:
            if prefix in key:
                if callable(resp):
                    return resp(argv)
                return resp
        return _cp("", "unhandled command", returncode=1)

    monkeypatch.setattr(wd, "_run_cmd", fake_run)
    return calls


# --- Finding 1 (CRITICAL): netsh wlan show interfaces rc=1 on healthy link ---

def test_interfaces_rc1_healthy_gateway_and_tailscale_never_reconnects(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("", "Location permission is required.", returncode=1)),
        ("netsh wlan show networks", _cp("SSID 1 : HomeWiFi\n", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp(
            "Network Destination        Netmask          Gateway       Interface  Metric\n"
            "          0.0.0.0          0.0.0.0      192.0.2.1    192.0.2.1     35\n"
        )),
        ("ping -n 1", _cp("Reply from 192.0.2.1: bytes=32 time=2ms TTL=64\n", returncode=0)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": True}}))),
    ])

    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    assert out["status"]["state"] == "working"
    assert out["status"]["watch_state"] == "healthy"
    assert out["status"]["radio_state"] == "unknown"
    assert out["status"]["wlan_query_ok"] is False
    assert out["status"]["gateway_ok"] is True
    assert out["status"]["tailscale_ok"] is True
    assert out["status"]["action"] == "none"
    assert not any("connect" in argv for argv in calls)
    assert not any("start-service" in " ".join(argv).lower() for argv in calls)


def test_both_netsh_wlan_rc1_healthy_tailscale_stays_working(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("", returncode=1)),
        ("netsh interface show interface", _cp(
            "Admin State    State          Type             Interface Name\n"
            "-------------------------------------------------------------------------\n"
            "Enabled        Connected      Dedicated        Wi-Fi\n"
        )),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("", "Location permission denied", returncode=1)),
        ("netsh wlan show networks", _cp("", "Location permission denied", returncode=1)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      192.0.2.1    192.0.2.1     35\n"
        )),
        ("ping -n 1", _cp("Request timed out.\n", returncode=1)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": True}}))),
    ])

    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    assert out["status"]["state"] == "working"
    assert out["status"]["watch_state"] == "healthy"
    assert out["status"]["wlan_query_ok"] is False
    assert out["status"]["tailscale_ok"] is True
    assert out["status"]["gateway_ok"] is False
    assert not any("connect" in argv for argv in calls)


# --- Finding 2 (HIGH): scan rc=1 or empty falls back to approved profiles ---

def test_scan_rc1_disconnected_falls_back_to_approved_saved_profile(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi", "BackupWiFi"))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp(
            "    State                  : disconnected\n"
            "    Radio status           : Hardware On\n"
            "                             Software On\n"
        )),
        ("netsh wlan show networks", _cp("", "Location permission is required.", returncode=1)),
        ("netsh wlan show profiles", _cp(
            "    All User Profile     : OtherNet\n"
            "    All User Profile     : BackupWiFi\n"
            "    All User Profile     : HomeWiFi\n"
        )),
        ("route print 0.0.0.0", _cp("", returncode=0)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": False}}))),
        ("netsh wlan connect", _cp("Connection request was completed successfully.\n", returncode=0)),
    ])

    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    connect_calls = [argv for argv in calls if argv[:3] == ["netsh", "wlan", "connect"]]
    assert connect_calls == [["netsh", "wlan", "connect", "name=HomeWiFi"]]
    assert out["status"]["action"] == "connect_approved"
    assert out["status"]["state"] == "working"
    assert out["status"]["watch_state"] == "recovering"


def test_scan_empty_disconnected_falls_back_even_when_profiles_query_rc1(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("    State                  : disconnected\n")),
        ("netsh wlan show networks", _cp("There are 0 networks currently visible.\n", returncode=0)),
        ("netsh wlan show profiles", _cp("", "denied", returncode=1)),
        ("route print 0.0.0.0", _cp("", returncode=0)),
        ("tailscale status --json", _cp("", returncode=1)),
        ("netsh wlan connect", _cp("ok\n", returncode=0)),
    ])

    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    connect_calls = [argv for argv in calls if argv[:3] == ["netsh", "wlan", "connect"]]
    assert connect_calls == [["netsh", "wlan", "connect", "name=HomeWiFi"]]
    assert out["status"]["action"] == "connect_approved"


# --- Finding 3 (HIGH): rotate approved profiles A -> B -> A ---

def test_profile_rotation_across_approved_profiles(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("A", "B"))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    tried = []
    t = T0
    for expected_delay in (120, 240, 480, 900):
        out = wd.tick(
            config_path=cfg,
            state_path=state,
            status_path=status,
            now=t,
            probe_ethernet_fn=lambda: {"up": False, "gateway": None},
            probe_wifi_fn=_wifi_probe(connected=False, visible=("A", "B"), saved=("A", "B"), gateway=None),
            probe_gateway_fn=lambda _g: False,
            probe_tailscale_fn=lambda _t: False,
            connect_profile_fn=lambda p: tried.append(p) or False,
        )
        assert out["status"]["action"] == "connect_approved"
        t += expected_delay

    assert tried == ["A", "B", "A", "B"]

    # Recovery resets rotation back to A on a subsequent outage.
    wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=t,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=True, visible=("A", "B"), saved=("A", "B")),
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=t + 120,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("A", "B"), saved=("A", "B"), gateway=None),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: tried.append(p) or False,
    )
    assert tried == ["A", "B", "A", "B", "A"]


# --- Finding 4 (MEDIUM): multi-line Radio status parsing ---

def test_multiline_radio_status_software_off(monkeypatch):
    _fake_runner(monkeypatch, [
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp(
            "There is 1 interface on the system:\n\n"
            "    Name                   : Wi-Fi\n"
            "    State                  : disconnected\n"
            "    Radio status           : Hardware On\n"
            "                             Software Off\n\n"
            "    Hosted network status  : Not available\n"
        )),
        ("netsh wlan show networks", _cp("", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp("", returncode=0)),
    ])
    probe = wd._default_probe_wifi(("HomeWiFi",))
    assert probe["radio_state"] in ("off", "software_off")


def test_multiline_radio_status_hardware_off(monkeypatch):
    _fake_runner(monkeypatch, [
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp(
            "    State                  : disconnected\n"
            "    Radio status           : Hardware Off\n"
            "                             Software On\n"
        )),
        ("netsh wlan show networks", _cp("", returncode=0)),
        ("netsh wlan show profiles", _cp("", returncode=0)),
        ("route print 0.0.0.0", _cp("", returncode=0)),
    ])
    probe = wd._default_probe_wifi(("HomeWiFi",))
    assert probe["radio_state"] in ("off", "hardware_off")


def test_radio_software_off_reports_failed_no_connect(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp(
            "    State                  : disconnected\n"
            "    Radio status           : Hardware On\n"
            "                             Software Off\n"
        )),
        ("netsh wlan show networks", _cp("SSID 1 : HomeWiFi\n", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp("", returncode=0)),
        ("tailscale status --json", _cp("", returncode=1)),
    ])
    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    assert out["status"]["watch_state"] == "radio_off"
    assert out["status"]["state"] == "failed"
    assert not any("connect" in argv for argv in calls)


# --- Finding 5 (MEDIUM): clock step backwards clamps next_retry_at ---

def test_clock_step_backwards_clamps_next_retry_at_and_persists(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    state.write_text(json.dumps({
        "version": wd.STATE_VERSION,
        "consecutive_failures": 1,
        "attempt_index": 1,
        "next_retry_at": T0 + 10_000_000,
        "last_status_write_at": T0,
        "last_signature": None,
    }), encoding="utf-8")

    attempts = []
    r1 = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("HomeWiFi",), saved=("HomeWiFi",), gateway=None),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: attempts.append(p) or False,
    )
    assert r1["status"]["action"] == "backoff_skip"
    assert r1["status"]["next_retry_at"] == wd.now_iso(T0 + 900)
    # Persisted on disk so future ticks do not keep re-clamping relative to now.
    saved_state = json.loads(state.read_text(encoding="utf-8"))
    assert saved_state["next_retry_at"] == T0 + 900

    # At T0 + 900, retry resumes normally.
    r2 = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0 + 900,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=False, visible=("HomeWiFi",), saved=("HomeWiFi",), gateway=None),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: False,
        connect_profile_fn=lambda p: attempts.append(p) or False,
    )
    assert attempts == ["HomeWiFi"]
    assert r2["status"]["action"] == "connect_approved"


# --- Finding 6 (MEDIUM): ping-blocked router with Tailscale healthy & early recovery working ---

def test_ping_blocked_router_with_tailscale_ok_is_healthy(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    connects = []
    out = wd.tick(
        config_path=cfg,
        state_path=state,
        status_path=status,
        now=T0,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=True, visible=("HomeWiFi",), gateway="192.0.2.1"),
        probe_gateway_fn=lambda _g: False,
        probe_tailscale_fn=lambda _t: True,
        connect_profile_fn=lambda p: connects.append(p) or True,
    )
    assert connects == []
    assert out["status"]["state"] == "working"
    assert out["status"]["watch_state"] == "healthy"
    assert out["status"]["gateway_ok"] is False
    assert out["status"]["tailscale_ok"] is True


def test_early_recovery_and_backoff_stay_working_until_sustained_failure(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"

    def run(ts):
        return wd.tick(
            config_path=cfg,
            state_path=state,
            status_path=status,
            now=ts,
            probe_ethernet_fn=lambda: {"up": False, "gateway": None},
            probe_wifi_fn=_wifi_probe(connected=False, visible=("HomeWiFi",), saved=("HomeWiFi",), gateway=None),
            probe_gateway_fn=lambda _g: False,
            probe_tailscale_fn=lambda _t: False,
            connect_profile_fn=lambda _p: False,
        )

    r1 = run(T0)
    assert r1["status"]["consecutive_failures"] == 1
    assert r1["status"]["state"] == "working"

    r1_backoff = run(T0 + 60)
    assert r1_backoff["status"]["action"] == "backoff_skip"
    assert r1_backoff["status"]["state"] == "working"

    r2 = run(T0 + 120)
    assert r2["status"]["consecutive_failures"] == 2
    assert r2["status"]["state"] == "working"

    r3 = run(T0 + 120 + 240)
    assert r3["status"]["consecutive_failures"] == 3
    assert r3["status"]["state"] == "failed"


# --- Finding 7 (LOW): exclude virtual adapters, detect renamed physical Ethernet NIC ---

def test_ethernet_probe_excludes_vethernet_and_detects_renamed_physical_nic(monkeypatch):
    # Case A: Get-NetAdapter returns only virtual/Wi-Fi adapters up (fallback/netsh not needed)
    _fake_runner(monkeypatch, [
        ("get-netadapter", _cp(json.dumps([
            {
                "Name": "vEthernet (Default Switch)",
                "InterfaceDescription": "Hyper-V Virtual Ethernet Adapter",
                "Status": "Up",
                "PhysicalMediaType": "802.3",
                "HardwareInterface": False,
            },
            {
                "Name": "Wi-Fi",
                "InterfaceDescription": "Intel(R) Wi-Fi 6 AX201",
                "Status": "Up",
                "PhysicalMediaType": "Native 802.11",
                "HardwareInterface": True,
            },
        ]))),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      192.0.2.1    192.0.2.1     35\n"
        )),
    ])
    assert wd._default_probe_ethernet() == {"up": False, "gateway": None}

    # Case B: Get-NetAdapter returns renamed physical Ethernet NIC "Office LAN"
    _fake_runner(monkeypatch, [
        ("get-netadapter", _cp(json.dumps({
            "Name": "Office LAN",
            "InterfaceDescription": "Realtek PCIe GbE Family Controller",
            "Status": "Up",
            "PhysicalMediaType": "802.3",
            "HardwareInterface": True,
        }))),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      10.0.0.1    10.0.0.15     25\n"
        )),
    ])
    assert wd._default_probe_ethernet() == {"up": True, "gateway": "10.0.0.1"}

    # Case C: netsh fallback excludes vEthernet and Tailscale, detects renamed "Office LAN"
    _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("", "unavailable", returncode=1)),
        ("netsh interface show interface", _cp(
            "Admin State    State          Type             Interface Name\n"
            "-------------------------------------------------------------------------\n"
            "Enabled        Connected      Dedicated        vEthernet (Default Switch)\n"
            "Enabled        Connected      Dedicated        Tailscale\n"
            "Enabled        Connected      Dedicated        Wi-Fi\n"
        )),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      192.0.2.1    192.0.2.1     35\n"
        )),
    ])
    assert wd._default_probe_ethernet() == {"up": False, "gateway": None}

    _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("", "unavailable", returncode=1)),
        ("netsh interface show interface", _cp(
            "Admin State    State          Type             Interface Name\n"
            "-------------------------------------------------------------------------\n"
            "Enabled        Connected      Dedicated        vEthernet (Default Switch)\n"
            "Enabled        Connected      Dedicated        Office LAN\n"
        )),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      10.0.0.1    10.0.0.15     25\n"
        )),
    ])
    assert wd._default_probe_ethernet() == {"up": True, "gateway": "10.0.0.1"}


# --- Hardening: expected_s present and patrol.classify handles refresh vs stall ---

def test_status_expected_s_patrol_alive_and_dead_detection(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    kwargs = dict(
        config_path=cfg,
        state_path=state,
        status_path=status,
        probe_ethernet_fn=lambda: {"up": True, "gateway": "192.0.2.1"},
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    wd.tick(now=T0, **kwargs)
    rec1 = patrol.check(patrol.tidy(json.loads(status.read_text(encoding="utf-8"))))
    assert rec1["numbers"]["expected_s"] == 2400

    # First sight at T0 -> healthy progress
    _prio1, msg1, entry1 = patrol.classify(rec1, None, T0, "", False)
    assert msg1.startswith("progress ")

    # Refreshed at T0 + 1800 -> NOT stalled at T0 + 2500
    wd.tick(now=T0 + 1800, **kwargs)
    rec2 = patrol.check(patrol.tidy(json.loads(status.read_text(encoding="utf-8"))))
    _prio2, msg2, _entry2 = patrol.classify(rec2, entry1, T0 + 2500, "", False)
    assert msg2.startswith("progress ")

    # Frozen at T0 (dead watchdog) -> STALLED at T0 + 2400
    _prio_dead, msg_dead, _entry_dead = patrol.classify(rec1, entry1, T0 + 2400, "", False)
    assert msg_dead.startswith("stalled ")


# --- Follow-up A: backward clock step > 10 min refreshes healthy heartbeat ---

def test_backward_clock_step_refreshes_healthy_heartbeat_and_avoids_false_stall(tmp_path):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    kwargs = dict(
        config_path=cfg,
        state_path=state,
        status_path=status,
        probe_ethernet_fn=lambda: {"up": True, "gateway": "192.0.2.1"},
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    wd.tick(now=T0, **kwargs)
    rec0 = patrol.check(patrol.tidy(json.loads(status.read_text(encoding="utf-8"))))
    _p0, _m0, entry0 = patrol.classify(rec0, None, T0, "", False)

    # Simulate clock stepping back > 10 min (last_status_write_at is 1000 s in the future).
    raw_state = json.loads(state.read_text(encoding="utf-8"))
    raw_state["last_status_write_at"] = T0 + 1000
    state.write_text(json.dumps(raw_state), encoding="utf-8")

    r_step = wd.tick(now=T0, **kwargs)
    assert r_step["wrote_status"] is True
    assert json.loads(state.read_text(encoding="utf-8"))["last_status_write_at"] == T0

    # No disk spam on the immediately following healthy tick.
    r_quiet = wd.tick(now=T0 + 120, **kwargs)
    assert r_quiet["wrote_status"] is False

    # Normal 30-min heartbeat fires again so patrol stays non-stalled at T0 + 2400.
    r_hb = wd.tick(now=T0 + 1800, **kwargs)
    assert r_hb["wrote_status"] is True
    rec_hb = patrol.check(patrol.tidy(json.loads(status.read_text(encoding="utf-8"))))
    _p_hb, msg_hb, _e_hb = patrol.classify(rec_hb, entry0, T0 + 2400, "", False)
    assert msg_hb.startswith("progress ")


# --- Follow-up B: degraded & no_approved_profile_visible stay working on ticks 1-2 ---

def test_degraded_and_no_approved_profile_escalate_only_on_third_tick(tmp_path):
    # Case 1: degraded (connected, gateway & Tailscale unreachable)
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state1, status1 = tmp_path / "s1.json", tmp_path / "st1.json"
    connects1 = []
    for idx, expected_state in enumerate(("working", "working", "failed"), start=1):
        out = wd.tick(
            config_path=cfg,
            state_path=state1,
            status_path=status1,
            now=T0 + (idx - 1) * 120,
            probe_ethernet_fn=lambda: {"up": False, "gateway": None},
            probe_wifi_fn=_wifi_probe(connected=True, visible=("HomeWiFi",), gateway="192.0.2.1"),
            probe_gateway_fn=lambda _g: False,
            probe_tailscale_fn=lambda _t: False,
            connect_profile_fn=lambda p: connects1.append(p) or True,
        )
        assert out["status"]["watch_state"] == "degraded"
        assert out["status"]["action"] == "none"
        assert out["status"]["consecutive_failures"] == idx
        assert out["status"]["state"] == expected_state
    assert connects1 == []

    # Recovery resets consecutive_failures to 0.
    rec1 = wd.tick(
        config_path=cfg,
        state_path=state1,
        status_path=status1,
        now=T0 + 360,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=True, visible=("HomeWiFi",), gateway="192.0.2.1"),
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    assert rec1["status"]["watch_state"] == "healthy"
    assert rec1["status"]["consecutive_failures"] == 0

    # Case 2: no_approved_profile_visible
    state2, status2 = tmp_path / "s2.json", tmp_path / "st2.json"
    connects2 = []
    for idx, expected_state in enumerate(("working", "working", "failed"), start=1):
        out = wd.tick(
            config_path=cfg,
            state_path=state2,
            status_path=status2,
            now=T0 + (idx - 1) * 120,
            probe_ethernet_fn=lambda: {"up": False, "gateway": None},
            probe_wifi_fn=_wifi_probe(connected=False, visible=("RogueAP",), saved=("RogueAP",), gateway=None),
            probe_gateway_fn=lambda _g: False,
            probe_tailscale_fn=lambda _t: False,
            connect_profile_fn=lambda p: connects2.append(p) or True,
        )
        assert out["status"]["action"] == "no_approved_profile_visible"
        assert out["status"]["watch_state"] == "disconnected"
        assert out["status"]["consecutive_failures"] == idx
        assert out["status"]["state"] == expected_state
    assert connects2 == []

    rec2 = wd.tick(
        config_path=cfg,
        state_path=state2,
        status_path=status2,
        now=T0 + 360,
        probe_ethernet_fn=lambda: {"up": False, "gateway": None},
        probe_wifi_fn=_wifi_probe(connected=True, visible=("HomeWiFi",), gateway="192.0.2.1"),
        probe_gateway_fn=lambda _g: True,
        probe_tailscale_fn=lambda _t: True,
    )
    assert rec2["status"]["watch_state"] == "healthy"
    assert rec2["status"]["consecutive_failures"] == 0


# --- Follow-up C: interfaces rc=1 + live OS default route -> degraded, 0 connects ---

def test_interfaces_rc1_with_live_default_route_is_degraded_never_reconnects(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",), gateway="10.9.9.9")
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("", "Location permission is required.", returncode=1)),
        ("netsh wlan show networks", _cp("SSID 1 : HomeWiFi\n", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp(
            "          0.0.0.0          0.0.0.0      192.0.2.1    192.0.2.1     35\n"
        )),
        ("ping -n 1", _cp("Request timed out.\n", returncode=1)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": False}}))),
    ])

    for idx, expected_state in enumerate(("working", "working", "failed"), start=1):
        out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0 + (idx - 1) * 120)
        assert out["status"]["wlan_query_ok"] is False
        assert out["status"]["watch_state"] == "degraded"
        assert out["status"]["action"] == "none"
        assert out["status"]["consecutive_failures"] == idx
        assert out["status"]["state"] == expected_state
    assert not any("connect" in argv for argv in calls)


def test_interfaces_rc1_without_os_default_route_ignores_static_cfg_gateway_and_connects(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",), gateway="192.0.2.1")
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("", "Location permission is required.", returncode=1)),
        ("netsh wlan show networks", _cp("SSID 1 : HomeWiFi\n", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp("", returncode=0)),
        ("ping -n 1", _cp("Request timed out.\n", returncode=1)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": False}}))),
        ("netsh wlan connect", _cp("Connection request was completed successfully.\n", returncode=0)),
    ])

    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    connect_calls = [argv for argv in calls if argv[:3] == ["netsh", "wlan", "connect"]]
    assert connect_calls == [["netsh", "wlan", "connect", "name=HomeWiFi"]]
    assert out["status"]["action"] == "connect_approved"
    assert out["status"]["watch_state"] == "recovering"
    assert out["status"]["state"] == "working"


def test_persistent_routes_only_returns_none_and_allows_connect(tmp_path, monkeypatch):
    route_out = (
        "===========================================================================\n"
        "Interface List\n"
        "  12...aa bb cc dd ee ff ......Intel(R) Wi-Fi 6 AX201\n"
        "===========================================================================\n"
        "\n"
        "IPv4 Route Table\n"
        "===========================================================================\n"
        "Active Routes:\n"
        "  None\n"
        "Persistent Routes:\n"
        "  Network Address          Netmask  Gateway Address  Metric\n"
        "          0.0.0.0          0.0.0.0      192.0.2.1  Default\n"
        "===========================================================================\n"
    )
    cfg = _write_cfg(tmp_path, profiles=("HomeWiFi",))
    state, status = tmp_path / "state.json", tmp_path / "msi-wifi-watch.json"
    calls = _fake_runner(monkeypatch, [
        ("get-netadapter", _cp("[]", returncode=0)),
        ("sc.exe query wlansvc", _cp("        STATE              : 4  RUNNING\n")),
        ("netsh wlan show interfaces", _cp("", "Location permission is required.", returncode=1)),
        ("netsh wlan show networks", _cp("SSID 1 : HomeWiFi\n", returncode=0)),
        ("netsh wlan show profiles", _cp("    All User Profile     : HomeWiFi\n", returncode=0)),
        ("route print 0.0.0.0", _cp(route_out, returncode=0)),
        ("ping -n 1", _cp("Request timed out.\n", returncode=1)),
        ("tailscale status --json", _cp(json.dumps({"BackendState": "Running", "Self": {"Online": False}}))),
        ("netsh wlan connect", _cp("Connection request was completed successfully.\n", returncode=0)),
    ])

    assert wd._default_gateway() is None
    out = wd.tick(config_path=cfg, state_path=state, status_path=status, now=T0)
    connect_calls = [argv for argv in calls if argv[:3] == ["netsh", "wlan", "connect"]]
    assert connect_calls == [["netsh", "wlan", "connect", "name=HomeWiFi"]]
    assert out["status"]["action"] == "connect_approved"
    assert out["status"]["watch_state"] == "recovering"
    assert out["status"]["state"] == "working"
