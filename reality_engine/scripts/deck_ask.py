from __future__ import annotations
import calendar
import datetime as dt
import json
import os
import re
import sys
import time
from reality_engine.scripts import deck_ask_store as st

TOOLS = ("find_company", "list_slides", "search_slides", "read_slides", "calculate", "track_targets", "retrieve")
NATURE_ALLOWLIST = ("actual", "adjusted", "guidance", "projection")
MAX_TOKENS = 6000
MAX_CHARS = 23500  # about 5,875 tokens at four characters per token


def _jlen(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _trunc(shown: int, total: int, how: str, **extra) -> dict:
    out = {"shown": shown, "total": total, "remaining": max(0, total - shown), "how": how}
    out.update(extra)
    return out


def _bump_trunc(container: dict, flag: str, shown: int, how: str, extra: dict | None = None) -> None:
    note = container.get(flag)
    if isinstance(note, dict):
        note["remaining"] = int(note.get("remaining") or 0) + 1
        note["shown"] = shown
        if how:
            note["how"] = how
        if extra:
            note.update(extra)
    else:
        note = {"shown": shown, "remaining": 1, "how": how}
        if extra:
            note.update(extra)
        container[flag] = note


def _pop_dict_list(container, key, how, flag=None, extra_fn=None) -> bool:
    lst = container.get(key)
    if not isinstance(lst, list) or not lst:
        return False
    item = lst.pop()
    extra = extra_fn(item) if extra_fn else None
    _bump_trunc(container, flag or f"{key}_truncated", len(lst), how, extra)
    return True


def _fit(out: dict) -> dict:
    """Bound every reply to about 6,000 tokens; announce every cut with what is left and how to get it."""
    if not isinstance(out, dict) or _jlen(out) <= MAX_CHARS:
        return out

    # 1. shorten page text in read_slides slides, with a text_from continuation
    def trim_texts(floor: int) -> bool:
        changed = False
        while _jlen(out) > MAX_CHARS:
            slides = out.get("slides")
            if not isinstance(slides, list):
                break
            cands = [
                s for s in slides if isinstance(s, dict) and isinstance(s.get("text"), str) and len(s["text"]) > floor
            ]
            if not cands:
                break
            s = max(cands, key=lambda x: len(x["text"]))
            old = s["text"]
            excess = _jlen(out) - MAX_CHARS
            start = int(s.get("text_next_from") or s.get("text_from") or 0)
            total = int(s.get("text_total_chars") or (len(old) + start))
            rem_before = int(s.get("text_remaining_chars") or 0)
            newlen = max(floor, len(old) - excess - 120)
            if newlen >= len(old):
                newlen = max(floor, len(old) // 2)
            if floor and newlen == len(old) and len(old) > floor:
                newlen = floor
            if newlen >= len(old):
                break
            cut = len(old) - newlen
            s["text"] = old[:newlen]
            s["text_truncated"] = True
            s["text_total_chars"] = total
            s["text_remaining_chars"] = rem_before + cut
            s["text_next_from"] = start + newlen
            s["text_how"] = (
                f"call read_slides with sha256={out.get('sha256')} slides=[{s.get('slide')}] text_from={start + newlen}"
            )
            changed = True
        return changed

    # 2. trim lists, always with a count left and a way to get them
    def slide_facts_trim() -> bool:
        slides = out.get("slides")
        if not isinstance(slides, list):
            return False
        best = None
        for s in slides:
            if isinstance(s, dict) and isinstance(s.get("facts"), list) and s["facts"]:
                if best is None or len(s["facts"]) > len(best["facts"]):
                    best = s
        if best is None:
            return False
        best["facts"].pop()
        start = int(best.get("facts_from") or 0)
        total = int(best.get("facts_total") or (start + len(best["facts"]) + 1))
        nxt = start + len(best["facts"])
        best["facts_shown"] = len(best["facts"])
        best["facts_truncated"] = {
            "shown": len(best["facts"]),
            "total": total,
            "remaining": max(0, total - nxt),
            "next_fact_from": nxt,
            "how": f"call read_slides with sha256={out.get('sha256')} slides=[{best.get('slide')}] fact_from={nxt}",
        }
        return True

    def candidate_presentations_trim() -> bool:
        cands = out.get("candidates")
        if not isinstance(cands, list):
            return False
        best = None
        for c in cands:
            if isinstance(c, dict) and isinstance(c.get("presentations"), list) and c["presentations"]:
                if best is None or len(c["presentations"]) > len(best["presentations"]):
                    best = c
        if best is None:
            return False
        best["presentations"].pop()
        _bump_trunc(
            best,
            "presentations_truncated",
            len(best["presentations"]),
            "call list_slides with the company symbol/ISIN and presentation=sha256 or a date range",
        )
        return True

    def slides_pop_trim() -> bool:
        slides = out.get("slides")
        if not isinstance(slides, list) or not slides:
            return False
        item = slides.pop()
        if isinstance(item, dict) and ("facts" in item or "text" in item):
            nums = (
                out.get("slides_truncated", {}).get("next_slides", [])
                if isinstance(out.get("slides_truncated"), dict)
                else []
            )
            nums = list(nums or [])
            if "slide" in item:
                nums.append(item["slide"])
            _bump_trunc(
                out,
                "slides_truncated",
                len(slides),
                "call read_slides again with slides=<next_slides> (fewer slides per call)",
                {"next_slides": sorted(nums)[:20]},
            )
        else:
            nxt = item.get("slide") if isinstance(item, dict) else None
            extra = {"next_from": nxt} if nxt is not None else None
            _bump_trunc(
                out,
                "slides_truncated",
                len(slides),
                "call list_slides again with slide_from=<next_from>",
                extra,
            )
        return True

    def pop_string_list(key: str, how: str) -> bool:
        lst = out.get(key)
        if not isinstance(lst, list) or not lst:
            return False
        lst.pop()
        _bump_trunc(out, f"{key}_truncated", len(lst), how)
        return True

    steps = [
        lambda: _pop_dict_list(
            out, "revision_value_changes", "ask read_slides with a narrower slide/filter; revision_note still lists every change",
            "revision_value_changes_truncated",
        ),
        lambda: pop_string_list(
            "revision_notes", "ask read_slides with a narrower slide/filter; revision_note still lists every change"
        ),
        lambda: pop_string_list(
            "revision_pointers", "ask list_slides or read_slides for one presentation"
        ),
        lambda: _pop_dict_list(
            out, "unconfirmed", "advance fact_from (read) or offset (search) by unconfirmed rows shown, or narrow filters"
        ),
        slide_facts_trim,
        lambda: _pop_dict_list(
            out, "nearest_other", "narrow basis/part or read the slide with read_slides", "nearest_other_truncated"
        ),
        lambda: _pop_dict_list(
            out, "nearest", "narrow period/words or read the presentation with read_slides", "nearest_truncated"
        ),
        candidate_presentations_trim,
        lambda: _pop_dict_list(
            out,
            "hits",
            "raise limit (max 20) or narrow company/period/basis/part/words",
            "hits_truncated",
        ),
        lambda: _pop_dict_list(
            out,
            "unread_slides",
            "read one presentation at a time with read_slides",
            "unread_slides_truncated",
        ),
        lambda: _pop_dict_list(
            out,
            "refused_slides",
            "read one presentation at a time with read_slides",
            "refused_slides_truncated",
        ),
        lambda: _pop_dict_list(
            out,
            "partly_read_slides",
            "narrow period/basis/part or read one slide at a time",
            "partly_read_slides_truncated",
        ),
        slides_pop_trim,
        lambda: _pop_dict_list(
            out, "speaking", "call search_slides or read_slides with the presentation sha256", "speaking_truncated"
        ),
        lambda: _pop_dict_list(out, "held", "narrow by period/from/to", "held_truncated"),
        lambda: _pop_dict_list(
            out, "candidates", "pass an exact symbol or ISIN, or a longer sha256 prefix", "candidates_truncated"
        ),
        lambda: _pop_dict_list(
            out, "conflicts", "ask read_slides for one slide; conflict_with on each fact keeps both sides",
            "conflicts_truncated",
        ),
    ]
    for floor in (600, 150, 0):
        if _jlen(out) <= MAX_CHARS:
            break
        trim_texts(floor)
        while _jlen(out) > MAX_CHARS:
            progressed = False
            for fn in steps:
                if _jlen(out) <= MAX_CHARS:
                    break
                if fn():
                    progressed = True
                    break
            if not progressed:
                break
    # 3. last resort: clip very long string fields and say how many fields were clipped
    if _jlen(out) > MAX_CHARS:
        clipped = [0]

        def clip_strings(obj, root=False, depth=0):
            if isinstance(obj, dict):
                for k in list(obj.keys()):
                    if k in ("sha256", "replaced_by", "revised_from"):
                        continue
                    if root and k in ("message", "how", "say", "tracking_status", "period_note",
                                      "former_names_note", "revision_note", "revision_pointer"):
                        continue
                    v = obj[k]
                    if isinstance(v, str) and len(v) > 160:
                        obj[k] = v[:159] + "…"
                        clipped[0] += 1
                    elif isinstance(v, (dict, list)) and depth < 8:
                        clip_strings(v, False, depth + 1)
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    if isinstance(v, str) and len(v) > 160:
                        obj[i] = v[:159] + "…"
                        clipped[0] += 1
                    elif isinstance(v, (dict, list)) and depth < 8:
                        clip_strings(v, False, depth + 1)

        for limit in (160, 80, 40):
            if _jlen(out) <= MAX_CHARS:
                break
            clipped[0] = 0

            def clip_once(obj, root=False, depth=0, lim=limit):
                if isinstance(obj, dict):
                    for k in list(obj.keys()):
                        if k in ("sha256", "replaced_by", "revised_from"):
                            continue
                        if root and k in ("message", "how", "say", "tracking_status", "period_note",
                                          "former_names_note", "revision_note", "revision_pointer"):
                            continue
                        v = obj[k]
                        if isinstance(v, str) and len(v) > lim:
                            obj[k] = v[: lim - 1] + "…"
                            clipped[0] += 1
                        elif isinstance(v, (dict, list)) and depth < 8:
                            clip_once(v, False, depth + 1, lim)
                elif isinstance(obj, list):
                    for i, v in enumerate(obj):
                        if isinstance(v, str) and len(v) > lim:
                            obj[i] = v[: lim - 1] + "…"
                            clipped[0] += 1
                        elif isinstance(v, (dict, list)) and depth < 8:
                            clip_once(v, False, depth + 1, lim)

            clip_once(out, True, 0, limit)
            if clipped[0]:
                out["fields_clipped"] = int(out.get("fields_clipped") or 0) + clipped[0]
    return out


def _clip(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _date(value, name: str) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return dt.date.fromisoformat(str(value).strip()).isoformat()
    except ValueError as e:
        raise ValueError(f"{name} must be YYYY-MM-DD, got {value!r}") from e


def _brief(view: dict) -> dict:
    out = dict(company=view.get("company_name") or "", symbol=view.get("symbol") or "", isin=view.get("isin") or "")
    for key in ("former_names", "short_names"):
        allv = list(view.get(key) or [])
        if allv:
            out[key] = allv[:8]
            if len(allv) > 8:
                out[f"{key}_total"] = len(allv)
                out[f"{key}_truncated"] = _trunc(8, len(allv), "read the identity_db security_name rows for all names")
    return out


def _near_items(near: list[dict], shown: int = 8) -> tuple[list[dict], dict]:
    items = [dict(_brief(h["view"]), matched=h.get("match") or "near spelling",
                  matched_value=h.get("matched") or "", score=h.get("score", 0)) for h in near[:shown]]
    meta = {"did_you_mean_total": len(near), "did_you_mean_shown": len(items)}
    if len(near) > len(items):
        meta["did_you_mean_truncated"] = _trunc(
            len(items), len(near), "pass an exact symbol, ISIN or name from these suggestions, or narrow the spelling"
        )
    return (items, meta)


def _near_error(company, near: list[dict]) -> dict:
    items, meta = _near_items(near)
    names = ", ".join(f"{x['company']} ({x['symbol'] or x['isin']})" for x in items if x.get("company"))
    return {"found": False, "candidates": [], "candidates_total": 0, "did_you_mean": items,
            "message": f"not found: no company matches {company!r}; did you mean: {names}", **meta}


def _resolve(con, path, company, cut=None, identity_db=None):
    if not isinstance(company, str) or not company.strip():
        return (None, None, {"found": False, "invalid_input": True,
                             "message": "not found: company must be a non-empty ISIN, symbol or name"})
    cat = st.catalog(con, path, identity_db)
    res = st.resolve_one(cat, company.strip(), cut)
    if res is None:
        return (None, None, {"found": False, "message": f"not found: no company matches {company!r}"})
    if res.get("near"):
        return (None, None, _near_error(company, res["near"]))
    if res.get("ambiguous"):
        hits, total, shown = res["hits"], res.get("total", len(res["hits"])), res["hits"][:8]
        out = {"found": False, "ambiguous": True, "message": "company not unique: pass one of these ISINs or symbols",
               "candidates": [_brief(h["view"]) for h in shown], "candidates_total": total,
               "candidates_shown": len(shown)}
        if total > len(shown):
            out["candidates_truncated"] = _trunc(len(shown), total, "pass the exact symbol or ISIN, or narrow the name")
        return (None, None, out)
    return (res["entry"], res["view"], None)


_HEX_ID = re.compile(r"[0-9a-fA-F]{8,64}")


def _valid_hex_id(value) -> bool:
    s = str(value or "").strip()
    return bool(_HEX_ID.fullmatch(s))


def _pick_presentation(con, ps: list[dict], presentation: str | None, cut):
    if not presentation:
        return (None, None)
    pref = str(presentation).strip().lower()
    if not _valid_hex_id(pref):
        return (None, {"found": False, "invalid_input": True,
                       "message": "presentation must be a hex sha256 id of 8 to 64 characters"})
    matches = [p for p in ps if p["sha256"].startswith(pref)]
    if len(matches) == 1:
        return (matches[0], None)
    if len(matches) > 1:
        shown = matches[:8]
        out = {"found": False, "ambiguous": True, "message": "presentation not unique: use a longer sha256 prefix",
               "candidates": [{"sha256": p["sha256"], "date": p["date"], "period": p["period"]} for p in shown],
               "candidates_total": len(matches), "candidates_shown": len(shown)}
        if len(matches) > len(shown):
            out["candidates_truncated"] = _trunc(len(shown), len(matches), "pass a longer sha256 prefix")
        return (None, out)
    rows = con.execute("SELECT sha256,known_at FROM deck WHERE lower(sha256) LIKE ?", (pref + "%",)).fetchall()
    if rows:
        before = [r for r in rows if st.known_le(r[1], cut)]
        if before:
            return (None, {"found": False, "message": "not found: presentation is not for this company"})
        return (None, {"found": False, "message": "not found: presentation is known after as_of"})
    return (None, {"found": False, "message": f"not found: no presentation with sha256 starting {presentation!r}"})


def _slide_page(con, deck_id: int, page: int):
    return con.execute(
        "SELECT page,heading,slide_heading,source,check_note,text FROM page WHERE deck_id=? AND page=?",
        (deck_id, page),
    ).fetchone()


def _hint(con, sha: str, page: int, text: str) -> str:
    metrics, seen = ([], set())
    for r in con.execute(
        "SELECT metric FROM presentation_fact_all WHERE deck_sha256=? AND page=? ORDER BY fact_id", (sha, page)
    ):
        m = " ".join(str(r[0] or "").split())
        if m and m.lower() not in seen:
            seen.add(m.lower())
            metrics.append(m)
            if len(metrics) >= 8:
                break
    if metrics:
        return _clip("; ".join(metrics), 110)
    return _clip(" ".join(str(text or "").split()[:10]), 110)


def _asof_desc(cut) -> str:
    return cut.isoformat(timespec="seconds") if cut else "latest"


def _slide_brand_fallback(
    con, path, text: str, cut, identity_db=None, offset: int = 0, limit: int = 8
) -> tuple[list[dict], int, dict]:
    clauses = []
    for t in (t for t in st.norm(text).split() if t):
        q = '"' + t.replace('"', '""') + '"'
        if q not in clauses:
            clauses.append(q)
    if not clauses:
        return ([], 0, {})
    match = " AND ".join(clauses)
    sql_cut = cut.strftime("%Y-%m-%dT%H:%M:%S") if isinstance(cut, dt.datetime) else None
    extra = " AND substr(d.known_at,1,19) <= ?" if sql_cut is not None else ""
    arg = (match, sql_cut) if sql_cut is not None else (match,)
    raw = con.execute(
        "SELECT d.id,d.sha256,d.isin,d.company_name,d.symbol,d.known_at,d.title,d.quarter,p.page "
        "FROM page_fts JOIN page p ON p.id=page_fts.rowid JOIN deck d ON d.id=p.deck_id "
        f"WHERE page_fts MATCH ?{extra} ORDER BY bm25(page_fts), p.id LIMIT 301",
        arg,
    ).fetchall()
    capped, raw = len(raw) > 300, raw[:300]
    found, cache = {}, {}
    for r in raw:
        d = dict(r)
        if not st.known_le(d.get("known_at"), cut):
            continue
        d["sha256"] = str(d["sha256"]).lower()
        d["date"] = str(d.get("known_at") or "")[:10]
        d["period"] = st.report_period(con, d, cache)
        key = str(d.get("isin") or "").upper() or st.compact(d.get("symbol") or "") or d["sha256"]
        found.setdefault(key, {"deck": d, "pages": set()})["pages"].add(int(d["page"]))
    if not found:
        return ([], 0, {})
    cat = st.catalog(con, path, identity_db)
    out = []
    for got in found.values():
        d, pages = got["deck"], sorted(got["pages"])
        view = next((e["view"] for e in cat["entries"].values()
                     if str(d.get("isin") or "").upper() in {str(x).upper() for x in e.get("all_isins", ())}), None)
        brief = _brief(view) if view else {"company": d.get("company_name") or "",
                                            "symbol": d.get("symbol") or "", "isin": d.get("isin") or ""}
        item = {**brief, "matched": "found on slides, not a company name", "matched_value": text, "score": 0,
                "found_on_slides": pages[:10], "found_on_slides_total": len(pages),
                "presentations": [st.deck_summary(d)]}
        if len(pages) > 10:
            item["found_on_slides_truncated"] = _trunc(
                10, len(pages), f"at most 10 slide pages per company are listed; call search_slides("
                f"{(d.get('symbol') or d.get('isin'))!r}, [{text!r}]) for the rest")
        out.append(item)
    out.sort(key=lambda x: (-x.get("found_on_slides_total", 0), x.get("symbol") or "", x.get("isin") or ""))
    start, size = max(0, int(offset or 0)), max(1, min(int(limit or 8), 50))
    meta = {"brand_slide_pages_capped": {"searched_pages": 300, "how": "top 300 ranked matching slide pages; "
                                         "narrow the word or use search_slides for all matches"}} if capped else {}
    return (out[start:start + size], len(out), meta)


def find_company(
    text: str, as_of=None, db=None, identity_db=None, identity=None, identity_path=None, offset=0, limit=8
) -> dict:
    identity_db = identity_db or identity or identity_path
    if not isinstance(text, str) or not text.strip():
        return {"found": False, "invalid_input": True,
                "message": "not found: text must be a company name, symbol or ISIN"}
    try:
        start, size = max(0, int(offset or 0)), max(1, min(int(limit or 8), 50))
    except (TypeError, ValueError):
        raise ValueError("offset must be a non-negative integer and limit a positive integer")
    con, path = st.connect(db)
    try:
        cut = st.cutoff(as_of)
        cat = st.catalog(con, path, identity_db)
        hits, total = st.match_company(cat, text.strip(), cut, offset=start, limit=size, with_total=True)
        if not hits and total == 0:
            near, ntotal = st.near_companies(cat, text.strip(), cut, offset=start, limit=size)
            if ntotal:
                items = [{**_brief(h["view"]), "matched": h["match"], "matched_value": h["matched"],
                          "score": h["score"]} for h in near]
                names = ", ".join(f"{x['company']} ({x['symbol'] or x['isin']})" for x in items if x.get("company"))
                out = {"found": False, "candidates": [], "candidates_total": 0, "did_you_mean": items,
                       "did_you_mean_total": ntotal, "did_you_mean_shown": len(items),
                       "message": f"not found: no company matches {text!r}; did you mean: {names}"}
                if start:
                    out["did_you_mean_offset"] = start
                if ntotal > start + len(items):
                    out["did_you_mean_truncated"] = _trunc(
                        len(items), ntotal, f"pass an exact symbol/ISIN/name from these suggestions, or call "
                        f"find_company with offset={start + len(items)}", remaining=ntotal - start - len(items),
                        next_offset=start + len(items))
                out.update(st.identity_note(cat))
                return _fit(out)
            brand, btotal, bmeta = _slide_brand_fallback(
                con, path, text.strip(), cut, identity_db, offset=start, limit=size
            )
            if btotal:
                out = {"found": bool(brand), "on_slides_only": True, "candidates": brand, "candidates_total": btotal,
                       "candidates_shown": len(brand), "message": (
                           "not a company name: these companies have slides carrying the word; marked found on "
                           "slides, not a company name" if brand else
                           f"not found: no company at offset {start} ({btotal} companies carry {text!r} on slides)")}
                if start:
                    out["candidates_offset"] = start
                if btotal > start + len(brand):
                    out["candidates_truncated"] = _trunc(
                        len(brand), btotal, f"call find_company with offset={start + len(brand)} and limit={size}, "
                        "or pass an exact symbol/ISIN", remaining=btotal - start - len(brand),
                        next_offset=start + len(brand))
                out.update(bmeta)
                out.update(st.identity_note(cat))
                return _fit(out)
            out = {"found": False, "message": f"not found: no company matches {text!r}", "candidates": [],
                   "candidates_total": 0}
            out.update(st.identity_note(cat))
            return _fit(out)
        cands, cache = [], {}
        for h in hits:
            ps = st.presentations(con, h["entry"], cut, cache)
            item = {**_brief(h["view"]), "matched": h["match"], "matched_value": h["matched"], "score": h["score"],
                    "presentations": [_summary_mark(con, p, cut, cache) for p in ps]}
            ye = st.year_end_month(con, h["entry"].get("store_isins") or h["entry"].get("all_isins"))
            if ye and ye != 3:
                item["year_end"] = st.year_end_name(ye)
                item["period_note"] = st.year_end_note(ye)
            cands.append(item)
        out = {"found": bool(cands), "candidates": cands, "candidates_total": total, "candidates_shown": len(cands)}
        if start:
            out["candidates_offset"] = start
        if total > start + len(cands):
            out["candidates_truncated"] = _trunc(
                len(cands), total, f"call find_company with offset={start + len(cands)} or an exact symbol/ISIN",
                remaining=total - start - len(cands), next_offset=start + len(cands))
        if not cands:
            out["message"] = f"not found: no company matches {text!r} at offset {start} ({total} in total)"
        out.update(st.identity_note(cat))
        return _fit(out)
    finally:
        con.close()


def _period_meta(ye) -> dict:
    if ye and ye != 3:
        return {"year_end": st.year_end_name(ye), "period_note": st.year_end_note(ye)}
    return {}


def _held_fields(ps: list[dict], n: int = 8) -> dict:
    held = [st.deck_summary(p) for p in ps[:n]]
    out = {"held": held, "held_total": len(ps), "held_shown": len(held)}
    if len(ps) > len(held):
        out["held_truncated"] = _trunc(
            len(held), len(ps), "narrow period/from/to; pass presentation=<sha256> for one held presentation"
        )
    return out


def list_slides(
    company: str,
    presentation: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    as_of=None,
    db=None,
    identity_db=None,
    slide_from: int | None = None,
) -> dict:
    con, path = st.connect(db)
    try:
        cut = st.cutoff(as_of)
        cat = st.catalog(con, path, identity_db)
        entry, view, err = _resolve(con, path, company, cut, identity_db)
        if err:
            return _fit({**err, **st.identity_note(cat)})
        pcache: dict = {}
        ps = st.presentations(con, entry, cut, pcache)
        company_brief = _brief(view)
        ye = st.year_end_month(con, entry.get("store_isins") or entry.get("all_isins"))
        pm = _period_meta(ye)
        if not ps:
            return _fit(
                {
                    "found": False,
                    "company": company_brief,
                    "message": f"not found: no presentation held on or before {_asof_desc(cut)}",
                    "held": [],
                    **pm,
                    **st.identity_note(cat),
                }
            )
        chosen = None
        if presentation:
            all_ps = st.presentations(con, entry, cut, pcache, include_superseded=True)
            chosen, err = _pick_presentation(con, all_ps or ps, presentation, cut)
            if err:
                return _fit({**err, "company": company_brief, **st.identity_note(cat)})
        elif period and str(period).strip():
            targets = st.period_specs(period, ye)
            matches = [p for p in ps if st.presentation_matches_period(p, targets, ye)]
            if not matches:
                return _fit(
                    {
                        "found": False,
                        "company": company_brief,
                        "message": f"not found: no presentation for period {st.period_spec(period, ye)['label']} held on or before {_asof_desc(cut)}",
                        **_held_fields(ps),
                        **_period_meta(ye),
                        **st.identity_note(cat),
                    }
                )
            chosen = matches[0]
        elif date_from or date_to:
            frm, to = (_date(date_from, "from"), _date(date_to, "to"))
            matches = [p for p in ps if (frm is None or p["date"] >= frm) and (to is None or p["date"] <= to)]
            if not matches:
                return _fit(
                    {
                        "found": False,
                        "company": company_brief,
                        "message": "not found: no presentation in the requested date range",
                        **_held_fields(ps),
                        **pm,
                        **st.identity_note(cat),
                    }
                )
            chosen = matches[0]
        else:
            chosen = ps[0]
        pages = con.execute(
            "SELECT page,heading,slide_heading,source,text FROM page WHERE deck_id=? ORDER BY page", (chosen["id"],)
        ).fetchall()
        start_from = None
        if slide_from not in (None, ""):
            try:
                start_from = int(slide_from)
            except (TypeError, ValueError):
                return _fit(
                    {
                        "found": False,
                        "invalid_input": True,
                        "message": "slide_from must be a slide number",
                        "company": company_brief,
                        **st.identity_note(cat),
                    }
                )
        rev_ctx = st.revision_context(con, chosen["sha256"], cut, pcache)
        deck_conflicts = st.same_deck_conflicts(con, chosen["sha256"], ye, pcache)
        conf_slide_set = {
            int(f.get("slide") or 0) for cl in deck_conflicts for f in cl.get("facts") or []
        }
        rev_slide_set = set()
        for c in rev_ctx.get("value_changes") or []:
            for side in ("older", "newer"):
                sd = c.get(side) or {}
                if sd.get("sha256") == chosen["sha256"]:
                    rev_slide_set.add(int(sd.get("slide") or 0))
        slides = []
        for r in pages:
            pno = int(r["page"])
            if start_from is not None and pno < start_from:
                continue
            item = {
                "slide": pno,
                "heading": _clip(r["heading"] or r["slide_heading"] or "", 90),
                "hint": _hint(con, chosen["sha256"], pno, st.decode(r["text"])),
                "read": st.page_source_read(r["source"]),
            }
            if pno in conf_slide_set:
                item["conflict"] = True
            if pno in rev_slide_set:
                item["revision_changed"] = True
            slides.append(item)
        out = {
            "found": True,
            "company": company_brief,
            "sha256": chosen["sha256"],
            "date": chosen["date"],
            "period": chosen["period"],
            "read": bool(chosen["read"]),
            "slides": slides,
            "slides_total": len(pages),
            "slides_shown": len(slides),
            **pm,
            **st.identity_note(cat),
        }
        if chosen.get("quarter_certain") == "no":
            out["period_certain"] = False
        elif chosen.get("quarter_certain") == "yes":
            out["period_certain"] = True
        if start_from is not None:
            out["slide_from"] = start_from
        if chosen.get("newer_revision_unread"):
            out["newer_revision_unread"] = True
        if chosen.get("revised_from"):
            out["revised_from"] = chosen["revised_from"]
        if chosen.get("replaced_by"):
            out["replaced_by"] = chosen["replaced_by"]
        if deck_conflicts:
            out["conflict"] = True
            out["cautious"] = True
            out["conflicts"] = deck_conflicts
            out["conflicts_total"] = len(deck_conflicts)
            out["conflict_notes"] = [c.get("note") or "" for c in deck_conflicts]
        if len(rev_ctx.get("revision_group") or []) >= 2:
            out["revision"] = True
        out.update(_revision_public(rev_ctx, detailed=False))
        return _fit(out)
    finally:
        con.close()


def _matched(words: list[str], hay: str) -> list[str]:
    hay_toks = st.norm(hay).split()
    hay_keys = set()
    for t in hay_toks:
        hay_keys.add(st._spell(t))
        hay_keys.update(st._tok_keys(t))
    out = []
    for w in words:
        parts = st.norm(w).split()
        ok = bool(parts)
        for p in parts:
            if not ok:
                break
            variants = set(st.spell_variants(p))
            for k in list(variants):
                variants.update(st._tok_keys(k))
            if variants & hay_keys:
                continue
            if len(p) >= 4 and any(any(h.startswith(v) for v in variants) for h in hay_keys):
                continue
            ok = False
        if ok:
            out.append(w)
    return out


def _page_facts_full(con, sha: str, page: int) -> list[dict]:
    return [
        dict(r)
        for r in con.execute(
            "SELECT pa.fact_id, f.*, pa.measure_id FROM presentation_fact_all pa JOIN fact f ON f.id=pa.fact_id "
            "WHERE pa.deck_sha256=? AND pa.page=? ORDER BY pa.fact_id",
            (sha, page),
        ).fetchall()
    ]


_MENTION_RE = re.compile(
    r"(?i)(?:[1-4]\s*Q|Q\s*[1-4]|[12]\s*H|H\s*[12]|9\s*M)\s*-?\s*(?:FY|CY|F|C)\s*'?(?:20)?\d{2}(?:\s*[-/]\s*(?:20)?\d{2})?|(?:FY|CY|F|C)\s*'?(?:20)?\d{2}(?:\s*[-/]\s*(?:20)?\d{2})?|(?:\d{1,2}(?:st|nd|rd|th)?\s*[-/ .]\s*)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*[-'\u2019.,/ ]?\s*(?:\d{1,2}(?:st|nd|rd|th)?,?\s*)?(?:\d{2}|\d{4})|\b\d{4}-\d{2}-\d{2}\b"
)
_MONTH_NUM = {
    m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))
}


def _period_start(target: dict) -> dt.date:
    end = dt.date.fromisoformat(target["end"])
    months = {"quarter": 3, "half": 6, "nine_months": 9, "year": 12}.get(target["kind"])
    if not months:
        return end
    idx = end.year * 12 + end.month - 1 - (months - 1)
    return dt.date(idx // 12, idx % 12 + 1, 1)


def _mention_specs(s: str, year_end: int | None = None) -> list[dict]:
    s = s.replace("\u2019", "'").replace("\u2018", "'").strip()
    try:
        return st.period_specs(s, year_end)
    except ValueError:
        pass
    m = re.match(r"(?i)(?:(\d{1,2})(?:st|nd|rd|th)?\s*[-/ .]\s*)?([a-z]+)\.?\s*[-'\u2019.,/ ]?\s*(\d{2}|\d{4})", s)
    if not m:
        return []
    mo = _MONTH_NUM.get(m.group(2)[:3].lower())
    if not mo:
        return []
    yy = m.group(3)
    year = int(yy) if len(yy) == 4 else (2000 + int(yy) if int(yy) < 70 else 1900 + int(yy))
    last = calendar.monthrange(year, mo)[1]
    day = int(m.group(1)) if m.group(1) and 1 <= int(m.group(1)) <= last else last
    return [
        {
            "kind": "month",
            "label": s,
            "end": dt.date(year, mo, last).isoformat(),
            "date": dt.date(year, mo, day).isoformat(),
        }
    ]


def _mention_matches(ms: dict | None, target: dict) -> bool:
    if not ms or not target or target.get("targets"):
        return bool(
            ms and target and (not target.get("targets") or any(_mention_matches(ms, t) for t in target["targets"]))
        )
    if target["kind"] == "date":
        if ms.get("kind") == "month":
            return ms.get("date") == target["end"] or ms.get("end") == target["end"]
        return ms.get("end") == target["end"]
    if ms.get("kind") == target["kind"] and ms.get("end") == target["end"]:
        return True
    if ms.get("kind") == "month":
        d = dt.date.fromisoformat(ms.get("date") or ms["end"])
        if _period_start(target) <= d <= dt.date.fromisoformat(target["end"]):
            return True
    return False


def _text_period_match(text: str, target, year_end: int | None = None) -> bool:
    targets = st._target_list(target)
    if not targets:
        return False
    for m in _MENTION_RE.finditer(str(text or "")):
        for ms in _mention_specs(m.group(0), year_end):
            if any(_mention_matches(ms, t) for t in targets):
                return True
    return False


def _fact_period_ok(f: dict, target, year_end: int | None = None) -> bool:
    if not target:
        return True
    return st.fact_matches_period(f, target, year_end)


def _clean_nature(nature) -> list[str] | None:
    if nature is None or nature == "" or nature == []:
        return None
    if isinstance(nature, str):
        raw = [nature]
    elif isinstance(nature, (list, tuple, set)):
        raw = list(nature)
    else:
        raise ValueError(
            f"nature must be one of {', '.join(NATURE_ALLOWLIST)} (or a list of them), got {nature!r}"
        )
    if not raw:
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(
                f"nature must be one of {', '.join(NATURE_ALLOWLIST)}, got {item!r}"
            )
        val = item.strip().lower()
        if not val or val not in NATURE_ALLOWLIST:
            raise ValueError(
                f"nature must be one of {', '.join(NATURE_ALLOWLIST)}, got {item!r}"
            )
        if val not in out:
            out.append(val)
    return out or None


def _nature_match(f: dict, natures: list[str] | None) -> bool:
    if not natures:
        return True
    return str(f.get("nature") or "").strip().lower() in natures


def _fact_ok(
    f: dict, target, basis, part, heading: str = "", year_end: int | None = None,
    natures: list[str] | None = None,
) -> bool:
    if target and (not _fact_period_ok(f, target, year_end)):
        return False
    if not st.basis_match(f, basis):
        return False
    if not st.part_match(f, part, heading):
        return False
    if not _nature_match(f, natures):
        return False
    return True


def _settle_unit_words(items: list[dict]) -> None:
    """Move pending unit words onto the first item of each slide only, then drop the pending key."""
    seen = set()
    for it in items:
        pending = it.pop("_unit_words_pending", None)
        if pending is None:
            continue
        key = (str(it.get("sha256") or ""), it.get("slide"))
        if key in seen:
            continue
        seen.add(key)
        if pending:
            it["unit_words_on_slide"] = pending


def _lead_rank(hints: dict) -> tuple[int, int]:
    """Ordinary hints ahead of weak (not_own_label) leads; unknown length last."""
    if hints.get("period_rule") != "not_own_label":
        return (0, 0)
    return (1, 1 if hints.get("period_length_unknown") else 0)


def _unconfirmed(f, hints, meta, page, heading, text, year_end):
    item = _fact_out(f, page_text=text, presentation_period=meta["period"], year_end=year_end, heading=heading)
    if item.get("unit") is None:
        item["_unit_words_pending"] = _unit_words_on_slide(heading, text, f.get("region"))
    words = " ".join(text.split())
    pos = words.find(str(f.get("amount") or ""))
    start = max(0, pos - 120)
    if not words:
        words = f.get("evidence") or heading or f.get("region") or f["metric"]
        item["words_source"] = "reader or heading, no slide text"
    clip_len = 100 if hints == {"heading_words": True} else 150
    return {**item, "sha256": meta["sha256"], "slide": page, "date": meta["date"],
            "cautious": True, "hints": hints, "heading": _clip(heading, 100),
            "slide_words": _clip(words[start:], clip_len)}


def _add_alternatives(out, unconfirmed, total, unfiltered, offset, filter_label: str = "period, basis and part"):
    if total:
        out["unconfirmed"] = unconfirmed
        out["unconfirmed_total"] = total
        if offset:
            out["unconfirmed_from"] = offset
        if total > offset + len(unconfirmed):
            arg = "fact_from" if "slides" in out else "offset"
            out["unconfirmed_truncated"] = _trunc(
                len(unconfirmed), total, f"advance {arg} by the number of unconfirmed rows shown",
                remaining=total - offset - len(unconfirmed))
    if not out["found"] and unfiltered is not None:
        count = sum(r["rows"] for r in unfiltered)
        out["without_filters"] = {"rows": count, "slides": unfiltered[:3], "slides_total": len(unfiltered)}
        out["message"] += f". Without {filter_label} filters, {count} rows on the slides searched."
        if total:
            out["message"] += f" See {total} unconfirmed matches."


def _nearest_facts(
    con, pages_info: list[tuple[dict, int]], target, basis, part, year_end: int | None = None,
    natures: list[str] | None = None,
) -> tuple[list[dict], int]:
    out, seen = ([], set())
    for p, page in pages_info:
        facts = _page_facts_full(con, p["sha256"], page)
        for f in facts:
            if target and (not _fact_ok(f, target, None, None, "", year_end)):
                continue
            marks = {}
            if basis and (not st.basis_match(f, basis)):
                marks["another_basis"] = str(f.get("basis_value") or "not confirmed")
            if part and (not st.part_match(f, part, p.get("_heading") or "")):
                marks["another_part"] = str(
                    f.get("scope_name") or f.get("entity") or f.get("scope_value") or "not confirmed"
                )
            if natures and (not _nature_match(f, natures)):
                marks["another_nature"] = str(f.get("nature") or "not confirmed")
            if not marks or st.matching_hints(f, target, basis, part, year_end):
                continue
            key = (p["sha256"], page, f.get("metric"), f.get("amount"), f.get("period"))
            if key in seen:
                continue
            seen.add(key)
            item = _fact_out(f, presentation_period=p["period"], always_presentation=True, year_end=year_end,
                             heading=p.get("_heading") or "")
            if item.get("unit") is None:
                item["_unit_words_pending"] = _unit_words_on_slide(p.get("_heading") or "", "", f.get("region"))
            item = {"sha256": p["sha256"], "slide": int(page), "date": p["date"], **item}
            item.update(marks)
            out.append(item)
    out.sort(key=lambda x: (1 if x.get("chart_read") else 0, 1 if not x.get("printed_sure", True) else 0))
    _settle_unit_words(out)
    return (out[:6], max(0, len(out) - 6))


def _deck_hits(
    con,
    ps: list[dict],
    qtext: str,
    words: list[str],
    limit: int,
    cut,
    target,
    basis=None,
    part=None,
    year_end=None,
    offset: int = 0,
    natures: list[str] | None = None,
):
    hits, seen_pages, page_candidates = ([], set(), [])
    unconfirmed, unfiltered, hint_count = [], [], 0
    conf_cache: dict = {}
    rev_cache: dict = {}
    rev_change_cache: dict = {}
    # Round 5: select unconfirmed leads first (at most one heading-only lead per slide),
    # then count and slice that same list, so paging walks each selected lead exactly once.
    selected_leads: list[tuple] = []
    heading_lead_slides = set()
    for deck_rank, p in enumerate(ps):
        ev = st.lookup_evidence(con, qtext, p["sha256"], 1000, cut, 12)
        ev_sha = str(ev.get("sha256") or p["sha256"]).lower()
        meta = p
        if ev_sha != p["sha256"]:
            r = con.execute(
                "SELECT id,sha256,isin,company_name,symbol,known_at,title,quarter FROM deck WHERE sha256=?", (ev_sha,)
            ).fetchone()
            if r:
                meta = dict(r)
                meta["sha256"] = ev_sha
                meta["date"] = str(meta["known_at"] or "")[:10]
                meta["period"] = st.report_period(con, meta)
        text_map = ev.get("text") or {}
        for rank, page in enumerate(ev.get("pages") or []):
            page = int(page)
            key = (meta["sha256"], page)
            if key in seen_pages:
                continue
            seen_pages.add(key)
            info = text_map.get(page) or text_map.get(str(page)) or {}
            if not info:
                r = _slide_page(con, meta["id"], page)
                if not r:
                    continue
                info = {"heading": r["heading"], "source": r["source"], "text": st.decode(r["text"])}
            heading = info.get("heading") or ""
            text = info.get("text") or ""
            facts = _page_facts_full(con, meta["sha256"], page)
            page_candidates.append(({**meta, "_heading": heading}, page))
            matching = facts
            filtered = bool(target or basis or part or natures)
            if filtered:
                ok = []
                word_rows = 0
                for f in facts:
                    row_text = " ".join(str(f.get(k) or "") for k in
                                        ("metric", "entity", "series", "region", "qualifiers", "evidence"))
                    in_row = bool(_matched(words, row_text))
                    # Round 4: heading words widen only unconfirmed leads, never confirmed hits.
                    in_heading = bool(_matched(words, heading + " " + row_text))
                    if not in_row and not in_heading:
                        continue
                    if in_row:
                        word_rows += 1
                    if _fact_ok(f, target, basis, part, heading, year_end, natures):
                        if in_row:
                            ok.append(f)
                        else:
                            lead_key = (meta["sha256"], page)
                            if lead_key not in heading_lead_slides:
                                heading_lead_slides.add(lead_key)
                                selected_leads.append(
                                    (f, {"heading_words": True}, meta, page, heading, text, True))
                        continue
                    if (target or basis or part) and _nature_match(f, natures):
                        hints = st.matching_hints(f, target, basis, part, year_end)
                        if hints:
                            selected_leads.append((f, hints, meta, page, heading, text, False))
                if word_rows:
                    unfiltered.append({"sha256": meta["sha256"], "slide": page, "rows": word_rows})
                if not word_rows and _matched(words, text.replace(heading, " ") if heading else text):
                    ok = [f for f in facts if _fact_ok(f, target, basis, part, heading, year_end, natures)]
                text_only = (not facts and target and not (basis or part or natures)
                             and _text_period_match(heading + " " + text, target, year_end))
                if not ok and not text_only:
                    continue
            hay = (
                heading
                + " "
                + text
                + " "
                + " ".join(
                    (
                        str(f.get(k) or "")
                        for f in facts
                        for k in ("metric", "amount", "unit", "scope_name", "entity", "series", "region", "qualifiers", "evidence")
                    )
                )
            )
            matched = _matched(words, hay)
            if filtered and not matched:
                continue
            score = 1.0 / (1 + rank) + 0.05 / (1 + deck_rank)
            matching = ok if filtered else facts
            chart_only = bool(matching) and all(_trust_fields(f).get("chart_read") for f in matching)
            hit = {
                "sha256": meta["sha256"],
                "slide": page,
                "date": meta["date"],
                "period": meta["period"],
                "heading": _clip(heading, 90),
                "read": st.page_source_read(info.get("source")),
                "matched": matched,
                "snippet": _clip(text, 200),
                "_score": score,
                "_chart_only": chart_only,
            }
            stored_units = sorted({str(f.get("unit") or "").strip() for f in facts if str(f.get("unit") or "").strip()})
            stored_currs = sorted({str(f.get("currency") or "").strip() for f in facts if str(f.get("currency") or "").strip()})
            if stored_units:
                hit["units"] = stored_units
            if stored_currs:
                hit["currencies"] = stored_currs
            hit_says = []
            clusters = st.same_deck_conflicts(con, meta["sha256"], year_end, conf_cache)
            rctx = st.revision_context(con, meta["sha256"], cut, rev_cache)
            fmap = rev_change_cache.get(meta["sha256"])
            if fmap is None:
                fmap = _revision_fact_changes(rctx)
                rev_change_cache[meta["sha256"]] = fmap
            matched_ids = set()
            if clusters or fmap:
                row_matched = [
                    f for f in matching
                    if _matched(words, " ".join(
                        str(f.get(k) or "")
                        for k in ("metric", "amount", "unit", "scope_name", "entity", "series", "region",
                                  "qualifiers", "evidence")
                    ))
                ]
                focus_facts = row_matched or matching
                matched_ids = {int(f.get("fact_id", f.get("id"))) for f in focus_facts
                               if f.get("fact_id", f.get("id")) is not None}
            # same-deck printed conflicts touching this slide's returned facts
            if clusters:
                ref_clusters = []
                for cl in clusters:
                    ids = {int(x["fact_id"]) for x in cl.get("facts") or [] if x.get("fact_id") is not None}
                    if ids & matched_ids:
                        ref_clusters.append(cl)
                if ref_clusters:
                    hit["cautious"] = True
                    hit["conflict"] = True
                    hit["conflicts"] = ref_clusters
                    hit["conflict_note"] = "\n".join(c.get("note") or "" for c in ref_clusters)
                    hit["_conflict_clusters"] = ref_clusters
                    for cl in ref_clusters:
                        hit_says.append(_conflict_say(cl, str(meta.get("date") or "")))
            matched_changes, mc_seen = [], set()
            for fid in matched_ids:
                c = fmap.get(fid)
                if c and id(c) not in mc_seen:
                    mc_seen.add(id(c))
                    matched_changes.append(c)
            base_rp = _revision_public(rctx, detailed=False)
            if base_rp:
                for k in ("revised_from", "replaced_by"):
                    if base_rp.get(k):
                        hit[k] = base_rp[k]
                if base_rp.get("newer_revision_unread"):
                    hit["newer_revision_unread"] = True
                if base_rp.get("possible_revision"):
                    hit["possible_revision"] = base_rp["possible_revision"]
                if base_rp.get("revision_group") or base_rp.get("replaced_by") or base_rp.get("revised_from"):
                    hit["_rev_base"] = {"sha256": meta["sha256"], "date": meta.get("date") or "",
                                        "title": meta.get("title") or "", **base_rp}
            if matched_changes:
                detail_rp = _revision_public(rctx, detail_changes=matched_changes)
                if detail_rp.get("revision_note"):
                    hit["revision_note"] = detail_rp["revision_note"]
                if detail_rp.get("revision_value_changes"):
                    hit["revision_value_changes"] = detail_rp["revision_value_changes"]
                hit["_rev_meta"] = {"sha256": meta["sha256"], "date": meta.get("date") or "",
                                    "title": meta.get("title") or "", **detail_rp}
                rev_say = _revision_changes_say(matched_changes)
                if rev_say:
                    hit_says.append(rev_say)
            if hit_says:
                hit["say"] = "; ".join(hit_says)
            if any(not str(f.get("unit") or "").strip() for f in facts):
                unit_words = _unit_words_on_slide(
                    heading, text,
                    " ".join(str(f.get("region") or "") for f in facts if not str(f.get("unit") or "").strip()),
                )
                if unit_words:
                    hit["unit_words_on_slide"] = unit_words
            hits.append(hit)
    hits.sort(key=lambda h: (h["_chart_only"], -h["_score"], h["sha256"], h["slide"]))
    for h in hits:
        h.pop("_score", None)
        h.pop("_chart_only", None)
    total = len(hits)
    nearest, nearest_rem = ([], 0)
    if not hits and (basis or part or natures):
        nearest, nearest_rem = _nearest_facts(con, page_candidates, target, basis, part, year_end, natures)
    start = max(0, int(offset or 0))
    # Strong leads before weak (not_own_label) leads; unknown printed length last.
    selected_leads.sort(key=lambda lead: _lead_rank(lead[1]))
    hint_count = len(selected_leads)
    _lead_keep = {"fact_id", "metric", "amount", "unit", "currency", "period", "period_len",
                  "period_end", "period_note", "basis", "scope", "part", "entity", "series", "region",
                  "sha256", "slide", "date", "cautious", "hints", "heading", "slide_words",
                  "printed_sure", "say", "_unit_words_pending"}
    for lf, lhints, lmeta, lpage, lheading, ltext, slim in selected_leads[start : start + limit]:
        item = _unconfirmed(lf, lhints, lmeta, lpage, lheading, ltext, year_end)
        unconfirmed.append({k: v for k, v in item.items() if k in _lead_keep} if slim else item)
    _settle_unit_words(unconfirmed)
    return hits[start : start + limit], nearest, total, nearest_rem, unconfirmed, hint_count, unfiltered


def _summary_mark(con, p: dict, cut=None, cache=None) -> dict:
    """Deck summary with affected-deck flags for list entries."""
    s = st.deck_summary(p)
    cache = cache if isinstance(cache, dict) else {}
    try:
        conflicts = st.same_deck_conflicts(con, p["sha256"], None, cache)
    except Exception:
        conflicts = []
    if conflicts:
        s["conflict"] = True
        s["cautious"] = True
        s["conflicts_total"] = len(conflicts)
        s["conflict_notes"] = [c.get("note") or "" for c in conflicts]
    try:
        ctx = st.revision_context(con, p["sha256"], cut, cache)
    except Exception:
        ctx = {}
    if ctx.get("possible_revision"):
        s["possible_revision"] = ctx["possible_revision"]
    if len(ctx.get("revision_group") or []) >= 2:
        s["revision"] = True
        pub = _revision_public(ctx, detailed=False)
        if pub.get("revision_pointer"):
            s["revision_pointer"] = pub["revision_pointer"]
        if ctx.get("newer_revision_unread"):
            s["newer_revision_unread"] = True
    return s


def _hydrate(con, d: dict, cache=None) -> dict:
    d = dict(d)
    d["sha256"] = str(d["sha256"]).lower()
    d["date"] = str(d.get("date") or (d.get("known_at") or "")[:10])
    if not d.get("period"):
        d["period"] = st.report_period(con, d, cache)
    if "read" not in d:
        pages, readers = con.execute(
            "SELECT COUNT(*),SUM(CASE WHEN source LIKE 'reader%' THEN 1 ELSE 0 END) FROM page WHERE deck_id=?",
            (d["id"],),
        ).fetchone()
        d.update(pages=int(pages or 0), read=bool(readers), fully_read=bool(pages and readers and (readers >= pages)))
    return d


FTS_LIMIT = 500


def _fts_decks(con, words: list[str], cut, meta: dict | None = None) -> list[dict]:
    terms = []
    for w in words:
        phrase = st.norm(w)
        toks = [t for t in phrase.split() if t]
        if not toks or all(t in _FTS_OPERATORS for t in toks):
            continue
        q = '"' + phrase.replace('"', '""') + '"'
        if q not in terms:
            terms.append(q)
    if not terms:
        return []
    match = " OR ".join(terms)
    sql_cut = cut.strftime("%Y-%m-%dT%H:%M:%S") if isinstance(cut, dt.datetime) else None
    scored: dict[str, float] = {}
    reached = []
    for table, sel, join in (
        ("page_fts", "p.id", "JOIN page p ON p.id=page_fts.rowid JOIN deck d ON d.id=p.deck_id"),
        ("fact_fts", "f.id", "JOIN fact f ON f.id=fact_fts.rowid JOIN deck d ON d.id=f.deck_id"),
    ):
        arg = (match, sql_cut) if sql_cut is not None else (match,)
        extra = " AND substr(d.known_at,1,19) <= ?" if sql_cut is not None else ""
        hits = con.execute(
            f"SELECT d.sha256,bm25({table}) AS s FROM {table} {join} "
            f"WHERE {table} MATCH ?{extra} ORDER BY s LIMIT {FTS_LIMIT}",
            arg,
        ).fetchall()
        if len(hits) >= FTS_LIMIT:
            reached.append(table)
        for sha, sc in hits:
            s = str(sha).lower()
            if s not in scored or float(sc) < scored[s]:
                scored[s] = float(sc)
    if meta is not None and reached:
        meta["fts_limit_reached"] = {
            "tables": reached,
            "limit": FTS_LIMIT,
            "how": "narrow words, company or dates so fewer pages match",
        }
    decks = []
    for sha, rank_score in sorted(scored.items(), key=lambda kv: (kv[1], kv[0])):
        r = con.execute(
            "SELECT id,sha256,isin,company_name,symbol,known_at,title,quarter,exchange FROM deck WHERE sha256=?", (sha,)
        ).fetchone()
        if not r or not st.known_le(r["known_at"], cut):
            continue
        d = dict(r)
        d["sha256"] = str(d["sha256"]).lower()
        d["date"] = str(d["known_at"] or "")[:10]
        d["_rank"] = rank_score
        decks.append(d)
    return decks


def _global_other_periods(con, target, cut, raw_decks):
    targets = st._target_list(target)
    ends = [t["end"] for t in targets if t.get("end")]
    end = dt.date.fromisoformat(ends[0]) if ends else None
    rows = []
    for r in con.execute("SELECT id,sha256,isin,company_name,symbol,known_at,title,quarter FROM deck").fetchall():
        if not st.known_le(r["known_at"], cut):
            continue
        d = dict(r)
        d["sha256"] = str(d["sha256"]).lower()
        d["date"] = str(d["known_at"] or "")[:10]
        rows.append(d)
    if end:
        rows.sort(
            key=lambda d: (
                (abs((dt.date.fromisoformat(d["date"]) - end).days), d["sha256"]) if d["date"] else (99999, d["sha256"])
            )
        )
    else:
        rows.sort(key=lambda d: d["sha256"])
    by_sha = {d["sha256"]: d for d in rows}
    near_raw = rows[:5]
    speak_raw = []
    if ends:
        marks = ",".join("?" * len(ends))
        seen = set()
        for r in con.execute(
            f"SELECT DISTINCT pa.deck_sha256 FROM presentation_fact_all pa JOIN fact f ON f.id=pa.fact_id "
            f"WHERE pa.period_end IN ({marks}) AND (f.period_reason IS NULL OR f.period_reason IN ('point or unknown','at_the_date_or_over_the_period_not_proven')) ORDER BY pa.deck_sha256",
            ends,
        ):
            sha = str(r[0]).lower()
            if sha in by_sha and sha not in seen:
                seen.add(sha)
                speak_raw.append(by_sha[sha])
        speak_raw.sort(key=lambda d: (d["date"], d["sha256"]), reverse=True)
    cache = {}
    nearest = [st.deck_summary(_hydrate(con, d, cache)) for d in near_raw]
    speaking = [st.deck_summary(_hydrate(con, d, cache)) for d in speak_raw[:5]]
    meta = {"nearest_total": len(rows), "nearest_shown": len(nearest),
            "speaking_total": len(speak_raw), "speaking_shown": len(speaking)}
    how = "narrow with company/from/to or omit period and use presentation_offset"
    if len(rows) > len(nearest):
        meta["nearest_truncated"] = _trunc(len(nearest), len(rows), how)
    if len(speak_raw) > len(speaking):
        meta["speaking_truncated"] = _trunc(len(speaking), len(speak_raw), how)
    speak_shas = {d["sha256"] for d in speak_raw}
    cand_raw = [d for d in raw_decks if d["sha256"] in {x["sha256"] for x in near_raw} | speak_shas]
    if not cand_raw:
        cand_raw = near_raw + speak_raw[:5]
    return (nearest, speaking, cand_raw, meta)


def _slide_state(source, check_note) -> str:
    note = str(check_note or "").lower()
    if note.startswith("reader reply rejected"):
        return "refused"
    if not str(source or "").startswith("reader"):
        return "unread"
    return "read"


def _coverage_lists(con, shas: list[str], cap: int = 12) -> tuple[list[dict], list[dict], int, int]:
    if not shas:
        return ([], [], 0, 0)
    marks = ",".join("?" * len(shas))
    rows = con.execute(
        f"SELECT d.sha256,p.page,p.source,p.check_note FROM page p JOIN deck d ON d.id=p.deck_id "
        f"WHERE d.sha256 IN ({marks}) ORDER BY d.sha256,p.page",
        [str(s).lower() for s in shas],
    ).fetchall()
    unread, refused = ([], [])
    nu = nr = 0
    for r in rows:
        state = _slide_state(r[2], r[3])
        if state == "unread":
            nu += 1
            if len(unread) < cap:
                unread.append({"sha256": str(r[0])[:8], "slide": int(r[1]), "source": r[2]})
        elif state == "refused":
            nr += 1
            if len(refused) < cap:
                refused.append({"sha256": str(r[0])[:8], "slide": int(r[1]), "reason": str(r[3])[:100]})
    return (unread, refused, nu, nr)


def _coverage_text(unread: list, refused: list, nu: int, nr: int) -> str:
    parts = []
    if nu:
        named = ", ".join(f"{x['sha256']}:{x['slide']}" for x in unread[:5])
        parts.append(f"{nu} unread slide(s) ({named})")
    if nr:
        named = ", ".join(f"{x['sha256']}:{x['slide']}" for x in refused[:5])
        parts.append(f"{nr} refused slide(s) ({named})")
    return ("coverage before no facts: " + "; ".join(parts) + ". ") if parts else ""


_FTS_OPERATORS = {"or", "and", "not", "near"}


def _clean_search_words(words) -> list[str]:
    if isinstance(words, str):
        words = words.split()
    raw = [str(w).strip() for w in words or [] if str(w).strip()]
    if not raw:
        raise ValueError("pass non-empty words[] (English words or synonyms)")
    out = []
    for w in raw:
        toks = [t for t in st.norm(w).split() if t]
        if not toks or all(t in _FTS_OPERATORS for t in toks):
            continue
        out.append(w)
    if not out:
        raise ValueError(
            "refused: words have no searchable text; punctuation and operators (OR, AND, NOT, NEAR, quotes, *) are literal data"
        )
    return out


def search_slides(
    company: str | None = None,
    words: list[str] | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    as_of=None,
    limit: int = 6,
    basis: str | None = None,
    part=None,
    db=None,
    identity_db=None,
    offset: int = 0,
    presentation_offset: int = 0,
    nature: str | list[str] | None = None,
) -> dict:
    natures = _clean_nature(nature)
    words = _clean_search_words(words)
    expanded = list(words)
    for w in words:
        if not re.fullmatch(r"[A-Za-z]+", str(w).strip()):
            continue
        for p in st.norm(w).split():
            for v in st.spell_variants(p):
                if v and v not in expanded:
                    expanded.append(v)
    try:
        offset = max(0, int(offset or 0))
        presentation_offset = max(0, int(presentation_offset or 0))
    except (TypeError, ValueError):
        raise ValueError("offset and presentation_offset must be non-negative integers")
    limit = max(1, min(int(limit or 6), 20))
    qtext = " ".join(expanded)
    con, path = st.connect(db)
    try:
        cut = st.cutoff(as_of)
        cat = st.catalog(con, path, identity_db)
        frm, to = (_date(date_from, "from"), _date(date_to, "to"))
        hint_decks = set()
        weak_hint_decks = set()
        period_not_held, nearest, speaking, other_meta, company_out = (False, [], [], {}, None)
        target, ye, pm, trunc, fts_meta = (None, None, {}, {}, {})
        if company is not None and str(company).strip() != "":
            entry, view, err = _resolve(con, path, company, cut, identity_db)
            if err:
                return _fit({**err, **st.identity_note(cat)})
            ye = st.year_end_month(con, entry.get("store_isins") or entry.get("all_isins"))
            pm = _period_meta(ye)
            target = st.period_spec(period, ye) if period and str(period).strip() else None
            ps = st.presentations(con, entry, cut)
            company_out = _brief(view)
            if not ps:
                return _fit(
                    {
                        "found": False,
                        "company": company_out,
                        "message": f"not found: no presentation held on or before {_asof_desc(cut)}",
                        "presentations_total": 0,
                        "presentations_shown": 0,
                        **pm,
                        **st.identity_note(cat),
                    }
                )
            if target:
                exact = [p for p in ps if st.presentation_matches_period(p, target, ye)]
                speak_all = [p for p in ps if p not in exact and st.has_period(con, p["sha256"], target, ye, hint_decks, weak_hint_decks)]
                if exact:
                    candidates = exact + speak_all
                else:
                    period_not_held = True
                    targets = st._target_list(target)
                    ends = [dt.date.fromisoformat(t["end"]) for t in targets if t.get("end")]

                    def _dist(p):
                        pe = st.presentation_period_end(p, ye)
                        return min(abs((pe - e).days) for e in ends) if pe and ends else 999999

                    near_all = sorted(ps, key=_dist)
                    nearest = [st.deck_summary(p) for p in near_all[:3]]
                    speaking = [st.deck_summary(p) for p in speak_all[:3]]
                    other_meta = {"nearest_total": len(near_all), "nearest_shown": len(nearest),
                                  "speaking_total": len(speak_all), "speaking_shown": len(speaking)}
                    how = "narrow period/from/to or omit period and use presentation_offset"
                    if len(near_all) > len(nearest):
                        other_meta["nearest_truncated"] = _trunc(len(nearest), len(near_all), how)
                    if len(speak_all) > len(speaking):
                        other_meta["speaking_truncated"] = _trunc(len(speaking), len(speak_all), how)
                    candidates = list({p["sha256"]: p for p in speak_all[:3] + near_all[:3]}.values())
            elif frm or to:
                candidates = [p for p in ps if (frm is None or p["date"] >= frm) and (to is None or p["date"] <= to)]
                if not candidates:
                    return _fit(
                        {
                            "found": False,
                            "company": company_out,
                            "message": "not found: no presentation in the requested date range",
                            **_held_fields(ps),
                            **pm,
                            **st.identity_note(cat),
                        }
                    )
            else:
                candidates = ps
            candidates = sorted(candidates, key=lambda p: (p["date"], p["sha256"]), reverse=True)
        else:
            target = st.period_spec(period) if period and str(period).strip() else None
            target_decks = _fts_decks(con, expanded, cut, fts_meta)
            cache = {}
            if target:
                hyd = [_hydrate(con, d, cache) for d in target_decks]
                exact = [h for h in hyd if st.presentation_matches_period(h, target, None)]
                exact_shas = {h["sha256"] for h in exact}
                speak_all = [
                    h for h in hyd if h["sha256"] not in exact_shas and st.has_period(con, h["sha256"], target, None, hint_decks, weak_hint_decks)
                ]
                if exact:
                    candidates = exact + speak_all
                else:
                    period_not_held = True
                    nearest, speaking, cand_raw, other_meta = _global_other_periods(con, target, cut, target_decks)
                    candidates = [_hydrate(con, d, cache) for d in cand_raw]
            elif frm or to:
                candidates = [
                    _hydrate(con, d, cache)
                    for d in target_decks
                    if (frm is None or d["date"] >= frm) and (to is None or d["date"] <= to)
                ]
            else:
                candidates = [_hydrate(con, d, cache) for d in target_decks]
        if hint_decks or weak_hint_decks:
            # Never displace a presentation with a confirmed date or call a hint a speaking deck.
            # Ordinary hint decks precede weak (not_own_label-only) hint decks before slicing.
            seen = {d["sha256"] for d in candidates}
            pool = ps if company_out is not None else hyd
            strong_extra = hint_decks - seen
            weak_extra = weak_hint_decks - seen - strong_extra
            candidates.extend(d for d in pool if d["sha256"] in strong_extra)
            candidates.extend(d for d in pool if d["sha256"] in weak_extra)
        eligible = len(candidates)
        shown_candidates = candidates[presentation_offset : presentation_offset + 8]
        if eligible > presentation_offset + len(shown_candidates):
            trunc["presentations_truncated"] = _trunc(
                len(shown_candidates),
                eligible,
                f"call search_slides with presentation_offset={presentation_offset + len(shown_candidates)} "
                "(same arguments) or narrow company/period/from/to",
                remaining=eligible - presentation_offset - len(shown_candidates),
                presentation_offset=presentation_offset,
                next_presentation_offset=presentation_offset + len(shown_candidates),
            )
        candidates = shown_candidates
        hits, nearest_filtered, total_hits, nearest_rem, hints, hint_count, unfiltered = _deck_hits(
            con, candidates, qtext, words, limit, cut, target, basis, part, year_end=ye, offset=offset,
            natures=natures,
        )
        all_conflicts, conflict_seen = [], set()
        rev_notes_seen, rev_note_list, rev_changes_seen, rev_changes = set(), [], set(), []
        rev_text_seen, rev_text_list = set(), []
        rev_pointers_seen, rev_pointers = set(), []
        rev_groups: dict[str, dict] = {}
        for h in hits:
            if company_out is None:
                d = next((x for x in candidates if x["sha256"] == h["sha256"]), None)
                if d:
                    h["company"] = d.get("company_name") or d.get("symbol") or ""
                    h["symbol"] = d.get("symbol") or ""
            for cl in h.pop("_conflict_clusters", None) or []:
                key = (h["sha256"], tuple(sorted(int(x["fact_id"]) for x in cl.get("facts") or []
                                                 if x.get("fact_id") is not None)))
                if key in conflict_seen:
                    continue
                conflict_seen.add(key)
                all_conflicts.append(cl)
            rbase = h.pop("_rev_base", None)
            if rbase:
                sha = rbase["sha256"]
                rev_groups.setdefault(sha, {k: v for k, v in rbase.items()
                                            if k not in ("revision_value_changes", "revision_notes")})
                ptr = rbase.get("revision_pointer")
                if ptr and ptr not in rev_pointers_seen:
                    rev_pointers_seen.add(ptr)
                    rev_pointers.append(ptr)
            rmeta = h.pop("_rev_meta", None)
            if rmeta:
                sha = rmeta["sha256"]
                rev_groups.setdefault(sha, {k: v for k, v in rmeta.items()
                                            if k not in ("revision_value_changes", "revision_notes")})
                for n in rmeta.get("revision_notes") or []:
                    if n not in rev_notes_seen:
                        rev_notes_seen.add(n)
                        rev_note_list.append(n)
                rt = rmeta.get("revision_note")
                if rt and rt not in rev_text_seen:
                    rev_text_seen.add(rt)
                    rev_text_list.append(rt)
                for c in rmeta.get("revision_value_changes") or []:
                    ck = (sha, c.get("metric"), c.get("period"), c.get("older", {}).get("sha256"),
                          c.get("newer", {}).get("sha256"), c.get("note"))
                    if ck not in rev_changes_seen:
                        rev_changes_seen.add(ck)
                        rev_changes.append(c)
        weak = not any((h["matched"] for h in hits))
        out = {
            "found": bool(hits),
            "hits": hits,
            "weak": weak,
            "hits_total": total_hits,
            "hits_shown": len(hits),
            "searched_presentations": len(candidates),
            "presentations_total": eligible,
            "presentations_shown": len(candidates),
            ("company" if company_out is not None else "scope"): (
                company_out if company_out is not None else "all_companies"
            ),
        }
        if all_conflicts:
            out["conflict"] = True
            out["conflicts"] = all_conflicts
            out["conflicts_total"] = len(all_conflicts)
            out["conflict_notes"] = [c.get("note") or "" for c in all_conflicts]
            out["cautious"] = True
        if rev_groups:
            out["revision"] = True
            out["revision_groups"] = list(rev_groups.values())
            for rg in rev_groups.values():
                if rg.get("possible_revision") and "possible_revision" not in out:
                    out["possible_revision"] = rg["possible_revision"]
        if rev_pointers:
            out["revision_pointers"] = rev_pointers
            if len(rev_pointers) == 1:
                out["revision_pointer"] = rev_pointers[0]
        if rev_note_list:
            out["revision_notes"] = rev_note_list
        if rev_text_list:
            out["revision_note"] = "\n".join(rev_text_list)
        elif rev_pointers:
            out["revision_note"] = "\n".join(rev_pointers)
        if rev_changes:
            out["revision_value_changes"] = rev_changes
        if presentation_offset:
            out["presentation_offset"] = presentation_offset
        if offset:
            out["hits_offset"] = offset
        if pm:
            out.update(pm)
        out.update(st.identity_note(cat))
        if trunc:
            out.update(trunc)
        if fts_meta:
            out.update(fts_meta)
        if total_hits > offset + len(hits):
            out["hits_truncated"] = _trunc(
                len(hits),
                total_hits,
                f"call search_slides with offset={offset + len(hits)} (same arguments), raise limit (max 20) "
                "or narrow company/period/basis/part/words",
                remaining=total_hits - offset - len(hits),
                next_offset=offset + len(hits),
            )
        if period_not_held:
            out.update({"period_not_held": True, **other_meta, "nearest": nearest, "speaking": speaking})
        if nearest_filtered:
            out["nearest_other"] = nearest_filtered
            if nearest_rem:
                out["nearest_other_truncated"] = _trunc(
                    len(nearest_filtered),
                    len(nearest_filtered) + nearest_rem,
                    "narrow basis/part or read the slide with read_slides",
                )
        if not hits:
            if total_hits and offset and not hints:
                out["message"] = (
                    f"not found: offset {offset} is past the {total_hits} matching hit(s); call search_slides with a smaller offset"
                )
                return _fit(out)
            unread, refused, nu, nr = _coverage_lists(con, [p["sha256"] for p in candidates])
            if unread:
                out["unread_slides"] = unread
                out["unread_slides_total"] = nu
            if refused:
                out["refused_slides"] = refused
                out["refused_slides_total"] = nr
            cov = _coverage_text(unread, refused, nu, nr)
            if nearest_filtered:
                near_marks = (
                    "another_basis, another_part or another_nature"
                    if natures
                    else "another_basis or another_part"
                )
                out["message"] = (
                    "not found: "
                    + cov
                    + "no slide matched the requested period/basis/part"
                    + ("/nature" if natures else "")
                    + f"; nearest_other are marked {near_marks}"
                )
            elif period_not_held:
                out["message"] = (
                    "not found: "
                    + cov
                    + "no words on slides in nearest/speaking presentations; see nearest and speaking"
                )
            else:
                out["message"] = (
                    "not found: " + cov + "no slide matched the supplied words in the searched presentations"
                )
        if natures:
            out["nature_filter"] = natures
        if target or basis or part or natures:
            flabel = "period, basis, part and nature" if natures else "period, basis and part"
            _add_alternatives(out, hints, hint_count, unfiltered, offset, flabel)
        return _fit(out)
    finally:
        con.close()


_BAR_NOTE = re.compile(
    r"\b(?:bars?|axis|axes|gridlines?|ticks?|markers?|chart|read\s+against|read\s+visually|visual\s+comparison|"
    r"line\s+point|line\s+position|bar\s+height|height\s+of)\b"
)


def _plain_change(c: dict) -> dict:
    item = dict(c)
    item.pop("older_fact_ids", None)
    item.pop("newer_fact_ids", None)
    return item


def _revision_pointer(ctx: dict | None) -> str | None:
    """One short per-deck pointer; details belong only to changed figures."""
    group = (ctx or {}).get("revision_group") or []
    if len(group) < 2:
        return None
    latest = str(group[0].get("date") or "")
    if not latest:
        return None
    n = len((ctx or {}).get("value_changes") or [])
    return f"a revised version was filed on {latest}; {n} figures changed"


def _revision_note_text(notes: list[str], changes: list[dict]) -> str:
    if not notes:
        return ""
    if len(notes) == 1:
        return notes[0]
    old = changes[0]["older"]
    new = changes[0]["newer"]
    same_pair = all(c["older"]["sha256"] == old["sha256"] and c["newer"]["sha256"] == new["sha256"]
                    for c in changes)
    if same_pair:
        items = []
        for c in changes:
            o, n = c["older"], c["newer"]
            items.append(
                f"{c['metric']} ({c['period']}, {c['basis']}, {c['scope']}): later slide "
                f"{n['slide']} prints {n['say']}; earlier slide {o['slide']} prints {o['say']}"
            )
        return (
            f"Later filing {new['sha256']} dated {new['date']} and earlier filing {old['sha256']} "
            f"dated {old['date']} print different values for the same measure, period, basis and "
            f"scope; neither value is called wrong. " + "; ".join(items) + "."
        )
    return "\n".join(notes)


def _revision_public(ctx: dict | None, detail_changes: list[dict] | None = None,
                     detailed: bool = False) -> dict:
    """Reply fields for a presentation's revision chain, possible revision and printed value changes.

    Only changed-figure hits carry the full details (`detail_changes`); every other reply gets
    one short per-deck pointer and the revision links."""
    if not ctx:
        return {}
    out = {}
    if ctx.get("possible_revision"):
        out["possible_revision"] = ctx["possible_revision"]
    group = ctx.get("revision_group") or []
    if len(group) < 2:
        if ctx.get("newer_revision_unread"):
            out["newer_revision_unread"] = True
            if ctx.get("replaced_by"):
                out["replaced_by"] = ctx["replaced_by"]
        return out
    out.update({
        "revision_group": group,
        "revised_from": ctx.get("revised_from"),
        "replaced_by": ctx.get("replaced_by"),
        "newer_revision_unread": bool(ctx.get("newer_revision_unread")),
    })
    pointer = _revision_pointer(ctx)
    if pointer:
        out["revision_pointer"] = pointer
    all_changes = [_plain_change(c) for c in (ctx.get("value_changes") or [])]
    if detail_changes is not None:
        matched = [_plain_change(c) for c in detail_changes]
    elif detailed:
        matched = all_changes
    else:
        matched = []
    if matched:
        notes = [c.get("note") or "" for c in matched if c.get("note")]
        out["revision_value_changes"] = matched
        if notes:
            out["revision_notes"] = notes
            out["revision_note"] = _revision_note_text(notes, matched)
    elif pointer and all_changes:
        out["revision_note"] = pointer
    return out


def _revision_fact_changes(ctx: dict | None) -> dict[int, dict]:
    return st.revision_fact_changes(ctx)


def _revision_say(change: dict) -> str:
    newer, older = change.get("newer") or {}, change.get("older") or {}
    return (
        f"later filing {newer.get('sha256')} dated {newer.get('date')} (slide {newer.get('slide')}) "
        f"prints {newer.get('say')}; earlier filing {older.get('sha256')} dated {older.get('date')} "
        f"(slide {older.get('slide')}) prints {older.get('say')}; neither value is called wrong"
    )


def _revision_changes_say(changes: list[dict]) -> str:
    parts = []
    seen = set()
    for c in changes:
        key = (c.get("newer", {}).get("sha256"), c.get("older", {}).get("sha256"),
               c.get("metric"), c.get("period"), c.get("older", {}).get("slide"),
               c.get("newer", {}).get("slide"))
        if key in seen:
            continue
        seen.add(key)
        parts.append(_revision_say(c))
    return "; ".join(parts)


def _conflict_fact_view(item: dict) -> dict:
    keys = ("fact_id", "sha256", "date", "slide", "metric", "amount", "unit", "currency", "say",
            "period", "period_end", "basis", "scope")
    return {k: item[k] for k in keys if item.get(k) not in (None, "")}


def _conflict_attach(item: dict, cluster: dict) -> None:
    fid = item.get("fact_id")
    others = []
    for f in cluster.get("facts") or []:
        if f.get("fact_id") == fid:
            continue
        others.append(_conflict_fact_view(f))
    item["cautious"] = True
    item["conflict"] = True
    item["conflict_note"] = cluster.get("note") or ""
    item["conflict_with"] = others or [_conflict_fact_view(f) for f in cluster.get("facts") or []]


def _conflict_say(cluster: dict, fallback_date: str = "") -> str:
    parts = []
    for f in cluster.get("facts") or []:
        parts.append(
            f"{f.get('say') or f.get('amount')} (slide {f.get('slide')}, "
            f"filed {f.get('date') or fallback_date or 'not stated'})"
        )
    return (
        "same measure printed twice in this deck with different values: " + "; ".join(parts)
        + "; both values shown, at most cautious"
    )


def _trust_fields(f: dict) -> dict:
    """Transcription confidence only: printed, seen in the slide's text, no uncertainty.

    It says nothing about whether the measure, part or period is the one a question means.
    """
    raw_status = str(f.get("reader_status") or "").strip()
    status = raw_status.lower() or "none"
    fig_blob = f.get("figure_seen")
    fig_seen = str(fig_blob).strip() if fig_blob not in (None, "") else None
    unc = str(f.get("uncertainty") or "").strip()
    reasons = []
    if status != "printed":
        reasons.append(f"reader_status is {status}, not printed")
    if fig_seen == "picture":
        reasons.append("figure not found in the slide's text (seen only in the picture)")
    elif fig_seen != "text":
        reasons.append("figure not found in the slide's text")
    if unc:
        reasons.append("reader uncertainty: " + unc)
    out = {"figure_seen": fig_seen, "reader_status": status, "uncertainty": unc, "printed_sure": not reasons}
    if reasons:
        out["printed_sure_reason"] = "; ".join(reasons)
    if status == "estimate":
        note = (unc + " " + str(f.get("evidence") or "")).lower()
        if _BAR_NOTE.search(note) or fig_seen != "text":
            out["chart_read"] = True
            out["reader_note"] = "read from the height of a bar, not printed"
        else:
            out["reader_note"] = "marked as an estimate by the reader"
    other = str(f.get("other") or "").strip()
    if re.search(r"(?:^|[;\s])agreed=one reader only(?:\s*;|$)", other, re.I):
        note = "read by one reader, not confirmed by the second"
        out["reader_note"] = f"{out['reader_note']}; {note}" if out.get("reader_note") else note
    return out


def _scope_text(f: dict) -> tuple[str, str, str]:
    sv = str(f.get("scope_value") or "").strip().lower()
    name = str(f.get("scope_name") or "").strip()
    if sv == "company":
        return ("company", "", "")
    if name:
        return (name, name, sv if sv and sv != "unknown" else "unknown")
    if sv and sv != "unknown":
        return (sv, "", sv)
    return ("not stated", "", "")


def _balance_on_date(f: dict) -> bool:
    if f.get("period_type") != "point":
        return False
    from reality_engine.scripts import deck_labels as labels
    on_sheet = f.get("period_rule") in ("balance_sheet_point", "net_balance_point")
    return labels.is_balance_measure(str(f.get("metric") or ""), on_sheet)


_UNIT_SCALE_WORD = r"(?:lakhs?|lacs?|crores?|crs\.?|cr\.|millions?|billions?|thousands?)"
_UNIT_WORD_PATTERNS = (
    rf"(?i)\b(?:in|amount in|values? in|figures in)\s+((?:\u20b9|Rs\.?|INR|USD|EUR|\u00a3|\$)?\s*{_UNIT_SCALE_WORD})",
    rf"(?:\u20b9|Rs\.?|INR|USD|EUR|\u00a3|\$)\s*(?:in\s+)?{_UNIT_SCALE_WORD}",
    rf"(?i)\b{_UNIT_SCALE_WORD}(?=$|\s|\)|\]|,|;|:)",
    r"(?:\u20b9|Rs\.?|INR|USD|EUR|\u00a3|\$)",
    r"(?i)\b(sq\.?\s*ft|sqm|msf|mn\s+sq\s*ft|MTPA|KTPA|MMTPA|TPD|K\s*Ton|tonnes?|MW|GW|bps|basis\s+points|percent)\b",
    r"%",
)


def _unit_words_on_slide(*texts) -> list[str]:
    """Unit words printed on the slide, unassigned to any figure (max 5)."""
    src = " ".join(str(t or "") for t in texts)
    found, seen = [], set()
    for pat in _UNIT_WORD_PATTERNS:
        for m in re.finditer(pat, src):
            phrase = " ".join(m.group(0).split())
            if not phrase or len(phrase) > 48 or phrase.lower() in seen:
                continue
            seen.add(phrase.lower())
            found.append(phrase)
            if len(found) >= 5:
                return found
    return found


_ISO_CODES = {
    "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN", "BAM", "BBD", "BDT", "BGN", "BHD",
    "BIF", "BMD", "BND", "BOB", "BRL", "BSD", "BTN", "BWP", "BYN", "BZD", "CAD", "CDF", "CHF", "CLP", "CNY",
    "COP", "CRC", "CUP", "CVE", "CZK", "DJF", "DKK", "DOP", "DZD", "EGP", "ERN", "ETB", "EUR", "FJD", "FKP",
    "GBP", "GEL", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD", "HKD", "HNL", "HRK", "HTG", "HUF", "IDR", "ILS",
    "INR", "IQD", "IRR", "ISK", "JMD", "JOD", "JPY", "KES", "KGS", "KHR", "KMF", "KPW", "KRW", "KWD", "KYD",
    "KZT", "LAK", "LBP", "LKR", "LRD", "LSL", "LYD", "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU",
    "MUR", "MVR", "MWK", "MXN", "MYR", "MZN", "NAD", "NGN", "NIO", "NOK", "NPR", "NZD", "OMR", "PAB", "PEN",
    "PGK", "PHP", "PKR", "PLN", "PYG", "QAR", "RON", "RSD", "RUB", "RWF", "SAR", "SBD", "SCR", "SDG", "SEK",
    "SGD", "SHP", "SLL", "SOS", "SRD", "SSP", "STN", "SVC", "SYP", "SZL", "THB", "TJS", "TMT", "TND", "TOP",
    "TRY", "TTD", "TWD", "TZS", "UAH", "UGX", "USD", "UYU", "UZS", "VES", "VND", "VUV", "WST", "XAF", "XCD",
    "XOF", "XPF", "YER", "ZAR", "ZMW", "ZWL",
}
_ISO_ALT = "|".join(sorted(_ISO_CODES, key=len, reverse=True))
_CUR_SYMBOL_RE = re.compile(r"^\s*(US\$|US\s+\$|[₹$€£₩₽¥฿₦₱₫₪₺₴])")
_CUR_WORD_RE = re.compile(
    r"^\s*(Rs\.|Rs(?![A-Za-z])|Naira(?![A-Za-z])|Rupees?(?![A-Za-z])|"
    r"US\s+Dollars?(?![A-Za-z])|Dollars?(?![A-Za-z])|Euros?(?![A-Za-z])|Re(?![A-Za-z])|"
    r"(?:" + _ISO_ALT + r")(?![A-Za-z]))",
    re.I,
)
_CUR_CODE_RE = re.compile(r"^\s*([A-Z]{3})(?![A-Za-z])")
_CUR_TOKEN_RE = re.compile(
    r"US\$|US\s+\$|[₹$€£₩₽¥฿₦₱₫₪₺₴]|"
    r"(?<![A-Za-z])(?:Rs\.?|Naira(?![A-Za-z])|Rupees?(?![A-Za-z])|US\s+Dollars?(?![A-Za-z])|"
    r"Dollars?(?![A-Za-z])|Euros?(?![A-Za-z])|Re(?![A-Za-z])|(?:" + _ISO_ALT + r"))(?![A-Za-z])|"
    r"(?<![A-Za-z])[mkb](?:" + _ISO_ALT + r")(?![A-Za-z])",
    re.I,
)
_ANY_CUR_RE = _CUR_TOKEN_RE
_CUR_ATTACH = {"₹", "$", "€", "£", "₩", "₽", "¥", "฿", "₦", "₱", "₫", "₪", "₺", "₴", "US$"}
_SAY_SCALE_WORD = (
    r"(?:mn|mns|mm|bn|bns|cr\.?|crs\.?|crores?|lakhs?|lacs?|lac|millions?|billions?|thousands?|k|'000s?|000s?|m|b)"
)
_SCALE_TOKEN_RE = re.compile(r"(?i)" + _SAY_SCALE_WORD)
_ATTACHED_UNIT_TAIL = re.compile(r"(?i)^(?:" + _SAY_SCALE_WORD + r"|per(?:\s+share)?)(?![A-Za-z])")
_UNIT_DUP_PAREN = re.compile(
    r"(?i)^\(\s*(?:US\$|[₹$€£₩₽¥฿₦₱₫₪₺₴]|Rs\.?|INR|USD|EUR|GBP|(?:" + _ISO_ALT + r")|"
    r"Indian\s+Rupee|Rupees?|Dollars?|Euros?)\s*\)\s*"
)
_UNIT_IN_PREFIX = re.compile(
    r"(?i)^in\s+(?=" + _SAY_SCALE_WORD + r"(?![A-Za-z])|per\s+share\b|share\b)"
)
_NON_MONEY_UNIT_HINT_RE = re.compile(
    r"(?i)(?:%|percent|percentage|bps|basis\s+points?|^x$|times|days?|years?|yrs?|months?|hours?|hrs?|minutes?|weeks?|"
    r"\b(?:nos?\.?|number|count|heads?|shops?|stores?|outlets?|branches?|showrooms?|rooms?|hotels?|people|persons?|"
    r"employees?|headcount|customers?|clients?|users?|members?|visitors?|followers?|farmers?|growers?|retailers?|"
    r"dealers?|distributors?|partners?|suppliers?|doctors?|nurses?|teachers?|tutors?|students?|beds?|hospitals?|"
    r"clinics?|towers?|doors?|burners?|vehicles?|cars?|buses?|trucks?|ships?|vessels?|aircraft?|airports?|ports?|"
    r"terminals?|stations?|depots?|warehouses?|godowns?|tanks?|pumps?|rigs?|spindles?|looms?|machines?|devices?|"
    r"connections?|subscribers?|households?|families?|accounts?|reports?|cases?|packs?|pages?|tonnes?|tons?|lt|kg|"
    r"kgs|mt|kt|mmt|tpa|tpd|mw|mwp|gw|kw|kwh|mwh|gwh|gj|liters?|litres?|kl|mld|kld|mmscmd|sq\.?\s*ft\.?|sqft|sqm|"
    r"acres?|hectares?|mg|ml|bbl|barrels?|msf|rank|score|index|manhours?|man\s*hours?|lives|trips?|flights?)\b|/)"
)
_PER_SHARE_METRIC_RE = re.compile(
    r"(?i)(?:\beps\b|\bearnings?\s+per\s+(?:equity\s+)?share\b|"
    r"\bdividend\s+per\s+(?:equity\s+)?share\b|\bbook\s+value\s+per\s+(?:equity\s+)?share\b|"
    r"\bnav\s+per\s+(?:equity\s+)?share\b|\bnet\s+asset\s+value\s+per\s+share\b|"
    r"\bcash\s+earnings?\s+per\s+share\b|\bloss\s+per\s+share\b)"
)


def _currency_tokens(text) -> list[str]:
    return _CUR_TOKEN_RE.findall(str(text or ""))


def _currency_family(tok) -> str:
    t = str(tok or "").strip().lower()
    if not t:
        return ""
    t_nodot = t.rstrip(".")
    compact = t_nodot.replace(" ", "")
    if t_nodot in ("₹", "inr", "rs", "rupee", "rupees", "re") or t_nodot.endswith("inr"):
        return "INR"
    if compact in ("$", "us$", "usd", "dollar", "dollars", "usdollar", "usdollars") or compact.endswith("usd"):
        return "USD"
    if t_nodot in ("€", "eur", "euro", "euros") or t_nodot.endswith("eur"):
        return "EUR"
    if t_nodot in ("£", "gbp") or t_nodot.endswith("gbp"):
        return "GBP"
    if t_nodot in ("¥", "jpy", "yen"):
        return "JPY"
    if t_nodot == "naira":
        return "NGN"
    up = t_nodot.upper()
    return up if up in _ISO_CODES else up


def _currency_families(text) -> set[str]:
    return {_currency_family(t) for t in _currency_tokens(text) if _currency_family(t)}


def _match_currency_at(s: str):
    for rx in (_CUR_SYMBOL_RE, _CUR_WORD_RE, _CUR_CODE_RE):
        m = rx.match(s)
        if m:
            tok = m.group(1).strip()
            if rx is _CUR_CODE_RE and tok not in _ISO_CODES:
                return None
            return (tok, m.end())
    return None


def _currency_token(value) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    got = _match_currency_at(s)
    if got and (got[1] == len(s) or s[got[1]:].lstrip().startswith("(")):
        return got[0]
    return ""


def _cur_attaches(cur: str) -> bool:
    return cur in _CUR_ATTACH or (cur.endswith("$") and len(cur) <= 4)


def _clean_unit_text(s: str) -> str:
    s = " ".join(str(s or "").split())
    if not s:
        return ""
    s = _UNIT_DUP_PAREN.sub("", s).strip()
    s = _UNIT_IN_PREFIX.sub("", s).strip()
    if re.match(r"(?i)^/\s*", s):
        s = "/" + s.split("/", 1)[1].strip()
    if s.lower() in ("per share", "per-share"):
        s = "per share"
    return " ".join(s.split())


def _split_unit_currency(unit_raw) -> tuple[str, str, bool]:
    """Return (unit_without_currency, currency_extracted, compound_unit_kept_whole)."""
    s = " ".join(str(unit_raw or "").split())
    if not s:
        return ("", "", False)
    lead = re.match(r"(?i)^in\s+", s)
    probe = s[lead.end():] if lead else s
    got = _match_currency_at(probe)
    if got:
        cur, end = got
        rest = probe[end:]
        rest_clean = _clean_unit_text(rest)
        if not rest_clean:
            return ("", cur, False)
        if re.match(r"(?i)^(?:per\s*(?:equity\s+)?share|/\s*(?:equity\s+)?share)(?![A-Za-z])", rest_clean):
            return (rest_clean, cur, False)
        if _currency_tokens(rest):
            return (s, "", True)
        if "/" in rest_clean or re.search(r"(?i)\bper\b", rest_clean):
            return (s, "", True)
        r0 = rest.lstrip()
        if rest[0].isspace() or r0.startswith("(") or _ATTACHED_UNIT_TAIL.match(r0):
            return (rest_clean, cur, False)
        return (s, "", True)
    if _currency_tokens(s):
        return (s, "", True)
    return (_clean_unit_text(s), "", False)


def _amount_is_number(amount: str) -> bool:
    s = str(amount or "").strip()
    if not s or not re.search(r"\d", s):
        return False
    t = _CUR_TOKEN_RE.sub("", s)
    t = re.sub(r"(?i)^\s*(?:c\.?|approx\.?|~)\s*(?=\d)", "", t)
    t = re.sub(
        r"(?i)(?<![a-z])(?:thousand|thousands|million|millions|mn|mm|bn|billion|billions|crore|crores|cr\.?|crs\.?|"
        r"lakhs?|lacs?|lac|l|percent|percentage|bps|no\.?|k|m|b)(?![a-z])",
        "", t,
    )
    t = re.sub(r"(?i)\b(?:to|and)\b", "", t)
    t = re.sub(r"[%+\-–—~<>()\[\]\s.,'’/*#?]", "", t)
    return bool(t) and t.isdigit()


def _amount_has_unit_token(amount: str) -> bool:
    s = str(amount or "").strip()
    if not s:
        return False
    if re.search(r"(?:%|[A-Za-z]|/)\s*$", s):
        return True
    return bool(re.search(r"[A-Za-z]", s))


def _looks_per_share(metric: str, unit_raw: str) -> bool:
    m = str(metric or "")
    if "face value" in m.lower():
        return False
    if _PER_SHARE_METRIC_RE.search(m):
        return True
    u = str(unit_raw or "").lower()
    return bool("per share" in u or "per equity share" in u or re.search(r"/\s*(?:equity\s+)?share\b", u))


def _has_scale_word(text: str) -> bool:
    return bool(_SCALE_TOKEN_RE.search(str(text or "")))


def _strip_scale_words(text: str) -> str:
    s = re.sub(r"(?i)(?<![A-Za-z])" + _SAY_SCALE_WORD + r"(?![A-Za-z])", " ", str(text or ""))
    s = re.sub(r"(?i)^\s*in\s+", "", s)
    return _clean_unit_text(" ".join(s.split()))


def _append_unit(body: str, unit: str) -> str:
    b = body.rstrip()
    u = " ".join(str(unit or "").split())
    if not u:
        return b
    low_u = u.lower()
    if b.lower().endswith(low_u) and (re.search(r"[A-Za-z%]", u) or u.startswith("/")):
        before = b[-len(u) - 1:-len(u)] if len(b) > len(u) else ""
        if not before or not re.match(r"[A-Za-z]", before):
            return b
    if u == "%" or low_u == "x":
        if b.lower().endswith(low_u):
            return b
        if low_u == "x" and not re.search(r"(?:\d|\))\s*$", b):
            return b + " " + u
        return b + u
    if u.startswith("/"):
        return b + u
    while True:
        parts = u.split()
        if not parts:
            return b
        bparts = b.split()
        first = parts[0]
        if bparts:
            last = bparts[-1]
            if first.lower() == last.lower():
                u = " ".join(parts[1:])
                if not u:
                    return b
                continue
            if len(first) <= 2 and re.search(r"(?i)" + re.escape(first) + r"$", last):
                u = " ".join(parts[1:])
                if not u:
                    return b
                continue
        break
    if u == "%" or u.lower() == "x":
        return b if b.lower().endswith(u.lower()) else b + u
    if u.startswith("/"):
        return b + u
    return b + " " + u


# Stored in the unit field, but they only name the kind of value (a date, a rank); they are not units.
_UNIT_LABEL_RE = re.compile(
    r"(?i)count|date|time|year|quarter|ratio|position|rank|ranking|section|cin|multiple|x \(multiple\)|"
    r"date[- ]time|date and time|time of day|star rating|mm:ss"
)


def _append_qualified_unit(amount: str, unit_raw: str) -> str:
    """Keep the stored unit of a worded amount ("almost 200" + "mn") unless the amount already prints it."""
    unit = " ".join(unit_raw.split())
    if not unit or not re.search(r"\d", amount) or _UNIT_LABEL_RE.fullmatch(unit):
        return amount
    if _currency_families(unit):
        if re.search(r"\d[\d.,]*\s*(?:/|per\b|[A-Za-z])", amount):
            return amount
        unit = _split_unit_currency(unit)[0]
        if not unit:
            return amount
    if unit.lower() == "percentage":
        return amount if "%" in amount else amount + " " + unit
    pattern = re.escape(unit)
    if unit[0].isalnum():
        pattern = r"(?<![A-Za-z])" + pattern
    if unit[-1].isalnum():
        pattern = pattern + r"(?![A-Za-z0-9])"
    if re.search(pattern, amount, re.IGNORECASE):
        return amount
    return _append_unit(amount, unit)


def _say_non_numeric(amount: str, unit_raw: str, currency_raw: str, qualified: bool = True) -> str:
    stored = _currency_families(amount) | _currency_families(unit_raw) | _currency_families(currency_raw)
    need = stored - _currency_families(amount)
    if not need:
        return _append_qualified_unit(amount, unit_raw) if qualified else amount
    out = amount
    if unit_raw and (_currency_families(unit_raw) & need):
        out = out + " " + unit_raw
        need = stored - _currency_families(out)
    if need:
        tok = _currency_token(currency_raw)
        if tok and _currency_family(tok) in need:
            out = out + " " + tok
            need = stored - _currency_families(out)
    if need:
        for tok in _currency_tokens(currency_raw) + _currency_tokens(unit_raw):
            fam = _currency_family(tok)
            if fam in need:
                out = out + " " + tok
                need = stored - _currency_families(out)
                if not need:
                    break
    if unit_raw and unit_raw.lower() not in out.lower():
        out = out + " " + unit_raw
    return " ".join(out.split())


def _say_for_fact(f: dict, measure_kind: str = "") -> str:
    """Join only what is stored for this figure: amount, unit and currency.

    No sign is added, no currency is dropped, and nothing is inferred from the kind of measure.
    Missing currency/unit are stated with fixed notes.
    """
    amount = str(f.get("amount") if f.get("amount") is not None else "").strip()
    metric = str(f.get("metric") or "").strip()
    unit_raw = str(f.get("unit") or "").strip()
    currency_raw = str(f.get("currency") or "").strip()
    if not amount:
        return _say_non_numeric(metric, unit_raw, currency_raw, qualified=False)
    if not _amount_is_number(amount):
        return _say_non_numeric(amount, unit_raw, currency_raw)

    unit_display, cur_unit, compound = _split_unit_currency(unit_raw)
    per_share_scale_note = False
    if _looks_per_share(metric, unit_raw):
        if compound and _has_scale_word(unit_raw):
            probe = unit_raw
            got = _match_currency_at(probe)
            if got:
                cur, end = got
                rest = _strip_scale_words(probe[end:])
                compound = False
                cur_unit = cur
                unit_display = rest
            else:
                compound = False
                unit_display = _strip_scale_words(unit_raw)
            per_share_scale_note = True
        elif _has_scale_word(unit_display):
            unit_display = _strip_scale_words(unit_display)
            per_share_scale_note = True

    amount_fams = _currency_families(amount)
    unit_fams = _currency_families(unit_raw)
    field_fams = _currency_families(currency_raw)
    field_tok = _currency_token(currency_raw)

    if compound:
        suffix = " ".join(unit_raw.split())
        prefix = ""
    else:
        suffix = unit_display
        if field_tok:
            prefix = field_tok
        elif cur_unit:
            prefix = cur_unit
        else:
            prefix = ""
        if prefix and _currency_families(prefix) <= amount_fams:
            prefix = ""

    body = amount
    if prefix:
        body = (prefix + amount) if _cur_attaches(prefix) else (prefix + " " + amount)
    body = _append_unit(body, suffix)

    stored_fams = amount_fams | unit_fams | field_fams
    missing = stored_fams - _currency_families(body)
    if missing:
        for src in (currency_raw, unit_raw, amount):
            for tok in _currency_tokens(src):
                fam = _currency_family(tok)
                if fam in missing:
                    body = tok + " " + body
                    missing.discard(fam)

    notes = []
    if per_share_scale_note:
        notes.append("(scale of the table heading not applied)")
    elif not unit_raw and not _amount_has_unit_token(amount):
        notes.append("(unit not stored)")
    if not stored_fams and unit_raw and not _NON_MONEY_UNIT_HINT_RE.search(unit_display or unit_raw):
        notes.append("(currency not stored)")
    if notes:
        body = body + " " + " ".join(notes)
    return body


def _fact_out(
    f: dict,
    page_text: str = "",
    presentation_period: str | None = None,
    always_presentation: bool = False,
    year_end: int | None = None,
    heading: str = "",
) -> dict:
    out = {}
    fid = f.get("fact_id", f.get("id"))
    if fid is not None:
        out["fact_id"] = fid
    for k in ("metric", "amount", "entity", "series", "region", "qualifiers", "measure_id"):
        v = f.get(k)
        if v not in (None, "", "INR"):
            out[k] = str(v).strip()
    unit_raw = str(f.get("unit") or "").strip()
    currency_raw = str(f.get("currency") or "").strip()
    if currency_raw:
        out["currency"] = currency_raw
    if unit_raw:
        out["unit"] = unit_raw
    else:
        # Round 2: the figure keeps only unit: null; unit words are stated once per slide by the caller.
        out["unit"] = None
    raw_p = str(f.get("period") or "").strip()
    pe = str(f.get("period_end") or "").strip()[:10]
    pr = str(f.get("period_reason") or "").strip()
    pt = str(f.get("period_type") or "").strip()
    psrc = str(f.get("period_source") or "").strip()
    out.update(st.format_cautious_period(f, year_end, balance_on_date=_balance_on_date(f)))
    out["period_source"] = psrc if psrc else "not stated"
    if pr:
        out["period_reason"] = pr
    bv = str(f.get("basis_value") or "").strip()
    bs = str(f.get("basis_source") or "").strip()
    if bv and (not bs.startswith("unsettled:")):
        out["basis"] = bv
        if bs == "matched to filing":
            out["basis_source"] = bs
    else:
        out["basis"] = "not confirmed"
        if bs:
            out["basis_source"] = bs
    scope, part, skind = _scope_text(f)
    out["scope"] = scope
    if part:
        out["part"] = part
    if skind:
        out["scope_kind"] = skind
    sr = str(f.get("scope_reason") or "").strip()
    if sr:
        out["scope_reason"] = sr
    nv = str(f.get("nature") or "").strip()
    out["nature"] = nv if nv else "not confirmed"
    from reality_engine.scripts.deck_second_order import measures as _measures

    out["measure_kind"] = _measures.classify_measure_kind(
        f.get("metric"),
        unit_raw=f.get("unit") or "",
        currency_raw=f.get("currency") or "",
        figure_kind=f.get("figure_kind") or "",
        amount_raw=f.get("amount") or "",
        measure_id=f.get("measure_id") or "",
    )
    out["say"] = _say_for_fact(f)
    out.update(_trust_fields(f))
    if presentation_period and (always_presentation or presentation_period != out.get("period")):
        out["presentation_period"] = presentation_period
    return out


def _settled_basis_value(f: dict) -> str:
    bv = str(f.get("basis_value") or "").strip()
    bs = str(f.get("basis_source") or "")
    if bv and not bs.startswith("unsettled:") and str(f.get("basis_status") or "").strip().lower() != "unsettled":
        return bv
    return ""


def _presentation_headings(con, sha: str) -> dict:
    headings = {}
    deck = con.execute("SELECT id FROM deck WHERE sha256=?", (sha,)).fetchone()
    if deck:
        for r in con.execute(
            "SELECT page,heading,slide_heading FROM page WHERE deck_id=? ORDER BY page", (deck[0],)
        ).fetchall():
            headings[int(r[0])] = str(r[1] or r[2] or "")
    return headings
















_BASIS_WORDS = {"standalone", "consolidated", "adjusted", "reported", "restated",
                "provisional", "audited", "unaudited"}


def _basis_words(*texts) -> set:
    toks = set(st.norm(" ".join(str(t or "") for t in texts)).split())
    return toks & _BASIS_WORDS
















def read_slides(
    sha256: str,
    slides: list[int] | int,
    as_of=None,
    period: str | None = None,
    basis: str | None = None,
    part=None,
    db=None,
    identity_db=None,
    text_from: int | None = None,
    fact_from: int | None = None,
    compact: bool = False,
    words: list[str] | None = None,
    text_max_chars: int | None = None,
    basis_db=None,
    nature: str | list[str] | None = None,
) -> dict:
    natures = _clean_nature(nature)
    if not isinstance(sha256, str) or not sha256.strip():
        return _fit({"found": False, "invalid_input": True, "message": "not found: sha256 must be a presentation hash"})
    if not _valid_hex_id(sha256):
        return _fit(
            {
                "found": False,
                "invalid_input": True,
                "message": "sha256 must be a hex id of 8 to 64 characters",
            }
        )
    if isinstance(slides, int):
        slides = [slides]
    if not isinstance(slides, list) or not slides:
        return _fit(
            {
                "found": False,
                "invalid_input": True,
                "message": "not found: pass slides[] as a non-empty list of slide numbers",
            }
        )
    try:
        raw_want = [int(x) for x in slides]
    except (TypeError, ValueError):
        return _fit({"found": False, "invalid_input": True, "message": "slides[] must be slide numbers"})
    want, seen_want, dupes = ([], set(), [])
    for n in raw_want:
        if n in seen_want:
            if n not in dupes:
                dupes.append(n)
            continue
        seen_want.add(n)
        want.append(n)
    pref = sha256.strip().lower()
    con, path = st.connect(db)
    try:
        cut = st.cutoff(as_of)
        cat = st.catalog(con, path, identity_db)
        rows = con.execute(
            "SELECT id,sha256,isin,company_name,symbol,known_at,title,quarter,quarter_certain "
            "FROM deck WHERE lower(sha256) LIKE ?",
            (pref + "%",),
        ).fetchall()
        eligible_rows = [r for r in rows if st.known_le(r["known_at"], cut)]
        if not eligible_rows:
            if rows:
                return _fit(
                    {"found": False, "message": "not found: presentation is known after as_of", **st.identity_note(cat)}
                )
            return _fit(
                {
                    "found": False,
                    "message": f"not found: no presentation with sha256 starting {sha256!r}",
                    **st.identity_note(cat),
                }
            )
        if len(eligible_rows) > 1:
            cands = [{"sha256": r["sha256"], "date": str(r["known_at"] or "")[:10]} for r in eligible_rows]
            out = {
                "found": False,
                "ambiguous": True,
                "message": "presentation not unique: use a longer sha256 prefix",
                "candidates": cands[:8],
                "candidates_total": len(cands),
                "candidates_shown": min(8, len(cands)),
                **st.identity_note(cat),
            }
            if len(cands) > 8:
                out["candidates_truncated"] = _trunc(8, len(cands), "pass a longer sha256 prefix")
            return _fit(out)
        d = dict(eligible_rows[0])
        d["date"] = str(d["known_at"] or "")[:10]
        d["period"] = st.report_period(con, d)
        ye = st.year_end_month(con, [d.get("isin")]) if d.get("isin") else None
        pm = _period_meta(ye)
        scache: dict = {}
        rev_ctx = st.revision_context(con, d["sha256"], cut, scache)
        rev_fact_changes = _revision_fact_changes(rev_ctx)
        deck_conflicts = st.same_deck_conflicts(con, d["sha256"], ye, scache)
        conf_map = st.conflicts_for_fact(deck_conflicts)
        target = st.period_spec(period, ye) if period and str(period).strip() else None
        day = cut.date().isoformat() if cut else None
        view = None
        for e in cat["entries"].values():
            if str(d["isin"] or "").upper() in {str(x).upper() for x in e["all_isins"]}:
                view, _al = st._entry_view(e, day, cat.get("owners", {}))
                break
        name = view["company_name"] if view else d.get("company_name") or d.get("symbol") or d.get("isin") or ""
        symbol = view["symbol"] if view else d.get("symbol") or ""
        found, missing, no_period, nearest = ([], [], [], [])
        unconfirmed, unfiltered, hint_count = [], [], 0
        selected_leads: list[tuple] = []
        unread_slides, refused_slides, partly_read = ([], [], [])
        nearest_total = 0
        offset = 0
        if text_from not in (None, ""):
            try:
                offset = max(0, int(text_from))
            except (TypeError, ValueError):
                return _fit({"found": False, "invalid_input": True, "message": "text_from must be a character offset"})
        fstart = 0
        if fact_from not in (None, ""):
            try:
                fstart = max(0, int(fact_from))
            except (TypeError, ValueError):
                return _fit(
                    {"found": False, "invalid_input": True, "message": "fact_from must be a non-negative fact index"}
                )
        basis_overlay: dict = {}
        pres_headings: dict | None = None
        if basis_db:
            from reality_engine.scripts.deck_second_order import calculate_tool as _ct

            as_of_s = cut.isoformat(timespec="seconds") if isinstance(cut, dt.datetime) else (str(as_of) if as_of else None)
            basis_overlay = _ct._load_basis_overlay(basis_db, as_of_s)
        for no in want:
            r = _slide_page(con, d["id"], no)
            if not r:
                missing.append(no)
                continue
            heading = r["heading"] or r["slide_heading"] or ""
            full = _page_facts_full(con, d["sha256"], no)
            if basis_overlay:
                from reality_engine.scripts.deck_second_order import calculate_tool as _ct

                overlaid = []
                for f in full:
                    if not str(f.get("basis_value") or "").strip():
                        ov = _ct._overlay_for_fact(basis_overlay, int(f.get("fact_id")), d["sha256"], no) \
                            if f.get("fact_id") is not None else None
                        if ov:
                            f = {**f, "basis_value": ov["basis_value"], "basis_source": "matched to filing",
                                 "basis_status": "settled"}
                    overlaid.append(f)
                full = overlaid
            text = st.decode(r["text"])
            state = _slide_state(r["source"], r["check_note"])
            if state == "unread":
                unread_slides.append({"slide": no, "source": r["source"]})
            elif state == "refused":
                refused_slides.append({"slide": no, "reason": str(r["check_note"] or "")[:120]})
            if target or basis or part or natures:
                ok = [f for f in full if _fact_ok(f, target, basis, part, heading, ye, natures)]
                if full:
                    unfiltered.append({"sha256": d["sha256"], "slide": no, "rows": len(full)})
                if target or basis or part:
                    for f in full:
                        if not _nature_match(f, natures):
                            continue
                        hints = st.matching_hints(f, target, basis, part, ye)
                        if hints:
                            selected_leads.append((f, hints, d, no, heading, text))
                if target and not any(_fact_period_ok(f, target, ye) for f in full):
                    no_period.append(no)
                    if state == "read":
                        partly_read.append({"slide": no, "reason": "read but no facts of the requested period"})
                    continue
                if not ok:
                    if basis or part or natures:
                        for f in full:
                            if target and (not _fact_period_ok(f, target, ye)):
                                continue
                            marks = {}
                            if basis and (not st.basis_match(f, basis)):
                                marks["another_basis"] = str(f.get("basis_value") or "not confirmed")
                            if part and (not st.part_match(f, part, heading)):
                                marks["another_part"] = str(
                                    f.get("scope_name") or f.get("entity") or f.get("scope_value") or "not confirmed"
                                )
                            if natures and (not _nature_match(f, natures)):
                                marks["another_nature"] = str(f.get("nature") or "not confirmed")
                            if marks and not st.matching_hints(f, target, basis, part, ye):
                                if len(nearest) < 5:
                                    item = _fact_out(
                                        f, page_text=text, presentation_period=d["period"],
                                        always_presentation=True, year_end=ye, heading=heading,
                                    )
                                    if item.get("unit") is None:
                                        item["_unit_words_pending"] = _unit_words_on_slide(heading, text, f.get("region"))
                                    item = {
                                        "sha256": d["sha256"],
                                        "slide": no,
                                        "date": d["date"],
                                        **item,
                                    }
                                    item.update(marks)
                                    nearest.append(item)
                                else:
                                    nearest_total += 1
                    if state == "read":
                        partly_read.append(
                            {"slide": no, "reason": "read but no facts matched the requested period/basis/part"
                             + ("/nature" if natures else "")}
                        )
                    continue
                chosen = ok
            else:
                chosen = full
            facts = []
            for f in chosen:
                item = _fact_out(f, page_text=text, presentation_period=d["period"], year_end=ye, heading=heading)
                fid = item.get("fact_id")
                says = []
                if fid is not None:
                    try:
                        rev_change = rev_fact_changes.get(int(fid))
                    except (TypeError, ValueError):
                        rev_change = None
                    if rev_change:
                        item["revision_note"] = rev_change.get("note") or ""
                        says.append(_revision_say(rev_change))
                    cl = conf_map.get(int(fid))
                    if cl:
                        _conflict_attach(item, cl)
                        says.append(_conflict_say(cl, str(d.get("date") or "")))
                if says:
                    item["say"] = "; ".join(says)
                facts.append(item)
            facts.sort(key=lambda x: (1 if x.get("chart_read") else 0, 0 if x.get("printed_sure", True) else 1))
            facts_total = len(facts)
            if compact and words:
                clean_words = [str(w) for w in words if str(w).strip()]
                if clean_words:
                    scored = []
                    for fact in facts:
                        hay = " ".join(
                            str(fact.get(k) or "")
                            for k in ("metric", "amount", "unit", "entity", "series", "region", "qualifiers", "scope", "part")
                        )
                        scored.append((len(_matched(clean_words, hay)), fact))
                    if any(n for n, _ in scored):
                        scored.sort(key=lambda kv: -kv[0])
                        facts = [fact for n, fact in scored if n]
            facts = facts[fstart:] if fstart else facts
            show_text = text[offset:] if offset else text
            if compact and len(facts) > 6:
                facts = facts[:6]
            facts_shown = len(facts)
            slide_out = {
                "slide": no,
                "heading": heading,
                "read": st.page_source_read(r["source"]),
                "text": show_text,
                "facts": facts,
                "facts_total": facts_total,
                "facts_shown": facts_shown,
            }
            if not compact:
                slide_out = {
                    "sha256": d["sha256"],
                    **slide_out,
                    "date": d["date"],
                    "period": d["period"],
                }
            if facts_shown < facts_total:
                slide_out["facts_truncated"] = {
                    "shown": facts_shown,
                    "total": facts_total,
                    "remaining": facts_total - facts_shown,
                    "how": f"call read_slides with sha256={d['sha256']} slides=[{no}] "
                    f"without compact/words, or fact_from={fstart}",
                }
            text_limit = text_max_chars if text_max_chars is not None else (800 if compact else None)
            if text_limit is not None:
                try:
                    text_limit = max(0, int(text_limit))
                except (TypeError, ValueError):
                    return _fit({"found": False, "invalid_input": True,
                                 "message": "text_max_chars must be a non-negative integer"})
                cur_text = slide_out["text"]
                if len(cur_text) > text_limit:
                    slide_out["text"] = cur_text[:text_limit]
                    slide_out["text_truncated"] = True
                    slide_out["text_next_from"] = offset + text_limit
                    slide_out["text_total_chars"] = len(text)
                    slide_out["text_how"] = (
                        f"call read_slides with sha256={d['sha256']} slides=[{no}] text_from={offset + text_limit}"
                    )
            if compact:
                slimmed = []
                for fact in slide_out["facts"]:
                    slim = {
                        k: v for k, v in fact.items()
                        if (v not in (None, "") or k == "unit")
                        and not (k == "printed_sure" and v is True)
                        and not (k == "uncertainty" and v == "")
                    }
                    slimmed.append(slim)
                slide_out["facts"] = slimmed
            if fstart:
                slide_out["facts_from"] = fstart
            if offset:
                slide_out["text_from"] = offset
                slide_out["text_total_chars"] = len(text)
            if state == "unread":
                slide_out["read_state"] = "unread (small model only, not read by strong reader)"
            elif state == "refused":
                slide_out["read_state"] = "refused: " + str(r["check_note"] or "")[:120]
            if any(f.get("unit") is None for f in slide_out["facts"]):
                unit_words = _unit_words_on_slide(
                    heading, text,
                    " ".join(str(f.get("region") or "") for f in slide_out["facts"] if f.get("unit") is None),
                )
                if unit_words:
                    slide_out["unit_words_on_slide"] = unit_words
            returned_ids = {int(f.get("fact_id")) for f in slide_out["facts"] if f.get("fact_id") is not None}
            if any(not _settled_basis_value(raw) for raw in chosen
                   if raw.get("fact_id") is None or int(raw.get("fact_id")) in returned_ids):
                if pres_headings is None:
                    pres_headings = _presentation_headings(con, d["sha256"])
                heading_words = _basis_words(" ".join(pres_headings.values()))
                if "standalone" in heading_words and "consolidated" in heading_words:
                    slide_out["both_bases_in_presentation"] = True
            found.append(slide_out)
        selected_leads.sort(key=lambda lead: _lead_rank(lead[1]))
        hint_count = len(selected_leads)
        for lf, lhints, lmeta, lpage, lheading, ltext in selected_leads[fstart : fstart + 30]:
            unconfirmed.append(_unconfirmed(lf, lhints, lmeta, lpage, lheading, ltext, ye))
        _settle_unit_words(unconfirmed)
        _settle_unit_words(nearest)
        out = {
            "found": bool(found),
            "sha256": d["sha256"],
            "date": d["date"],
            "period": d["period"],
            "company": name,
            "symbol": symbol,
            "isin": d.get("isin") or "",
            "slides": found,
        }
        if d.get("quarter_certain") == "no":
            out["period_certain"] = False
        elif d.get("quarter_certain") == "yes":
            out["period_certain"] = True
        if pm:
            out.update(pm)
        out.update(st.identity_note(cat))
        detail_changes, detail_seen = [], set()
        for s in found:
            for item in s.get("facts") or []:
                fid = item.get("fact_id")
                if fid is None:
                    continue
                try:
                    c = rev_fact_changes.get(int(fid))
                except (TypeError, ValueError):
                    c = None
                if c and id(c) not in detail_seen:
                    detail_seen.add(id(c))
                    detail_changes.append(c)
        out.update(_revision_public(rev_ctx, detail_changes=detail_changes))
        if len(rev_ctx.get("revision_group") or []) >= 2:
            out["revision"] = True
        ref_clusters, ref_seen = [], set()
        for s in found:
            for item in s.get("facts") or []:
                fid = item.get("fact_id")
                if fid is None:
                    continue
                try:
                    cl = conf_map.get(int(fid))
                except (TypeError, ValueError):
                    cl = None
                if cl and id(cl) not in ref_seen:
                    ref_seen.add(id(cl))
                    ref_clusters.append(cl)
        if ref_clusters:
            out["conflict"] = True
            out["conflicts"] = ref_clusters
            out["conflicts_total"] = len(ref_clusters)
            out["conflict_notes"] = [c.get("note") or "" for c in ref_clusters]
            out["cautious"] = True
        if dupes:
            out["duplicate_slides_removed"] = dupes
        if unread_slides:
            out["unread_slides"] = unread_slides
            out["unread_slides_total"] = len(unread_slides)
        if refused_slides:
            out["refused_slides"] = refused_slides
            out["refused_slides_total"] = len(refused_slides)
        if partly_read:
            out["partly_read_slides"] = partly_read
        if missing:
            out["missing"] = missing
        if no_period:
            out["no_period_slide"] = no_period
        if nearest:
            out["nearest"] = nearest
            if nearest_total:
                out["nearest_truncated"] = {
                    "shown": len(nearest),
                    "remaining": nearest_total,
                    "how": "narrow basis/part or read one slide at a time",
                }
        if not found:
            cov = _coverage_text(
                [{"sha256": d["sha256"][:8], "slide": x["slide"]} for x in unread_slides],
                [{"sha256": d["sha256"][:8], "slide": x["slide"]} for x in refused_slides],
                len(unread_slides),
                len(refused_slides),
            )
            if partly_read and not (unread_slides or refused_slides):
                cov += f"coverage before no facts: {len(partly_read)} read slide(s) yielded no fact for the filters. "
            tlabel = target.get("label") if isinstance(target, dict) else period
            if nearest:
                near_marks = (
                    "another_basis, another_part or another_nature"
                    if natures
                    else "another_basis or another_part"
                )
                out["message"] = (
                    "not found: "
                    + cov
                    + "no fact matched the requested period/basis/part"
                    + ("/nature" if natures else "")
                    + f"; nearest are marked {near_marks}"
                )
            elif no_period:
                out["message"] = "not found: " + cov + f"no slide carries facts of period {tlabel}"
            elif missing:
                out["message"] = "not found: " + cov + f"presentation has no slides {missing}"
            else:
                out["message"] = "not found: " + cov + "no slide matched the requested filters"
        if natures:
            out["nature_filter"] = natures
        if target or basis or part or natures:
            flabel = "period, basis, part and nature" if natures else "period, basis and part"
            _add_alternatives(out, unconfirmed, hint_count, unfiltered, fstart, flabel)
        return _fit(out)
    finally:
        con.close()


def _issuer_short_names(db, identity_db, as_of) -> dict | None:
    if not identity_db:
        return None
    con, path = None, None
    try:
        con, path = st.connect(db)
        cat = st.catalog(con, path, identity_db)
        day = None
        try:
            cut = st.cutoff(as_of)
            day = cut.date().isoformat() if cut else None
        except Exception:
            day = None
        out: dict[str, list] = {}
        for e in cat["entries"].values():
            try:
                view, _al = st._entry_view(e, day, cat.get("owners", {}))
            except Exception:
                continue
            names = [str(x) for x in (view.get("short_names") or []) if str(x).strip()]
            if not names:
                continue
            for isin in e.get("all_isins", ()):
                if isin and str(isin).strip():
                    out[str(isin).strip().upper()] = names
        return out or None
    except Exception:
        return None
    finally:
        if con is not None:
            con.close()


def calculate(op, inputs, as_of=None, db=None, basis_db=None, fx_rates=None, identity_db=None,
              across_companies=False, revised_filing=False, progress=False) -> dict:
    """Fifth tool: deterministic scope-checked calculation over read slide facts.

    Ops include `margin_delta` with exactly 4 inputs `[a_num, a_den, b_num, b_den]`,
    returning the margin difference in percentage points with both legs explicit
    (`leg_a`/`leg_b`); every reply is `"cautious"` or `"refused"` (never `"sure"`), with
    both legs kept as raw evidence and all stored-field differences in `differences`.
    `across_companies=True`: `delta`, `ratio` or `sum` between two companies, when the question asks for it.
    `progress=True`: a later or earlier actual against a target whose period has not ended (guidance ops); flagged.
    `revised_filing=True`: `delta` of one figure between a filing and its revision (earlier first).
    An input may carry `range_point` ("low", "high" or "midpoint") when the question asks for it.
    See `calculate_tool.calculate`.
    """
    from reality_engine.scripts.deck_second_order import calculate_tool

    db_path = db if db is not None else st.store_path()
    as_of_s = as_of.isoformat(timespec="seconds") if isinstance(as_of, dt.datetime) else (
        as_of.date().isoformat() if isinstance(as_of, dt.date) else as_of)
    shorts = _issuer_short_names(db_path, identity_db, as_of_s)
    return calculate_tool.calculate(
        db_path, op, inputs, str(as_of_s) if as_of_s else None,
        basis_db=basis_db, fx_rates=fx_rates, issuer_short_names=shorts,
        across_companies=across_companies, revised_filing=revised_filing, progress=progress,
    )


def track_targets(
    company: str,
    words=None,
    date_from: str | None = None,
    date_to: str | None = None,
    as_of=None,
    db=None,
    identity_db=None,
    limit: int = 8,
    offset: int = 0,
) -> dict:
    """Sixth tool: track stated targets and forward-looking disclosures across decks."""
    from reality_engine.scripts import deck_targets_track

    return deck_targets_track.track_targets(
        company=company,
        words=words,
        date_from=date_from,
        date_to=date_to,
        as_of=as_of,
        db=db,
        identity_db=identity_db,
        limit=limit,
        offset=offset,
    )


def dispatch(tool: str, args: dict, db=None) -> dict:
    db = db or args.get("db")  # a named store is never swapped for the default one
    ident = args.get("identity_db", args.get("identity", args.get("identity_path", args.get("identity_database"))))
    if tool == "retrieve":
        from reality_engine.scripts.deck_second_order.retrieve import retrieve

        return retrieve(args.get("question"), args.get("as_of"), db=db, identity_db=ident)
    if tool == "find_company":
        return find_company(
            args.get("text"),
            args.get("as_of"),
            db=db,
            identity_db=ident,
            offset=args.get("offset", 0),
            limit=args.get("limit", 8),
        )
    if tool == "list_slides":
        return list_slides(
            args.get("company"),
            args.get("presentation"),
            args.get("period"),
            args.get("from", args.get("from_date")),
            args.get("to", args.get("to_date")),
            args.get("as_of"),
            db=db,
            identity_db=ident,
            slide_from=args.get("slide_from", args.get("offset")),
        )
    if tool == "search_slides":
        return search_slides(
            args.get("company"),
            args.get("words"),
            args.get("period"),
            args.get("from", args.get("from_date")),
            args.get("to", args.get("to_date")),
            args.get("as_of"),
            args.get("limit", 6),
            args.get("basis"),
            args.get("part", args.get("segment")),
            db=db,
            identity_db=ident,
            offset=args.get("offset", 0),
            presentation_offset=args.get("presentation_offset", 0),
            nature=args.get("nature"),
        )
    if tool == "read_slides":
        return read_slides(
            args.get("sha256"),
            args.get("slides"),
            args.get("as_of"),
            args.get("period"),
            args.get("basis"),
            args.get("part", args.get("segment")),
            db=db,
            identity_db=ident,
            text_from=args.get("text_from"),
            fact_from=args.get("fact_from"),
            compact=bool(args.get("compact")),
            words=args.get("words"),
            text_max_chars=args.get("text_max_chars"),
            basis_db=args.get("basis_db"),
            nature=args.get("nature"),
        )
    if tool == "track_targets":
        return track_targets(
            args.get("company"),
            args.get("words"),
            args.get("from", args.get("from_date")),
            args.get("to", args.get("to_date")),
            args.get("as_of"),
            db=db,
            identity_db=ident,
            limit=args.get("limit", 8),
            offset=args.get("offset", 0),
        )
    if tool == "calculate":
        return calculate(
            args.get("op"),
            args.get("inputs"),
            args.get("as_of"),
            db=db,
            basis_db=args.get("basis_db"),
            fx_rates=args.get("fx_rates", args.get("fx")),
            identity_db=ident,
            across_companies=args.get("across_companies", False),
            revised_filing=args.get("revised_filing", False),
            progress=args.get("progress", False),
        )
    return {"found": False, "message": f"unknown tool {tool!r}; use one of {', '.join(TOOLS)}"}


def _append_trace(trace_log, question_id, tool_name, elapsed_ms, output_bytes, args_summary) -> None:
    if not trace_log:
        return
    try:
        parent = os.path.dirname(os.path.abspath(trace_log))
        os.makedirs(parent, exist_ok=True)
        rec = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "question_id": question_id,
            "tool": tool_name,
            "elapsed_ms": round(elapsed_ms, 2),
            "output_bytes": output_bytes,
            "est_tokens": max(1, round(output_bytes / 4.0)),
            "args": args_summary,
        }
        with open(trace_log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    trace_log = os.environ.get("DECK_ASK_TRACE_LOG") or None
    question_id = os.environ.get("DECK_ASK_QUESTION_ID") or None
    pos: list[str] = []
    i = 0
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
            pos.append(a)
            i += 1
    if not pos or pos[0] not in TOOLS:
        print(
            json.dumps(
                {
                    "error": f"usage: python -m reality_engine.scripts.deck_ask TOOL '{{json}}' "
                    f"[- | @file] [--trace-log PATH --question-id QID] ; TOOLS: {', '.join(TOOLS)}"
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    tool_name = pos[0]
    t0 = time.perf_counter()
    try:
        raw = pos[1] if len(pos) > 1 else "{}"
        if str(raw).strip() == "-":
            buffer = getattr(sys.stdin, "buffer", None)
            if buffer is not None:
                raw_text = buffer.read().decode("utf-8-sig")
            else:
                raw_text = sys.stdin.read()
        elif str(raw).strip().startswith("@"):
            with open(str(raw).strip()[1:], encoding="utf-8-sig") as fh:
                raw_text = fh.read()
        else:
            raw_text = raw
        args = json.loads(raw_text if str(raw_text).strip() else "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        out = dispatch(tool_name, args, db=args.get("db"))
        summary = {k: (str(v)[:12] if k in ("sha256", "db", "basis_db") and v else v)
                   for k, v in args.items() if k not in ("inputs",)}
        if isinstance(args.get("inputs"), list):
            summary["n_inputs"] = len(args["inputs"])
        if isinstance(out, dict) and out.get("invalid_input"):
            msg = str(out.get("message") or out.get("error") or "invalid input")
            if msg.startswith("not found: "):
                msg = msg[len("not found: ") :]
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
        print(json.dumps({"found": False, "refused": True, "error": str(e)}, ensure_ascii=False, separators=(",", ":")))
        return 2
    except Exception as e:
        import sqlite3

        kind = "database error" if isinstance(e, (sqlite3.Error, OSError)) else type(e).__name__
        print(json.dumps({"found": False, "error": f"{kind}: {e}"}, ensure_ascii=False, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
