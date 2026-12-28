"""Policy register CLI: rules, temporary rules, priorities, preferences. History is append-only."""
from __future__ import annotations
import argparse, datetime as dt, importlib.util, json, os, re, socket, sys, tempfile
from contextlib import contextmanager
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
POLICY = Path(__file__).with_name("policy.json")
VERBATIM = Path("docs") / "rulings" / "RULINGS_VERBATIM.md"
RULINGS = Path("tasks") / "RULINGS.md"
QUOTED = ("tasks/RULINGS.md", "AGENTS.md", "docs/COMMAND_STRUCTURE.md", "docs/CONTROLLER.md")
NEVER_SOURCE = "tasks/RULINGS.md ## Never"
HANDOVER_SOURCE = "HANDOVER 23 Dec"
KINDS, SCOPES = ("ruling", "temporary", "priority", "preference"), ("role", "machine", "provider", "area")
FIELDS = ("id", "kind", "text", "scope", "from", "until", "source", "set_by", "enforced_by", "replaces")
TAG = {"ruling": "R", "temporary": "T", "priority": "P", "preference": "F"}; ALIAS = {"hp": "user2_hp", "claudeagent": "claude", "opencode-go": "opencode", "gpt": "openai", "codex": "openai"}

def host_machine(name=None):
    key = str(name or os.environ.get("COMPUTERNAME") or socket.gethostname() or "").strip().casefold().replace("-", "_")
    return {"user2": "MSI", "msi": "MSI", "user2_hp": "HP", "hp": "HP", "perfect_machine": "Perfect_Machine", "pc": "Perfect_Machine"}.get(key, "Perfect_Machine")

def broken(exc):
    return ("POLICY REGISTER BROKEN: " + " ".join(str(exc).split()))[:400]

def _when(now=None):
    now = now or dt.datetime.now().astimezone()
    if isinstance(now, str): now = dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
    return now if isinstance(now, dt.datetime) and now.tzinfo else dt.datetime.combine(now, dt.time(23, 59, 59)).astimezone()

def _parse_end(value, now):
    s = str(value)
    if s.lower().startswith("event:"): return None
    if len(s) == 10 and "T" not in s: return dt.datetime.combine(dt.date.fromisoformat(s), dt.time.min, tzinfo=now.tzinfo)
    got = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return got if got.tzinfo else got.replace(tzinfo=now.tzinfo)

def is_active(rule, now=None):
    now = _when(now)
    if rule.get("ended") or _parse_end(rule["from"], now) > now: return False
    end = _parse_end(rule["until"], now) if rule.get("until") else None
    return end is None or now < end

def is_expired(rule, now=None):
    now = _when(now)
    if rule.get("ended") or not rule.get("until") or str(rule["until"]).lower().startswith("event:"): return False
    try: return now >= _parse_end(rule["until"], now)
    except (ValueError, TypeError): return False

def _scope_ok(scope):
    if scope == "all": return True
    if not isinstance(scope, dict) or len(scope) != 1: return False
    key, value = next(iter(scope.items())); vals = value if isinstance(value, list) else [value]
    return key in SCOPES and bool(vals) and all(isinstance(v, str) and v.strip() for v in vals)

