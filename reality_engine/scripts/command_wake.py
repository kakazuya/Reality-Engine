"""Self-waking command round 3: look at what is wrong NOW (patrol --state-only) and send fixed words to the War Room when a present condition is new or still there. No history, acks or owner; gone conditions are deleted. One small JSON state file."""
import argparse, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
WAR_ROOM = "673466d7-0463-4e2c-854b-8e3da5eb9c0e"; NEON = "mcp:launch:9a610631cccfd08d040ce1d0a511f49d46139d39b7bdbbb3f2737233e2975e36"; CLAUDE_KEY = "claudeAgent/five_hour"
RND = "mcp:launch:dbe149fec1054abd6daffe6531712ac981cea17a21aeea07f05ee5359f06d8ab"
NEON_PAUSED = (1797964200, 1798395240)  # 22 Dec 2026 to 27 Dec 23:44 IST: no weekly limit left, the R&D Center (Astra) stands in
HOSTS, KINDS = ("PC", "MSI", "HP"), {"decision", "failed", "stalled", "unreachable", "review", "silent"}
SEVERE, NAME_RE = {"failed", "stalled", "unreachable", "silent"}, re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
DEFAULT_ROOT = Path(os.environ.get("REALITY_WAKE_ROOT", "D:/RealityEngine/controller/command/wake_shadow"))
REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_CHECKOUT = Path("C:/Users/user1/Downloads/Info_Diffusion_Model")
IST = timezone(timedelta(hours=5, minutes=30))
TASK_NAME, CAP_HOUR, CAP_DAY = "RealityEngineCommandWake", 6, 40
SEND_UNTIL = 88  # s after the start: patrol (80) and a last send (25) stay inside the task's 2 minutes, so the state is always saved
class Busy(RuntimeError): pass

@contextmanager
def acquire(root):
    root.mkdir(parents=True, exist_ok=True); fh = open(root / "wake.lock", "a+b")
    try:
        import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except (ImportError, OSError) as exc:
        fh.close(); raise Busy from exc
    try:
        yield
    finally: fh.close()
def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name); f.write(data)
    tmp.replace(path)
def _told(root):
    try: raw = json.loads((Path(root) / "policy_told.json").read_bytes())
    except (OSError, ValueError): return set()
    return {str(x) for x in raw} if isinstance(raw, list) else set()
def default_state():
    return {"conditions": {}, "misses": {h: 0 for h in HOSTS}, "war_sends": [], "war_fails": 0, "still_sent": None, "limit": {"pct": None, "reset": None, "low_at": None, "fired": None}, "policy_broken": None}
def load_state(root, now, write=True):
    path, state = root / "state.json", default_state()
    if not path.exists(): return state, False
    try:
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict): raise ValueError
    except (ValueError, OSError):
        if write:
            path.replace(root / f"state.json.broken-{int(now)}")
        return state, True
    state.update({k: raw[k] for k in state if k in raw})
    if not isinstance(state["conditions"], dict): state["conditions"] = {}
    return state, False
def real_present():
    script = REPO_ROOT / "reality_engine" / "scripts" / "patrol.py"
    proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(script), "--reader", "wake", "--state-only"], capture_output=True, timeout=80, cwd=str(REPO_ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)); return json.loads(proc.stdout.decode("utf-8", "replace"))
def real_sender(thread, message):
    if os.environ.get("REALITY_WAKE_DRYRUN"):
        return True
    exe = shutil.which("t3") or str(Path.home() / ".t3" / "bin" / "t3.cmd")
    try:
        return subprocess.run([exe, "thread", "send", thread, "-"], input=message.encode(), capture_output=True, timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError): return False
def real_quota():
    sys.path.insert(0, str(REPO_ROOT))
    from reality_engine.scripts import role_router as router
    windows, _ = router.snapshot(router.read(router.POLICY), router.CACHE)
    five = router.quota_summary(windows, datetime.now(timezone.utc)).get(CLAUDE_KEY) or {}
    return {"pct": five.get("remaining_pct"), "resets_at": five.get("resets_at"), "age_s": five.get("age_seconds")}
