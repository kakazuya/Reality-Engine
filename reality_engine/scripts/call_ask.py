"""Model tools to ask conference calls (T-263): exact stored words, never a guess.

Five tools over a call_turns store (see docs/CALLS_READER.md for the store):
find_company, list_calls, search_calls, read_turns, follow_topic.
The store is named by the CALL_STORE environment variable (or "db" in the JSON).
Known-at (as_of) comes from the filings table loaded by add_filing(csv): a call
counts as known at its filed_at; with no filed_at it counts 30 days after the
call date and carries filed_at_unknown. The crawl/built date is never used.
Reuses deck_ask's size bound, truncation notes, refusals and stdin JSON (T-258).
"""
from __future__ import annotations
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
from itertools import groupby
from pathlib import Path

from reality_engine.scripts import call_turns as ct
from reality_engine.scripts.audio_colab_check import guard_audio
from reality_engine.scripts.deck_ask import MAX_CHARS, _jlen, _pop_dict_list, _trunc

TOOLS = ("find_company", "list_calls", "search_calls", "read_turns", "follow_topic")
REFUSED_FORMATS = ("interview", "complaints", "remarks", "presentation")
OPERATORS = {"OR", "AND", "NOT", "NEAR"}
DEFAULT_DB = "out/calls.db"
FETCH_CAP = 5000
IDENTITY_ENV = "CALL_IDENTITY_DB"


# ---------------- small helpers (deck_ask patterns, reused not copied) ----------------

def _store(db=None, args=None):
    path = db or (args or {}).get("db") or os.environ.get("CALL_STORE") or DEFAULT_DB
    return path


def _connect(db=None, args=None):
    return ct.connect_ro(_store(db, args))


def _company_fields(name, reason, printed):
    """company = catalogue name ('' + company_reason when none); the printed
    line rides only as a labelled hint, never as the company."""
    out = {"company": name or "", "company_printed_hint": printed,
           "company_printed_is_hint": True, "company_name_as_of": "today"}
    if not name:
        out["company_reason"] = reason or "no identity catalogue name found"
    return out


def _row_get(row, key, default=None):
    try:
        return row[key] if key in row.keys() else default
    except Exception:
        return default


def _date(value, name):
    """Validate an ISO date/datetime argument; return its YYYY-MM-DD date part."""
    if value is None:
        return None
    s = str(value).strip()
    try:
        return dt.date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        raise ValueError(f"{name} must be a date like 2025-01-31, got {value!r}")


