"""T-241 ops gate: Shivam's operating rules as checks, so they are enforced, not remembered.

T-253 (Shivam, 5 Dec 2026: laptop ``agavaibh`` is main, workers only through T3 Code, HY4 Flash is paid) keeps only the
rules a script on this machine can really check. T3 ``delegate_task`` runs are not visible to these scripts, so the old
dsh/agy rules (no idle DeepSeek off-peak or Hydrogen in peak, at most 4 code workers) and the always-on hy4 loop rule are
gone rather than pretended; the Wolf/Eagle quota windows (24-26 Nov) ended and are dropped.

Rules (``ops_rules.json``, each with its source):
- heartbeat: a live ``job_watch wait`` of this account, but only while job_watch sees live work (a running registered
  job or runtime job); with nothing live there is nothing to watch;
- readers: two running ``v2.observations`` readers on one ``--out``, or a read-gate audit checkpoint of a reader output
  (``out_globs`` or a running ``--out``) that waits for a grade;
- quota: each listed account's weekly use is on pace for its target (none listed since T-253);
- ssd_only: no database under D:/RealityEngine changed in the last hour outside the allowed folders (MSI only);
- ssd_budget: today's bytes written to the SSD stay within its daily write budget (T-248), reported once a day. A host
  in ``uncapped_until_wear_pct`` (laptop ``agavaibh``, Shivam 9 Dec) has no cap while its latest wear reading in
  ``wear_log`` (``disk_health.py``) is below that percent and at most ``wear_max_age_days`` old; a reading at or above it
  (Shivam decides the new cap) or a stale/missing reading is reported once a day and the ``daily_gb`` cap applies.

``python -m reality_engine.scripts.ops_gate`` prints one ``RULE <name>: ...`` line per breach (exit 1) or ``ok``.
The Stop hook (``session_hooks.py stop``) blocks once on these lines (``cached_check``: reused for 5 minutes). Every
check is fast and fails open (a broken check prints a ``RULE ops_gate`` line, never an exception).
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import glob
import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import job_watch  # noqa: E402

RULES = Path(__file__).with_name("ops_rules.json")


def load_rules(path: Path | None = None) -> dict[str, Any]:
    return json.loads(Path(path or RULES).read_text(encoding="utf-8"))


def _cmdlines() -> list[str]:
    import psutil

    out = []
    for proc in psutil.process_iter(["cmdline"]):
        try:
            out.append(" ".join(proc.info.get("cmdline") or []))
        except Exception:  # noqa: BLE001 - a process that vanished is not a breach
            continue
    return out


def reader_outputs(rules: dict[str, Any], cmds: list[str]) -> set[str]:
    """Output DBs of page reads: the rules' globs plus every ``--out`` of a running ``v2.observations``."""
    outs = {p for g in rules["readers"]["out_globs"] for p in glob.glob(g)}
    for c in cmds:
        if "v2.observations" in c:
            m = re.search(r"--out[= ](\S+)", c)
            if m:
                outs.add(m.group(1))
    return {Path(o).as_posix() for o in outs}