def _rule_issues(r):
    if missing := [f for f in FIELDS if f not in r]: return [f"missing fields {missing}"]
    eb = r["enforced_by"]; bad = [msg for cond, msg in (
        (not isinstance(r["id"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,63}", r["id"]), "invalid id"),
        (r["kind"] not in KINDS, "invalid kind"),
        (not isinstance(r["text"], str) or not r["text"].strip() or "\n" in r["text"] or "\r" in r["text"], "text must be one non-empty line"),
        (not _scope_ok(r["scope"]), "invalid scope"),
        (r["kind"] == "temporary" and not (isinstance(r["until"], str) and r["until"].strip()), "temporary rule needs until"),
        (not isinstance(r["source"], str) or not r["source"].strip(), "no source"),
        (not isinstance(r["set_by"], str) or not r["set_by"].strip(), "set_by must be text"),
        ("words" in r and (not isinstance(r["words"], str) or not r["words"].strip()), "invalid words"),
        (eb != "agents read it" and not (isinstance(eb, dict) and all(isinstance(eb.get(k), str) and eb[k] for k in ("script", "check"))),
         "enforced_by must be 'agents read it' or {script, check}"),
        (r["replaces"] is not None and not isinstance(r["replaces"], str), "invalid replaces"),
        (r.get("ended") is not None and not isinstance(r.get("ended"), dict), "invalid ended"),
    ) if cond]
    for key in ("from", "until"):
        if key == "until" and r[key] is None: continue
        try: _parse_end(r[key], _when())
        except (ValueError, TypeError): bad.append(f"invalid {key}")
    return bad

_shape_ok = lambda data: isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("rules"), list) and isinstance(data.get("history"), list)

def schema_issues(data):
    if not _shape_ok(data): return ["invalid policy file shape"]
    out, seen = [], set()
    for r in data["rules"]:
        if not isinstance(r, dict): out.append("rule must be an object"); continue
        if r.get("id") in seen: out.append(f"duplicate id: {r.get('id')}")
        seen.add(r.get("id")); out += [f"{r.get('id')}: {m}" for m in _rule_issues(r)]
    return out

def load(path=POLICY):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if issues := schema_issues(data): raise ValueError("; ".join(issues))
    return data

def show_or_broken(path=POLICY, **kw):
    try: return show_text(load(path), **kw)
    except Exception as exc: return broken(exc)

_norm = lambda value: ALIAS.get((s := str(value).strip().casefold().replace(" ", "_")), s)

def _matches(scope, role, machine, provider, area):
    if not _scope_ok(scope): return False
    if scope == "all" or not any((role, machine, provider, area)): return True
    key, value = next(iter(scope.items())); given = {"role": role, "machine": machine, "provider": provider, "area": area}[key]
    return given is not None and any(_norm(v) == _norm(given) for v in (value if isinstance(value, list) else [value]))

def _line(r):
    text = f"{TAG.get(r.get('kind'), 'R')}: {r.get('text', '')}"
    until = r.get("until")
    if r.get("kind") == "temporary" and until and not str(until).lower().startswith("event:"): text += f" [until {until}]"
    return text

def show_text(data, *, role=None, machine=None, provider=None, area=None, now=None, limit=1500):
    now, rows = _when(now), []
    for r in data.get("rules", []) if isinstance(data, dict) else []:
        try:
            if isinstance(r, dict) and _scope_ok(r.get("scope")) and is_active(r, now) and _matches(r.get("scope"), role, machine, provider, area):
                rows.append(r)
        except (KeyError, ValueError, TypeError): continue
    if not rows: return "No policy rules in force."
    never = [r for r in rows if r.get("source") == NEVER_SOURCE]
    temp = [r for r in rows if r not in never and r.get("kind") == "temporary"]
    others = [(r.get("id"), _line(r)) for r in temp + [r for r in rows if r not in never and r.get("kind") != "temporary"]]
    base = ["Policy in force:"] + [_line(r) for r in never]
    for count in range(len(others), -1, -1):
        cut = [f"+{len(others) - count} more: {','.join(str(i) for i, _ in others[count:])}"] if count < len(others) else []
        text = "\n".join(base + [line for _, line in others[:count]] + cut)
        if len(text) <= limit or count == 0: return text

def _script_value(path, check):
    if path.suffix == ".json":
        obj = json.loads(path.read_text(encoding="utf-8"))
        for part in check.split("."): obj = obj[part]
        return obj
    text = path.read_text(encoding="utf-8")
    if check == "mode_floor":
        if not (match := re.search(r"remaining_pct[^\n]*>=\s*(\d+)", text)): raise ValueError("mode floor not found")
        return int(match.group(1))
    if check == "daily_cap":
        spec = importlib.util.spec_from_file_location("_policy_probe_api", path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        return {"2026-12-23": module.daily_cap("2026-12-23"), "default": module.daily_cap("2026-12-24")}
    raise ValueError(f"unknown python check {check}")

def _headings(path, prefix=""):
    try: return {prefix + line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("## ")}
    except OSError: return set()

def check(data, *, root=ROOT, now=None):
    root, now, issues = Path(root), _when(now), schema_issues(data)
    if not _shape_ok(data): return issues
    headings = _headings(root / VERBATIM)
    if not headings: issues.append(f"no source file: {VERBATIM}")
    headings |= _headings(root / RULINGS, "tasks/RULINGS.md ")
    docs = {}
    for name in QUOTED:
        try: docs[name] = (root / name).read_text(encoding="utf-8", errors="replace").casefold()
        except OSError: pass
    ids = {r.get("id") for r in data["rules"] if isinstance(r, dict)}; subjects = {}
    for r in data["rules"]:
        if not isinstance(r, dict): continue
        rid, eb, src = r.get("id"), r.get("enforced_by"), r.get("source")
        allowed = src in headings or (src == HANDOVER_SOURCE and r.get("words") == "to be recorded") or (
            src == "public_api.py" and isinstance(eb, dict) and "public_api" in str(eb.get("script", "")))
        if not allowed: issues.append(f"no source: {rid}: {src}")
        if re.search(r"(?i)owner", " ".join(str(r.get(k, "")) for k in ("text", "set_by", "subject"))):
            issues.append(f"personal name in text field: {rid}")
        if r.get("replaces") not in (None, "") and r["replaces"] not in ids: issues.append(f"replaces unknown id: {rid} -> {r['replaces']}")
        try: active = is_active(r, now)
        except (KeyError, ValueError, TypeError) as exc: issues.append(f"bad date: {rid}: {exc}"); active = False
        if active and r.get("subject"): subjects.setdefault(str(r["subject"]).casefold(), []).append(rid)
        try: expired = is_expired(r, now) or bool(r.get("ended"))
        except (KeyError, ValueError, TypeError): expired = False
        if expired and isinstance(r.get("text"), str):
            quote = r["text"].strip().casefold()
            issues += [f"expired but still quoted in {name}: {rid}" for name, doc in docs.items() if quote and quote in doc]
        if isinstance(eb, dict) and "value" in eb:
            try:
                actual = _script_value(root / str(eb.get("script", "")), str(eb.get("check", "")))
                if actual != eb["value"]: issues.append(f"script value differs: {rid}: {eb.get('script')} {eb.get('check')} is {actual!r}, register says {eb['value']!r}")
            except Exception as exc: issues.append(f"script value unreadable: {rid}: {exc}")
    issues += [f"two active rules on one subject: {s}: {', '.join(map(str, rids))}" for s, rids in subjects.items() if len(rids) > 1]
    return issues

@contextmanager
def locked(path, write):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt; lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl; fcntl.flock(lock, fcntl.LOCK_EX)
        data = load(path) if path.exists() else {"version": 1, "rules": [], "history": []}
        yield data
        if write:
            if issues := schema_issues(data): raise ValueError("; ".join(issues))
            fd, tmp = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(_dump(data)); fh.flush(); os.fsync(fh.fileno())
                os.replace(tmp, path)
            finally: Path(tmp).unlink(missing_ok=True)

def _dump(data):
    rules = data.get("rules", [])
    lines = ["{", '  "version": 1,', '  "rules": [']
    for i, r in enumerate(rules):
        lines.append("    " + json.dumps(r, ensure_ascii=False) + ("," if i < len(rules) - 1 else ""))
    lines += ["  ],", '  "history": ' + json.dumps(data.get("history", []), ensure_ascii=False), "}"]
    return "\n".join(lines) + "\n"

def add_rule(data, rule, now=None):
    now, rule = _when(now), dict(rule); rule.setdefault("ended", None)
    if any(isinstance(r, dict) and r.get("id") == rule.get("id") for r in data.get("rules", [])):
        raise ValueError(f"rule {rule.get('id')} exists")
    data.setdefault("rules", []).append(rule)
    if issues := schema_issues(data): data["rules"].pop(); raise ValueError("; ".join(issues))
    data.setdefault("history", []).append({"at": now.isoformat(), "event": "add", "id": rule["id"]})

def end_rule(data, rule_id, reason, now=None):
    now, reason = _when(now), (reason or "").strip()
    if not reason: raise ValueError("end needs --reason")
    row = next((r for r in data.get("rules", []) if isinstance(r, dict) and r.get("id") == rule_id), None)
    if row is None or row.get("ended"): raise ValueError(f"no open rule {rule_id}")
    row["ended"] = {"at": now.isoformat(), "reason": reason}
    data.setdefault("history", []).append({"at": now.isoformat(), "event": "end", "id": rule_id, "reason": reason})

def due_expired(data, told=(), now=None):
    now, told = _when(now), set(told or ())
    return [r for r in data.get("rules", []) if isinstance(r, dict) and r.get("id") not in told
            and not r.get("ended") and is_expired(r, now)]

def expiry_message(rules):
    return "policy expired: " + "; ".join(f"{r.get('id')}: {r.get('text', '')}" for r in rules)

def _parse_scope(raw):
    if raw.strip() == "all": return "all"
    match = re.fullmatch(r"\s*(role|machine|provider|area)\s*[:=]\s*(.+)", raw)
    if match:
        vals = [v.strip() for v in match.group(2).split(",") if v.strip()]
        if vals: return {match.group(1): vals if len(vals) > 1 else vals[0]}
    raise ValueError("scope must be 'all' or role|machine|provider|area:<value>")

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--policy", type=Path, default=POLICY); p.add_argument("--now", default=None); sub = p.add_subparsers(dest="do", required=True)
    sh = sub.add_parser("show")
    for name in ("role", "machine", "provider", "area"): sh.add_argument("--" + name)
    ad = sub.add_parser("add")
    for name in ("id", "kind", "text", "scope", "source", "set-by", "enforced-by"): ad.add_argument("--" + name, required=True)
    for name in ("from", "until", "replaces", "subject"): ad.add_argument("--" + name, dest="frm" if name == "from" else name, required=name == "from")
    en = sub.add_parser("end"); en.add_argument("id"); en.add_argument("--reason", required=True)
    sub.add_parser("check")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8")
    now = _when(a.now)
    if a.do in ("show", "check"):
        try: data = load(a.policy)
        except (OSError, ValueError) as exc: print(broken(exc)); return 1
        if a.do == "show": print(show_text(data, role=a.role, machine=a.machine, provider=a.provider, area=a.area, now=now)); return 0
        issues = check(data, root=ROOT, now=now); print("\n".join(issues) if issues else "policy ok"); return 1 if issues else 0
    try:
        if a.do == "add":
            try: eb = "agents read it" if a.enforced_by == "agents read it" else json.loads(a.enforced_by)
            except ValueError: eb = a.enforced_by
            rule = {"id": a.id, "kind": a.kind, "text": " ".join(a.text.split()), "scope": _parse_scope(a.scope),
                    "from": a.frm, "until": a.until, "source": a.source, "set_by": a.set_by,
                    "enforced_by": eb, "replaces": a.replaces, "subject": a.subject, "ended": None}
            with locked(a.policy, write=True) as data: add_rule(data, rule, now)
        else:
            with locked(a.policy, write=True) as data: end_rule(data, a.id, a.reason, now)
    except (OSError, ValueError) as exc: print(f"refused: {exc}", file=sys.stderr); return 1
    print(f"add ok: {a.id}" if a.do == "add" else f"end ok: {a.id}"); return 0

if __name__ == "__main__":
    sys.exit(main())