def _int(value, name, default, lo, hi):
    try:
        n = int(default if value is None else value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer")
    return max(lo, min(n, hi))


def _words_tokens(words):
    """Caller words as plain tokens (legacy helper): literal words only, operators refused."""
    return [label for _kind, label in _flat_terms(_parse_terms(words, None)[0],
                                                  _parse_terms(words, None)[1])]


def _entry_terms(entry):
    """One caller entry (phrase) as terms: ('w', word) or ('n', digits-without-commas)."""
    terms = []
    for t in re.findall(r"[A-Za-z]+|\d[\d,]*\d|\d+", str(entry)):
        if t[0].isdigit():
            terms.append(("n", t.replace(",", "")))
        elif t.upper() not in OPERATORS:
            terms.append(("w", t))
    return terms


def _parse_terms(words, any_of):
    """(and_terms, groups): `words` are all required; each any_of group is an OR of
    alternative phrases (each phrase's terms all together). No built-in synonyms:
    only the caller's own wordings, plus number comma-grouping variants."""
    if isinstance(words, str):
        words = [words]
    and_terms = []
    if isinstance(words, (list, tuple)):
        for w in words:
            and_terms.extend(_entry_terms(w))
    groups = []
    if any_of:
        entries = any_of if isinstance(any_of, (list, tuple)) else [any_of]
        # list of strings = one OR group; list of lists = one OR group per inner list
        if entries and all(isinstance(e, (list, tuple)) for e in entries):
            group_lists = entries
        else:
            group_lists = [entries]
        for gl in group_lists:
            alts = [ts for ts in (_entry_terms(e) for e in gl) if ts]
            if alts:
                groups.append(alts)
    flat = list(dict.fromkeys(and_terms + [t for g in groups for a in g for t in a]))
    return and_terms[:40], groups, flat


def _flat_terms(and_terms, groups):
    return list(dict.fromkeys(and_terms + [t for g in (groups or []) for a in g for t in a]))


def _western_grouping(digits):
    parts = []
    s = digits
    while len(s) > 3:
        parts.append(s[-3:]); s = s[:-3]
    parts.append(s)
    return ",".join(reversed(parts))


def _indian_grouping(digits):
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.append(head[-2:]); head = head[:-2]
    parts.append(head)
    return ",".join(list(reversed(parts)) + [tail])


def _number_variants(digits):
    out = [digits]
    for v in (_western_grouping(digits), _indian_grouping(digits)):
        if v not in out:
            out.append(v)
    return out


def _term_fts(term):
    kind, val = term
    if kind == "w":
        return f'"{val}"*'
    alts = [f'"{digits}"*' for digits in [val]]
    for v in _number_variants(val)[1:]:
        alts.append("(" + " AND ".join(f'"{p}"' for p in v.split(",")) + ")")
    return "(" + " OR ".join(alts) + ")" if len(alts) > 1 else alts[0]


def _fts_query_terms(and_terms, groups):
    parts = [_term_fts(t) for t in and_terms]
    for g in groups:
        alts = []
        for alt in g:
            alts.append("(" + " AND ".join(_term_fts(t) for t in alt) + ")" if len(alt) > 1
                        else _term_fts(alt[0]))
        parts.append("(" + " OR ".join(alts) + ")")
    return " AND ".join(parts)


def _term_pattern(term):
    kind, val = term
    if kind == "w":
        return re.compile(r"\b" + re.escape(val.lower()) + r"[a-z0-9]*")
    variants = sorted(_number_variants(val), key=len, reverse=True)
    return re.compile(r"(?<![\d,])(?:" + "|".join(re.escape(v) for v in variants) + r")(?![\d,])")


def _term_present(text, term):
    if not text:
        return False
    return _term_pattern(term).search(text.lower() if term[0] == "w" else text) is not None


def _terms_present_count(text, terms):
    return sum(1 for t in terms if _term_present(text, t))


def _score_sql(terms, alias="t"):
    """SQL ranking score: how many distinct caller terms stand in the turn text."""
    if not terms:
        return "0"
    parts = []
    for kind, val in terms:
        if kind == "w":
            parts.append(f"(instr(lower({alias}.text), '{val.lower()}') > 0)")
        else:
            parts.append("(" + " OR ".join(
                f"instr({alias}.text, '{v}') > 0" for v in _number_variants(val)) + ")")
    return "(" + " + ".join(parts) + ")"


def _has_filings(con):
    r = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filings'").fetchone()
    return r is not None


def _filing_join(con):
    """(join_sql, filed_selects) for alias d=documents; NULLs when no filings table."""
    if _has_filings(con):
        join = "LEFT JOIN filings f ON f.doc_hash = d.doc_hash "
        cols = ("f.filed_at AS filed_at, f.sure AS filed_sure, f.how AS filing_how, "
                "f.reason AS filing_reason, f.source_url AS filing_source, "
                "f.exchange AS filing_exchange, f.isin AS filing_isin")
    else:
        join = ""
        cols = ("NULL AS filed_at, NULL AS filed_sure, NULL AS filing_how, "
                "NULL AS filing_reason, NULL AS filing_source, NULL AS filing_exchange, "
                "NULL AS filing_isin")
    return join, cols


def _known_at(row):
    """(known_at_date|None, filed_at_unknown) from a document+filing row (dict-like).

    A printed-only call is known from its printed call date + 30 days, even when
    an unsure filing row exists (round 2 rule). Other states use filing time,
    else call date + 30 days.
    """
    filed = row["filed_at"] if "filed_at" in row.keys() else None
    cd = row["call_date_iso"] if "call_date_iso" in row.keys() else None
    state = row["call_date_state"] if "call_date_state" in row.keys() else None
    if state == "printed only" and cd:
        try:
            return (dt.date.fromisoformat(str(cd)[:10]) + dt.timedelta(days=30)).isoformat(), not bool(filed)
        except ValueError:
            return None, not bool(filed)
    if filed:
        return str(filed)[:10], False
    if cd:
        try:
            return (dt.date.fromisoformat(str(cd)[:10]) + dt.timedelta(days=30)).isoformat(), True
        except ValueError:
            return None, True
    return None, True


def _known_expr():
    return ("CASE WHEN d.call_date_state = 'printed only' AND d.call_date_iso IS NOT NULL "
            "THEN date(d.call_date_iso,'+30 days') "
            "WHEN f.filed_at IS NOT NULL AND f.filed_at <> '' THEN substr(f.filed_at,1,10) "
            "WHEN d.call_date_iso IS NOT NULL THEN date(d.call_date_iso,'+30 days') ELSE NULL END")


def _known_expr_sql(con):
    if not _has_filings(con):
        return "date(d.call_date_iso,'+30 days')"
    if "call_date_state" in _doc_columns(con):
        return _known_expr()
    return ("CASE WHEN f.filed_at IS NOT NULL AND f.filed_at <> '' THEN substr(f.filed_at,1,10) "
            "WHEN d.call_date_iso IS NOT NULL THEN date(d.call_date_iso,'+30 days') ELSE NULL END")


def _no_known_date_sql(con):
    """SQL condition: a call has neither a call date nor a filing time."""
    if _has_filings(con):
        return ("((f.filed_at IS NULL OR f.filed_at = '') AND "
                "(d.call_date_iso IS NULL OR trim(d.call_date_iso) = ''))")
    return "(d.call_date_iso IS NULL OR trim(d.call_date_iso) = '')"


def _known_fields(row, known):
    state = _row_get(row, "call_date_state")
    if state == "printed only" and known:
        return {"known_at_basis": "printed call date + 30 days",
                "known_at_note": f"printed only: known_at is printed call date + 30 days ({known})"}
    return {}


def _known_left_out_note(n):
    if not n:
        return {}
    return {"without_any_date_left_out": n,
            "known_at_note": (f"{n} calls without any date left out "
                              "(no filing time and no call date; as_of cannot place them)")}


def _today_iso():
    return dt.date.today().isoformat()


def _doc_columns(con):
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(documents)")}
    except sqlite3.Error:
        return set()


def _settled_store(con):
    """True when settle_call_dates has written states into this store."""
    if "call_date_state" not in _doc_columns(con):
        return False
    try:
        return con.execute("SELECT 1 FROM documents WHERE call_date_state IS NOT NULL LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def _order_expr(con, alias="d", falias="f"):
    """SQL expression for the date used in ordering and from/to filters.

    Settled stores: the settled call date (state checked by filing), never after
    its filing or today; without one the filing time decides the place in the
    order (clamped to today). A date only printed, with no filing time at all, is
    used as printed: calls must stand in time order. Legacy stores without settlement keep using
    call_date_iso (also never after today)."""
    today = _today_iso()
    if _settled_store(con):
        has_f = _has_filings(con)
        filed = f"{falias}.filed_at" if has_f else "NULL"
        filed_day = f"substr({falias}.filed_at,1,10)" if has_f else "NULL"
        return (
            "CASE "
            f"WHEN {alias}.call_date_iso IS NOT NULL AND {alias}.call_date_state = 'checked by filing' "
            f"AND {alias}.call_date_iso <= '{today}' "
            f"AND ({filed} IS NULL OR {filed} = '' OR {alias}.call_date_iso <= {filed_day}) "
            f"THEN {alias}.call_date_iso "
            f"WHEN {filed} IS NOT NULL AND {filed} <> '' THEN "
            f"CASE WHEN {filed_day} <= '{today}' THEN {filed_day} ELSE '{today}' END "
            f"WHEN {alias}.call_date_state = 'printed only' AND {alias}.call_date_iso <= '{today}' "
            f"THEN {alias}.call_date_iso "
            "ELSE NULL END")
    return (f"CASE WHEN {alias}.call_date_iso IS NULL THEN NULL "
            f"WHEN {alias}.call_date_iso <= '{today}' THEN {alias}.call_date_iso ELSE '{today}' END")


def _date_meta(r):
    """Settlement / order fields for a document+filing row."""
    state = _row_get(r, "call_date_state")
    cd = _row_get(r, "call_date_iso")
    printed = _row_get(r, "call_date_printed")
    reader = _row_get(r, "reader_date")
    reader_printed = _row_get(r, "reader_date_printed")
    filed = _row_get(r, "filed_at")
    filed_day = str(filed)[:10] if filed else None
    today = _today_iso()
    order = _row_get(r, "order_date")
    usable = bool(state == "checked by filing" and cd and cd <= today
                  and (not filed_day or cd <= filed_day))
    if order is None:
        if usable:
            order = cd
        elif filed_day:
            order = min(filed_day, today)
        elif state is None and cd:
            order = min(cd, today)
        elif state == "printed only" and cd and cd <= today:
            order = cd
    basis = None
    if order:
        if usable and order == cd:
            basis = "settled call date"
        elif filed_day and order == min(filed_day, today):
            basis = "filing time"
        elif state is None and cd and order == min(cd, today):
            basis = "reader call date (legacy store)"
        elif state == "printed only" and not filed_day and order == cd:
            basis = "printed call date, not checked by filing"
        elif order == today:
            basis = "today"
    note = None
    if state and state != "checked by filing":
        if order and filed_day:
            note = (f"no settled call date (state: {state}); placed in order by filing time {order}")
        elif order:
            note = f"no settled call date (state: {state}) and no filing time; placed by its printed date {order}"
        else:
            note = f"no settled call date (state: {state}) and no filing time; placed last"
        if state == "printed only":
            note = "printed date is not checked by filing; " + note
            if cd:
                note += f" (printed: {printed or cd})"
    elif state == "checked by filing" and cd and order and order != cd:
        if filed_day and order == min(filed_day, today):
            note = (f"settled date {cd} not usable (after its filing or today); "
                    f"placed in order by filing time {order}")
        else:
            note = f"settled date {cd} not usable; placed at {order}"
    return {
        "call_date_state": state,
        "call_date_reason": _row_get(r, "call_date_reason"),
        "call_date_page": _row_get(r, "call_date_page"),
        "call_date_words": _row_get(r, "call_date_words"),
        "reader_date": reader,
        "reader_date_printed": reader_printed,
        "order_date": order,
        "date_order_basis": basis,
        "date_note": note,
    }


def _apply_date_fields(v, r):
    meta_all = _date_meta(r)
    if meta_all.get("call_date_state") is None:
        return v  # legacy/unsettled store: keep the old compact reply shape
    meta = {k: val for k, val in meta_all.items() if val is not None}
    v.update(meta)
    if v.get("call_date_printed") and v.get("call_date") and v.get("order_date"):
        # the printed rendering rides beside the settled date; flag when the
        # settled/order date differs from the old reader date
        if meta.get("reader_date") and meta["reader_date"] != v["call_date"]:
            v["call_date_changed_from_reader"] = True
    return v


def _speaker_fields(row):
    """speaker_sure 0 -> speaker 'unsure' with the reason; the guess stays labelled."""
    out = {"speaker_sure": row["speaker_sure"], "speaker_reason": row["speaker_reason"],
           "printed_label": row["printed_label"]}
    for key in ("maybe_note_from", "closing_note", "check_text"):  # absent in older stores
        if key in row.keys() and row[key] is not None:
            out[key] = row[key]
    if row["speaker_sure"]:
        out["speaker"] = row["speaker"]
    else:
        out["speaker"] = "unsure"
        out["speaker_guess"] = row["speaker"]
    # new-store columns (absent in old stores): a hint only, never proof
    if "speaker_hint" in row.keys() and row["speaker_hint"]:
        out["speaker_hint"] = row["speaker_hint"]
        out["speaker_hint_reason"] = _row_get(row, "speaker_hint_reason")
    return out


def _as_terms(terms):
    out = []
    for t in terms or []:
        out.append(t if isinstance(t, tuple) else (("n", str(t).replace(",", ""))
                                                    if str(t).replace(",", "").isdigit()
                                                    else ("w", str(t))))
    return list(dict.fromkeys(out))


def _snippet(text, terms, width=260):
    """Exact substring around the place where most of the words stand together:
    the width-window holding the most distinct terms (then most hits, then earliest)."""
    terms = _as_terms(terms)
    if not text:
        return "", 0, []
    occ = []  # (start, term_index)
    for i, term in enumerate(terms):
        hay = text.lower() if term[0] == "w" else text
        for m in _term_pattern(term).finditer(hay):
            occ.append((m.start(), i))
    if not occ:
        return text[:width], 0, []
    occ.sort()
    import bisect
    starts = [o[0] for o in occ]
    best = None  # (distinct, hits, -start, win_start, win_end)
    for s, _i in occ:
        ws = max(0, s - width // 3)
        we = min(len(text), ws + width)
        ws = max(0, we - width)
        lo = bisect.bisect_left(starts, ws)
        hi = bisect.bisect_left(starts, we)
        distinct = len({occ[j][1] for j in range(lo, hi)})
        cand = (distinct, hi - lo, -ws, ws, we)
        if best is None or cand[:3] > best[:3]:
            best = cand
    _d, _h, _n, ws, we = best
    matched = [terms[i][1] for i in range(len(terms))
               if any(ws <= occ[j][0] < we and occ[j][1] == i for j in range(len(occ)))]
    return text[ws:we], ws, matched


def _matched_count(text, terms):
    return _terms_present_count(text or "", _as_terms(terms))


def _fit(out):
    """Bound a reply to about 6,000 tokens (deck_ask MAX_CHARS); every cut is announced."""
    if not isinstance(out, dict) or _jlen(out) <= MAX_CHARS:
        return out

    def turns_how(nxt):
        mode = ""
        if out.get("question_no") is not None:
            mode = f" question_no={out['question_no']}"
        elif out.get("words"):
            mode = " words=" + json.dumps(out["words"], ensure_ascii=False)
        elif out.get("asked_turns") is not None:
            mode = " turns=" + json.dumps(out["asked_turns"])
        return f"call read_turns with call={out.get('call')}{mode} turn_from={nxt}"

    # read_turns: serve whole turns until the limit, then the rest by turn_from.
    # A served turn's text is never emptied by the size limit.
    turns = out.get("turns")
    if isinstance(turns, list) and turns and all(
            isinstance(t, dict) and isinstance(t.get("text"), str) for t in turns):
        base = int(out.get("offset") or 0)

        def extra(_i, lst=turns, base=base):
            nxt = base + len(lst)
            return {"next_turn_from": nxt, "how": turns_how(nxt)}

        while _jlen(out) > MAX_CHARS and len(turns) > 1:
            _pop_dict_list(out, "turns", "", flag="turns_truncated", extra_fn=extra)
            out["shown"] = len(turns)
        while _jlen(out) > MAX_CHARS and len(turns) == 1 and len(turns[0]["text"]) > 1:
            t = turns[0]
            old = t["text"]
            start = int(t.get("text_from") or 0)
            total = int(t.get("text_total_chars") or (len(old) + start))
            newlen = max(1, len(old) - (_jlen(out) - MAX_CHARS) - 120)
            if newlen >= len(old):
                newlen = max(1, len(old) - 1)
            t["text"] = old[:newlen]
            t["text_truncated"] = True
            t["text_total_chars"] = total
            t["text_remaining_chars"] = total - (start + newlen)
            t["text_next_from"] = start + newlen
            t["text_how"] = (f"call read_turns with call={out.get('call')} "
                             f"turns=[{t.get('turn_no')}] text_from={start + newlen}")
        if _jlen(out) <= MAX_CHARS:
            return out
    # then drop list items from the end, always with shown/total/how
    for key in ("hits", "calls", "turns", "candidates"):
        while _jlen(out) > MAX_CHARS:
            lst = out.get(key)
            if not isinstance(lst, list) or not lst:
                break
            base = int(out.get("offset") or 0)

            def extra(_i, lst=lst, base=base, key=key):
                nxt = base + len(lst)
                if key == "candidates":
                    how = f"call find_company with offset={nxt}"
                else:
                    how = turns_how(nxt) if key == "turns" else f"call again with offset={nxt}"
                return {"next_offset": nxt, "how": how}

            _pop_dict_list(out, key, "", flag=f"{key}_truncated", extra_fn=extra)
            out[f"{key}_shown"] = len(lst)
            if key == "turns":
                out["shown"] = len(lst)
    # search_calls also counts at the top: after a cut for size those counts and the
    # pointer must speak of what is really in the reply, or paging skips the cut turns.
    if "hits_truncated" in out and isinstance(out.get("total"), int):
        nxt = int(out.get("offset") or 0) + len(out["hits"])
        left = max(0, out["total"] - nxt)
        out["shown"], out["remaining"] = len(out["hits"]), left
        out["how"] = f"call search_calls with offset={nxt}"
        out["truncated"] = _trunc(len(out["hits"]), out["total"], out["how"],
                                  remaining=left, next_offset=nxt)
        del out["hits_truncated"], out["hits_shown"]
    if _jlen(out) > MAX_CHARS or (out.get("found") and any(
            key in out and not out[key] for key in ("hits", "calls", "candidates", "turns"))):
        return _refused("reply exceeds size limit, narrow the request")
    return out


def _refused(message):
    return {"found": False, "invalid_input": True, "refused": True, "message": message[:2000]}


def _not_found(message, **extra):
    out = {"found": False, "message": message}
    out.update(extra)
    return _fit(out)


# ---------------- filings (add_filing) ----------------

FILING_COLS = ["doc_hash", "symbol", "isin", "exchange", "filed_at", "source_url",
               "announcement_id", "how", "sure", "reason"]


def _sure_value(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("1", "true", "yes", "y"):
        return 1
    if s in ("0", "false", "no", "n"):
        return 0
    return None


def add_filing(csv_path, db_path):
    """Load a filing CSV (doc_hash, symbol, isin, exchange, filed_at, source_url,
    announcement_id, how, sure, reason, or those names in other spellings) into
    the store's own small filings table. Returns counts; never touches turns."""
    import csv as _csv
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        reader = _csv.DictReader(fh)
        headers = reader.fieldnames or []
        rows = list(reader)
    alias = {"doc_hash": ("doc_hash", "sha256", "hash", "document_hash"),
             "filed_at": ("filed_at", "filed_on", "filing_date", "filed", "filed_time"),
             "sure": ("sure", "filed_at_sure", "certain", "filed_sure"),
             "source_url": ("source_url", "source", "url"),
             "symbol": ("symbol", "ticker"), "isin": ("isin",),
             "exchange": ("exchange",), "announcement_id": ("announcement_id", "announcement"),
             "how": ("how", "match_how", "matched_how"), "reason": ("reason",)}
    low = {h.lower().strip(): h for h in headers}

    def pick(row, canon):
        for a in alias[canon]:
            h = low.get(a)
            if h is not None and row.get(h) not in (None, ""):
                return row.get(h)
        return None

    con = sqlite3.connect(db_path)
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS filings(
            doc_hash TEXT PRIMARY KEY, symbol TEXT, isin TEXT, exchange TEXT, filed_at TEXT,
            source_url TEXT, announcement_id TEXT, how TEXT, sure INTEGER, reason TEXT)""")
        have = {r[1] for r in con.execute("PRAGMA table_info(filings)")}
        for c in FILING_COLS:
            if c not in have:
                con.execute(f"ALTER TABLE filings ADD COLUMN {c} TEXT")
        n = with_filed = sure0 = skipped = 0
        for row in rows:
            h = pick(row, "doc_hash")
            if not h:
                skipped += 1
                continue
            filed = pick(row, "filed_at")
            sure = _sure_value(pick(row, "sure"))
            con.execute(
                "INSERT OR REPLACE INTO filings(doc_hash,symbol,isin,exchange,filed_at,"
                "source_url,announcement_id,how,sure,reason) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (str(h).strip(), pick(row, "symbol"), pick(row, "isin"), pick(row, "exchange"),
                 filed, pick(row, "source_url"), pick(row, "announcement_id"),
                 pick(row, "how"), sure, pick(row, "reason")))
            n += 1
            with_filed += bool(filed)
            sure0 += sure == 0
        con.execute("CREATE INDEX IF NOT EXISTS idx_filings_symbol ON filings(symbol)")
        con.commit()
    finally:
        con.close()
    return {"db": os.path.abspath(db_path), "rows": n, "with_filed_at": with_filed,
            "sure_0": sure0, "skipped_no_doc_hash": skipped}


def settle_call_dates(db_path, today=None):
    """Settle call dates from printed candidates + sure filing times (second witness).
    Run after add_filing; never touches turns."""
    return ct.settle_call_dates(db_path, today=today)


# ---------------- companies ----------------

def _attach(con, identity_db):
    """Read-only SQLite sidecar, never the offline DuckDB catalogue."""
    path = identity_db if identity_db is not None else os.environ.get(IDENTITY_ENV)
    if not path:
        return None
    try:
        con.execute("ATTACH DATABASE ? AS ids", (Path(path).resolve().as_uri() + "?mode=ro",))
        con.execute("SELECT doc_hash,company_id,name_today,sure,method FROM ids.call_company LIMIT 0")
        con.execute("SELECT company_id,kind,value,valid_from,valid_to,name_today FROM ids.alias LIMIT 0")
    except (sqlite3.Error, OSError, ValueError):
        return None
    return con


def _identity(cat, doc):
    fields = _company_fields("", "company catalogue unavailable", doc["company_printed"])
    if cat is None:
        return fields
    row = cat.execute("SELECT * FROM ids.call_company WHERE doc_hash=?", (doc["doc_hash"],)).fetchone()
    if not row or not row["sure"]:
        fields["company_reason"] = row["method"] if row else "document absent from company catalogue"
        return fields
    fields = _company_fields(row["name_today"], None, doc["company_printed"])
    fields.update(_title_flag(cat, doc["doc_hash"], row["company_id"], row["name_today"]))
    return fields


# ---------------- a printed title that names another listed company ----------------

_EXCHANGES = {("bse",), ("national", "stock", "exchange", "of", "india")}
_EVENT = re.compile(r"(?i)\b(calls?|con-?call|conference|webinar|webcast|meet|meeting|discussion|transcript)\b")
_NOT_HEADING = re.compile(r"(?i)^\s*(sub\b|subject\b|dear\b|ref\b|re:|\d+\.\s)|https?:|www\.|(?<!ltd)[.;]\s*$")
# Words of a sentence, not of a heading.
_PROSE = re.compile(r"(?i)\b(we|our|please|the company|held|enclos\w*|inform\w*|hereby|has|have|had|"
                    r"will|is|are|was|were|kindly|regarding|pursuant|regulation)\b")
# A row naming a person, a moderator or a list of attendees is no title.
_HONORIFIC = re.compile(r"(?i)\b(mr|ms|mrs|dr)\b\.?")
_ATTENDEE_ROLE = re.compile(r"(?i)\b(moderator|management|officer|president|"
                            r"participants|speakers)\b|\banalysts?\s*:|^\s*\d+\s")
_CORP_SUFFIX = re.compile(r"(?i)\b(limited|ltd|pvt|private|llp|plc|inc|corp)\b")
_DR_POSSESSIVE = re.compile(r"(?i)\bdr\.?\s+[a-z]+['’]s\b")
# Unambiguous event words for the left side of a separator (omits bare "meet", a common first name).
_TITLE_EVENT = re.compile(r"(?i)\b(calls?|con-?call|conference|webinar|webcast|meetings?|discussion|transcript|earnings|results)\b")
_PERIOD_HINT = re.compile(r"(?i)\b(quarter|q[1-4]|fy\s*['’]?\d{2,4})\b")
# "First Last <dash, colon, comma, bracket> Firm" in an attendee list.
# A dash needs whitespace on at least one side so "FY-25" or "Tower-1" is not split.
_PERSON_FIRM = re.compile(r"^[^\w\"]*((?:[A-Z][\w.'’]*\s+){1,3}[A-Z][\w'’]*)(?:\s+[-–—]\s*|\s*[-–—]\s+|\s*[:,(\[|]\s*)(.+)$")
_HOST_ROW = re.compile(r"(?i)\b(moderator|hosted by|organi[sz]ed by)\b")
_DATE_END = re.compile(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2},? \d{4}\W*$")
_HOSTED = re.compile(r"(?i)\b(hosted|organi[sz]ed|moderated|arranged|facilitated|(meet|meeting) with)\b.*?(\b(limited|ltd)\b\.?|$)")
_ASIDE = re.compile(r"(?i)\((?:an? )?(?:subsidiary|formerly|erstwhile)[^)]*\)?")
_TITLE_NAMES = {}


def _listed_names(cat):
    """{name words without Ltd: {company_id}} and {company_id: today's name}."""
    path = next((r[2] for r in cat.execute("PRAGMA database_list") if r[1] == "ids"), "")
    key = (path, os.path.getmtime(path) if path else 0)
    if key not in _TITLE_NAMES:
        listed, rows = set(), []
        for cid, kind, value, today in cat.execute(
                "SELECT company_id,kind,value,name_today FROM ids.alias"):
            if kind in _NAME_KINDS:
                rows.append((_words(value or ""), cid, today or ""))
            elif kind not in ("isin", "printed"):
                listed.add(cid)
        names, today_of, own = {}, {}, {}
        for words, cid, today in rows:
            own.setdefault(cid, set()).add(words)
            if words and cid in listed and words not in _EXCHANGES:
                names.setdefault(words, set()).add(cid)
                today_of[cid] = today
        _TITLE_NAMES[key] = (names, today_of, max(map(len, names), default=0), own)
    return _TITLE_NAMES[key]


def _is_dr_company(text, names=()):
    """A 'Dr.' row that names a company, not a person (possessive, listed name, or short corp suffix)."""
    if not text or not re.match(r"(?i)^\W*dr\b\.?", text) or re.search(r"(?i)\b(mr|ms|mrs)\b\.?", text):
        return False
    m = _PERSON_FIRM.match(text)
    target = m[1] if m else text
    if _DR_POSSESSIVE.search(target):
        return True
    words = _words(target)
    if words in names:
        return True
    if not m and _CORP_SUFFIX.search(text) and not re.search(r"[-–—:,|]", text) and _TITLE_EVENT.search(text):
        return True
    return bool(len(words) <= 3 and _CORP_SUFFIX.search(target)
                and (m is not None or not re.search(r"[-–—:,|]", target)))


def _no_title(text, names=()):
    if (_NOT_HEADING.search(text) or _PROSE.search(text) or _ATTENDEE_ROLE.search(text)
            or (_HONORIFIC.search(text) and not _is_dr_company(text, names))):
        return True
    m = _PERSON_FIRM.match(text)
    # "Ambuja Cements, ACC, and ..." and "Acme Limited - ..." are companies, not people.
    # Event words or a period may sit on either side of the separator ("IHCL Earnings Call - Q3 FY 2022/23").
    return bool(m and _words(m[1]) not in names
                and not re.match(r"(?i)(and|the)\b", m[1]) and not re.search(r"(?i)\)\s*(limited|ltd)", m[2])
                and not re.search(r"(?i)\b(limited|ltd)\b", m[1])
                and not re.search(r"(?i),\s*and\b", m[2])
                and not _EVENT.search(m[2]) and not _PERIOD_HINT.search(m[2])
                and not _TITLE_EVENT.search(m[1]))


def _first_rows(cat, doc_hash):
    d = cat.execute("SELECT doc_id,header_json FROM documents WHERE doc_hash=?",
                    (doc_hash,)).fetchone()
    try:
        last = int(json.loads(d["header_json"] or "{}").get("title_page") or 1)
    except (TypeError, ValueError, AttributeError):
        last = 1
    return cat.execute("SELECT page,text FROM leftovers WHERE doc_id=? AND page<=? "
                       "ORDER BY leftover_id", (d["doc_id"], max(2, last))).fetchall()


def _title_lines(rows, names=()):
    """The printed title blocks only: a row with an event word (call, webinar,
    meet, conference ...) joined with the heading rows it wraps over. Letter
    prose and attendee rows end a block; the reader's company line is not read,
    as it is often a host or an attendee's firm."""
    texts = [row["text"] or "" for row in rows]
    head = [not _no_title(t, names) for t in texts]

    def employer(i):  # the row under a person's name is their firm
        return (i > 0 and bool(re.match(r"(?i)^\W*(mr|ms|mrs|dr)\b", texts[i-1]))
                and not _is_dr_company(texts[i-1], names))

    def joins(j, i):
        return (0 <= j < len(rows) and rows[j]["page"] == rows[i]["page"] and head[j]
                and len(texts[j]) <= 200 and not employer(j))

    spans = []
    for i, text in enumerate(texts):
        if not head[i] or not _EVENT.search(text) or employer(i):
            continue
        first, end = i, i
        # A title opened by a quote starts on its own row.
        while i - first < 3 and not texts[first].lstrip().startswith(('"', "“")) and joins(first - 1, i):
            first -= 1
        quoted = texts[first].lstrip().startswith(('"', "“"))
        # A title ends at its date or closing quote; what follows is logos.
        while (end - i < 2 and joins(end + 1, i) and not _DATE_END.search(texts[end])
               and not (quoted and texts[end].rstrip().endswith(('"', "”")))):
            end += 1
        if spans and first <= spans[-1][1]:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([first, end])
    return [" ".join(texts[a:b+1]) for a, b in spans]


def _title_companies(lines, names, longest):
    """Listed companies named in the lines: longest name first; a name of one
    word counts only with Ltd/Limited behind it."""
    found = []
    for line in lines:
        words = _words(_HOSTED.sub("", _ASIDE.sub(" ", line)))
        i = 0
        while i < len(words):
            for n in range(min(longest, len(words) - i), 0, -1):
                ids = names.get(words[i:i+n])
                # "t t" is a garbled logo: two-letter words need Ltd behind.
                if ids and ((n > 1 and any(len(w) > 2 for w in words[i:i+n])) or words[i+n:i+n+1] in (("ltd",), ("limited",))
                            or n == len(words)):
                    found.append((words[i:i+n], ids))
                    i += n - 1
                    break
            i += 1
    return found


def _title_flag(cat, doc_hash, owner, owner_name):
    """Say that the printed title names another or a second listed company.
    The call stays where it is filed: this is a flag, never a move."""
    try:
        names, today_of, longest, own = _listed_names(cat)
        rows = _first_rows(cat, doc_hash)
        found = _title_companies(_title_lines(rows, names), names, longest)
        hosts = set()
        if found:  # a firm in a moderator or "hosted by" row is the host
            texts = [row["text"] or "" for row in rows]
            for i, text in enumerate(texts):
                if _HOST_ROW.search(text):
                    tail = _words(" ".join(texts[i:i+2])[_HOST_ROW.search(text).start():])
                    hosts.update(w for w, _ in found
                                 if any(tail[k:k+len(w)] == w for k in range(len(tail))))
    except (sqlite3.Error, OSError):
        return {}
    others = []
    mine = own.get(owner, set()) | {_words(owner_name or "")}
    for words, ids in found:
        # Never the owner, nor a short name that sits inside the owner's own.
        if owner in ids or words in hosts or any(words == name[i:i+len(words)]
                               for name in mine for i in range(len(name))):
            continue
        name = today_of[min(ids)]
        if name not in others:
            others.append(name)
    if not others:
        return {}
    return {"title_also_names": others[:5],
            "title_note": (f"the printed title also names {', '.join(others[:5])}; the call is "
                           f"filed under {owner_name} and not moved: check whose management speaks")}


def _known_filter(con, cut):
    if not cut:
        return "1", []
    expr = _known_expr_sql(con)
    return f"{expr} <= ?", [cut]


def _words(value):
    words = re.findall(r"[^\W_]+", value.casefold().replace("&", " and "))
    while words and words[-1] in {"ltd", "limited"}:
        words.pop()
    return tuple(words)


def _literal(text):
    return " ".join(text.casefold().split())


def _span(row, cut):
    lo, hi = row["valid_from"], row["valid_to"]
    if cut and lo and lo > cut:
        return None
    if cut and hi and hi > cut:
        hi = None
    return [lo, hi] if lo or hi else None


_GENERAL = {"the", "and", "of", "co", "company", "corp", "corporation", "pvt", "private"}
# Price history in the identity catalogue ends here. A few later corporate
# actions have explicit end dates and must not move the snapshot boundary.
_TICKER_SNAPSHOT = "2026-12-04"
_NAME_KINDS = ("name", "master_name")


def _suggest_words(text, *, query=False):
    parts = _words(text.replace("'", "").replace("’", ""))
    joined = []
    for initial, group in groupby(parts, key=lambda w: len(w) == 1 and w.isalpha()):
        if initial:
            joined.append("".join(group))
        else:
            joined.extend(group)
    return tuple(w for w in joined if not query or w not in _GENERAL)


def _one_edit(a, b):
    """One substitution, insertion, deletion or adjacent transposition."""
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((i for i in range(len(a)) if a[i] != b[i]), len(a))
    if len(a) < len(b):
        return a[i:] == b[i + 1:]
    return a[i + 1:] == b[i + 1:] or (a[i:i+2][::-1] == b[i:i+2] and a[i+2:] == b[i+2:])


class _NameIndex:
    """Select by catalogue evidence only. Call counts rank unresolved choices."""

    def __init__(self, rows):
        self.current = {}
        self.full = {}
        self.names = {}
        self.suggestions = None
        self.words = {}
        self.codes = {}
        self.isins = {}
        self.current_isin = {}
        self.printed = {}
        self.initial_map = None
        master_full = {}
        for row in rows:
            sid = row["company_id"]
            name = row["name_today"] or ""
            if sid not in self.current:
                self.current[sid] = name
                if name:
                    self.full.setdefault(_literal(name), set()).add(sid)
            value = row["value"]
            if row["kind"] == "printed":
                # A name printed on a transcript counts only as a whole name.
                self.printed.setdefault(_words(value), set()).add(sid)
            elif row["kind"] in _NAME_KINDS:
                if row["kind"] == "master_name" and name:
                    master_full.setdefault(_literal(value), set()).add(sid)
                tokens = _words(value)
                self.names.setdefault(sid, []).append(row)
                for word in set(tokens):
                    self.words.setdefault(word, []).append((tokens, row))
            else:
                self.codes.setdefault(_literal(value), []).append(row)
                if row["kind"] == "isin":
                    self.isins.setdefault(sid, set()).add(value)
                    if not row["valid_from"] and not row["valid_to"]:
                        self.current_isin[sid] = value
        # A master name never makes another company's current name ambiguous.
        for value, sids in master_full.items():
            self.full.setdefault(value, sids)
        path = Path(__file__).with_name("company_aliases.json")
        aliases = json.loads(path.read_text(encoding="utf8"))
        self.brands = {_words(q): a["isin"] for q, a in aliases.items()}
        self.successors = {_words(q) for q, a in aliases.items() if a.get("successor_choice")}

    def _initials(self):
        """Initials of the full current name, for companies listed today."""
        if self.initial_map is None:
            today = dt.date.today().isoformat()
            listed = {r["company_id"] for rows in self.codes.values() for r in rows
                      if r["kind"] == "symbol_today" or r["kind"] != "isin" and r["valid_from"]
                      and (not r["valid_to"] or r["valid_to"] >= min(today, _TICKER_SNAPSHOT))}
            self.initial_map = {}
            for sid in listed & self.names.keys():
                words = _words(self.current[sid])
                short = "".join(w[0] for w in words if w not in {"and", "of"})
                keys = {short}
                if any(_words(r["value"]) == words and re.search(r"\b(ltd|limited)\W*$",
                       r["value"].casefold()) for r in self.names[sid]):
                    keys.add(short + "l")
                for k in keys:
                    if len(k) >= 3:
                        self.initial_map.setdefault(k, set()).add(sid)
        return self.initial_map

    def lookup(self, text, cut=None, counts=None):
        """Return (all matches, exact matches, evidence rows, one selected).

        Selected without asking: only the holder of the ticker or the full name,
        today or on the cut day, when no other company matches exactly. Every
        other exact match (former or printed name, nickname, initials, ended
        ticker) is listed first and confirmed.
        """
        counts = counts or {}
        raw, key = _literal(text), _words(text)
        codes = self.codes.get(raw, [])
        isin = [a for a in codes if a["kind"] == "isin"]
        if isin:
            ids = {a["company_id"] for a in isin}
            return ids, ids, isin, len(ids) == 1
        # One word without Ltd may be a ticker or a namesake: judged below.
        literal = self.full.get(raw, set()) if len(key) > 1 or raw != " ".join(key) else set()
        brand = []
        if key in self.brands:
            brand = [a for a in self.codes.get(self.brands[key].casefold(), []) if a["kind"] == "isin"]
        matches = list(codes) + brand
        holders = {r["company_id"] for r in codes}
        day = cut or dt.date.today().isoformat()

        def covers(r):
            lo, hi = r["valid_from"], r["valid_to"]
            return (not lo or lo <= day) and (not hi or day <= hi or hi == _TICKER_SNAPSHOT)

        tickers = self._tickers(codes, cut)
        named, former, prefixes = set(literal), set(self.printed.get(key, ())), set()
        dated = {}  # company -> whether a dated row for this name covers the day
        if key:
            for words, row in self.words.get(key[0], []):
                sid = row["company_id"]
                if words[:len(key)] == key:
                    prefixes.add(sid)
                elif not any(words[i:i+len(key)] == key for i in range(1, len(words))):
                    continue
                matches.append(row)
                if words != key:
                    continue
                if row["valid_from"] or row["valid_to"]:
                    dated[sid] = dated.get(sid, False) or covers(row)
                if row["kind"] == "master_name" or _words(self.current[sid]) == key:
                    named.add(sid)
                else:
                    former.add(sid)
        owners = {sid for sid, on_day in dated.items() if on_day} if cut else set()
        # One bare word is a ticker; it names a company only with Ltd/Limited.
        full_name = bool(re.search(r"\b(ltd|limited)\W*$", raw))
        typed = len(key) > 1 or full_name
        usable = tickers | (named | owners if typed else set())
        exact = tickers | named | former | holders | {a["company_id"] for a in brand}
        initials = self._initials().get(raw, set()) if re.fullmatch(r"[a-z]{3,}", raw) else set()
        if cut:
            # On a given day, a holder proven to be of another time is no rival.
            if tickers:
                exact -= {r["company_id"] for r in codes
                          if (r["valid_from"] or r["valid_to"])} - usable
            if owners and (full_name or tickers):
                exact -= {sid for sid, on_day in dated.items() if not on_day} - tickers
        # Initials match exactly only when one listed company has them; shared
        # ones are offered when nothing else matches.
        if len(initials) == 1 or not exact:
            exact |= initials
        matched = {r["company_id"] for r in matches} | exact
        # ...but never when the text is the ticker: the name matches stay listed.
        if literal and not tickers:
            matched = exact
        single = (key not in self.successors and len(exact) == 1 and exact <= usable
                  # A namesake with calls held still makes a bare word doubtful.
                  and (bool(literal) or full_name and exact <= owners or not any(counts.get(r, 0) for r in prefixes - exact)))
        # A current ticker opens its company; namesakes are named in the reply.
        if len(tickers) == 1 and key not in self.successors:
            single = True
        return matched, exact, matches, single

    def _tickers(self, codes, cut):
        """Companies holding this code today, or on the as_of day."""
        day = cut or dt.date.today().isoformat()
        return {r["company_id"] for r in codes
                if (r["valid_from"] or r["valid_to"])
                and (not r["valid_from"] or r["valid_from"] <= day)
                and (not r["valid_to"] or day <= r["valid_to"] or r["valid_to"] == _TICKER_SNAPSHOT)
                or r["kind"] == "symbol_today" and not cut}

    def namesakes(self, text, chosen, matches, cut=None):
        """Other companies whose NAME holds the typed words, or that held this
        ticker before, when the text was a current ticker."""
        held = self.codes.get(_literal(text), [])
        if chosen not in self._tickers(held, cut):
            return []
        return sorted(({r["company_id"] for r in matches if r["kind"] in _NAME_KINDS}
                       | {r["company_id"] for r in held}) - {chosen})

    def exact_ids(self, text, counts=None, cut=None):
        return self.lookup(text, cut, counts)[1]

    def _suggest(self, text):
        terms = _suggest_words(text, query=True)
        if not terms or not 3 <= max(map(len, terms)) <= 80:
            return set()
        if self.suggestions is None:
            self.suggestions = {}
            for sid, rows in self.names.items():
                for row in rows:
                    for word in _suggest_words(row["value"]):
                        self.suggestions.setdefault(word, set()).add(sid)
        # Require every significant term to match within one recorded name.
        # Try ordinary abbreviations first, then spelling. Keep reverse
        # prefixes too, but a one-edit neighbour beats a much shorter stem.
        for spelling in (False, True):
            candidates = None
            allowed = []
            for term in terms:
                words = {w for w in self.suggestions if w == term or
                         (len(term) >= 3 and w.startswith(term))}
                shorter = {term[:i] for i in range(3, len(term)) if term[:i] in self.suggestions}
                if spelling or (shorter and not words):
                    near = {w for w in self.suggestions if _one_edit(w, term)}
                    words.update(near)
                    if near:
                        shorter = {w for w in shorter if len(w) >= len(term) - 1}
                words.update(shorter)
                owners = set().union(*(self.suggestions[w] for w in words))
                candidates = owners if candidates is None else candidates & owners
                if not candidates:
                    break
                allowed.append(words)
            result = set()
            for sid in candidates or ():
                for row in self.names[sid]:
                    tokens = _suggest_words(row["value"])
                    if all(words.intersection(tokens) for words in allowed):
                        result.add(sid)
                        break
            if result:
                return result
        return set()

    def ranked(self, text, counts, cut=None):
        ids, exact, matches, single = self.lookup(text, cut, counts)
        if not single and not any(r["kind"] in _NAME_KINDS for r in matches):
            suggested = self._suggest(text)
            if suggested - ids:
                ids |= suggested
                if not exact:
                    matches = []  # Distinguish suggestions from strict evidence.
        # Today's ticker holder first, then an ended one with calls, then calls held.
        held = self.codes.get(_literal(text), [])
        holders = {r["company_id"] for r in held}
        current = self._tickers(held, cut)
        renamed = self.renamed(text, cut)
        order = sorted(ids, key=lambda sid: (sid not in exact, sid not in current, sid not in renamed,
                                             not (sid in holders and counts.get(sid, 0)),
                                             -counts.get(sid, 0), sid))
        return order, matches, single

    def renamed(self, text, cut=None):
        """{company_id: today's ticker} when the exchange changed the typed ticker
        and nobody holds the old one now."""
        held = self.codes.get(_literal(text), [])
        if cut or self._tickers(held, cut):
            return {}
        old = {r["company_id"] for r in held if r["kind"] == "nse_symbol"}
        return {r["company_id"]: r["value"] for rows in self.codes.values() for r in rows
                if r["kind"] == "symbol_today" and r["company_id"] in old
                and _literal(r["value"]) != _literal(text)}

    def describe(self, sid, cut):
        isins = sorted(self.isins.get(sid, ()))
        former = {}
        for row in self.names.get(sid, []):
            if row["kind"] != "name":
                continue
            name = row["value"]
            if _words(name) == _words(self.current[sid]):
                continue
            if cut and row["valid_from"] and row["valid_from"] > cut:
                continue
            span = _span(row, cut)
            dates = former.setdefault(name, [])
            if span and span not in dates:
                dates.append(span)
        extra = {}
        if len(former) > 10:
            extra["former_names_omitted"] = len(former) - 10
            former = dict(list(former.items())[:10])
        return {**extra, "company_id": sid, "company": self.current[sid], "company_name_as_of": "today",
                "isin": self.current_isin.get(sid) or (isins[-1] if isins else None), "former_names": former,
                **({"isins": isins} if len(isins) > 1 else {})}


def _dated_reply(con, cut, out):
    if cut:
        out["as_of"] = cut
        if not _has_filings(con) or not con.execute(
                "SELECT 1 FROM filings f JOIN documents d USING(doc_hash) "
                "WHERE f.filed_at IS NOT NULL AND f.filed_at <> '' LIMIT 1").fetchone():
            out["filing_warning"] = (
                "No filing times loaded. Call date + 30 days is an estimate "
                "and may show calls before filing.")
    return _fit(out)


def _companies(cat, text, cut, start=0, size=8):
    if cat is None:
        return [], {"found": False, "refused": True, "candidates": [],
                    "message": "company catalogue unavailable: set CALL_IDENTITY_DB to the SQLite sidecar"}
    index = _NameIndex(cat.execute("SELECT * FROM ids.alias"))
    join = _filing_join(cat)[0] if cut else ""
    condition, params = _known_filter(cat, cut)
    counts, examples = {}, {}
    for sid, sym, hint in cat.execute(
            "SELECT c.company_id,d.symbol,d.company_printed FROM documents d "
            "JOIN ids.call_company c ON c.doc_hash=d.doc_hash " + join +
            "WHERE c.sure=1 AND " + condition + " ORDER BY d.doc_id", params):
        counts[sid] = counts.get(sid, 0) + 1
        examples.setdefault(sid, (sym, hint))
    ids, matches, single = index.ranked(text, counts, cut)
    exact = index.exact_ids(text, counts, cut)
    page, renamed = [], index.renamed(text, cut)
    for sid in ids[start:start + size]:
        choice = index.describe(sid, cut)
        if sid in renamed:
            choice["ticker_now"] = renamed[sid]
        choice["calls_total"] = counts.get(sid, 0)
        choice["exact"] = sid in exact
        choice["validity"] = []
        for row in matches:
            if row["company_id"] == sid:
                span = _span(row, cut)
                if span and span not in choice["validity"]:
                    choice["validity"].append(span)
        if sid in examples:
            choice["symbol"], hint = examples[sid]
            choice.update(_company_fields(choice["company"], None, hint))
        else:
            choice["alias_only"] = True
        if single and sid == ids[0]:
            others = sorted(index.namesakes(text, sid, matches, cut), key=lambda s: (-counts.get(s, 0), s))
            if others:
                choice["namesakes"] = [index.current[s] for s in others[:8]]
                choice["namesakes_total"] = len(others)
                choice["namesakes_note"] = (
                    f"{text!r} is the ticker of {choice['company']}; other companies whose name "
                    "matches, or that held this ticker before, are listed: ask by full name or "
                    "ISIN if you meant one of them")
        page.append(choice)
    out = {"found": bool(page), "candidates": page, "candidates_total": len(ids),
           "candidates_shown": len(page), "offset": start, "ambiguous": len(ids) > 1,
           "confirmation_required": bool(ids) and not single}
    if ids and ids[0] in renamed:
        out["ticker_note"] = (f"this ticker is now {renamed[ids[0]]} ({index.current[ids[0]]}): "
                              f"ask for {renamed[ids[0]]} to confirm")
    if cut and ids:
        marks = ",".join("?" for _ in ids)
        left_count = cat.execute(
            "SELECT COUNT(*) FROM documents d JOIN ids.call_company c ON c.doc_hash=d.doc_hash "
            + join + f"WHERE c.sure=1 AND c.company_id IN ({marks}) AND "
            + _no_known_date_sql(cat), ids).fetchone()[0]
        out.update(_known_left_out_note(left_count))
    if not page:
        out["message"] = "not found: no matching company at this offset"
    elif not single and len(shared := index.full.get(_literal(text), ())) > 1:
        out["message"] = f"{len(shared)} companies share this name; choose an ISIN"
    elif not single:
        out["message"] = ("closest match, confirm" if len(ids) == 1 or not matches else
                          "ambiguous company: choose an ISIN or full current name")
    nxt = start + len(page)
    if nxt < len(ids):
        out["candidates_truncated"] = _trunc(len(page), len(ids),
            f"call find_company with offset={nxt}", remaining=len(ids)-nxt, next_offset=nxt)
    return page, out


@guard_audio
def find_company(text, as_of=None, db=None, offset=0, limit=8, identity_db=None):
    if not isinstance(text, str) or not text.strip():
        return _refused("not found: text must be a company name, symbol or ISIN")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = min(8, _int(limit, "limit", 8, 1, 50))
    cut = _date(as_of, "as_of")
    con = _connect(db)
    try:
        _, out = _companies(_attach(con, identity_db), text, cut, start, size)
        return _dated_reply(con, cut, out)
    finally:
        con.close()


def _company_refusal(cat, text, cut):
    choices, out = _companies(cat, text, cut)
    if choices and not out["confirmation_required"]:
        return choices[0], None
    if choices:
        out.update(found=False, refused=True)
    return None, out


def _company_sql(row):
    return ("d.doc_hash IN (SELECT doc_hash FROM ids.call_company WHERE company_id=? AND sure=1)",
            [row["company_id"]])


def _call_view(r, catalogue=None):
    known, unknown = _known_at(r)
    sure = r["filed_sure"]
    mgmt = []
    try:
        parts = json.loads(r["participants_json"] or "[]")
    except (TypeError, ValueError):
        parts = []
    for p in parts:
        if isinstance(p, dict) and p.get("role") == "management":
            mgmt.append({"name": p.get("name_printed"), "designation": p.get("designation"),
                         "firm": p.get("firm")})
    v = {"doc_hash": r["doc_hash"], "symbol": r["symbol"],
         "call_date": r["call_date_iso"], "call_date_printed": r["call_date_printed"],
         "quarter": r["quarter_printed"], "quarter_printed": r["quarter_printed"],
         "filed_at": r["filed_at"] or None, "filed_at_known": bool(r["filed_at"]),
         "filed_at_unknown": unknown, "filed_at_sure": (bool(sure) if sure is not None else None),
         "known_at": known, "pages": r["n_pages"], "turns": r["n_turns"],
         "state": r["status"], "status": r["status"], "status_reason": r["status_reason"],
         "call_format": r["call_format"], "management_participants": mgmt}
    v.update(_identity(catalogue, r))
    v.update(_known_fields(r, known))
    _apply_date_fields(v, r)
    hdr = _row_get(r, "header_json")
    if hdr:
        try:
            parsed = json.loads(hdr)
        except (TypeError, ValueError):
            parsed = {}
        if isinstance(parsed, dict) and parsed.get("call_date_reason") and not v.get("call_date_reason"):
            v["call_date_reason"] = parsed["call_date_reason"]
    if r["filed_at"]:
        v["filing"] = {"how": r["filing_how"], "sure": sure, "reason": r["filing_reason"],
                       "exchange": r["filing_exchange"], "source_url": r["filing_source"]}
        if sure == 0:
            v["filed_at_note"] = "filed_at matched unsure (sure 0): treat the time as unproven"
    return v


@guard_audio
def list_calls(company, from_=None, to=None, as_of=None, db=None, offset=0, limit=50,
               identity_db=None):
    """Calls of one company: date, quarter as printed, filed_at, pages, turns,
    state (unsplittable calls listed, never hidden) and management participants.
    as_of is compared with known_at (filed_at, else call date + 30 days)."""
    if not isinstance(company, str) or not company.strip():
        return _refused("not found: company must be a symbol, ISIN or name")
    dfrom, dto, cut = _date(from_, "from"), _date(to, "to"), _date(as_of, "as_of")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit, "limit", 50, 1, 200)
    con = _connect(db)
    try:
        cat = _attach(con, identity_db)
        row, refusal = _company_refusal(cat, company, cut)
        if refusal:
            return _dated_reply(con, cut, refusal)
        join, cols = _filing_join(con)
        frag, company_params = _company_sql(row)
        base_params = list(company_params)
        where = [frag]
        params = list(company_params)
        order_expr = _order_expr(con)
        if dfrom:
            where.append(f"{order_expr} IS NOT NULL AND {order_expr} >= ?"); params.append(dfrom)
        if dto:
            where.append(f"{order_expr} IS NOT NULL AND {order_expr} <= ?"); params.append(dto)
        condition, date_params = _known_filter(con, cut)
        base = f"FROM documents d {join}WHERE " + " AND ".join([*where, condition])
        params.extend(date_params)
        total = con.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
        order = f"ORDER BY ({order_expr} IS NULL), {order_expr}, d.doc_hash LIMIT ? OFFSET ?"
        rows = con.execute(f"SELECT d.*, {cols}, {order_expr} AS order_date {base} {order}",
                           params + [size, start]).fetchall()
        calls = [_call_view(r, cat) for r in rows]
        out = {"found": bool(calls), "company": row, "calls": calls,
               "calls_total": total, "calls_shown": len(calls), "offset": start}
        if cut:
            left_count = con.execute(
                f"SELECT COUNT(*) FROM documents d {join}WHERE {frag} AND {_no_known_date_sql(con)}",
                base_params).fetchone()[0]
            out.update(_known_left_out_note(left_count))
        if any(c.get("date_note") for c in calls):
            out["order_note"] = ("Calls without a settled call date are placed in order by filing time "
                                 "(never after their filing or today); see order_date, date_order_basis "
                                 "and date_note on each call.")
        if total > start + len(calls):
            out["calls_truncated"] = _trunc(
                len(calls), total, f"call list_calls with offset={start + len(calls)}",
                remaining=total - start - len(calls), next_offset=start + len(calls))
        if not calls:
            out["message"] = (f"not found: no calls of {company!r} known at {cut}"
                              if cut else f"not found: no calls of {company!r} in that range")
        return _dated_reply(con, cut, out)
    finally:
        con.close()


# ---------------- search_calls ----------------

def _turn_view(r, tokens=None, catalogue=None):
    v = {"doc_hash": r["doc_hash"], "call_date": r["call_date_iso"],
         "call_date_printed": r["call_date_printed"], "quarter": r["quarter_printed"],
         "symbol": r["symbol"],
         "turn_no": r["turn_no"], "role": r["role"], "kind": r["kind"],
         "question_no": r["question_no"], "answers_question": r["answers_question"],
         "page": r["page_start"], "page_start": r["page_start"], "page_end": r["page_end"],
         "text_chars": len(r["text"] or "")}
    v.update(_identity(catalogue, r))
    v.update(_speaker_fields(r))
    if r["role"] == "analyst":
        v["said_by"] = "analyst"
    known, unknown = _known_at(r)
    v["known_at"] = known
    v.update(_known_fields(r, known))
    if unknown:
        v["filed_at_unknown"] = True
    if r["filed_at"]:
        v["filed_at"] = r["filed_at"]
        v["filed_at_sure"] = (bool(r["filed_sure"]) if r["filed_sure"] is not None else None)
    _apply_date_fields(v, r)
    if tokens:
        snip, start, matched = _snippet(r["text"] or "", tokens)
        v["snippet"] = snip
        v["snippet_start"] = start
        v["matched"] = matched
    return v


def _search_filters(con, company_row, role, kind, dfrom, dto, extra=()):
    """Filters shared by the search count and its as_of left-out count."""
    where = ["d.call_format NOT IN ('interview','complaints','remarks','presentation')"]
    params = []
    if company_row is not None:
        frag, p = _company_sql(company_row)
        where.append(frag); params.extend(p)
    if role:
        where.append("t.role = ?"); params.append(str(role).lower())
    if kind:
        where.append("t.kind = ?"); params.append(str(kind).lower())
    order_expr = _order_expr(con)
    if dfrom:
        where.append(f"{order_expr} IS NOT NULL AND {order_expr} >= ?"); params.append(dfrom)
    if dto:
        where.append(f"{order_expr} IS NOT NULL AND {order_expr} <= ?"); params.append(dto)
    where.extend(extra)
    return where, params


def _search_where(con, company_row, role, kind, dfrom, dto, cut):
    """(fts_free_where, params, join, cols) shared by count/fetch for turns.
    The filings join rides along only when as_of needs known_at in SQL; otherwise
    filing fields are fetched for the returned page alone (big-store speed)."""
    if cut or _settled_store(con):
        join, cols = _filing_join(con)
    else:
        join = ""
        cols = ("NULL AS filed_at, NULL AS filed_sure, NULL AS filing_how, "
                "NULL AS filing_reason, NULL AS filing_source, NULL AS filing_exchange, "
                "NULL AS filing_isin")
    condition, date_params = _known_filter(con, cut)
    where, params = _search_filters(con, company_row, role, kind, dfrom, dto, extra=(condition,))
    params.extend(date_params)
    return where, params, join, cols


@guard_audio
def search_calls(words=None, any_of=None, company=None, role=None, kind=None, from_=None, to=None,
                 as_of=None, db=None, limit=10, offset=0, identity_db=None):
    """Best turns for the caller's words, with a snippet, speaker, role, page, turn
    and question numbers. Words alone work. `words` are all required; `any_of` is a
    list of alternative wordings (any one of them, beside `words`). Numbers match
    with and without thousands commas (western and Indian grouping). Selection is
    one fixed ranked pool (most distinct terms first, then earliest call), counted
    before slicing: walking `offset` pages serves every selected turn exactly once,
    and the next offset is always the offset really passed. `total` is the selected
    pool size; `matches_total` counts every match before ranking."""
    and_terms, groups, flat_terms = _parse_terms(words, any_of)
    if not flat_terms:
        return _refused("not found: words must hold at least one real word "
                        "(empty and operator-only words are refused)")
    dfrom, dto, cut = _date(from_, "from"), _date(to, "to"), _date(as_of, "as_of")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit, "limit", 10, 1, 100)
    con = _connect(db)
    try:
        cat = _attach(con, identity_db)
        crow = None
        if company is not None:
            if not isinstance(company, str) or not company.strip():
                return _refused("company must be a symbol, ISIN or name")
            crow, refusal = _company_refusal(cat, company, cut)
            if refusal:
                return _dated_reply(con, cut, refusal)
        where, params, join, cols = _search_where(con, crow, role, kind, dfrom, dto, cut)
        fts = _fts_query_terms(and_terms, groups)
        wsql = " AND ".join(where)
        base = ("FROM turns_fts JOIN turns t ON t.turn_id = turns_fts.rowid "
                f"JOIN documents d ON d.doc_id = t.doc_id {join}WHERE turns_fts MATCH ?")
        matches_total = con.execute(f"SELECT COUNT(*) {base} AND {wsql}",
                                    [fts] + params).fetchone()[0]
        left_count = 0
        if cut:
            lwhere, lparams = _search_filters(
                con, crow, role, kind, dfrom, dto, extra=(_no_known_date_sql(con),))
            left_count = con.execute(
                f"SELECT COUNT(DISTINCT t.doc_id) {base} AND " + " AND ".join(lwhere),
                [fts] + lparams).fetchone()[0]
        # Selection first: one fixed pool, ranked in SQL, independent of the page.
        order_expr = _order_expr(con)
        pool = []
        if matches_total:
            score = _score_sql(flat_terms)
            pool = con.execute(
                f"SELECT t.turn_id, {score} AS _score, {order_expr} AS order_date {base} AND {wsql} "
                f"ORDER BY _score DESC, (order_date IS NULL), order_date, "
                f"d.doc_hash, t.turn_no LIMIT ?",
                [fts] + params + [FETCH_CAP]).fetchall()
        selected = len(pool)
        hits = []
        if pool and start < selected:
            page_pool = pool[start:start + size]
            ids = [r["turn_id"] for r in page_pool]
            fjoin, fcols = _filing_join(con)
            doc_cols = _doc_columns(con)
            dcols = ", ".join(f"d.{c}" for c in ("call_date_state", "call_date_reason", "call_date_page",
                                                 "call_date_words", "reader_date", "reader_date_printed")
                              if c in doc_cols)
            if dcols:
                dcols = ", " + dcols
            tcols = ("t.turn_id, t.doc_id, t.turn_no, t.speaker, t.role, t.speaker_sure, "
                     "t.speaker_reason, t.printed_label, t.kind, t.question_no, "
                     "t.answers_question, t.page_start, t.page_end, t.text")
            turn_cols = {r[1] for r in con.execute("PRAGMA table_info(turns)")}
            if {"speaker_hint", "speaker_hint_reason"} <= turn_cols:
                tcols += ", t.speaker_hint, t.speaker_hint_reason"
            rows = {r["turn_id"]: dict(r) for r in con.execute(
                f"SELECT {tcols}, d.doc_hash, d.symbol, d.company_printed, d.call_date_printed, "
                f"d.call_date_iso, d.quarter_printed{dcols}, {fcols}, {order_expr} AS order_date "
                f"FROM turns t JOIN documents d ON d.doc_id = t.doc_id {fjoin} "
                f"WHERE t.turn_id IN ({','.join('?' * len(ids))})", ids)}
            hits = [_turn_view(rows[r["turn_id"]], flat_terms, cat)
                    for r in page_pool if r["turn_id"] in rows]
        out = {"found": bool(hits), "words": [v for _k, v in and_terms],
               "hits": hits, "total": selected, "matches_total": matches_total,
               "shown": len(hits), "remaining": max(0, selected - start - len(hits)),
               "offset": start, "ranked_fetched": selected}
        if any(h.get("date_note") for h in hits):
            out["order_note"] = ("Turns from calls without a settled call date are placed in order by "
                                 "filing time (never after their filing or today); see order_date, "
                                 "date_order_basis and date_note on each hit.")
        if any_of:
            out["any_of"] = any_of
        if matches_total > selected:
            out["rank_note"] = (f"selection is the best {selected} of {matches_total} matches "
                                "(fixed pool, ranked in SQL); narrow by company, role, kind "
                                "or dates to rank the rest")
        if selected > start + len(hits):
            out["how"] = f"call search_calls with offset={start + len(hits)}"
            out["truncated"] = _trunc(len(hits), selected, out["how"],
                                      remaining=selected - start - len(hits),
                                      next_offset=start + len(hits))
        if company and crow is not None:
            out["company"] = crow
        if cut:
            out.update(_known_left_out_note(left_count))
        if not hits:
            if selected and start >= selected:
                out["message"] = (f"not found: past the end: offset {start} requested, "
                                  f"{selected} selected in all "
                                  f"({matches_total} matches in all)")
            else:
                out["message"] = "not found: no turn says those words under those filters"
        return _dated_reply(con, cut, out)
    finally:
        con.close()


# ---------------- read_turns ----------------

def _resolve_call(con, call, cut):
    """(row|None, refusal|None). Accepts a doc_id int or a doc_hash prefix of 8-64 hex."""
    condition, params = _known_filter(con, cut)
    join = _filing_join(con)[0] if cut else ""
    if isinstance(call, int):
        predicate, value = "d.doc_id=?", call
    else:
        value = str(call or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{8,64}", value):
            return None, _refused("not found: call must be a doc_hash prefix or a doc_id")
        predicate = "lower(d.doc_hash) LIKE lower(?) || '%'"
    rows = con.execute(f"SELECT d.* FROM documents d {join}WHERE {predicate} AND {condition}",
                       [value] + params).fetchall()
    s = str(value)
    if len(rows) == 1:
        return rows[0], None
    if not rows:
        if cut:
            full_join, full_cols = _filing_join(con)
            full = con.execute(
                f"SELECT d.*, {full_cols} FROM documents d {full_join}WHERE {predicate}",
                [value]).fetchall()
            if len(full) == 1:
                known, _unknown = _known_at(full[0])
                state = _row_get(full[0], "call_date_state")
                if known is None:
                    extra = {"known_at": None, "without_any_date_left_out": 1,
                             "known_at_note": ("call has no filing time and no call date; "
                                               "as_of cannot place it")}
                    if state is not None:
                        extra["call_date_state"] = state
                    return None, _not_found(
                        f"not found: call {s!r} has no filing time and no call date; "
                        f"as_of {cut} cannot place it", **extra)
                if known > cut:
                    extra = {"known_at": known}
                    if state is not None:
                        extra["call_date_state"] = state
                    extra.update(_known_fields(full[0], known))
                    return None, _not_found(
                        f"not found: call {s!r} is not known until {known} (after as_of {cut})",
                        **extra)
        return None, _not_found(f"not found: no call matches hash prefix {s!r}")
    return None, {"found": False, "ambiguous": True,
                  "candidates": [{"doc_hash": r["doc_hash"], "call_date": r["call_date_iso"],
                                  "symbol": r["symbol"]} for r in rows[:10]],
                  "candidates_total": len(rows),
                  "message": f"ambiguous call: prefix {s!r} matches {len(rows)} calls; "
                             "pass a longer prefix"}


def _read_turn_view(r, text_from, text_max):
    full = r["text"] or ""
    total = len(full)
    start = max(0, min(int(text_from or 0), total))
    piece = full[start:]
    if text_max is not None and len(piece) > int(text_max):
        piece = piece[:int(text_max)]
    v = {"turn_no": r["turn_no"], "role": r["role"], "kind": r["kind"],
         "question_no": r["question_no"], "answers_question": r["answers_question"],
         "page": r["page_start"], "page_start": r["page_start"], "page_end": r["page_end"],
         "text": piece, "text_from": start, "text_total_chars": total,
         "chars": total}
    v.update(_speaker_fields(r))
    if r["role"] == "analyst":
        v["said_by"] = "analyst"
    shown_end = start + len(piece)
    if shown_end < total:
        v["text_truncated"] = True
        v["text_remaining_chars"] = total - shown_end
        v["text_next_from"] = shown_end
    return v


@guard_audio
def read_turns(call, turns=None, question_no=None, words=None, db=None,
               text_from=0, text_max_chars=None, turn_from=0, as_of=None, identity_db=None):
    """Full stored text in order: chosen turns, or a question WITH all its answers,
    or (words given) every turn carrying those words. Long texts are paged by
    text_from/text_next_from; a cut is never silent. `words` never drops an
    answer from a question; it only marks matches there."""
    cut = _date(as_of, "as_of")
    tstart = _int(turn_from, "turn_from", 0, 0, 10 ** 9)
    tfrom = _int(text_from, "text_from", 0, 0, 10 ** 9)
    if text_max_chars is not None:
        text_max_chars = _int(text_max_chars, "text_max_chars", 0, 1, 10 ** 9)
    con = _connect(db)
    try:
        doc, refusal = _resolve_call(con, call, cut)
        if refusal:
            return _dated_reply(con, cut, refusal)
        join, cols = _filing_join(con)
        drow = con.execute(
            f"SELECT d.*, {cols} FROM documents d {join}WHERE d.doc_id=?",
            (doc["doc_id"],)).fetchone()
        known, unknown = _known_at(drow)
        cat = _attach(con, identity_db)
        word_terms = _parse_terms(words, None)[2] if words else []
        tokens = [v for _k, v in word_terms]
        missing = []
        if question_no is not None:
            qn = _int(question_no, "question_no", 0, 1, 10 ** 9)
            sel = con.execute(
                "SELECT * FROM turns WHERE doc_id=? AND "
                "((kind='question' AND question_no=?) OR answers_question=?) ORDER BY turn_no",
                (doc["doc_id"], qn, qn)).fetchall()
            if not any(r["kind"] == "question" for r in sel):
                return _not_found(
                    f"not found: no question {qn} in this call "
                    f"({doc['call_date_iso'] or 'date unknown'})",
                    doc_hash=doc["doc_hash"], call_date=doc["call_date_iso"])
            mode = {"question_no": qn}
        elif turns:
            if not isinstance(turns, (list, tuple)):
                return _refused("not found: turns must be a list of turn numbers")
            nums = []
            for t in turns:
                nums.append(_int(t, "turns", 0, 1, 10 ** 9))
            nums = list(dict.fromkeys(nums))
            sel = con.execute(
                f"SELECT * FROM turns WHERE doc_id=? AND turn_no IN "
                f"({','.join('?' * len(nums))}) ORDER BY turn_no",
                [doc["doc_id"]] + nums).fetchall()
            have = {r["turn_no"] for r in sel}
            missing = [n for n in nums if n not in have]
            if not sel:
                return _not_found("not found: none of those turns exist in this call",
                                  doc_hash=doc["doc_hash"], missing_turns=missing)
            mode = {"asked_turns": nums}
        elif tokens:
            sel_all = con.execute(
                "SELECT * FROM turns WHERE doc_id=? ORDER BY turn_no",
                (doc["doc_id"],)).fetchall()
            sel = [r for r in sel_all
                   if _terms_present_count(r["text"], word_terms) == len(word_terms)]
            mode = {"words": tokens}
        else:
            return _refused("not found: pass turns, question_no, or words")
        total = len(sel)
        page = sel[tstart:]
        views = []
        for r in page:
            v = _read_turn_view(r, tfrom, text_max_chars)
            if tokens:
                v["matched"] = [t[1] for t in word_terms if _term_present(r["text"], t)]
            views.append(v)
        out = {"found": bool(views), "call": doc["doc_hash"], "doc_hash": doc["doc_hash"],
               "symbol": doc["symbol"],
               "call_date": doc["call_date_iso"], "call_date_printed": doc["call_date_printed"],
               "quarter": doc["quarter_printed"],
               "known_at": known, "turns": views, "total": total, "shown": len(views),
               "offset": tstart}
        out.update(_identity(cat, doc))
        out.update(mode)
        out.update(_known_fields(drow, known))
        _apply_date_fields(out, drow)
        if unknown:
            out["filed_at_unknown"] = True
        if missing:
            out["missing_turns"] = missing
        if total > tstart + len(views):
            out["turns_truncated"] = _trunc(
                len(views), total,
                f"call read_turns with call={doc['doc_hash']} turn_from={tstart + len(views)}"
                + (f" question_no={question_no}" if question_no is not None else ""),
                remaining=total - tstart - len(views), next_turn_from=tstart + len(views))
        if words and question_no is not None:
            out["words_note"] = "words mark matches only; a question is always served with all its answers"
        return _dated_reply(con, cut, out)
    finally:
        con.close()


# ---------------- follow_topic ----------------

@guard_audio
def follow_topic(company, words=None, any_of=None, as_of=None, db=None, per_call=3, limit_calls=100,
                 offset=0, identity_db=None):
    """The best few places for the words in each call of one company, calls in
    time order, so a promise and later words stand side by side. No verdict,
    no kind judgement: stored fields only. Calls are selected and counted first
    (exact per-call match counts), then paged; each call says how many places
    were left out (`left_out`) and how to get them (`more_how`)."""
    if not isinstance(company, str) or not company.strip():
        return _refused("not found: company must be a symbol, ISIN or name")
    and_terms, groups, flat_terms = _parse_terms(words, any_of)
    if not flat_terms:
        return _refused("not found: words must hold at least one real word")
    cut = _date(as_of, "as_of")
    start = _int(offset, "offset", 0, 0, 10 ** 9)
    size = _int(limit_calls, "limit_calls", 100, 1, 1000)
    keep = _int(per_call, "per_call", 3, 1, 20)
    con = _connect(db)
    try:
        cat = _attach(con, identity_db)
        crow, refusal = _company_refusal(cat, company, cut)
        if refusal:
            return _dated_reply(con, cut, refusal)
        join, cols = _filing_join(con)
        frag, params = _company_sql(crow)
        where = [frag, "d.call_format NOT IN ('interview','complaints','remarks','presentation')"]
        filter_where, filter_params = list(where), list(params)
        condition, date_params = _known_filter(con, cut)
        wsql = " AND ".join([*where, condition])
        params.extend(date_params)
        fts = _fts_query_terms(and_terms, groups)
        base = ("FROM turns_fts JOIN turns t ON t.turn_id = turns_fts.rowid "
                f"JOIN documents d ON d.doc_id = t.doc_id {join}WHERE turns_fts MATCH ?")
        left_count = 0
        if cut:
            left_count = con.execute(
                f"SELECT COUNT(DISTINCT t.doc_id) {base} AND " +
                " AND ".join([*filter_where, _no_known_date_sql(con)]),
                [fts] + filter_params).fetchone()[0]
        # One FTS pass. Keep the same first turn IDs per call as the former
        # per-document MATCH query, then fetch their text by primary key.
        order_expr = _order_expr(con)
        doc_cols = _doc_columns(con)
        dcols = ", ".join(f"d.{c}" for c in ("call_date_state", "call_date_reason", "call_date_page",
                                             "call_date_words", "reader_date", "reader_date_printed")
                          if c in doc_cols)
        if dcols:
            dcols = ", " + dcols
        matches = con.execute(
            f"SELECT t.doc_id,t.turn_id {base} AND {wsql} "
            f"ORDER BY ({order_expr} IS NULL),{order_expr},d.doc_hash,t.turn_id",
            [fts] + params)
        counts, selected = {}, {}
        for doc_id, turn_id in matches:
            counts[doc_id] = counts.get(doc_id, 0) + 1
            if start < len(counts) <= start + size and counts[doc_id] <= max(keep * 10, 50):
                selected.setdefault(doc_id, []).append(turn_id)
        calls_total = len(counts)
        matched_total = sum(counts.values())
        labels = [v for _k, v in and_terms]
        calls = []
        for doc_id, ids in selected.items():
            cnt = counts[doc_id]
            marks = ",".join("?" for _ in ids)
            rows = con.execute(
                f"SELECT t.*,d.doc_hash,d.symbol,d.company_printed,d.call_date_printed,"
                f"d.call_date_iso,d.quarter_printed{dcols},{cols},{order_expr} AS order_date "
                f"FROM turns t JOIN documents d ON d.doc_id=t.doc_id {join}WHERE t.turn_id IN ({marks})",
                ids).fetchall()
            crow_doc = rows[0]
            ranked = sorted(rows, key=lambda r: (-_terms_present_count(r["text"], flat_terms),
                                                 r["turn_no"] or 0))[:keep]
            hits = [_turn_view(r, flat_terms, cat) for r in ranked]
            known, unknown = _known_at(crow_doc)
            cv = {"doc_hash": crow_doc["doc_hash"], "call_date": crow_doc["call_date_iso"],
                  "call_date_printed": crow_doc["call_date_printed"],
                  "quarter": crow_doc["quarter_printed"], "known_at": known,
                  "matches": cnt, "shown": len(hits), "left_out": max(0, cnt - len(hits)),
                  "hits": hits}
            cv.update(_identity(cat, crow_doc))
            cv.update(_known_fields(crow_doc, known))
            _apply_date_fields(cv, crow_doc)
            if cv["left_out"] > 0:
                how = (f"call search_calls with company={company} "
                       f"words={json.dumps(labels, ensure_ascii=False)}")
                if any_of:
                    how += f" any_of={json.dumps(any_of, ensure_ascii=False)}"
                if crow_doc["call_date_iso"]:
                    how += f" from={crow_doc['call_date_iso']} to={crow_doc['call_date_iso']}"
                elif cv.get("order_date"):
                    how += f" from={cv['order_date']} to={cv['order_date']}"
                if cut:
                    how += f" as_of={cut}"
                how += f" to see all {cnt} places in this call"
                cv["more_how"] = how
            if unknown:
                cv["filed_at_unknown"] = True
            calls.append(cv)
        page = calls
        out = {"found": bool(page), "company": crow, "words": labels,
               "calls": page, "calls_total": calls_total, "calls_shown": len(page),
               "per_call": keep, "offset": start, "matched_turns": matched_total}
        if any(c.get("date_note") for c in page):
            out["order_note"] = ("Calls without a settled call date are placed in order by filing time "
                                 "(never after their filing or today); see order_date, date_order_basis "
                                 "and date_note on each call.")
        if any_of:
            out["any_of"] = any_of
        if cut:
            out.update(_known_left_out_note(left_count))
        if calls_total > start + len(page):
            out["calls_truncated"] = _trunc(
                len(page), calls_total,
                f"call follow_topic with offset={start + len(page)}",
                remaining=calls_total - start - len(page), next_offset=start + len(page))
        if not page:
            if calls_total and start >= calls_total:
                out["message"] = (f"not found: past the end: offset {start} requested, "
                                  f"{calls_total} calls in all ({matched_total} matched "
                                  "turns in all)")
            else:
                out["message"] = "not found: no call of this company says those words"
        return _dated_reply(con, cut, out)
    finally:
        con.close()


# ---------------- CLI (deck_ask pattern: JSON argument, '-' stdin, env store) ----------------

def dispatch(tool, args, db=None):
    db = db or args.get("db")
    idb = args.get("identity_db", args.get("identity"))
    if tool == "find_company":
        return find_company(args.get("text"), args.get("as_of"), db=db,
                            offset=args.get("offset", 0), limit=args.get("limit", 8),
                            identity_db=idb)
    if tool == "list_calls":
        return list_calls(args.get("company"), args.get("from", args.get("from_date")),
                          args.get("to", args.get("to_date")), args.get("as_of"), db=db,
                          offset=args.get("offset", 0), limit=args.get("limit", 50),
                          identity_db=idb)
    if tool == "search_calls":
        return search_calls(args.get("words"), args.get("any_of"), args.get("company"),
                            args.get("role"), args.get("kind"),
                            args.get("from", args.get("from_date")),
                            args.get("to", args.get("to_date")), args.get("as_of"), db=db,
                            limit=args.get("limit", 10), offset=args.get("offset", 0),
                            identity_db=idb)
    if tool == "read_turns":
        return read_turns(args.get("call"), args.get("turns"), args.get("question_no"),
                          args.get("words"), db=db, text_from=args.get("text_from", 0),
                          text_max_chars=args.get("text_max_chars"),
                          turn_from=args.get("turn_from", 0), as_of=args.get("as_of"),
                          identity_db=idb)
    if tool == "follow_topic":
        return follow_topic(args.get("company"), args.get("words"), args.get("any_of"),
                            args.get("as_of"), db=db,
                            per_call=args.get("per_call", 3),
                            limit_calls=args.get("limit_calls", args.get("limit", 100)),
                            offset=args.get("offset", 0), identity_db=idb)
    return {"found": False, "message": "unknown tool"}


def _append_trace(trace_log, question_id, tool_name, elapsed_ms, output_bytes, args_summary):
    if not trace_log:
        return
    try:
        parent = os.path.dirname(os.path.abspath(trace_log))
        os.makedirs(parent, exist_ok=True)
        rec = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "question_id": question_id, "tool": tool_name,
               "elapsed_ms": round(elapsed_ms, 2), "output_bytes": output_bytes,
               "est_tokens": max(1, round(output_bytes / 4.0)), "args": args_summary}
        with open(trace_log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    trace_log = os.environ.get("CALL_ASK_TRACE_LOG") or None
    question_id = os.environ.get("CALL_ASK_QUESTION_ID") or None
    pos, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--trace-log" and i + 1 < len(argv):
            trace_log, i = argv[i + 1], i + 2
        elif a.startswith("--trace-log="):
            trace_log, i = a.split("=", 1)[1], i + 1
        elif a == "--question-id" and i + 1 < len(argv):
            question_id, i = argv[i + 1], i + 2
        elif a.startswith("--question-id="):
            question_id, i = a.split("=", 1)[1], i + 1
        else:
            pos.append(a); i += 1
    if not pos or pos[0] not in TOOLS:
        print(json.dumps({"error": f"usage: python -m reality_engine.scripts.call_ask TOOL "
                                   f"'{{json}}' [- | @file] [--trace-log PATH --question-id QID] "
                                   f"; TOOLS: {', '.join(TOOLS)}"},
                         ensure_ascii=False, separators=(",", ":")))
        return 2
    tool_name = pos[0]
    t0 = time.perf_counter()
    try:
        raw = pos[1] if len(pos) > 1 else "{}"
        if str(raw).strip() == "-":
            buffer = getattr(sys.stdin, "buffer", None)
            raw_text = buffer.read().decode("utf-8-sig") if buffer is not None else sys.stdin.read()
        elif str(raw).strip().startswith("@"):
            with open(str(raw).strip()[1:], encoding="utf-8-sig") as fh:
                raw_text = fh.read()
        else:
            raw_text = raw
        args = json.loads(raw_text if str(raw_text).strip() else "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        out = dispatch(tool_name, args, db=args.get("db"))
        summary = {k: (str(v)[:12] if k in ("call", "db") and v else v) for k, v in args.items()}
        if isinstance(out, dict) and out.get("invalid_input"):
            msg = str(out.get("message") or out.get("error") or "invalid input")
            if msg.startswith("not found: "):
                msg = msg[len("not found: "):]
            text = json.dumps({"found": False, "refused": True, "error": msg},
                              ensure_ascii=False, separators=(",", ":"))
            _append_trace(trace_log, question_id, tool_name,
                          (time.perf_counter() - t0) * 1000.0, len(text.encode("utf-8")), summary)
            print(text)
            return 2
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        _append_trace(trace_log, question_id, tool_name,
                      (time.perf_counter() - t0) * 1000.0, len(text.encode("utf-8")), summary)
        print(text)
        return 0
    except ValueError as e:
        print(json.dumps({"found": False, "refused": True, "error": str(e)[:2000]},
                         ensure_ascii=False, separators=(",", ":")))
        return 2
    except Exception as e:
        kind = "database error" if isinstance(e, (sqlite3.Error, OSError)) else type(e).__name__
        print(json.dumps({"found": False, "error": f"{kind}: {e}"[:2000]},
                         ensure_ascii=False, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())



