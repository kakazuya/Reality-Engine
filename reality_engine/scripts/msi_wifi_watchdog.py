"""Pre-login MSI-local Wi-Fi recovery watchdog (offline-safe, SYSTEM task).

Runs as NT AUTHORITY\\SYSTEM at boot and every 2 minutes on MSI (User2) via
install_msi_wifi_watchdog_task.ps1. Probes read-only first and never touches a
healthy Ethernet or Wi-Fi link. Retries only approved saved Wi-Fi profiles from
a local allowlist (public profile names only, never keys/passwords) with
exponential backoff (120 -> 240 -> 480 -> 900 s cap). Writes public status JSON
compatible with patrol.py only on state change or every 30 minutes while healthy.

No credentials, Wi-Fi keys, tokens, or personal data are read, logged, or saved.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

JOB = "msi-wifi-watch"
AREA = "msi-connectivity-recovery"
OWNER = "MSI"
MACHINE = "MSI"
STATE_VERSION = 1

DEFAULT_BASE_DIR = Path("D:/Eastern/wifi_watch")
DEFAULT_CONFIG_PATH = DEFAULT_BASE_DIR / "config.json"
DEFAULT_STATE_PATH = DEFAULT_BASE_DIR / "state.json"
DEFAULT_LOCK_PATH = DEFAULT_BASE_DIR / "state.lock"
DEFAULT_STATUS_PATH = Path("D:/Eastern/status/msi-wifi-watch.json")

BACKOFF_STEPS = (120, 240, 480, 900)
MAX_BACKOFF_SECONDS = max(BACKOFF_STEPS)
SUSTAINED_FAILURE_THRESHOLD = 3
HEALTHY_HEARTBEAT_S = 1800
STATUS_EXPECTED_S = 2400
MAX_STATUS_BYTES = 1500
CMD_TIMEOUT_S = 15
GATEWAY_TIMEOUT_S = 2.0
RADIO_OFF_STATES = frozenset({"off", "hardware_off", "software_off"})

VIRTUAL_ADAPTER_RE = re.compile(
    r"(?i)(vethernet|virtual|hyper-v|\bwsl\b|vmware|vbox|virtualbox|"
    r"tailscale|loopback|bluetooth|wi-fi direct|\btap\b|\btun\b|"
    r"teredo|isatap|wan miniport|npcap|vpn|wireguard|zerotier|hamachi|docker)"
)
WIRELESS_ADAPTER_RE = re.compile(
    r"(?i)(\bwi-?fi\b|wireless|\bwlan\b|802\.11)"
)

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-()]{0,63}\Z")
SECRET_RE = re.compile(
    r"(?i)@|bearer |\bsk-|api[_-]?key|password|passphrase|key[_-]?material|"
    r"\bpsk\b|token=|account[_ -]?id|providerInstanceId|://[^/ ]+:"
)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


class Busy(RuntimeError):
    """Another watchdog tick currently holds the sidecar lock."""


def now_iso(ts: int | float) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_json(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def has_secret(data: object) -> bool:
    try:
        text = encode_json(data).decode("utf-8", "replace")
    except (TypeError, ValueError):
        return True
    return bool(SECRET_RE.search(text))


def atomic_write_json(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = encode_json(data)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(raw)
            fh.flush()
            fh.close()
            tmp.replace(path)
        finally:
            try:
                fh.close()
            except OSError:
                pass
            tmp.unlink(missing_ok=True)


@contextmanager
def sidecar_lock(lock_path: Path):
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path.resolve()).lower()
    with _THREAD_LOCKS_GUARD:
        tlock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    if not tlock.acquire(blocking=False):
        raise Busy("watchdog tick already running")
    fh = None
    try:
        fh = open(lock_path, "a+b")
        try:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            pass
        except OSError as exc:
            raise Busy("watchdog lock busy") from exc
        yield
    finally:
        if fh is not None:
            try:
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except (ImportError, OSError):
                pass
            fh.close()
        tlock.release()


def backoff_delay(consecutive_failures: int) -> int:
    idx = min(max(int(consecutive_failures) - 1, 0), len(BACKOFF_STEPS) - 1)
    return BACKOFF_STEPS[idx]


def is_safe_profile_name(name: object) -> bool:
    return (isinstance(name, str) and bool(PROFILE_NAME_RE.fullmatch(name))
            and not SECRET_RE.search(name))


def _valid_ip(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def _valid_targets(raw: object) -> tuple[tuple[str, int], ...]:
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, int]] = []
    for item in raw:
        if (isinstance(item, (list, tuple)) and len(item) == 2
                and _valid_ip(item[0]) and type(item[1]) is int and 0 < item[1] < 65536):
            out.append((str(item[0]).strip(), item[1]))
    return tuple(out)


def load_config(config_path: Path) -> tuple[dict | None, str | None]:
    """Load public allowlist config. Fails closed on missing, empty, or unsafe values."""
    path = Path(config_path)
    if not path.exists():
        return None, "blocked_no_allowlist"
    try:
        raw = json.loads(path.read_bytes())
    except (OSError, ValueError, UnicodeDecodeError):
        return None, "blocked_no_allowlist"
    if not isinstance(raw, dict) or has_secret(raw):
        return None, "blocked_no_allowlist"
    profiles_raw = raw.get("approved_profiles")
    if not isinstance(profiles_raw, list):
        return None, "blocked_no_allowlist"
    profiles: list[str] = []
    for item in profiles_raw:
        if is_safe_profile_name(item) and item not in profiles:
            profiles.append(item)
    if not profiles:
        return None, "blocked_no_allowlist"
    return {
        "approved_profiles": tuple(profiles),
        "gateway": _valid_ip(raw.get("gateway")),
        "tailscale_targets": _valid_targets(raw.get("tailscale_targets")),
    }, None


def _valid_gateway_ip(value: object) -> str | None:
    s = _valid_ip(value)
    if not s:
        return None
    addr = ipaddress.ip_address(s)
    if addr.is_unspecified or addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return None
    return s


def fresh_state() -> dict:
    return {
        "version": STATE_VERSION,
        "consecutive_failures": 0,
        "attempt_index": 0,
        "next_retry_at": None,
        "last_status_write_at": None,
        "last_signature": None,
    }


def _quarantine(path: Path, now: int) -> None:
    target = path.with_name(f"{path.name}.broken-{int(now)}")
    counter = 1
    while target.exists():
        target = path.with_name(f"{path.name}.broken-{int(now)}-{counter}")
        counter += 1
    try:
        path.replace(target)
    except OSError:
        pass


def _load_state_with_meta(state_path: Path, now: int) -> tuple[dict, bool, bool]:
    path = Path(state_path)
    if not path.exists():
        return fresh_state(), False, False
    try:
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict):
            raise ValueError("not dict")
        if type(raw.get("version")) is not int or raw["version"] != STATE_VERSION:
            raise ValueError("bad version")
        fails = raw.get("consecutive_failures")
        if type(fails) is not int or fails < 0:
            raise ValueError("bad consecutive_failures")
        attempt_index = raw.get("attempt_index", fails)
        if type(attempt_index) is not int or attempt_index < 0:
            raise ValueError("bad attempt_index")
        for key in ("next_retry_at", "last_status_write_at"):
            val = raw.get(key)
            if val is not None and (type(val) is not int or val < 0):
                raise ValueError(f"bad {key}")
        sig = raw.get("last_signature")
        if sig is not None and not isinstance(sig, list):
            raise ValueError("bad last_signature")
        next_retry_at = raw.get("next_retry_at")
        clamped = False
        if next_retry_at is not None:
            max_allowed = int(now) + MAX_BACKOFF_SECONDS
            if next_retry_at > max_allowed:
                next_retry_at = max_allowed
                clamped = True
        return {
            "version": STATE_VERSION,
            "consecutive_failures": fails,
            "attempt_index": attempt_index,
            "next_retry_at": next_retry_at,
            "last_status_write_at": raw.get("last_status_write_at"),
            "last_signature": sig,
        }, False, clamped
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        _quarantine(path, now)
        return fresh_state(), True, False


def load_state(state_path: Path, now: int) -> tuple[dict, bool]:
    state, quarantined, _clamped = _load_state_with_meta(state_path, now)
    return state, quarantined


def _run_cmd(argv: list[str], timeout: float = CMD_TIMEOUT_S) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        shell=False,
        creationflags=NO_WINDOW,
    )


def _parse_kv_output(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        if key and key not in out:
            out[key] = v.strip()
    return out


def _parse_radio_status(text: str) -> str:
    """Parse Windows 'Radio status' including multi-line Hardware/Software continuation."""
    found = False
    parts: list[str] = []
    for line in text.splitlines():
        if not found:
            m = re.match(r"^\s*Radio\s+status\s*:\s*(.*)$", line, re.IGNORECASE)
            if m:
                found = True
                parts.append(m.group(1).strip().lower())
        else:
            stripped = line.strip()
            if not stripped or ":" in stripped:
                break
            parts.append(stripped.lower())
    if not found:
        return "unknown"
    combined = " ".join(parts)
    hw_off = bool(re.search(r"\bhardware\s+off\b", combined))
    sw_off = bool(re.search(r"\bsoftware\s+off\b", combined))
    if hw_off and sw_off:
        return "off"
    if hw_off:
        return "hardware_off"
    if sw_off:
        return "software_off"
    if re.search(r"\boff\b", combined):
        return "off"
    if re.search(r"\bhardware\s+on\b|\bsoftware\s+on\b|\bon\b", combined):
        return "on"
    return "unknown"


def _default_gateway() -> str | None:
    try:
        proc = _run_cmd(["route", "print", "0.0.0.0"], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in proc.stdout.splitlines():
        if line.strip().lower().startswith("persistent routes"):
            break
        parts = line.split()
        # Active Routes rows have 5 columns: Dest Netmask Gateway Interface Metric.
        if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
            gw = _valid_gateway_ip(parts[2])
            if gw:
                return gw
    return None


def _is_physical_ethernet_adapter(item: dict) -> bool:
    status = str(item.get("Status") or "").strip().lower()
    if status != "up":
        return False
    if item.get("HardwareInterface") is False:
        return False
    name = str(item.get("Name") or "")
    desc = str(item.get("InterfaceDescription") or "")
    media = str(item.get("PhysicalMediaType") or "")
    combined = f"{name} {desc}"
    if VIRTUAL_ADAPTER_RE.search(combined):
        return False
    if media:
        media_low = media.lower()
        if WIRELESS_ADAPTER_RE.search(media_low) or "bluetooth" in media_low:
            return False
        if "802.3" in media_low or "ethernet" in media_low:
            return True
        if "unspecified" in media_low and not WIRELESS_ADAPTER_RE.search(combined):
            return True
        return False
    return not WIRELESS_ADAPTER_RE.search(combined)


def _default_probe_ethernet() -> dict:
    # Prefer Get-NetAdapter -Physical to avoid virtual adapters and catch renamed wired NICs.
    try:
        ps = _run_cmd(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "Get-NetAdapter -Physical | "
                "Select-Object Name,InterfaceDescription,Status,PhysicalMediaType,HardwareInterface | "
                "ConvertTo-Json -Compress",
            ],
            timeout=5,
        )
        if ps.returncode == 0:
            raw = ps.stdout.strip()
            if not raw:
                return {"up": False, "gateway": None}
            data = json.loads(raw)
            items = [data] if isinstance(data, dict) else data
            if not isinstance(items, list):
                raise ValueError("unexpected Get-NetAdapter json")
            up = any(_is_physical_ethernet_adapter(it) for it in items if isinstance(it, dict))
            return {"up": up, "gateway": _default_gateway() if up else None}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    # Fallback: parse netsh interface show interface with strict virtual/wireless exclusion.
    try:
        proc = _run_cmd(["netsh", "interface", "show", "interface"], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {"up": False, "gateway": None}
    if proc.returncode != 0:
        return {"up": False, "gateway": None}
    up = False
    for line in proc.stdout.splitlines():
        m = re.match(r"^\s*(\S+)\s+(\S+)\s+(\S+)\s+(.+?)\s*$", line)
        if not m:
            continue
        admin_state, conn_state, iface_type, iface_name = m.groups()
        if admin_state.lower() != "enabled" or conn_state.lower() != "connected":
            continue
        if iface_type.lower() != "dedicated":
            continue
        if VIRTUAL_ADAPTER_RE.search(iface_name) or WIRELESS_ADAPTER_RE.search(iface_name):
            continue
        up = True
        break
    return {"up": up, "gateway": _default_gateway() if up else None}


def _query_wlansvc() -> bool | None:
    try:
        proc = _run_cmd(["sc.exe", "query", "WlanSvc"], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        if "STATE" in line.upper():
            return "RUNNING" in line.upper()
    return None


def _default_probe_wifi(approved_profiles: tuple[str, ...]) -> dict:
    wlansvc_running = _query_wlansvc()
    gateway = _default_gateway()
    if wlansvc_running is False:
        return {
            "wlansvc_running": False,
            "wlan_query_ok": False,
            "scan_ok": False,
            "scan_empty": True,
            "profiles_query_ok": False,
            "radio_state": "unknown",
            "connected": False,
            "visible_approved_profiles": [],
            "saved_approved_profiles": [],
            "profile_visible": False,
            "gateway": gateway,
        }
    radio_state = "unknown"
    connected = False
    wlan_query_ok = False
    try:
        iface = _run_cmd(["netsh", "wlan", "show", "interfaces"], timeout=5)
        wlan_query_ok = iface.returncode == 0
        if wlan_query_ok:
            kv = _parse_kv_output(iface.stdout)
            if "there is no wireless interface" in iface.stdout.lower():
                radio_state = "absent"
            else:
                state_val = kv.get("state", "").lower()
                connected = state_val == "connected"
                parsed_radio = _parse_radio_status(iface.stdout)
                if parsed_radio != "unknown":
                    radio_state = parsed_radio
                elif connected or state_val == "disconnected":
                    radio_state = "on"
    except (OSError, subprocess.SubprocessError):
        pass

    visible_set: set[str] = set()
    scan_ok = False
    try:
        nets = _run_cmd(["netsh", "wlan", "show", "networks"], timeout=8)
        scan_ok = nets.returncode == 0
        if scan_ok:
            for line in nets.stdout.splitlines():
                m = re.match(r"^\s*SSID\s+\d+\s*:\s*(.+?)\s*$", line)
                if m and m.group(1):
                    visible_set.add(m.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    scan_empty = len(visible_set) == 0

    saved_set: set[str] = set()
    profiles_query_ok = False
    try:
        profs = _run_cmd(["netsh", "wlan", "show", "profiles"], timeout=5)
        profiles_query_ok = profs.returncode == 0
        if profiles_query_ok:
            for line in profs.stdout.splitlines():
                m = re.match(r"^\s*All User Profile\s*:\s*(.+?)\s*$", line)
                if m and m.group(1):
                    saved_set.add(m.group(1))
    except (OSError, subprocess.SubprocessError):
        pass

    visible_approved = [p for p in approved_profiles if p in visible_set]
    saved_approved = [p for p in approved_profiles if p in saved_set]
    return {
        "wlansvc_running": wlansvc_running,
        "wlan_query_ok": wlan_query_ok,
        "scan_ok": scan_ok,
        "scan_empty": scan_empty,
        "profiles_query_ok": profiles_query_ok,
        "radio_state": radio_state,
        "connected": connected,
        "visible_approved_profiles": visible_approved,
        "saved_approved_profiles": saved_approved,
        "profile_visible": bool(visible_approved),
        "gateway": gateway,
    }


def _default_probe_gateway(gateway_ip: str | None) -> bool:
    ip = _valid_ip(gateway_ip)
    if not ip:
        return False
    try:
        proc = _run_cmd(["ping", "-n", "1", "-w", "1000", ip], timeout=GATEWAY_TIMEOUT_S + 2)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _default_probe_tailscale(targets: tuple[tuple[str, int], ...]) -> bool:
    try:
        proc = _run_cmd(["tailscale", "status", "--json"], timeout=5)
        if proc.returncode == 0:
            data = json.loads(proc.stdout)
            if isinstance(data, dict) and data.get("BackendState") == "Running":
                self_node = data.get("Self") or {}
                if isinstance(self_node, dict) and self_node.get("Online") is True:
                    if not targets:
                        return True
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    for host, port in targets:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except OSError:
            continue
    return False


def _default_start_wlansvc() -> bool:
    # Verify stopped right before attempting Start-Service (never touch running WlanSvc).
    if _query_wlansvc() is not False:
        return False
    try:
        proc = _run_cmd(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Start-Service -Name WlanSvc -ErrorAction Stop"],
            timeout=CMD_TIMEOUT_S,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _default_connect_profile(profile_name: str) -> bool:
    if not is_safe_profile_name(profile_name):
        return False
    try:
        proc = _run_cmd(["netsh", "wlan", "connect", f"name={profile_name}"], timeout=CMD_TIMEOUT_S)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _build_status(
    *,
    now: int,
    patrol_state: str,
    watch_state: str,
    radio_state: str,
    link_kind: str,
    profile_visible: bool,
    gateway_ok: bool,
    tailscale_ok: bool,
    action: str,
    consecutive_failures: int,
    next_retry_at: int | None,
    wlan_query_ok: bool | None = None,
) -> dict:
    ts = now_iso(now)
    blocker = ""
    if patrol_state in ("blocked", "failed"):
        blocker = f"{watch_state} ({action})" if action != "none" else watch_state
    status = {
        "job": JOB,
        "area": AREA,
        "owner": OWNER,
        "machine": MACHINE,
        "state": patrol_state,
        "watch_state": watch_state,
        "at": ts,
        "updated": ts,
        "radio_state": radio_state,
        "wlan_query_ok": wlan_query_ok,
        "link_kind": link_kind,
        "profile_visible": bool(profile_visible),
        "gateway_ok": bool(gateway_ok),
        "tailscale_ok": bool(tailscale_ok),
        "action": action,
        "consecutive_failures": int(consecutive_failures),
        "next_retry_at": now_iso(next_retry_at) if next_retry_at is not None else None,
        # Keep only expected_s in numbers so patrol.classify tracks `updated` for stall detection
        # instead of hashing static boolean metrics and falsely stalling a healthy watchdog.
        "numbers": {
            "expected_s": STATUS_EXPECTED_S,
        },
        "next": f"{watch_state} {link_kind}"[:80],
        "blocker": blocker[:80],
    }
    raw = encode_json(status)
    if len(raw) > MAX_STATUS_BYTES:
        raise ValueError(f"status payload exceeds {MAX_STATUS_BYTES} bytes: {len(raw)}")
    if has_secret(status):
        raise ValueError("secret detected in status payload")
    return status


def _status_signature(status: dict) -> list:
    return [
        status["state"],
        status["watch_state"],
        status["radio_state"],
        status.get("wlan_query_ok"),
        status["link_kind"],
        status["profile_visible"],
        status["gateway_ok"],
        status["tailscale_ok"],
        status["action"],
        status["consecutive_failures"],
    ]


def tick(
    *,
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    state_path: Path | str = DEFAULT_STATE_PATH,
    status_path: Path | str = DEFAULT_STATUS_PATH,
    lock_path: Path | str | None = None,
    now: int | None = None,
    probe_ethernet_fn=None,
    probe_wifi_fn=None,
    probe_gateway_fn=None,
    probe_tailscale_fn=None,
    start_wlansvc_fn=None,
    connect_profile_fn=None,
) -> dict:
    """Execute one bounded watchdog tick. Safe and idempotent."""
    now = int(time.time() if now is None else now)
    config_path = Path(config_path)
    state_path = Path(state_path)
    status_path = Path(status_path)
    lock_path = Path(lock_path) if lock_path is not None else state_path.with_name("state.lock")

    probe_ethernet_fn = probe_ethernet_fn or _default_probe_ethernet
    probe_wifi_fn = probe_wifi_fn or _default_probe_wifi
    probe_gateway_fn = probe_gateway_fn or _default_probe_gateway
    probe_tailscale_fn = probe_tailscale_fn or _default_probe_tailscale
    start_wlansvc_fn = start_wlansvc_fn or _default_start_wlansvc
    connect_profile_fn = connect_profile_fn or _default_connect_profile

    try:
        with sidecar_lock(lock_path):
            state, quarantined, clamped = _load_state_with_meta(state_path, now)
            old_state = dict(state)
            cfg, cfg_err = load_config(config_path)
            approved = cfg["approved_profiles"] if cfg else ()
            cfg_gateway = cfg["gateway"] if cfg else None
            ts_targets = cfg["tailscale_targets"] if cfg else ()

            fails = state["consecutive_failures"]
            attempt_index = state["attempt_index"]
            next_retry_at = state["next_retry_at"]
            action = "none"
            radio_state = "unknown"
            wlan_query_ok: bool | None = None
            link_kind = "none"
            profile_visible = False
            gateway_ok = False
            tailscale_ok = False
            patrol_state = "failed"
            watch_state = "disconnected"

            # 1. Read-only Ethernet probe first; never touch Wi-Fi if wired link is healthy.
            eth = probe_ethernet_fn() or {}
            eth_up = bool(eth.get("up"))
            if eth_up:
                gateway_ok = bool(probe_gateway_fn(eth.get("gateway") or cfg_gateway))
                tailscale_ok = bool(probe_tailscale_fn(ts_targets))
                if gateway_ok or tailscale_ok:
                    link_kind = "ethernet"
                    patrol_state = "working"
                    watch_state = "healthy"
                    fails = 0
                    attempt_index = 0
                    next_retry_at = None

            # 2. If Ethernet is not healthy, probe Wi-Fi read-only and always probe reachability.
            if watch_state != "healthy":
                wifi = probe_wifi_fn(approved) or {}
                wlansvc_running = wifi.get("wlansvc_running")
                wlan_query_ok = wifi.get("wlan_query_ok")
                if wlan_query_ok is not None:
                    wlan_query_ok = bool(wlan_query_ok)
                radio_state = str(wifi.get("radio_state") or "unknown")
                connected = bool(wifi.get("connected"))
                visible_raw = wifi.get("visible_approved_profiles") or []
                saved_raw = wifi.get("saved_approved_profiles")
                profiles_query_ok = wifi.get("profiles_query_ok")
                scan_failed_or_empty = (wifi.get("scan_ok") is False) or (wifi.get("scan_empty") is True)
                visible_approved = [p for p in visible_raw if p in approved and is_safe_profile_name(p)]
                saved_set = (
                    {p for p in saved_raw if p in approved and is_safe_profile_name(p)}
                    if saved_raw is not None else None
                )
                if visible_approved:
                    if saved_set is not None and profiles_query_ok is not False:
                        candidates = [p for p in visible_approved if p in saved_set]
                    else:
                        candidates = visible_approved
                elif scan_failed_or_empty:
                    # Scan failed or returned empty: fall back to approved saved profiles (or allowlist
                    # if profile enumeration itself failed). Still blocked if allowlist is absent/empty.
                    if saved_set is not None and profiles_query_ok is not False:
                        candidates = [p for p in approved if p in saved_set and is_safe_profile_name(p)]
                    else:
                        candidates = [p for p in approved if is_safe_profile_name(p)]
                else:
                    candidates = []
                profile_visible = bool(visible_approved)

                gateway_ok = bool(probe_gateway_fn(wifi.get("gateway") or cfg_gateway))
                tailscale_ok = bool(probe_tailscale_fn(ts_targets))

                if gateway_ok or tailscale_ok:
                    link_kind = "wifi" if connected else ("ethernet" if eth_up else "unknown")
                    patrol_state = "working"
                    watch_state = "healthy"
                    fails = 0
                    attempt_index = 0
                    next_retry_at = None
                elif wlansvc_running is False:
                    if next_retry_at is not None and now < next_retry_at:
                        action = "backoff_skip"
                        watch_state = "backoff"
                        patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"
                    else:
                        fails += 1
                        next_retry_at = now + backoff_delay(fails)
                        started = bool(start_wlansvc_fn())
                        action = "start_wlansvc"
                        if started:
                            watch_state = "recovering"
                            patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"
                        else:
                            watch_state = "disconnected"
                            patrol_state = "failed"
                elif cfg_err == "blocked_no_allowlist":
                    # Fail closed when disconnected and allowlist is absent/empty.
                    action = "blocked_no_allowlist"
                    patrol_state = "blocked"
                    watch_state = "blocked_no_allowlist"
                elif connected or (wlan_query_ok is False and bool(wifi.get("gateway"))):
                    # Associated link (or live OS default route when WLAN query failed) with
                    # neither gateway nor Tailscale reachable: never blindly reset/reconnect.
                    link_kind = "wifi" if connected else ("ethernet" if eth_up else "unknown")
                    action = "none"
                    watch_state = "degraded"
                    fails += 1
                    patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"
                elif radio_state in RADIO_OFF_STATES:
                    action = "none"
                    watch_state = "radio_off"
                    patrol_state = "failed"
                elif not candidates:
                    action = "no_approved_profile_visible"
                    watch_state = "disconnected"
                    fails += 1
                    patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"
                elif next_retry_at is not None and now < next_retry_at:
                    action = "backoff_skip"
                    watch_state = "backoff"
                    patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"
                else:
                    target_profile = candidates[attempt_index % len(candidates)]
                    attempt_index += 1
                    fails += 1
                    next_retry_at = now + backoff_delay(fails)
                    ok = bool(connect_profile_fn(target_profile))
                    action = "connect_approved"
                    watch_state = "recovering" if ok else "disconnected"
                    patrol_state = "working" if fails < SUSTAINED_FAILURE_THRESHOLD else "failed"

            status = _build_status(
                now=now,
                patrol_state=patrol_state,
                watch_state=watch_state,
                radio_state=radio_state,
                link_kind=link_kind,
                profile_visible=profile_visible,
                gateway_ok=gateway_ok,
                tailscale_ok=tailscale_ok,
                action=action,
                consecutive_failures=fails,
                next_retry_at=next_retry_at,
                wlan_query_ok=wlan_query_ok,
            )
            sig = _status_signature(status)
            last_write = state["last_status_write_at"]
            should_write_status = (
                clamped
                or not status_path.exists()
                or sig != state["last_signature"]
                or (
                    watch_state == "healthy"
                    and (last_write is None or now < last_write or now - last_write >= HEALTHY_HEARTBEAT_S)
                )
            )

            state["consecutive_failures"] = fails
            state["attempt_index"] = attempt_index
            state["next_retry_at"] = next_retry_at
            state["last_signature"] = sig
            if should_write_status:
                atomic_write_json(status_path, status)
                state["last_status_write_at"] = now

            wrote_status = should_write_status
            wrote_state = quarantined or clamped or wrote_status or state != old_state
            if wrote_state:
                atomic_write_json(state_path, state)

            return {
                "busy": False,
                "quarantined": quarantined,
                "wrote_status": wrote_status,
                "wrote_state": wrote_state,
                "status": status,
                "exit_code": 0,
            }
    except Busy:
        return {
            "busy": True,
            "quarantined": False,
            "wrote_status": False,
            "wrote_state": False,
            "status": None,
            "exit_code": 0,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MSI pre-login Wi-Fi recovery watchdog")
    parser.add_argument("command", choices=("tick", "status"), nargs="?", default="tick")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    parser.add_argument("--status", dest="status_path", default=str(DEFAULT_STATUS_PATH))
    args = parser.parse_args(argv)
    if args.command == "status":
        p = Path(args.status_path)
        if not p.exists():
            print(json.dumps({"job": JOB, "machine": MACHINE, "present": False}))
            return 0
        print(p.read_text(encoding="utf-8", errors="replace"))
        return 0
    result = tick(config_path=args.config, state_path=args.state, status_path=args.status_path)
    return int(result["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
