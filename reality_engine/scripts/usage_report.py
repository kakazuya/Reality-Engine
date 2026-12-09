"""Orchestrator usage report for Shivam's review (asked 10 Dec 2026).

Writes a phone-readable HTML report plus a JSON twin to
``D:/RealityEngine/reports/<YYYY-MM-DD>_orchestrator_usage.html`` (date in IST)
covering a window (default: the last 24 hours; ``--since``/``--until`` ISO
times, naive times read as IST). Every time shown is IST (UTC+5:30), computed
with ``datetime`` only.

Sections: (1) quota burn per paid lane from the ``harness_quota`` log plus the
current ``orchestrator_budget``; (2) tokens per thread and per model from Claude
Code session files and the OpenCode (Muse Ember) database — Antigravity has no
token source here, so only its quota % from section 1 is shown; (3) orchestrator
thread lifetimes from T3 state, with HANDOVER detection in the objective logs;
(4) a short "what this means" paragraph computed from those numbers.

Read-only on every source (SQLite opened ``mode=ro``; in the OpenCode database
only ``session_v2``/``session_message`` are read — never the account,
credential or kv tables, and no token, key or credential is ever printed).
No network. A source that is missing or unreadable is skipped with a note in
the report rather than guessed at.

    python -m reality_engine.scripts.usage_report [--since ISO] [--until ISO]
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from reality_engine.scripts.harness_quota import orchestrator_budget, weekly_per_window

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
DEFAULT_OUT_DIR = Path("D:/RealityEngine/reports")
QUOTA_LOG = Path("D:/RealityEngine/quota/quota_log.jsonl")
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
OPENCODE_DB = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
T3_STATE = Path.home() / ".t3" / "userdata" / "statev2.sqlite"
T3_CACHES = Path.home() / ".t3" / "caches"
OBJECTIVE_DIR = Path("D:/RealityEngine/objective")
FAILED_STATUSES = {"failed", "error", "cancelled", "canceled", "interrupted"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
W_RE = re.compile(r"^\s*(W\d+(?:\+W\d+)*)\b")


def parse_time(text: str) -> dt.datetime:
    """ISO time to aware UTC. A naive time is read as IST (Shivam's clock)."""
    t = dt.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return t.astimezone(dt.timezone.utc)


def fmt_ist(t: dt.datetime | None) -> str:
    return "" if t is None else t.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def _ro_connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ---- 1. Quota burn ---------------------------------------------------------------------------------------------

def read_quota_log(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    if not path.exists():
        return rows, [f"Quota log not found: {path}"]
    bad = 0
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            if not all(k in r for k in ("lane", "checkedAt", "five_used", "week_used")):
                raise ValueError("missing lane/checkedAt/five_used/week_used")
            r["_checked"] = parse_time(r["checkedAt"])
            rows.append(r)
        except (ValueError, TypeError):
            bad += 1
    if bad:
        notes.append(f"Skipped {bad} unreadable quota-log line(s).")
    rows.sort(key=lambda r: r["_checked"])
    return rows, notes


def quota_section(rows: list[dict[str, Any]], caches: Path, since: dt.datetime, until: dt.datetime,
                  notes: list[str]) -> dict[str, Any]:
    hours = max((until - since).total_seconds() / 3600, 0.0)
    budget: dict[str, Any] = {"orchestrator": None, "orchestrator_note": "", "lanes": []}
    try:
        budget = orchestrator_budget(caches, until, [{k: v for k, v in r.items() if not k.startswith("_")}
                                                     for r in rows])
    except Exception as exc:  # a broken cache must not sink the report
        notes.append(f"Current orchestrator budget unavailable ({type(exc).__name__}).")
    current = {l["lane"]: l for l in budget.get("lanes", [])}
    lanes: dict[str, dict[str, Any]] = {}
    for lane in sorted({r["lane"] for r in rows} | set(current)):
        in_win = [r for r in rows if r["lane"] == lane and since <= r["_checked"] < until]
        d5 = dw = 0.0
        for a, b in zip(in_win, in_win[1:]):
            # Only rises inside the same 5h and weekly windows count as burn;
            # a changed reset means the window rolled over.
            if a.get("five_reset") != b.get("five_reset") or a.get("week_reset") != b.get("week_reset"):
                continue
            if _num(b["five_used"]) > _num(a["five_used"]):
                d5 += _num(b["five_used"]) - _num(a["five_used"])
            if _num(b["week_used"]) >= _num(a["week_used"]):
                dw += _num(b["week_used"]) - _num(a["week_used"])
        cur = current.get(lane, {})
        lanes[lane] = {
            "lane": lane,
            "readings_in_window": len(in_win),
            "five_used_pct_per_hour": round(d5 / hours, 3) if hours else None,
            "weekly_used_pct_in_window": round(dw, 2),
            "weekly_per_window_pct": round(weekly_per_window(
                [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows], lane), 2),
            "five_used_now": cur.get("five_used"),
            "week_used_now": cur.get("week_used"),
            "five_left": cur.get("five_left"),
            "week_left": cur.get("week_left"),
            "allowed_pct": cur.get("allowed_pct"),
            "allowance": cur.get("allowance"),
            "handover": cur.get("handover"),
            "five_reset_ist": fmt_ist(parse_time(cur["five_reset"])) if cur.get("five_reset") else "",
            "week_reset": cur.get("week_reset"),
            "week_reset_ist": fmt_ist(parse_time(cur["week_reset"])) if cur.get("week_reset") else "",
            "checked_at_ist": fmt_ist(in_win[-1]["_checked"]) if in_win else "",
        }
    return {"lanes": [lanes[k] for k in sorted(lanes)], "current_pick": budget.get("orchestrator"),
            "current_note": budget.get("orchestrator_note", ""), "notes": notes}


# ---- 2a. Claude Code tokens --------------------------------------------------------------------------------------

def claude_title_map(t3_state: Path) -> tuple[dict[str, str], list[str]]:
    """Session uuid -> T3 thread title, but only on an exact id found verbatim in a
    thread payload. Time-overlap guesses are deliberately not made (they mislead)."""
    mapping: dict[str, str] = {}
    notes: list[str] = []
    if not t3_state.exists():
        return mapping, [f"T3 state not found (Claude sessions shown by file name): {t3_state}"]
    try:
        con = _ro_connect(t3_state)
        try:
            for title, payload in con.execute(
                    "SELECT title, payload_json FROM orchestration_v2_projection_threads"):
                for uuid in UUID_RE.findall(payload or ""):
                    mapping.setdefault(uuid.lower(), title or "")
        finally:
            con.close()
    except sqlite3.Error as exc:
        notes.append(f"T3 state unreadable for Claude titles ({exc.__class__.__name__}).")
    return mapping, notes


def claude_tokens(projects: Path, since: dt.datetime, until: dt.datetime,
                  titles: dict[str, str], notes: list[str]) -> dict[str, Any]:
    per_session: dict[str, dict[str, Any]] = {}
    per_model: dict[str, dict[str, Any]] = {}
    fields = ("input", "output", "cache_creation", "cache_read")
    keys = (("input_tokens", "input"), ("output_tokens", "output"),
            ("cache_creation_input_tokens", "cache_creation"),
            ("cache_read_input_tokens", "cache_read"))

    def blank(label: str) -> dict[str, Any]:
        return {"label": label, "messages": 0, **{f: 0 for f in fields}, "total": 0}

    files = sorted(projects.glob("*/*.jsonl")) if projects.exists() else []
    if not projects.exists():
        notes.append(f"Claude projects dir not found: {projects}")
    for path in files:
        stem = path.stem
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            msg = r.get("message") if isinstance(r, dict) else None
            usage = msg.get("usage") if isinstance(msg, dict) else None
            ts_raw = r.get("timestamp") if isinstance(r, dict) else None
            if not isinstance(usage, dict) or not ts_raw:
                continue
            try:
                ts = parse_time(ts_raw)
            except ValueError:
                continue
            if not (since <= ts < until):
                continue
            model = str(msg.get("model") or "unknown")
            sess = per_session.setdefault(stem, blank(titles.get(stem.lower()) or path.name))
            sess.update({"session_file": path.name, "mapped": bool(titles.get(stem.lower()))})
            mod = per_model.setdefault(model, blank(model))
            for src, dst in keys:
                v = int(_num(usage.get(src)))
                sess[dst] += v
                mod[dst] += v
            for row in (sess, mod):
                row["messages"] += 1
                row["total"] = sum(row[f] for f in fields)
    by_total = lambda r: -r["total"]  # noqa: E731
    return {"per_session": sorted(per_session.values(), key=by_total),
            "per_model": sorted(per_model.values(), key=by_total), "notes": notes}


# ---- 2b. OpenCode (Muse Ember) tokens --------------------------------------------------------------------------

def opencode_tokens(db_path: Path, since: dt.datetime, until: dt.datetime,
                    notes: list[str]) -> dict[str, Any]:
    per_session: dict[str, dict[str, Any]] = {}
    per_model: dict[str, dict[str, Any]] = {}
    fields = ("input", "output", "reasoning", "cache_read", "cache_write")
    if not db_path.exists():
        notes.append(f"OpenCode database not found: {db_path}")
        return {"per_session": [], "per_model": [], "notes": notes}
    try:
        con = _ro_connect(db_path)
        try:
            titles = {r[0]: r[1] for r in con.execute("SELECT id, title FROM session_v2")}
            lo, hi = int(since.timestamp() * 1000), int(until.timestamp() * 1000)
            # Only session_v2 / session_message are read. Token fields live in the
            # JSON `data` column: tokens{input,output,reasoning,cache{read,write}}
            # and model{id,providerID,variant} on assistant messages.
            rows = con.execute(
                "SELECT session_id, data FROM session_message "
                "WHERE time_created >= ? AND time_created < ?", (lo, hi)).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        notes.append(f"OpenCode database unreadable ({exc.__class__.__name__}); section skipped.")
        return {"per_session": [], "per_model": [], "notes": notes}

    def blank(label: str) -> dict[str, Any]:
        return {"label": label, "messages": 0, **{f: 0 for f in fields}, "total": 0}

    for session_id, data in rows:
        try:
            obj = json.loads(data or "{}")
        except ValueError:
            continue
        toks = obj.get("tokens") if isinstance(obj, dict) else None
        if not isinstance(toks, dict):
            continue
        model = obj.get("model") if isinstance(obj.get("model"), dict) else {}
        mlabel = f"{model['providerID']}/{model['id']}" if model.get("providerID") and model.get("id") \
            else str(model.get("id") or "unknown")
        cache = toks.get("cache") if isinstance(toks.get("cache"), dict) else {}
        vals = {"input": int(_num(toks.get("input"))), "output": int(_num(toks.get("output"))),
                "reasoning": int(_num(toks.get("reasoning"))),
                "cache_read": int(_num(cache.get("read"))), "cache_write": int(_num(cache.get("write")))}
        sess = per_session.setdefault(session_id, blank(titles.get(session_id) or str(session_id)))
        sess["session_id"] = session_id
        mod = per_model.setdefault(mlabel, blank(mlabel))
        for row in (sess, mod):
            for f in fields:
                row[f] += vals[f]
            row["messages"] += 1
            row["total"] = sum(row[f] for f in fields)
    by_total = lambda r: -r["total"]  # noqa: E731
    return {"per_session": sorted(per_session.values(), key=by_total),
            "per_model": sorted(per_model.values(), key=by_total), "notes": notes}


# ---- 3. Orchestrator lifetimes -----------------------------------------------------------------------------------

def _model_from_payload(payload: str | None) -> str:
    try:
        obj = json.loads(payload or "{}")
        sel = obj.get("modelSelection") if isinstance(obj, dict) else None
        if isinstance(sel, dict) and sel.get("model"):
            return str(sel["model"])
        if isinstance(sel, str):
            return sel
        return str(obj.get("model") or "") if isinstance(obj, dict) else ""
    except ValueError:
        return ""


def orchestrators(t3_state: Path, objective_dir: Path, notes: list[str]) -> dict[str, Any]:
    if not t3_state.exists():
        notes.append(f"T3 state not found: {t3_state}")
        return {"threads": [], "notes": notes}
    try:
        con = _ro_connect(t3_state)
        try:
            threads = con.execute(
                "SELECT thread_id, title, provider_instance_id, payload_json, created_at, updated_at "
                "FROM orchestration_v2_projection_threads WHERE lower(title) LIKE '%orchestrator%' "
                "ORDER BY created_at").fetchall()
            runs = con.execute(
                "SELECT thread_id, status, requested_at, completed_at, provider_instance_id "
                "FROM orchestration_v2_projection_runs").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        notes.append(f"T3 state unreadable ({exc.__class__.__name__}); section skipped.")
        return {"threads": [], "notes": notes}
    by_thread: dict[str, dict[str, Any]] = {}
    for thread_id, status, requested, completed, _prov in runs:
        agg = by_thread.setdefault(thread_id, {"runs": 0, "failed": 0, "statuses": {}, "last": None})
        agg["runs"] += 1
        st = str(status or "")
        agg["statuses"][st] = agg["statuses"].get(st, 0) + 1
        if st.lower() in FAILED_STATUSES:
            agg["failed"] += 1
        for raw in (requested, completed):
            if raw:
                try:
                    t = parse_time(raw)
                except ValueError:
                    continue
                if agg["last"] is None or t > agg["last"]:
                    agg["last"] = t
    out = []
    for thread_id, title, provider, payload, created, updated in threads:
        agg = by_thread.get(thread_id, {"runs": 0, "failed": 0, "statuses": {}, "last": None})
        start = parse_time(created) if created else None
        last = agg["last"]
        if updated:
            try:
                upd = parse_time(updated)
                last = upd if last is None or upd > last else last
            except ValueError:
                pass
        m = W_RE.match(title or "")
        log_name = f"{m.group(1).replace('+', '')}_log.md" if m else None
        has_handover = None
        if log_name:
            log_path = objective_dir / log_name
            if log_path.exists():
                has_handover = "HANDOVER" in log_path.read_text(encoding="utf-8", errors="ignore")
            else:
                log_name = None
        out.append({
            "title": title or "", "provider": provider or "", "model": _model_from_payload(payload),
            "start_ist": fmt_ist(start), "last_activity_ist": fmt_ist(last),
            "lifetime_hours": round((last - start).total_seconds() / 3600, 2) if start and last else None,
            "runs": agg["runs"], "failed_runs": agg["failed"], "statuses": agg["statuses"],
            "handover_log": log_name or "", "has_handover": has_handover,
        })
    out.sort(key=lambda r: r["start_ist"], reverse=True)
    return {"threads": out, "notes": notes}


# ---- 4. Meaning ----------------------------------------------------------------------------------------------------

def meaning_paragraph(quota: dict[str, Any], until: dt.datetime) -> str:
    parts = []
    for lane in quota["lanes"]:
        wpw = lane.get("weekly_per_window_pct")
        week_left = lane.get("week_left")
        # Fall back to the last logged reading when no live cache reading exists.
        if week_left is None and lane.get("week_used_now") is not None:
            week_left = round(100.0 - float(lane["week_used_now"]), 1)
        if wpw is None or week_left is None or float(wpw) <= 0:
            parts.append(f"{lane['lane']}: no measured weekly cost yet, so no hours estimate.")
            continue
        per_hour = float(wpw) / 5.0  # one full 5h window costs wpw% weekly; steady burn spreads it over 5 hours
        afford = float(week_left) / per_hour
        cap = ""
        if lane.get("week_reset"):
            left_h = (parse_time(lane["week_reset"]) - until).total_seconds() / 3600
            if 0 <= left_h < afford:
                cap = f", capped at {left_h:.1f} hours until the weekly reset"
                afford = left_h
        parts.append(f"{lane['lane']} burns about {per_hour:.2f}% of its weekly quota per "
                     f"orchestrator-hour at steady full-window pace and can still afford about "
                     f"{afford:.1f} orchestrator-hours before its weekly reset{cap}.")
    if not parts:
        return "No paid-lane quota readings were available, so no orchestrator-hour estimate can be made."
    return ("At measured pace (weekly % per full 5-hour window, spread evenly over 5 hours): "
            + " ".join(parts))


# ---- Assembly / rendering ------------------------------------------------------------------------------------------

def build_report(since: dt.datetime, until: dt.datetime, *, quota_log: Path = QUOTA_LOG,
                 caches: Path = T3_CACHES, claude_projects: Path = CLAUDE_PROJECTS,
                 opencode_db: Path = OPENCODE_DB, t3_state: Path = T3_STATE,
                 objective_dir: Path = OBJECTIVE_DIR) -> dict[str, Any]:
    notes: list[str] = []
    rows, q_notes = read_quota_log(quota_log)
    notes += q_notes
    quota = quota_section(rows, caches, since, until, [])
    notes += quota["notes"]
    quota["notes"] = []
    titles, t_notes = claude_title_map(t3_state)
    notes += t_notes
    claude = claude_tokens(claude_projects, since, until, titles, [])
    opencode = opencode_tokens(opencode_db, since, until, [])
    orch = orchestrators(t3_state, objective_dir, [])
    notes += claude["notes"] + opencode["notes"] + orch["notes"]
    for sec in (claude, opencode, orch):
        sec["notes"] = []
    return {
        "since_ist": fmt_ist(since), "until_ist": fmt_ist(until),
        "window_hours": round((until - since).total_seconds() / 3600, 2),
        "quota": quota, "claude_tokens": claude, "opencode_tokens": opencode,
        "antigravity_tokens": {
            "note": "No Antigravity token source is available on this machine; only quota % "
                    "(section 1) is shown for the Antigravity lanes.",
            "per_model": []},
        "orchestrators": orch,
        "meaning": meaning_paragraph(quota, until),
        "notes": notes,
    }


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    th = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tw"><table><tr>{th}</tr>{body}</table></div>'


def _n(v: Any) -> str:
    return "—" if v is None else f"{v:,}" if isinstance(v, (int, float)) and float(v) == int(v) else str(v)


def _p(v: Any) -> str:
    return "—" if v is None else f"{float(v):g}%"


def render_html(d: dict[str, Any]) -> str:
    q = d["quota"]
    pick = q.get("current_pick")
    pick_txt = f"{pick['lane']} ({pick.get('model', '')}, allowance {pick.get('allowance')}%)" if pick else "none"
    q_rows = [[l["lane"], _p(l["five_used_pct_per_hour"]), _p(l["weekly_used_pct_in_window"]),
               _p(l["weekly_per_window_pct"]), _p(l["five_used_now"]), _p(l["week_used_now"]),
               _p(l["five_left"]), _p(l["week_left"]), _p(l["allowed_pct"]), _p(l["allowance"]),
               ("\u2705" if l["handover"] else "no") if l["handover"] is not None else "—",
               l["five_reset_ist"], l["week_reset_ist"], l["readings_in_window"]]
              for l in q["lanes"]]
    q_html = _table(["Lane", "5h %/hour in window", "Weekly % used in window", "Weekly % per full 5h",
                     "5h used now", "Weekly used now", "5h left", "Weekly left", "Allowed %/5h window",
                     "Allowance left", "Handover?", "5h reset (IST)", "Weekly reset (IST)", "Readings"],
                    q_rows) or "<p>No quota readings.</p>"
    c = d["claude_tokens"]
    c_html = _table(["Thread / session file", "Messages", "Input", "Output", "Cache create", "Cache read", "Total"],
                    [[r["label"] + ("" if r["label"].endswith(".jsonl") else f" [{r.get('session_file','')}]"),
                      _n(r["messages"]), _n(r["input"]), _n(r["output"]), _n(r["cache_creation"]),
                      _n(r["cache_read"]), _n(r["total"])] for r in c["per_session"]])
    c_model = _table(["Claude model", "Messages", "Input", "Output", "Cache create", "Cache read", "Total"],
                     [[r["label"], _n(r["messages"]), _n(r["input"]), _n(r["output"]), _n(r["cache_creation"]),
                       _n(r["cache_read"]), _n(r["total"])] for r in c["per_model"]])
    o = d["opencode_tokens"]
    o_html = _table(["Thread", "Session", "Messages", "Input", "Output", "Reasoning", "Cache read", "Cache write", "Total"],
                    [[r["label"], r.get("session_id", ""), _n(r["messages"]), _n(r["input"]), _n(r["output"]),
                      _n(r["reasoning"]), _n(r["cache_read"]), _n(r["cache_write"]), _n(r["total"])]
                     for r in o["per_session"]])
    o_model = _table(["OpenCode model", "Messages", "Input", "Output", "Reasoning", "Cache read", "Cache write", "Total"],
                     [[r["label"], _n(r["messages"]), _n(r["input"]), _n(r["output"]), _n(r["reasoning"]),
                       _n(r["cache_read"]), _n(r["cache_write"]), _n(r["total"])] for r in o["per_model"]])
    orch_rows = [[r["title"], r["provider"], r["model"], r["start_ist"], r["last_activity_ist"],
                  _p(r["lifetime_hours"]) if r["lifetime_hours"] is None else f"{r['lifetime_hours']}h",
                  r["runs"], r["failed_runs"],
                  (("\u2705 " if r["has_handover"] else "") + r["handover_log"]) if r["handover_log"]
                  else (r["has_handover"] if r["has_handover"] is not None else "—")]
                 for r in d["orchestrators"]["threads"]]
    orch_html = _table(["Thread", "Provider", "Model", "Start (IST)", "Last activity (IST)", "Lifetime",
                        "Runs", "Failed runs", "HANDOVER log"], orch_rows)
    notes = "".join(f"<li>{html.escape(n)}</li>" for n in d["notes"]) or "<li>None.</li>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Orchestrator usage — {html.escape(d['until_ist'])}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:12px;color:#111;background:#fff;font-size:14px;line-height:1.4}}
h1{{font-size:19px}} h2{{font-size:16px;margin-top:22px}}
.tw{{overflow-x:auto}} table{{border-collapse:collapse;white-space:nowrap}}
th,td{{border:1px solid #bbb;padding:4px 7px;text-align:left}} th{{background:#eee}}
p.note{{color:#555;font-size:12px}}
</style></head><body>
<h1>Orchestrator usage</h1>
<p>Window: {html.escape(d['since_ist'])} to {html.escape(d['until_ist'])} ({d['window_hours']} hours). All times IST. Current orchestrator pick: {html.escape(str(pick_txt))}.</p>

<h2>1. Quota burn per paid lane</h2>
{q_html}
<p class="note">5h %/hour = rise in 5h % used inside the same 5h window, summed over the report window, divided by window hours. Weekly % in window likewise. "Weekly % per full 5h" is measured by <code>harness_quota.weekly_per_window</code> over the whole log. Current columns are from <code>harness_quota.orchestrator_budget</code> at the window end.</p>

<h2>2. Tokens per thread and per model</h2>
<h3>Claude threads (per session file)</h3>
{c_html or '<p>No Claude usage lines in window.</p>'}
<p class="note">Every assistant line's <code>message.usage</code> is summed as written. A session is titled only where its id appears verbatim in a T3 thread payload; otherwise the session file name is shown.</p>
<h3>Claude per model</h3>
{c_model or '<p>None.</p>'}
<h3>OpenCode / Muse Ember (per thread)</h3>
{o_html or '<p>No OpenCode token messages in window.</p>'}
<h3>OpenCode per model</h3>
{o_model or '<p>None.</p>'}
<h3>Antigravity</h3>
<p>{html.escape(d['antigravity_tokens']['note'])}</p>

<h2>3. Orchestrator lifetimes</h2>
{orch_html or '<p>No orchestrator threads found.</p>'}
<p class="note">Runs and failed runs from T3 state; HANDOVER checked in <code>D:/RealityEngine/objective/&lt;W&gt;_log.md</code>. Failed = failed/error/cancelled/interrupted.</p>

<h2>4. What this means</h2>
<p>{html.escape(d['meaning'])}</p>

<h2>Notes</h2>
<ul>{notes}</ul>
</body></html>
"""


def write_report(data: dict[str, Any], out_dir: Path, until: dt.datetime) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = until.astimezone(IST).strftime("%Y-%m-%d")
    html_path = out_dir / f"{stamp}_orchestrator_usage.html"
    json_path = out_dir / f"{stamp}_orchestrator_usage.json"
    html_path.write_text(render_html(data), encoding="utf-8")
    json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return html_path, json_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Orchestrator usage report (read-only; no network).")
    ap.add_argument("--since", help="ISO start time (naive = IST); default: 24 hours before --until/now")
    ap.add_argument("--until", help="ISO end time (naive = IST); default: now")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--quota-log", type=Path, default=QUOTA_LOG)
    ap.add_argument("--caches", type=Path, default=T3_CACHES)
    ap.add_argument("--claude-projects", type=Path, default=CLAUDE_PROJECTS)
    ap.add_argument("--opencode-db", type=Path, default=OPENCODE_DB)
    ap.add_argument("--t3-state", type=Path, default=T3_STATE)
    ap.add_argument("--objective-dir", type=Path, default=OBJECTIVE_DIR)
    a = ap.parse_args(argv)
    until = parse_time(a.until) if a.until else dt.datetime.now(dt.timezone.utc)
    since = parse_time(a.since) if a.since else until - dt.timedelta(hours=24)
    if since >= until:
        ap.error("--since must be before --until")
    data = build_report(since, until, quota_log=a.quota_log, caches=a.caches,
                        claude_projects=a.claude_projects, opencode_db=a.opencode_db,
                        t3_state=a.t3_state, objective_dir=a.objective_dir)
    html_path, json_path = write_report(data, a.out_dir, until)
    print(f"wrote {html_path}")
    print(f"wrote {json_path}")
    for lane in data["quota"]["lanes"]:
        print(f"{lane['lane']}: 5h %/hour={lane['five_used_pct_per_hour']} "
              f"weekly-in-window={lane['weekly_used_pct_in_window']}% "
              f"weekly/full-5h={lane['weekly_per_window_pct']}% "
              f"week_used_now={lane['week_used_now']} week_left={lane['week_left']}")
    print(data["meaning"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
