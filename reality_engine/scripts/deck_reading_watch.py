"""Quality watch for a multi-day deck reading. Reads a capture read-only; never stops the reading.
python -I -B reality_engine/scripts/deck_reading_watch.py [RUN_OR_CAPTURE] [--now ISO] [--out JSON]
Reads state.db mode=ro (batch/filing) and the tail of the newest archive files only; writes a patrol-compatible
JSON (<1,500 chars) with state working or failed (blocker = flag). A flag never stops the reading."""
from __future__ import annotations
import argparse, collections, datetime as dt, json, pathlib, re, sqlite3, sys, zlib
EXPECTED_MODELS = ("beam-contributor", "hy4-flash", "subq-savant-1.4-free")   # the last one until 24 Dec 2026 04:15
DEFAULT_PATHS = [r"D:\deck_exam", r"D:\deck_full", r"C:\RE\deck_exam", r"C:\RE\deck_full"]
# Learned from finished trial captures on User2_HP: 14 capture-hours with >=100 pages (22 Dec 15:00-23:00 IST) and
# 9 pooled laptop hours; partial startup/tail hours (<100 pages) excluded.
LIMITS = {
    "valid_pages": (213, 1406, "low"), "refused_per_1000": (0.0, 53.4, "high"),
    "rows_per_page": (21.83, 37.26, "both"), "empty_pages_per_1000": (45.8, 169.3, "high"),
    "printed_found_share": (0.853, 0.984, "low"), "reply_seconds_median": (85.8, 272.4, "high"),
}
CHECK_MAX = {"low_number_recall": 51.6, "digit_mismatch": 12.0, "not_a_json_array": 1.7}
MIN_HOUR_PAGES, TAIL_BYTES = 100, 64_000_000
HY4_REMOVED = "2026-12-25"                    # its paid lane went that day: a later record is not expected
def model_name(model, completed_at):
    return "hy4-flash after its removal" if model == "hy4-flash" and (not completed_at or completed_at[:10] >= HY4_REMOVED) else model
def _paths(p):
    if not p:
        found = [(max(f.stat().st_mtime for f in (pathlib.Path(x) / "capture").glob("state.db*")), x) for x in DEFAULT_PATHS
                 if (pathlib.Path(x) / "capture" / "state.db").exists()]
        p = max(found)[1] if found else None             # the run written last, so exam -> full needs no change here
        if not p:
            raise FileNotFoundError("no capture folder among " + ", ".join(DEFAULT_PATHS))
    q = pathlib.Path(p); cap = q / "capture" if (q / "capture" / "state.db").exists() else q
    if not (cap / "state.db").exists():
        raise FileNotFoundError(f"state.db not found under {q}")
    return cap.parent, cap
def _iso(s):
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None
    return d if d.tzinfo else d.astimezone()
def _hour(d):
    return d.replace(minute=0, second=0, microsecond=0).isoformat()
def _tail_records(path, max_bytes=TAIL_BYTES):
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
        data = f.read()
    pos = 0
    while (i := data.find(b"\x1f\x8b\x08", pos)) >= 0:
        d, out, p = zlib.decompressobj(31), [], i
        try:
            while not d.eof:
                if p >= len(data):
                    raise zlib.error("torn")
                chunk = data[p:p + 65536]; out.append(d.decompress(chunk)); p += len(chunk) - len(d.unused_data)
        except zlib.error:
            pos = i + 1; continue
        for line in b"".join(out).split(b"\n"):
            if line:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass
        pos = p
def _file_start(path):
    m = re.search(r"_(\d{8})_(\d{6})_", path.name)
    try:
        return dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").astimezone() if m else None
    except ValueError:
        return None