def real_thread(thread):
    """(status, last_ts) for a T3 thread, read as patrol.thread_status does."""
    uri = (Path.home() / ".t3/userdata/statev2.sqlite").resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=.3)) as db:
            row = db.execute("select status,completed_at,requested_at from orchestration_v2_projection_runs where thread_id=? order by ordinal desc limit 1", (thread,)).fetchone()
            if not row:
                return "", None
            waiting = db.execute("select 1 from orchestration_v2_projection_runtime_requests where thread_id=? and resolved_at is null limit 1", (thread,)).fetchone()
            status = "waiting" if waiting else "idle" if row[0] in ("completed", "cancelled", "failed", "interrupted") else "running" if row[0] == "running" else ""; when = row[1] or row[2]
            return status, (datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() if when else None)
    except sqlite3.Error:
        return "", None
def dur(seconds):
    m = int(seconds // 60)
    return f"{m}m" if m < 120 else f"{m // 60}h{m % 60:02d}m"
def limit_low(lim, now):
    return lim.get("pct") is not None and lim["pct"] < 5 and (not lim.get("reset") or lim["reset"] > now)
def deputy(now):
    return RND if NEON_PAUSED[0] <= now < NEON_PAUSED[1] else NEON
def caps_ok(state, now):
    state["war_sends"] = [t for t in state["war_sends"] if t > now - 86400]
    return sum(1 for t in state["war_sends"] if t > now - 3600) < CAP_HOUR and len(state["war_sends"]) < CAP_DAY
def bundle(keys, state, now, neon=False):
    lines = []
    if neon:
        reset = state["limit"].get("reset")
        if limit_low(state["limit"], now): lines.append(f"Opus is out {datetime.fromtimestamp(reset).strftime('until %H:%M ') if reset else ''}; act on these only")
        else: lines.append("The War Room did not take the message; act on these only")
    lines.append(f"command wake: {len(keys)} present")
    for key in sorted(keys, key=lambda k: state["conditions"][k]["first_seen"]):
        machine, job, kind, detail = key.split("/")
        if kind == "silent":
            line = f"{machine} silent"
        else:
            line = f"{kind} {machine}/{job}" + (f" {detail}" if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,19}", detail) else "")
        lines.append(f"{line} {dur(now - state['conditions'][key]['first_seen'])}")
    return "\n".join(lines)
def run_once(root=None, now=None, present_fn=None, sender_fn=None, quota_fn=None, thread_fn=None, dry=False):
    started = time.monotonic(); now = int(time.time() if now is None else now); root = Path(root or DEFAULT_ROOT)
    present_fn, sender_fn = present_fn or real_present, sender_fn or real_sender
    quota_fn, thread_fn = quota_fn or real_quota, thread_fn or real_thread
    try:
        with acquire(root):
            return _tick(root, now, present_fn, sender_fn, quota_fn, thread_fn, dry, started)
    except Busy:
        return {"busy": True, "sent": []}
def _tick(root, now, present_fn, sender_fn, quota_fn, thread_fn, dry, started):
    state, broken = load_state(root, now, write=not dry)
    try: got = present_fn() or {}
    except Exception:
        got = {"present": [{"machine": "PC", "job": "patrol", "kind": "failed", "detail": ""}], "machines": ["PC"]}
    conds_in, machines = got.get("present") or [], set(got.get("machines") or [])
    unreach = {c.get("machine") for c in conds_in if c.get("kind") == "unreachable"}
    for host in HOSTS:
        state["misses"][host] = state["misses"].get(host, 0) + 1 if host in unreach else 0 if host in machines else state["misses"].get(host, 0)
    old, present = state["conditions"], {}
    for c in conds_in:
        machine, kind, job = c.get("machine"), c.get("kind"), c.get("job") or ""
        if machine not in HOSTS or kind not in KINDS or not NAME_RE.match(job): continue
        if kind == "unreachable" and state["misses"].get(machine, 0) < 3: continue
        if kind == "silent" and (machine != "MSI" or state["misses"].get("MSI", 0) < 2): continue
        key = f"{machine}/{job}/{kind}/{c.get('detail') or '' if kind == 'review' else ''}"
        present[key] = old.get(key) or {"first_seen": now, "last_sent": None, "times_sent": 0, "neon_sent": None}
    if state["misses"].get("MSI", 0) >= 2:
        skey = "MSI/heartbeat/silent/"
        present[skey] = old.get(skey) or {"first_seen": now, "last_sent": None, "times_sent": 0, "neon_sent": None}
    # A machine that did not answer this look has not been repaired: what was open there stays open, already told.
    blind = unreach | (set(HOSTS) - machines) | ({"PC"} if any(c.get("job") == "patrol" for c in conds_in) else set())
    if not dry and root == DEFAULT_ROOT and present_fn is real_present:
        # A planner error cannot suppress a wake or trigger an extra send.
        try:
            if __package__:
                from . import dispatch
            else:
                sys.path.insert(0, str(REPO_ROOT))
                from reality_engine.scripts import dispatch
            dispatch.notify(pc_online="PC" not in blind)
        except Exception:
            print("Shadow planner unavailable", file=sys.stderr)
    present |= {k: c for k, c in old.items() if k.split("/")[0] in blind and k not in present and k.split("/")[2] != "unreachable"}
    state["conditions"] = present
    q, lim = quota_fn() or {}, state["limit"]
    reset = datetime.fromisoformat(q["resets_at"].replace("Z", "+00:00")).timestamp() if q.get("resets_at") else 0
    # An old reading still holds when it was low and its reset is ahead: within one window the limit only falls.
    if q.get("pct") is not None and ((q.get("age_s") or 0) <= 1800 or (q["pct"] < 20 and reset > now)):
        lim["pct"] = q["pct"]
        if q["pct"] < 20 and reset: lim["reset"], lim["low_at"] = reset, now
    limit_back = bool(lim.get("reset") and lim.get("fired") != lim["reset"] and now >= lim["reset"] + 300)
    status, last_ts = thread_fn(WAR_ROOM)
    due = [k for k, c in present.items() if c["last_sent"] is None or k.split("/")[2] not in ("review", "silent") and ((c["times_sent"] < 4 and now - c["last_sent"] >= 3600) or (c["times_sent"] >= 4 and now - c["last_sent"] >= 21600))]
    sent, would = [], []
    def send(thread, message):
        if dry:
            would.append((thread, message)); return True
        ok = bool(sender_fn(thread, message))
        if ok: sent.append((thread, message))
        return ok
    late = lambda: time.monotonic() - started > SEND_UNTIL  # too late is not a failed send: the next tick tells it
    def war(message):
        if late() or not caps_ok(state, now):
            return False
        if send(WAR_ROOM, message):
            state["war_sends"].append(now); state["war_fails"] = 0; return True
        state["war_fails"] += 1; return False
    def stand_in(message):
        if late() or not caps_ok(state, now) or not send(deputy(now), message):
            return False
        state["war_sends"].append(now); return True
    real_tick = not dry and root == DEFAULT_ROOT and present_fn is real_present and REPO_ROOT.resolve() == MAIN_CHECKOUT.resolve()
    try:
        if str(REPO_ROOT) not in sys.path: sys.path.insert(0, str(REPO_ROOT))
        from reality_engine.scripts import policy
        data = policy.load(policy.POLICY)
        if state.get("policy_broken"):
            state["policy_broken"] = None
        if real_tick:
            told = _told(root)
            expired = policy.due_expired(data, told, datetime.fromtimestamp(now, IST))
            if expired and war(policy.expiry_message(expired)):
                atomic(root / "policy_told.json", json.dumps(sorted(told | {r["id"] for r in expired})).encode())
    except Exception as exc:
        line = policy.broken(exc) if "policy" in locals() else f"POLICY REGISTER BROKEN: {' '.join(str(exc).split())}"[:400]
        if state.get("policy_broken") != line and war(line):
            state["policy_broken"] = line
    if broken: war("state file was broken; started empty")
    if limit_back and war("limit back"): lim["fired"], lim["pct"] = lim["reset"], None  # the old low reading no longer counts
    if status == "idle" and last_ts and now - last_ts >= 2700 and got.get("active") and (state["still_sent"] is None or now - state["still_sent"] >= 7200) and war("still running, look at it"):
        state["still_sent"] = now
    # Failed sends never lock the War Room out: it is tried first on every tick, the deputy only after that try failed.
    out_neon = limit_low(lim, now)
    if due and caps_ok(state, now):
        if out_neon:
            keys = [k for k in due if not present[k]["neon_sent"]]
            if keys and stand_in(bundle(keys, state, now, neon=True)):
                for k in keys: present[k]["neon_sent"] = now
        elif status == "running" and not any(k.split("/")[2] in SEVERE for k in due):
            pass
        elif war(bundle(due, state, now)):
            for k in due:
                present[k]["last_sent"], present[k]["times_sent"] = now, present[k]["times_sent"] + 1
        elif state["war_fails"] >= 2:
            keys = [k for k in due if not present[k]["neon_sent"]]
            if keys and stand_in(bundle(keys, state, now, neon=True)):
                for k in keys: present[k]["neon_sent"] = now
    if not dry:
        atomic(root / "state.json", json.dumps(state, sort_keys=True).encode())
    return {"busy": False, "sent": sent, "would_send": would, "conditions": len(present), "broken": broken, "capped": not caps_ok(state, now)}
def install_task(repo_root, remove=False):
    # wscript + run_hidden.vbs: "powershell -WindowStyle Hidden" flashes a window at every start.
    scripts = Path(repo_root) / "reality_engine" / "scripts"
    action = f'wscript.exe //B //Nologo "{scripts / "run_hidden.vbs"}" "{scripts / "wake_tick.cmd"}"'
    if remove:
        r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True, timeout=30); return {"ok": r.returncode == 0, "task": TASK_NAME, "removed": True}
    r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "MINUTE", "/MO", "5", "/TR", action, "/F"], capture_output=True, text=True, timeout=30)
    if r.returncode != 0: return {"ok": False, "error": (r.stdout + r.stderr)[:300]}
    try:
        q = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"], capture_output=True, text=True, timeout=30)
        xml_root, ns = ET.fromstring(q.stdout), {}
        if "}" in xml_root.tag:
            ns = {"t": xml_root.tag.split("}")[0].strip("{")}; ET.register_namespace("", ns["t"])
        settings = xml_root.find("t:Settings", ns) if ns else xml_root.find("Settings")
        for tag, val in (("DisallowStartIfOnBatteries", "false"), ("StopIfGoingOnBatteries", "false"), ("Hidden", "true"), ("MultipleInstancesPolicy", "IgnoreNew"), ("ExecutionTimeLimit", "PT2M")):
            el = settings.find(f"t:{tag}", ns) if ns else settings.find(tag)
            if el is not None: el.text = val
        p = Path(tempfile.gettempdir()) / "reality_wake_task.xml"
        p.write_text('<?xml version="1.0" encoding="UTF-16"?>' + ET.tostring(xml_root, encoding="unicode"), encoding="utf-8")
        subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(p), "/F"], capture_output=True, timeout=30)
    except Exception as exc:
        return {"ok": True, "task": TASK_NAME, "enabled": False, "action": action, "xml_patch_error": f"{type(exc).__name__}: {exc}"[:200]}
    subprocess.run(["schtasks", "/Change", "/TN", TASK_NAME, "/DISABLE"], capture_output=True, timeout=30); return {"ok": True, "task": TASK_NAME, "enabled": False, "action": action}
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("run").add_argument("--dry", action="store_true")
    sub.add_parser("status"); sub.add_parser("install"); sub.add_parser("remove")
    args = parser.parse_args(argv)
    if args.action in (None, "run"):
        out = run_once(root=args.root, dry=bool(getattr(args, "dry", False)))
        print(json.dumps(out.get("would_send") or out, default=str)); return 3 if out.get("busy") else 0
    if args.action == "status":
        state, broken = load_state(Path(args.root), int(time.time()), write=False)
        print(json.dumps({"conditions": len(state["conditions"]), "misses": state["misses"], "war_sends_24h": len(state["war_sends"]), "limit": state["limit"], "war_fails": state["war_fails"], "broken": broken})); return 0
    print(json.dumps(install_task(REPO_ROOT, remove=args.action == "remove"))); return 0
if __name__ == "__main__":
    sys.exit(main())