def quota_lines(rules: dict[str, Any], now: dt.datetime) -> list[str]:
    q = rules["quota"]
    out = []
    for acc in q["accounts"]:
        start, end = dt.datetime.fromisoformat(acc["from"]), dt.datetime.fromisoformat(acc["by"])
        if not (start <= now <= end):
            continue
        try:
            st = json.loads(Path(acc["config"], "usage_status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        limits = st.get("rate_limits") or {}
        seven = (limits.get("seven_day") or {}).get("used_percentage")
        five = (limits.get("five_hour") or {}).get("used_percentage")
        if seven is not None and five is not None:
            from reality_engine.scripts import quota_pace
            u = {"five": float(five), "weekly": float(seven), "saved_at": st.get("_saved_at", ""),
                 "five_reset": int((limits.get("five_hour") or {}).get("resets_at") or 0)}
            quota_pace.record(acc["name"], u)
            k, _src = quota_pace.learned_k(acc["name"])
            p = quota_pace.plan(u, float(acc["target_pct"]), end, now, k)
            if float(five) < p["five_due_now"] - q.get("slack_pct", 10):
                p.update(name=acc["name"], k_source=_src)
                out.append("RULE quota: " + quota_pace.line(p) + f" - start more work ({acc['source']})")
        own = os.path.normcase(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")))
        mine = os.path.normcase(os.path.abspath(acc["config"])) == own    # the handoff is the full account's own job
        if mine and five is not None and float(five) >= q.get("five_hour_handoff_pct", 90):
            out.append(f"RULE quota: {acc['name']} 5-hour window at {five}% - hand work to the other manager, "
                       "Hydrogen or DeepSeek")
    return out


def _is_junction(path: str) -> bool:
    try:
        return os.path.islink(path) or Path(path).is_junction()
    except (OSError, AttributeError):
        return False


def ssd_lines(rules: dict[str, Any], now: dt.datetime) -> list[str]:
    cfg = rules["ssd_only"]
    if cfg.get("hosts") and socket.gethostname() not in cfg["hosts"]:
        return []
    root = Path(cfg["root"])
    allowed = set(cfg["allowed_dirs"])
    cutoff = now.timestamp() - 3600
    bad = []
    skip = set(cfg.get("skip_dirs", []))
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth == 0:
            # a junction (tg_build -> C:/RealityEngine/tg_build) points at the SSD, so it is not an HDD write
            dirnames[:] = [d for d in dirnames if d not in allowed and d not in skip
                           and not _is_junction(os.path.join(dirpath, d))]
        elif depth >= cfg.get("max_depth", 3):     # tg_build/<run>/cNN/cNN.db sits at depth 3; deeper is raw files
            dirnames[:] = []
        for name in filenames:
            if not (fnmatch.fnmatch(name, "*.db") or fnmatch.fnmatch(name, "*.db-wal")):
                continue
            try:
                if os.stat(os.path.join(dirpath, name)).st_mtime > cutoff:   # a WAL DB moves its -wal file
                    bad.append(os.path.join(dirpath, name))
            except OSError:
                continue
    return [f"RULE ssd_only: database written on the HDD in the last hour: {p} ({cfg['source']})" for p in bad[:5]]


def latest_wear(log: Path, host: str) -> dict | None:
    """Newest SSD wear row for ``host`` in the disk_health ledger (rows carrying ``wear_pct``), or None."""
    if not log.exists():
        return None
    best = None
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("host") == host and r.get("wear_pct") is not None and (best is None or r["at"] >= best["at"]):
            best = r
    return best


def ssd_budget_lines(rules: dict[str, Any], now: dt.datetime, host: str | None = None,
                     written: int | None = None, boot: float | None = None, state_dir: Path | None = None,
                     wear: dict | None | bool = False) -> list[str]:
    """Bytes written to the SSD today against its daily budget (T-248). The disk counter runs from boot, so the
    first check of a day (or after a reboot) stores a base; later checks add what was written since. Reported once a
    day, so a breach is seen at the end of a turn without blocking every later stop."""
    cfg = rules.get("ssd_budget")
    host = host or socket.gethostname()
    if not cfg or host not in cfg["daily_gb"]:
        return []
    if written is None or boot is None:
        import psutil  # noqa: PLC0415
        disk = cfg["disk"].get(host)
        counters = psutil.disk_io_counters(perdisk=True)
        if disk not in counters:
            return []
        written, boot = counters[disk].write_bytes, psutil.boot_time()
    folder = Path(state_dir or Path(__file__).resolve().parents[2] / cfg["state_dir"])
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{now:%Y-%m-%d}.json"
    st = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    boot = float(round(boot))   # Windows reports boot time with sub-second jitter between calls
    if "boot" not in st or abs(st["boot"] - boot) > 60:   # new day or a reboot: carry today's writes, counter restarts
        st["carried"] = st.get("carried", 0) + st.get("last", 0) - st.get("base", 0)
        # a boot today means the whole counter is today's; a boot before today leaves only "from now" countable
        booted_today = dt.datetime.fromtimestamp(boot).date() == now.date()
        st.update(boot=boot, base=0 if booted_today else written)
    st["last"] = written
    today = st["carried"] + written - st["base"]
    budget = cfg["daily_gb"][host] * 1e9
    lines = []
    limit_pct = cfg.get("uncapped_until_wear_pct", {}).get(host)
    if limit_pct is not None:   # Shivam 9 Dec: no cap while the drive's wear reading stays below limit_pct
        if wear is False:       # not injected by a test: read the ledger
            wear = latest_wear(Path(cfg.get("wear_log", "C:/RealityEngine/ledger/disk_health.jsonl")), host)
        age = (now - dt.datetime.fromisoformat(wear["at"])).days if wear else None
        if wear and age is not None and age <= cfg.get("wear_max_age_days", 8) and wear["wear_pct"] < limit_pct:
            f.write_text(json.dumps(st), encoding="utf-8")
            return []
        if not st.get("wear_reported"):
            st["wear_reported"] = True
            if wear and wear["wear_pct"] >= limit_pct:
                lines.append(f"RULE ssd_budget: {host} SSD wear reading is {wear['wear_pct']}% ({wear['at'][:10]}), at or "
                             f"above {limit_pct}%: the no-cap ruling of 9 Dec ends, ask Shivam for the new daily budget; "
                             f"{budget / 1e9:.0f} GB/day applies meanwhile ({cfg['source']})")
            else:
                lines.append(f"RULE ssd_budget: no SSD wear reading for {host} in the last "
                             f"{cfg.get('wear_max_age_days', 8)} days, so the no-cap ruling cannot be confirmed: run "
                             f"python -m reality_engine.scripts.disk_health (elevated; CrystalDiskInfo on this laptop); "
                             f"{budget / 1e9:.0f} GB/day applies meanwhile")
    if today > budget and not st.get("reported"):
        st["reported"] = True
        lines.append(f"RULE ssd_budget: {today / 1e9:.0f} GB written to the SSD today, budget {budget / 1e9:.0f} GB - find "
                     f"the job (resource watchdog / run ledger) and apply docs/SSD_WRITE_PROTOCOL.md ({cfg['source']})")
    f.write_text(json.dumps(st), encoding="utf-8")
    return lines


PAUSE_FILE = Path("D:/RealityEngine/hy4_out/OPS_PAUSED.txt")


def paused_reason(pause_file: Path | None = None) -> str:
    """T-245 (Shivam 26 Nov: operations stop by 08:00 27 Nov, then cleanup only): the first line of the pause file.

    While the file exists the checkpoint-grade rule stays quiet (a stop Shivam ordered is not a breach); the heartbeat,
    two-readers, quota and SSD rules still run. Delete the file to resume.
    """
    path = Path(pause_file or PAUSE_FILE)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return (text.splitlines()[0] if text else "paused") or "paused"


def check(now: dt.datetime | None = None, rules: dict[str, Any] | None = None,
          cmdlines: list[str] | None = None, pause_file: Path | None = None) -> list[str]:
    now = now or dt.datetime.now()
    rules = rules or load_rules()
    lines: list[str] = []
    paused = paused_reason(pause_file)
    # T-253: a heartbeat only while job_watch sees live work; T3 delegate runs are invisible here, so not asked for
    live = job_watch.live_jobs() or job_watch.live_registered()
    if live and not job_watch.waiter_alive(owner=job_watch.waiter_owner()):
        lines.append(f"RULE heartbeat: job_watch sees live work but no live job_watch wait of this account "
                     f"({job_watch.waiter_owner()}) - arm `python reality_engine/scripts/job_watch.py wait "
                     f"--timeout-seconds {rules['heartbeat']['max_timeout_s']}` in the background "
                     f"({rules['heartbeat']['source']})")
    cmds = cmdlines if cmdlines is not None else _cmdlines()
    readers: dict[str, int] = {}
    for c in cmds:
        # only the interpreter itself counts: a "bash -c ..." wrapper or the py launcher would double one reader
        first = os.path.basename(c.split(" ", 1)[0].strip('"')).lower()
        m = re.search(r"--out[= ](\S+)", c) if "v2.observations" in c and first.startswith("python") else None
        if m:
            out = Path(m.group(1).strip("\"'")).as_posix().lower()
            readers[out] = readers.get(out, 0) + 1
    for out, n in sorted(readers.items()):
        if n > 1:   # a loop that survived TaskStop: two readers race on one output and lose pages (24 Nov, 3 times)
            lines.append(f"RULE readers: {n} readers write {out} at once - kill the older reader")
    from reality_engine.v2 import read_gate  # noqa: PLC0415
    for out in ([] if paused else sorted(reader_outputs(rules, cmds))):
        for bad in read_gate.pending_checkpoints(out):
            name = bad.split(":", 1)[0]
            fix = read_gate.audit_dir(out) / name.replace(".jsonl", ".fix.md")
            if not bad.endswith("not graded") and fix.is_file() and now.timestamp() - fix.stat().st_mtime < 86400:
                continue    # a failed audit with a named fix under 24 h old (Eagle: a forgotten fix must not hide)
            grading = read_gate.audit_dir(out) / name.replace(".jsonl", ".grading.md")
            if bad.endswith("not graded") and grading.is_file() and now.timestamp() - grading.stat().st_mtime < 3 * 3600:
                continue    # a named grader is on it (job id + owner in the note); stale after 3 h
            lines.append(f"RULE readers: audit checkpoint of {out} needs a passing grade ({bad}) - grade it (someone "
                         "who did not write its prompt), or for a fail write ckpt_NNNN.fix.md naming the fix and its owner")
    lines += quota_lines(rules, now)
    lines += ssd_lines(rules, now)
    lines += ssd_budget_lines(rules, now)
    return lines


def safe_check() -> list[str]:
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 - a hook must never break a session
        return [f"RULE ops_gate: the check itself failed ({type(exc).__name__}: {exc})"]


CACHE = Path(__file__).resolve().parents[2] / ".tmp" / f"ops_gate_{Path(job_watch.waiter_owner()).name.lstrip('.')}.json"   # one per account
CACHE_SECONDS = 300


def cached_check(cache: Path | None = None, max_age: int = CACHE_SECONDS) -> list[str]:
    """``safe_check`` reused for ``max_age`` seconds, so the Stop hook does not pay ~7 s on every turn."""
    path = Path(cache or CACHE)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        if dt.datetime.now().timestamp() - float(rec["at"]) < max_age:
            return list(rec["lines"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    lines = safe_check()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": dt.datetime.now().timestamp(), "lines": lines}), encoding="utf-8")
    except OSError:
        pass
    return lines


def main(argv: list[str] | None = None) -> int:
    lines = safe_check()
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({"at": dt.datetime.now().timestamp(), "lines": lines}), encoding="utf-8")
    except OSError:
        pass
    print("\n".join(lines) if lines else "ops_gate: ok")
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