def _archive_records(cap, since, until):
    """Records completed in [since, until] from the tail of the newest archive files only."""
    seen = set()
    for kind in ("valid", "quarantine"):
        files = [f for f in sorted((cap / "archive" / kind).glob("*.gz"), key=lambda p: p.name, reverse=True)
                 if (_file_start(f) is None or _file_start(f) <= until)]
        budget = TAIL_BYTES
        for f in files[:2]:
            if budget <= 0:
                break
            for r in _tail_records(f, min(budget, f.stat().st_size)):
                rid = r.get("record_id")
                if rid in seen:
                    continue
                t = _iso(r.get("completed_at"))
                if not t or not (since <= t <= until):
                    continue
                seen.add(rid); yield r
            budget -= min(budget, f.stat().st_size)
            if _file_start(f) is None or _file_start(f) <= since:
                break
def _pid(r, p):
    return f"{((r.get('doc') or {}).get('sha256') or '?')[:8]}:{p}"
def _add(bucket, key, value):
    if len(bucket.setdefault(key, [])) < 10 and value not in bucket[key]:
        bucket[key].append(value)
def hourly_rows(root, cap, now):
    db = sqlite3.connect(cap.joinpath("state.db").resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        batches = db.execute("SELECT sha256,first,last,status,problems,rows,seconds,finished_at FROM batch WHERE status IN ('valid','quarantined')").fetchall()
        filings = db.execute("SELECT status,done_at FROM filing").fetchall()
    finally:
        db.close()
    hours = {}
    def row(h):
        return hours.setdefault(h, {"hour": h, "valid_pages": 0, "refused_pages": 0, "refused_by_check": collections.Counter(),
                                    "valid_rows": 0, "leaf_seconds": [], "pages": 0, "examples": {}})
    for b in batches:
        t = _iso(b["finished_at"])
        if not t or t > now or b["status"] in ("waiting", "blank"):     # not read: neither valid nor refused
            continue
        h = _hour(t); R = row(h); span = b["last"] - b["first"] + 1
        if b["status"] == "valid":
            R["valid_pages"] += span; R["valid_rows"] += b["rows"] or 0
            for p in range(b["first"], min(b["last"], b["first"] + 1) + 1):
                pid = _pid({"doc": {"sha256": b["sha256"]}}, p); _add(R["examples"], "rows_per_page", pid); _add(R["examples"], "all", pid)
        else:
            R["refused_pages"] += span
            for code in (b["problems"] or "").split(","):
                if code.strip():
                    R["refused_by_check"][code.strip()] += span
            _add(R["examples"], "refused", _pid({"doc": {"sha256": b["sha256"]}}, b["first"]))
        R["pages"] += span
        if b["seconds"] is not None:
            R["leaf_seconds"].append(float(b["seconds"]))
    listed = ()                       # models of our own image reader (deck_two_lane)
    for p in (cap / "image_reader.json", root / "image_reader.json"):
        if p.exists():
            listed = tuple(json.loads(p.read_text(encoding="utf-8-sig")).get("models", ()))
            break
    expected = EXPECTED_MODELS + listed
    since = (now - dt.timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    arch = {}
    for r in _archive_records(cap, since, now):
        h = _hour(_iso(r["completed_at"]))
        A = arch.setdefault(h, {"pages": 0, "empty": 0, "tn": 0, "tf": 0, "models": collections.Counter(), "replies": 0})
        p = r.get("pages") or {}; first, last = p.get("first") or 0, p.get("last") or 0
        span = max(0, last - first + 1); chk = r.get("checks") or {}; rpp = chk.get("rows_per_page") or {}
        A["replies"] += 1
        if "stream_cut" in (chk.get("problems") or []):
            continue  # cut in mid-stream: names no model, holds no whole page, and its pages are read again
        A["pages"] += span
        model = model_name(((r.get("model") or {}).get("served")) or "missing", r.get("completed_at")); A["models"][model] += 1
        if chk.get("text_numbers"):
            A["tn"] += int(chk["text_numbers"]); A["tf"] += int(chk.get("text_numbers_found") or 0)
        for pg in range(first, last + 1):
            pid = _pid(r, pg); _add(row(h)["examples"], "all", pid)
            if int(rpp.get(str(pg), 0) or 0) == 0:
                A["empty"] += 1; _add(row(h)["examples"], "empty", pid)
            if model not in expected:
                _add(row(h)["examples"], "model", pid)
            if (chk.get("text_numbers_found") or 0) < (chk.get("text_numbers") or 0):
                _add(row(h)["examples"], "printed_found_share", pid)
    rows = []
    for h in sorted(hours):
        R = hours[h]; A = arch.get(h, {}); total = R["pages"]
        R["empty_pages_per_1000"] = round(1000 * A["empty"] / A["pages"], 1) if A.get("pages") else None
        R["printed_found_share"] = round(A["tf"] / A["tn"], 4) if A.get("tn") else None
        R["models"] = dict(A.get("models") or {}); R["archive_replies"] = A.get("replies", 0)
        R["refused_per_1000"] = round(1000 * R["refused_pages"] / total, 1) if total else 0.0
        R["refused_by_check_per_1000"] = {k: round(1000 * v / total, 1) for k, v in R["refused_by_check"].items()} if total else {}
        R["rows_per_page"] = round(R["valid_rows"] / R["valid_pages"], 2) if R["valid_pages"] else None
        s = sorted(R.pop("leaf_seconds"))
        R["reply_seconds_median"] = round(s[len(s) // 2], 1) if s else None
        rows.append(R)
    left = sum(1 for f in filings if f["status"] not in ("done", "partial", "waiting") or (f["done_at"] and (_iso(f["done_at"]) or now) > now))
    written = root / "written.json"
    try:
        gb = round(int(json.loads(written.read_text(encoding="utf-8")).get("bytes", 0)) / 1e9, 2) if written.exists() else None
    except (OSError, ValueError, TypeError):
        gb = None
    last_finish = max((_iso(b["finished_at"]) for b in batches if _iso(b["finished_at"]) and _iso(b["finished_at"]) <= now), default=None)
    stop = False
    if now.tzinfo and (now - dt.datetime.now().astimezone()).total_seconds() > -120:
        try:
            st = json.loads((cap / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        stop = (root / "STOP").exists() or (cap / "STOPPED.json").exists() or st.get("state") in ("stopped", "failed", "paused")
    current = {"stop": bool(stop or (left and last_finish and (now - last_finish).total_seconds() > 3600)),
               "presentations_left": left, "gb_written": gb, "image_models": list(listed), "last_finish": last_finish.isoformat() if last_finish else None}
    return rows, current
def _bad(v, lo, hi, side):
    if v is None:
        return False
    return v < lo if side == "low" else v > hi if side == "high" else (v < lo or v > hi)
def flags_for(rows, current=None):
    """Noisy measures need two consecutive full hours (>=100 pages) outside range; wrong model/stop flags at once."""
    full = [r for r in rows if (r.get("pages") or 0) >= MIN_HOUR_PAGES]
    last = full[-1] if full else (rows[-1] if rows else None); prev = full[-2] if len(full) > 1 else None
    flags = []
    def ex(r, key):
        d = (r or {}).get("examples") or {}
        return (d.get(key) or d.get("all") or [])[:10]
    if full:
        for m, (lo, hi, side) in LIMITS.items():
            v = last.get(m)
            if m == "valid_pages" and current is not None and current.get("presentations_left", 1) == 0:
                continue  # queue finished: a low final tail hour is not a fault
            if _bad(v, lo, hi, side) and prev is not None and _bad(prev.get(m), lo, hi, side):
                flags.append({"hour": last["hour"], "measure": m, "value": v, "normal": [lo, hi], "examples": ex(last, "empty" if m.startswith("empty") else "refused" if m.startswith("refused") else "rows_per_page" if m == "rows_per_page" else m)})
        for code, hi in CHECK_MAX.items():
            v = (last.get("refused_by_check_per_1000") or {}).get(code); pv = (prev.get("refused_by_check_per_1000") or {}).get(code) if prev else None
            if v is not None and v > hi and pv is not None and pv > hi:
                flags.append({"hour": last["hour"], "measure": "refused:" + code, "value": v, "normal": [0.0, hi], "examples": ex(last, "refused")})
    expected = EXPECTED_MODELS + tuple((current or {}).get("image_models") or ())
    wrong = {m: n for m, n in ((last or {}).get("models") or {}).items() if m not in expected and n}
    if wrong:
        flags.append({"hour": (last or {}).get("hour"), "measure": "model", "value": ",".join(sorted(wrong)), "normal": list(expected), "examples": ex(last, "model")})
    if current and current.get("stop") and current.get("presentations_left", 0) > 0:
        flags.append({"hour": (last or {}).get("hour"), "measure": "stop", "value": "stopped", "normal": ["running", "pages>0"], "examples": ex(last, "all")})
    return flags
def status_record(machine, rows, current, flags):
    last = rows[-1] if rows else {}; numbers = {"expected_s": 3600}
    for k in ("valid_pages", "refused_per_1000", "rows_per_page", "empty_pages_per_1000", "printed_found_share", "reply_seconds_median"):
        if last.get(k) is not None:
            numbers[k] = last[k]
    numbers["left"] = current.get("presentations_left", 0)
    if current.get("gb_written") is not None:
        numbers["gb_written"] = current["gb_written"]
    flag = flags[0] if flags else None
    rec = {"job": "reading_watch", "area": "reading_watch", "owner": machine, "machine": machine,
           "state": "failed" if flags else "working", "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "commit": "", "branch": "", "numbers": numbers,
           "next": "flag " + flag["measure"] if flag else "last hour " + str(last.get("hour")),
           "blocker": (f"{flag['hour']} {flag['measure']}={flag['value']} outside {flag['normal']}" if flag else ""),
           "report": json.dumps({"hour": flag["hour"], "measure": flag["measure"], "normal": flag["normal"], "examples": flag["examples"]}, separators=(",", ":")) if flag else "",
           "not_checked": "", "thread": ""}
    while len(json.dumps(rec, ensure_ascii=False, separators=(",", ":"))) > 1500 and rec["report"]:
        rep = json.loads(rec["report"]); rep["examples"] = rep["examples"][:max(0, len(rep["examples"]) - 1)]
        rec["report"] = json.dumps(rep, separators=(",", ":")) if rep["examples"] else ""
    return rec
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", nargs="?", help="run folder or capture folder; default first of D:\\deck_exam, D:\\deck_full, C:\\RE\\deck_exam, C:\\RE\\deck_full")
    ap.add_argument("--now", help="ISO time for replay/testing; default now")
    ap.add_argument("--hours", type=int, default=3)
    ap.add_argument("--out", type=pathlib.Path, help="small patrol JSON (default out/watch/watch.json beside repo)")
    ap.add_argument("--no-out", action="store_true")
    ap.add_argument("--machine", choices=("PC", "MSI", "HP"), default="HP", help="name the patrol knows this laptop by")
    a = ap.parse_args(argv); now = _iso(a.now) or dt.datetime.now().astimezone()
    out = a.out or pathlib.Path(__file__).resolve().parents[2] / "out/watch/watch.json"
    machine = a.machine
    try:
        root, cap = _paths(a.path); rows, current = hourly_rows(root, cap, now); flags = flags_for(rows, current)
        rec = status_record(machine, rows, current, flags)
        if not a.no_out:
            out.parent.mkdir(parents=True, exist_ok=True); tmp = out.with_suffix(out.suffix + ".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"); tmp.replace(out)
        print(json.dumps({"capture": str(cap), "hours": rows[-max(1, a.hours):], "current": current, "flags": flags, "status": rec}, ensure_ascii=False, indent=1))
        return 0
    except Exception as e:
        rec = {"job": "reading_watch", "area": "reading_watch", "owner": machine, "machine": machine, "state": "failed",
               "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "commit": "", "branch": "",
               "numbers": {"expected_s": 3600}, "next": "", "blocker": f"{type(e).__name__}: {e}"[:180], "report": "", "not_checked": "", "thread": ""}
        if not a.no_out:
            try:
                out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            except OSError:
                pass
        print(json.dumps(rec, ensure_ascii=False)); return 1
if __name__ == "__main__":
    sys.exit(main())
