"""Chronological target tracking across investor presentations (read-only).

Reads directly from ``decks.db`` via ``deck_ask_store.py`` — no separate target
store or extraction DB. Implements Gap 5 (War Room rules, 25 Dec 2026):

1. ``no_longer_mentioned_in_later_read_decks`` is returned ONLY when at least one
   later PIT-visible presentation exists (filed strictly after the last matching
   deck's ``known_at`` and ``<= as_of``), EVERY later presentation has a positive
   authoritative ``deck.pages`` count and exact pages ``1..N`` all in read state
   (zero unread, zero refused, zero missing or extra pages, and no unstored
   ``replaced_by`` revision), the query contains at least one topic token, zero
   exact hits and zero related-topic hits appear in those later decks, and every
   later deck checked fits and is explicitly named with its full ``sha256``.
2. Precedence when later decks exist: related-topic hits surface as
   ``possible_rewording_or_update`` (also listing any incomplete later decks);
   otherwise any incomplete coverage (unread, refused, missing/extra page,
   unknown/NULL/0/invalid ``deck.pages``, or ``newer_revision_unread``) returns
   ``not_mentioned_in_read_slides_incomplete_coverage``; otherwise empty topic
   tokens return ``cannot_verify_no_topic_tokens``; otherwise if all checked later
   deck references cannot fit within ``MAX_CHARS``, clean absence is withheld as
   ``incomplete_history_truncated_narrow_dates``.
3. No status code, message, or ``say`` ever asserts that a target was dropped or
   missed as a fact. ``say`` and full ``sha256`` IDs are never clipped.
4. Topic tokens are separated from numbers, units, and period labels so reworded
   or updated targets surface as ``possible_rewording_or_update`` alongside
   ``other_forward_slides`` on every later deck checked.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
from typing import Any

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st

SAY_CAUTION = (
    "Absence from later read slides only shows the target was not mentioned there; "
    "it does not prove the target was dropped or missed."
)

VALID_STATUSES = (
    "inventory",
    "mentioned",
    "possible_rewording_or_update",
    "no_longer_mentioned_in_later_read_decks",
    "not_mentioned_in_read_slides_incomplete_coverage",
    "cannot_verify_no_topic_tokens",
    "incomplete_history_truncated_narrow_dates",
    "cannot_tell_no_later_decks_held",
    "no_earlier_match",
)

_FORWARD_RE = re.compile(
    r"(?i)\b(?:"
    r"guidance|guided|target(?:s|ed|ing)?|outlook|roadmap|aspiration(?:s|al)?|vision|"
    r"commission(?:ed|ing)?|milestone(?:s)?|ramp[\s-]?up|capex\s+plan|"
    r"by\s+(?:fy|cy)\s*'?(?:20)?\d{2}|by\s+20[2-4]\d|"
    r"post[\s-]?expansion|post[\s-]?commissioning"
    r")\b"
)

_PERIOD_COMPACT_PATTERNS = (
    (re.compile(r"(?i)\b([1-4])\s*Q\s*[-']?\s*(FY|CY)\s*'?(?:20)?(\d{2})\b"), r"q\1\2\3"),
    (re.compile(r"(?i)\bQ\s*([1-4])\s*[-']?\s*(FY|CY)\s*'?(?:20)?(\d{2})\b"), r"q\1\2\3"),
    (re.compile(r"(?i)\b([12])\s*H\s*[-']?\s*(FY|CY)\s*'?(?:20)?(\d{2})\b"), r"h\1\2\3"),
    (re.compile(r"(?i)\bH\s*([12])\s*[-']?\s*(FY|CY)\s*'?(?:20)?(\d{2})\b"), r"h\1\2\3"),
    (re.compile(r"(?i)\b9\s*M\s*[-']?\s*(FY|CY)\s*'?(?:20)?(\d{2})\b"), r"9m\1\2"),
    (re.compile(r"(?i)\b(FY|CY)\s*'?(?:20)?(\d{2})(?:\s*[-/]\s*(?:20)?\d{2})?\b"), r"\1\2"),
)

_PERIOD_TOKEN_RE = re.compile(
    r"^(?:q[1-4](?:fy|cy)\d{2}|h[12](?:fy|cy)\d{2}|9m(?:fy|cy)\d{2}|(?:fy|cy)\d{2}|"
    r"q[1-4]|h[12]|9m|fy|cy|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)(?:\d{2}|\d{4})?|"
    r"19\d{2}|20[0-4]\d)$"
)

_PERIOD_KEEP_RE = re.compile(
    r"^(?:q[1-4](?:fy|cy)\d{2}|h[12](?:fy|cy)\d{2}|9m(?:fy|cy)\d{2}|(?:fy|cy)\d{2})$"
)

_PURE_NUM_UNIT_RE = re.compile(r"^(\d+)([a-z]+)$")
_COMMA_NUM_RE = re.compile(r"(?<=\d),(?=\d)")

_UNIT_TOKENS = {
    "cr", "crs", "crore", "crores", "lakh", "lakhs", "lac", "lacs",
    "mn", "mns", "mm", "million", "millions", "bn", "bns", "billion", "billions",
    "thousand", "thousands", "k", "m", "b",
    "inr", "rs", "re", "rupee", "rupees", "usd", "dollar", "dollars", "eur", "euro", "euros", "gbp", "jpy",
    "kl", "kld", "mld", "ml", "l", "ltr", "litre", "litres", "liter", "liters",
    "mw", "mwp", "gw", "gwp", "kw", "kwh", "mwh", "gwh", "gj",
    "mt", "mnt", "mmt", "mtpa", "kt", "ktpa", "mmtpa", "tpd", "tpa", "kg", "kgs",
    "ton", "tons", "tonne", "tonnes",
    "sqft", "sq", "ft", "sqm", "msf", "km", "kms", "acre", "acres", "hectare", "hectares",
    "bps", "pct", "percent", "percentage", "x", "nos", "no",
    "yr", "yrs", "year", "years", "qtr", "qtrs", "quarter", "quarters",
    "mo", "month", "months", "day", "days", "hr", "hrs", "hour", "hours",
    "yoy", "qoq", "mom", "cagr",
}

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "for", "from",
    "has", "have", "in", "into", "is", "it", "its", "of", "on", "or", "over", "per",
    "the", "to", "under", "up", "vs", "with", "within", "will", "would", "can", "could",
    "may", "might", "shall", "should", "that", "this", "these", "those", "which",
    "target", "targets", "targeted", "targeting", "guidance", "guided",
    "expect", "expected", "expecting", "expectation", "achieve", "achieved", "achieving",
    "complete", "completed", "completion", "additional", "added", "add",
    "approx", "approximately", "around", "about", "roughly", "circa",
    "least", "more", "less", "than", "plan", "plans", "planned", "planning",
    "aim", "aims", "aimed", "project", "projected", "projection", "projections",
    "outlook", "roadmap", "track", "set", "ready", "build", "building", "stood",
    "cross", "crossed", "crosses", "surpass", "reach", "reached", "milestone",
    "not", "near",
}

_GENERIC_TOPIC_TOKENS = {
    "unit", "capacity", "production", "revenue", "sales", "growth", "margin",
    "profit", "ebitda", "pat", "phase", "new", "total", "india", "plant",
    "facility", "block", "line", "segment", "business", "platform",
    "expansion", "volume", "rate", "annual", "run", "work", "key", "update",
    "data", "power", "energy", "operations", "operational", "commercial",
    "manufacturing", "dispatches", "dispatch", "deliveries", "delivery",
    "commission", "commissioned", "commissioning", "development", "india",
    "company", "group", "consolidated", "standalone", "global", "market",
}


@functools.lru_cache(maxsize=16384)
def _normalize_text(text: str) -> str:
    """Normalize text with comma-number joining, period compaction, and unit spacing."""
    s = str(text or "")
    if not s:
        return ""
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    s = _COMMA_NUM_RE.sub("", s)
    for pat, repl in _PERIOD_COMPACT_PATTERNS:
        s = pat.sub(repl, s)
    s = st.norm(s)
    if not s:
        return ""
    out: list[str] = []
    for tok in s.split():
        if _PERIOD_KEEP_RE.fullmatch(tok):
            out.append(tok)
            continue
        m = _PURE_NUM_UNIT_RE.fullmatch(tok)
        if m:
            out.append(m.group(1))
            out.append(m.group(2))
            continue
        out.append(tok)
    return " ".join(out)


@functools.lru_cache(maxsize=65536)
def _token_stems(tok: str) -> frozenset[str]:
    """Return normalized spelling/singular/plural stems for one token."""
    t = str(tok or "").strip().lower()
    if not t:
        return frozenset()
    if t.isdigit() or _PERIOD_KEEP_RE.fullmatch(t):
        return frozenset((t,))
    keys: set[str] = set()
    base = st._spell(t)
    keys.add(t)
    keys.add(base)
    keys.update(st._tok_keys(t))
    if t.isalpha():
        for v in st.spell_variants(t):
            bv = st._spell(v)
            keys.add(v)
            keys.add(bv)
            keys.update(st._tok_keys(v))
    for k in list(keys):
        if len(k) > 4 and k.endswith(("ches", "shes", "xes", "zes", "ses")):
            keys.add(k[:-2])
        elif len(k) > 4 and k.endswith("es") and k[:-2].endswith(("o", "s", "x", "z", "ch", "sh")):
            keys.add(k[:-2])
    return frozenset(keys)


def _parse_query(words: Any) -> dict[str, Any] | None:
    """Parse ``words`` into inventory mode (None) or topic-mode token sets."""
    if words is None:
        return None
    if isinstance(words, str):
        raw_items = [words] if words.strip() else []
    elif isinstance(words, (list, tuple)):
        raw_items = [str(w).strip() for w in words if str(w or "").strip()]
    else:
        raise ValueError("words must be a string or list of strings")
    if not raw_items:
        return None

    raw_text = " ".join(raw_items)
    norm_text = _normalize_text(raw_text)
    raw_toks = [t for t in norm_text.split() if t]
    if not raw_toks or all(t in da._FTS_OPERATORS for t in raw_toks):
        raise ValueError(
            "refused: words have no searchable text; punctuation and operators "
            "(OR, AND, NOT, NEAR, quotes, *) are literal data"
        )

    query_tokens: list[str] = []
    topic_tokens: list[str] = []
    seen_q: set[str] = set()
    seen_t: set[str] = set()
    for t in raw_toks:
        if t in _STOPWORDS:
            continue
        if t not in seen_q:
            seen_q.add(t)
            query_tokens.append(t)
        if _is_topic_token(t) and t not in seen_t:
            seen_t.add(t)
            topic_tokens.append(t)

    if not query_tokens:
        # Fallback if the query consisted solely of stopword-listed words.
        for t in raw_toks:
            if t not in da._FTS_OPERATORS and t not in seen_q:
                seen_q.add(t)
                query_tokens.append(t)
    if not query_tokens:
        raise ValueError("refused: words have no searchable text")

    return {
        "raw": raw_text,
        "query_tokens": query_tokens,
        "topic_tokens": topic_tokens,
        "query_stems": {t: _token_stems(t) for t in query_tokens},
        "topic_stems": {t: _token_stems(t) for t in topic_tokens},
    }


def _is_topic_token(tok: str) -> bool:
    if not tok:
        return False
    if tok.isdigit() or re.fullmatch(r"\d+[a-z]?|[a-z]?\d+", tok):
        return False
    if _PERIOD_TOKEN_RE.fullmatch(tok):
        return False
    if tok in _UNIT_TOKENS or tok in _STOPWORDS:
        return False
    if len(tok) < 2:
        return False
    return True


def _token_matches_keys(tok: str, stems: set[str], hay_keys: set[str]) -> bool:
    if stems & hay_keys:
        return True
    if tok.isalpha() and len(tok) >= 5:
        for s in stems:
            if len(s) >= 5 and any(h.startswith(s) for h in hay_keys if h.isalpha()):
                return True
    return False


def _slide_hay_keys(heading: str, slide_heading: str, text: str, facts: list[dict]) -> tuple[str, set[str]]:
    parts = [heading, slide_heading, text]
    for f in facts:
        for k in ("metric", "amount", "unit", "currency", "period", "entity", "series", "qualifiers", "evidence"):
            v = f.get(k)
            if v not in (None, ""):
                parts.append(str(v))
    raw = " ".join(p for p in parts if p)
    norm_s = _normalize_text(raw)
    keys: set[str] = set()
    for t in norm_s.split():
        keys.update(_token_stems(t))
    return raw, keys


def _deck_has_pages_col(con) -> bool:
    cols = {str(r[1]) for r in con.execute("PRAGMA table_info(deck)")}
    return "pages" in cols


def _dt_key(known_at: Any) -> dt.datetime | None:
    return st._parse_dt(known_at)


def _is_strictly_later(candidate_known_at: Any, ref_known_at: Any) -> bool:
    d_cand = _dt_key(candidate_known_at)
    d_ref = _dt_key(ref_known_at)
    if d_cand is not None and d_ref is not None:
        return d_cand > d_ref
    return str(candidate_known_at or "") > str(ref_known_at or "")


def _coverage_for_deck(deck_pages_meta: Any, page_rows: list[dict]) -> dict[str, Any]:
    distinct_pages: set[int] = set()
    duplicate_set: set[int] = set()
    read_pages: set[int] = set()
    bad_state_pages: set[int] = set()
    invalid_pages: list[Any] = []
    unread_slides: list[dict] = []
    refused_slides: list[dict] = []
    for r in page_rows:
        raw_p = r.get("page")
        if not isinstance(raw_p, int) or isinstance(raw_p, bool) or raw_p < 1:
            invalid_pages.append(raw_p)
            continue
        pno = int(raw_p)
        if pno in distinct_pages:
            duplicate_set.add(pno)
        else:
            distinct_pages.add(pno)
        state = da._slide_state(r.get("source"), r.get("check_note"))
        if state == "read":
            read_pages.add(pno)
        elif state == "unread":
            bad_state_pages.add(pno)
            unread_slides.append({"slide": pno, "source": str(r.get("source") or "")})
        elif state == "refused":
            bad_state_pages.add(pno)
            refused_slides.append({"slide": pno, "reason": str(r.get("check_note") or "")[:120]})

    duplicate_pages = sorted(duplicate_set)
    pages_read = len(read_pages - bad_state_pages)
    declared_ok = (
        isinstance(deck_pages_meta, int)
        and not isinstance(deck_pages_meta, bool)
        and deck_pages_meta > 0
    )
    if declared_ok:
        pages_total = int(deck_pages_meta)
        expected = set(range(1, pages_total + 1))
        missing_pages = sorted(expected - distinct_pages)
        extra_pages = sorted(distinct_pages - expected)
        fully_read = bool(
            pages_total > 0
            and distinct_pages == expected
            and pages_read == pages_total
            and not unread_slides
            and not refused_slides
            and not missing_pages
            and not extra_pages
            and not invalid_pages
            and not duplicate_pages
        )
    else:
        pages_total = 0
        missing_pages = []
        extra_pages = []
        fully_read = False

    return {
        "pages_total": pages_total,
        "pages_total_known": declared_ok,
        "pages_stored": len(distinct_pages),
        "pages_read": pages_read,
        "unread_slides": unread_slides,
        "refused_slides": refused_slides,
        "missing_pages": missing_pages,
        "extra_pages": extra_pages,
        "invalid_pages": invalid_pages,
        "duplicate_pages": duplicate_pages,
        "fully_read": fully_read,
    }


def _apply_cautious_period(item: dict[str, Any], f: dict, year_end: int | None = None) -> dict[str, Any]:
    pf = st.format_cautious_period(f, year_end, balance_on_date=da._balance_on_date(f))
    item["period"] = pf["period"]
    pr = str(f.get("period_reason") or "").strip()
    if pr:
        item["period_reason"] = pr
    if pf.get("date_not_settled"):
        item["date_not_settled"] = True
    if pf.get("period_note"):
        item["period_note"] = pf["period_note"]
    if (
        pf.get("cautious")
        or pf.get("date_not_settled")
        or pr
        or pf["period"] == "not confirmed"
        or pf["period"].endswith("(not confirmed)")
    ):
        item["cautious"] = True
    return item


def _guidance_fact_item(f: dict, year_end: int | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "fact_id": f.get("id"),
        "slide": int(f.get("page") or 0),
        "metric": f.get("metric"),
        "amount": f.get("amount"),
        "unit": f.get("unit"),
        "period": f.get("period"),
        "nature": f.get("nature"),
    }
    _apply_cautious_period(item, f, year_end)
    for k in ("entity", "series", "qualifiers", "currency"):
        v = f.get(k)
        if v not in (None, ""):
            item[k] = str(v).strip()
    return item


def _forward_reason(has_guidance: bool, has_projection: bool, has_marker: bool) -> str:
    parts: list[str] = []
    if has_guidance:
        parts.append("guidance_fact")
    elif has_projection:
        parts.append("projection_fact")
    if has_marker:
        parts.append("forward_marker")
    return "+".join(parts)


def _scan_deck(con, deck: dict, has_pages_col: bool, parsed_q: dict | None, cut, rev_cache: dict,
               year_end: int | None = None) -> dict[str, Any]:
    deck_id = deck["id"]
    sha = str(deck["sha256"]).lower()
    meta_pages = None
    if has_pages_col:
        row = con.execute("SELECT pages FROM deck WHERE id=?", (deck_id,)).fetchone()
        if row is not None and isinstance(row[0], int) and not isinstance(row[0], bool) and row[0] > 0:
            meta_pages = row[0]

    raw_pages = [
        dict(r)
        for r in con.execute(
            "SELECT page,heading,slide_heading,source,check_note,text FROM page WHERE deck_id=? ORDER BY page",
            (deck_id,),
        ).fetchall()
    ]
    raw_facts = [
        dict(r)
        for r in con.execute(
            "SELECT id,page,metric,amount,unit,currency,period,period_end,period_type,period_reason,"
            "period_status,period_rule,entity,series,qualifiers,evidence,nature,not_a_fact "
            "FROM fact WHERE deck_id=? ORDER BY page,id",
            (deck_id,),
        ).fetchall()
    ]

    facts_by_page: dict[int, list[dict]] = {}
    guidance_all: list[dict] = []
    for f in raw_facts:
        if str(f.get("not_a_fact") or "").strip():
            continue
        pno = int(f.get("page") or 0)
        facts_by_page.setdefault(pno, []).append(f)
        nat = str(f.get("nature") or "").strip().lower()
        if nat in ("guidance", "projection"):
            guidance_all.append(f)

    cov = _coverage_for_deck(meta_pages, raw_pages)
    forward_all: list[dict] = []
    matched_all: list[dict] = []
    related_all: list[dict] = []

    for p in raw_pages:
        pno = int(p["page"])
        heading = str(p.get("heading") or p.get("slide_heading") or "")
        slide_heading = str(p.get("slide_heading") or "")
        text = st.decode(p.get("text"))
        pfacts = facts_by_page.get(pno, [])

        has_guid = any(str(f.get("nature") or "").strip().lower() == "guidance" for f in pfacts)
        has_proj = any(str(f.get("nature") or "").strip().lower() == "projection" for f in pfacts)
        has_mark = bool(_FORWARD_RE.search(heading + " " + slide_heading + " " + text))
        if has_guid or has_proj or has_mark:
            guid_cnt = sum(1 for f in pfacts if str(f.get("nature") or "").strip().lower() in ("guidance", "projection"))
            fitem: dict[str, Any] = {
                "slide": pno,
                "heading": da._clip(heading or slide_heading, 90),
                "reason": _forward_reason(has_guid, has_proj, has_mark),
            }
            if guid_cnt:
                fitem["guidance_count"] = guid_cnt
            forward_all.append(fitem)

        if parsed_q is None:
            continue

        raw_hay, hay_keys = _slide_hay_keys(heading, slide_heading, text, pfacts)
        matched_q = [
            t for t in parsed_q["query_tokens"]
            if _token_matches_keys(t, parsed_q["query_stems"][t], hay_keys)
        ]
        if len(matched_q) == len(parsed_q["query_tokens"]):
            g_hits = [
                _apply_cautious_period({
                    "fact_id": f.get("id"),
                    "metric": f.get("metric"),
                    "amount": f.get("amount"),
                    "unit": f.get("unit"),
                    "period": f.get("period"),
                    "nature": f.get("nature"),
                }, f, year_end)
                for f in pfacts
                if str(f.get("nature") or "").strip().lower() in ("guidance", "projection")
            ][:3]
            mitem: dict[str, Any] = {
                "slide": pno,
                "heading": da._clip(heading or slide_heading, 90),
                "matched": matched_q,
                "snippet": da._clip(text or raw_hay, 180),
            }
            if has_guid or has_proj or has_mark:
                mitem["forward"] = True
            if g_hits:
                mitem["guidance_facts"] = g_hits
            matched_all.append(mitem)
            continue

        topic_tokens = parsed_q["topic_tokens"]
        if topic_tokens:
            matched_t = [
                t for t in topic_tokens
                if _token_matches_keys(t, parsed_q["topic_stems"][t], hay_keys)
            ]
            accept = False
            if len(topic_tokens) == 1:
                accept = len(matched_t) == 1
            elif len(matched_t) >= 2:
                accept = True
            elif len(matched_t) == 1 and matched_t[0] not in _GENERIC_TOPIC_TOKENS:
                accept = True
            if accept:
                non_generic = sum(1 for t in matched_t if t not in _GENERIC_TOPIC_TOKENS)
                related_all.append({
                    "slide": pno,
                    "heading": da._clip(heading or slide_heading, 90),
                    "matched_topic": matched_t,
                    "forward": bool(has_guid or has_proj or has_mark),
                    "snippet": da._clip(text or raw_hay, 160),
                    "_score": (len(matched_t), non_generic, 1 if (has_guid or has_proj) else 0, 1 if has_mark else 0, -pno),
                })

    related_all.sort(key=lambda x: x["_score"], reverse=True)
    for r in related_all:
        r.pop("_score", None)

    forward_all.sort(key=lambda x: (0 if x.get("guidance_count") else 1, -int(x.get("guidance_count") or 0), x["slide"]))

    matched_slides = {m["slide"] for m in matched_all}
    other_forward = [f for f in forward_all if f["slide"] not in matched_slides]

    rev_ctx = st.revision_context(con, sha, cut, rev_cache)
    info: dict[str, Any] = {
        "sha256": sha,
        "known_at": str(deck.get("known_at") or ""),
        "date": str(deck.get("date") or ""),
        "period": str(deck.get("period") or ""),
        **cov,
        "guidance_all": guidance_all,
        "forward_all": forward_all,
        "other_forward_all": other_forward,
        "matched_all": matched_all,
        "related_all": related_all,
    }
    if deck.get("quarter_certain") == "no":
        info["period_certain"] = False
    elif deck.get("quarter_certain") == "yes":
        info["period_certain"] = True
    if deck.get("revised_from"):
        info["revised_from"] = deck["revised_from"]
    if deck.get("replaced_by"):
        info["replaced_by"] = deck["replaced_by"]
    if deck.get("newer_revision_unread"):
        info["newer_revision_unread"] = True
    if rev_ctx.get("possible_revision"):
        info["possible_revision"] = rev_ctx["possible_revision"]
    return info


def _attach_capped_defects(out: dict[str, Any], key: str, items: list, cap: int, sha: str, omit_empty: bool = False) -> None:
    if omit_empty and not items:
        return
    shown = items[:cap]
    out[key] = shown
    if len(items) > cap:
        out[f"{key}_total"] = len(items)
        out[f"{key}_shown"] = len(shown)
        out[f"{key}_truncated"] = da._trunc(
            len(shown), len(items),
            f"call list_slides or read_slides with sha256={sha} to inspect all {len(items)} {key}",
        )


def _deck_ref(info: dict, slide_cap: int = 8) -> dict[str, Any]:
    sha = info["sha256"]
    out: dict[str, Any] = {
        "sha256": sha,
        "date": info["date"],
        "period": info["period"],
        "pages_read": info["pages_read"],
        "pages_total": info["pages_total"],
        "fully_read": info["fully_read"],
    }
    if not info.get("pages_total_known", True):
        out["pages_total_known"] = False
        out["pages_stored"] = info.get("pages_stored", 0)
    _attach_capped_defects(out, "unread_slides", info["unread_slides"], slide_cap, sha, omit_empty=False)
    _attach_capped_defects(out, "refused_slides", info["refused_slides"], slide_cap, sha, omit_empty=False)
    _attach_capped_defects(out, "missing_pages", info["missing_pages"], slide_cap, sha, omit_empty=True)
    _attach_capped_defects(out, "extra_pages", info.get("extra_pages") or [], slide_cap, sha, omit_empty=True)
    _attach_capped_defects(out, "invalid_pages", info.get("invalid_pages") or [], slide_cap, sha, omit_empty=True)
    _attach_capped_defects(out, "duplicate_pages", info.get("duplicate_pages") or [], slide_cap, sha, omit_empty=True)
    for k in ("period_certain", "revised_from", "replaced_by", "newer_revision_unread", "possible_revision"):
        if k in info:
            out[k] = info[k]
    return out


def _minimal_deck_ref(entry: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "sha256": entry["sha256"],
        "date": entry["date"],
        "period": entry["period"],
        "pages_read": entry["pages_read"],
        "pages_total": entry["pages_total"],
        "fully_read": bool(entry.get("fully_read", False)),
    }
    if entry.get("pages_total_known") is False:
        out["pages_total_known"] = False
    for list_k, count_k in (
        ("unread_slides", "unread_count"),
        ("refused_slides", "refused_count"),
        ("missing_pages", "missing_count"),
        ("extra_pages", "extra_count"),
        ("invalid_pages", "invalid_count"),
        ("duplicate_pages", "duplicate_count"),
    ):
        total = entry.get(f"{list_k}_total", len(entry.get(list_k) or []))
        if total:
            out[count_k] = total
    if entry.get("newer_revision_unread"):
        out["newer_revision_unread"] = True
    if entry.get("replaced_by"):
        out["replaced_by"] = entry["replaced_by"]
    return out


def _cap_list(items: list[dict], cap: int, label: str, how: str) -> tuple[list[dict], dict[str, Any]]:
    shown = items[:cap]
    meta: dict[str, Any] = {f"{label}_total": len(items), f"{label}_shown": len(shown)}
    if len(items) > cap:
        meta[f"{label}_truncated"] = da._trunc(len(shown), len(items), how)
    return shown, meta


def _inventory_entry(info: dict, g_cap: int = 12, f_cap: int = 10,
                     year_end: int | None = None) -> dict[str, Any]:
    out = _deck_ref(info)
    g_items = [_guidance_fact_item(f, year_end) for f in info["guidance_all"]]
    shown_g, g_meta = _cap_list(
        g_items, g_cap, "guidance_facts",
        f"call read_slides with sha256={info['sha256']} nature=['guidance','projection'] for full facts",
    )
    shown_f, f_meta = _cap_list(
        info["forward_all"], f_cap, "forward_slides",
        f"call list_slides with company and presentation={info['sha256']} for all slides",
    )
    out["guidance_facts"] = shown_g
    out.update(g_meta)
    out["forward_slides"] = shown_f
    out.update(f_meta)
    return out


def _later_entry(info: dict, rel_cap: int = 4, fwd_cap: int = 5) -> dict[str, Any]:
    out = _deck_ref(info)
    shown_r, r_meta = _cap_list(
        info["related_all"], rel_cap, "related_mentions",
        f"call read_slides with sha256={info['sha256']} slides=<slide> to inspect related mentions",
    )
    shown_f, f_meta = _cap_list(
        info["other_forward_all"], fwd_cap, "other_forward_slides",
        f"call list_slides with company and presentation={info['sha256']} to inspect other forward slides",
    )
    out["related_mentions"] = shown_r
    out.update(r_meta)
    out["other_forward_slides"] = shown_f
    out.update(f_meta)
    return out


def _match_entry(info: dict, key: str = "matched_all", m_cap: int = 4) -> dict[str, Any]:
    out = _deck_ref(info)
    items = info[key]
    shown, meta = _cap_list(
        items, m_cap, key,
        f"call read_slides with sha256={info['sha256']} slides=<slide> for full slide text and facts",
    )
    out[key] = shown
    out.update(meta)
    return out


def _trim_to_fit(out: dict[str, Any]) -> dict[str, Any]:
    """Shrink verbose nested lists before falling back to deck_ask._fit.

    Always preserves ``say``, ``tracking_status``, and full 64-char ``sha256``
    values. If all entries of ``later_decks_checked`` cannot fit within
    ``MAX_CHARS``, withholds ``no_longer_mentioned_in_later_read_decks`` and
    returns ``incomplete_history_truncated_narrow_dates``.
    """
    if da._jlen(out) <= da.MAX_CHARS:
        return out

    def pop_nested(container_key: str, list_key: str, how: str) -> bool:
        items = out.get(container_key)
        if not isinstance(items, list) or not items:
            return False
        best = None
        for it in items:
            if isinstance(it, dict) and isinstance(it.get(list_key), list) and it[list_key]:
                if best is None or len(it[list_key]) > len(best[list_key]):
                    best = it
        if best is None:
            return False
        best[list_key].pop()
        da._bump_trunc(best, f"{list_key}_truncated", len(best[list_key]), how)
        return True

    def drop_snippets(container_key: str, list_key: str) -> bool:
        changed = False
        for it in out.get(container_key) or []:
            if isinstance(it, dict):
                for row in it.get(list_key) or []:
                    if isinstance(row, dict) and "snippet" in row:
                        row.pop("snippet", None)
                        changed = True
        return changed

    trim_plan = [
        lambda: drop_snippets("later_decks_checked", "related_mentions"),
        lambda: drop_snippets("matches", "matched_all"),
        lambda: drop_snippets("matches", "related_mentions"),
        lambda: pop_nested("later_decks_checked", "other_forward_slides", "read_slides for this deck"),
        lambda: pop_nested("presentations", "guidance_facts", "read_slides with nature=['guidance','projection']"),
        lambda: pop_nested("presentations", "forward_slides", "list_slides for this deck"),
        lambda: pop_nested("later_decks_checked", "related_mentions", "read_slides for this deck"),
        lambda: pop_nested("matches", "matched_all", "read_slides for this deck"),
        lambda: pop_nested("matches", "related_mentions", "read_slides for this deck"),
        lambda: da._pop_dict_list(
            out, "matches", "narrow date range or words; call track_targets with a smaller limit", "matches_truncated"
        ),
        lambda: da._pop_dict_list(
            out, "presentations", "call track_targets with a smaller limit or offset", "presentations_truncated"
        ),
    ]
    for step in trim_plan:
        while da._jlen(out) > da.MAX_CHARS:
            if not step():
                break
        if da._jlen(out) <= da.MAX_CHARS:
            return out

    # Compact long message listing, later_decks_checked, and incomplete_later_decks while keeping full SHAs.
    later = out.get("later_decks_checked")
    inc_list = out.get("incomplete_later_decks")
    if da._jlen(out) > da.MAX_CHARS and (
        (isinstance(later, list) and later) or (isinstance(inc_list, list) and inc_list)
    ):
        total_later = int(out.get("later_decks_total") or (len(later) if isinstance(later, list) else 0))
        if isinstance(out.get("message"), str) and len(out["message"]) > 400:
            status = out.get("tracking_status")
            if status == "no_longer_mentioned_in_later_read_decks":
                out["message"] = (
                    f"no exact or related-topic match in {total_later} fully read later presentation(s); "
                    f"all full sha256 IDs are listed in later_decks_checked."
                )
            else:
                out["message"] = (
                    f"status={status} across {total_later} later presentation(s); "
                    f"narrow from/to dates for full per-deck details."
                )
        if isinstance(later, list) and later:
            out["later_decks_checked"] = [_minimal_deck_ref(x) for x in later if isinstance(x, dict)]
            out["later_decks_details_compacted"] = True
        if isinstance(inc_list, list) and inc_list:
            out["incomplete_later_decks_total"] = int(out.get("incomplete_later_decks_total") or len(inc_list))
            out["incomplete_later_decks"] = [_minimal_deck_ref(x) for x in inc_list if isinstance(x, dict)]
            out["incomplete_later_decks_details_compacted"] = True
        if da._jlen(out) <= da.MAX_CHARS:
            return out

    # Still too large even with minimal refs: trim later_decks_checked and
    # incomplete_later_decks together (largest first), keeping full 64-char SHAs
    # and withholding clean absence so no omitted deck is implied absent.
    if da._jlen(out) > da.MAX_CHARS and (
        isinstance(out.get("later_decks_checked"), list)
        or isinstance(out.get("incomplete_later_decks"), list)
    ):
        later_arr = out.get("later_decks_checked") if isinstance(out.get("later_decks_checked"), list) else None
        inc_arr = out.get("incomplete_later_decks") if isinstance(out.get("incomplete_later_decks"), list) else None
        total_later = int(out.get("later_decks_total") or (len(later_arr) if later_arr is not None else 0))
        total_inc = int(out.get("incomplete_later_decks_total") or (len(inc_arr) if inc_arr is not None else 0))
        if out.get("tracking_status") == "no_longer_mentioned_in_later_read_decks":
            out["tracking_status"] = "incomplete_history_truncated_narrow_dates"
            out["message"] = (
                f"history exceeds reply size limit: showing a subset of {total_later} later presentation(s); "
                f"cannot confirm absence across all later decks. Narrow from/to dates so all decks fit."
            )
        else:
            out["message"] = (
                f"status={out.get('tracking_status')}; history exceeds reply size limit "
                f"({total_later} later, {total_inc} incomplete). Narrow from/to dates to inspect all decks."
            )
        if later_arr is not None:
            out["later_decks_total"] = total_later
        if inc_arr is not None:
            out["incomplete_later_decks_total"] = total_inc
        while da._jlen(out) > da.MAX_CHARS:
            l_len = len(later_arr) if later_arr is not None else 0
            i_len = len(inc_arr) if inc_arr is not None else 0
            if l_len == 0 and i_len == 0:
                break
            if i_len >= l_len and inc_arr is not None and i_len > 0:
                inc_arr.pop()
                shown_i = len(inc_arr)
                out["incomplete_later_decks_shown"] = shown_i
                out["incomplete_later_decks_truncated"] = da._trunc(
                    shown_i, total_inc,
                    "narrow from/to dates so all incomplete later presentations fit in one reply",
                    remaining=max(0, total_inc - shown_i),
                )
            elif later_arr is not None and l_len > 0:
                later_arr.pop()
                shown_l = len(later_arr)
                out["later_decks_shown"] = shown_l
                out["later_decks_truncated"] = da._trunc(
                    shown_l, total_later,
                    "narrow from/to dates so all later presentations fit in one reply",
                    remaining=max(0, total_later - shown_l),
                )
        if later_arr is not None and "later_decks_shown" not in out:
            out["later_decks_shown"] = len(later_arr)
        if inc_arr is not None and "incomplete_later_decks_shown" not in out:
            out["incomplete_later_decks_shown"] = len(inc_arr)
        if da._jlen(out) <= da.MAX_CHARS:
            return out

    return da._fit(out)


def _format_deck_names(infos: list[dict]) -> str:
    return ", ".join(f"{x['sha256'][:8]} ({x['date']}, {x['period'] or 'period unknown'})" for x in infos)


def _format_incomplete(infos: list[dict]) -> str:
    parts: list[str] = []
    for x in infos:
        if x["fully_read"] and not x.get("newer_revision_unread"):
            continue
        bits: list[str] = []
        if x.get("newer_revision_unread"):
            bits.append(f"unread newer revision {x.get('replaced_by') or 'unknown'}")
        if not x.get("pages_total_known", True):
            bits.append(f"declared pages unknown (missing/NULL/0/invalid); stored {x.get('pages_stored', 0)} row(s)")
        if x["unread_slides"]:
            bits.append("unread " + ",".join(str(s["slide"]) for s in x["unread_slides"][:6]))
        if x["refused_slides"]:
            bits.append("refused " + ",".join(str(s["slide"]) for s in x["refused_slides"][:6]))
        if x["missing_pages"]:
            bits.append("missing " + ",".join(str(p) for p in x["missing_pages"][:6]))
        if x.get("extra_pages"):
            bits.append("extra " + ",".join(str(p) for p in x["extra_pages"][:6]))
        if x.get("invalid_pages"):
            bits.append("invalid page num " + ",".join(str(p) for p in x["invalid_pages"][:6]))
        if x.get("duplicate_pages"):
            bits.append("duplicate " + ",".join(str(p) for p in x["duplicate_pages"][:6]))
        if not bits:
            bits.append(f"pages_read={x['pages_read']}/{x['pages_total']}")
        parts.append(f"{x['sha256']} [{'; '.join(bits)}]")
    return "; ".join(parts)


def _incomplete_entry(x: dict) -> dict[str, Any]:
    sha = x["sha256"]
    item: dict[str, Any] = {
        "sha256": sha,
        "date": x["date"],
        "period": x["period"],
        "pages_read": x["pages_read"],
        "pages_total": x["pages_total"],
        "fully_read": bool(x.get("fully_read", False)),
    }
    if not x.get("pages_total_known", True):
        item["pages_total_known"] = False
        item["pages_stored"] = x.get("pages_stored", 0)
    if x.get("newer_revision_unread"):
        item["newer_revision_unread"] = True
        if x.get("replaced_by"):
            item["replaced_by"] = x["replaced_by"]
    _attach_capped_defects(item, "unread_slides", x["unread_slides"], 12, sha, omit_empty=False)
    _attach_capped_defects(item, "refused_slides", x["refused_slides"], 12, sha, omit_empty=False)
    _attach_capped_defects(item, "missing_pages", x["missing_pages"], 12, sha, omit_empty=True)
    _attach_capped_defects(item, "extra_pages", x.get("extra_pages") or [], 12, sha, omit_empty=True)
    _attach_capped_defects(item, "invalid_pages", x.get("invalid_pages") or [], 12, sha, omit_empty=True)
    _attach_capped_defects(item, "duplicate_pages", x.get("duplicate_pages") or [], 12, sha, omit_empty=True)
    return item


def track_targets(
    company: str,
    words: Any = None,
    date_from: str | None = None,
    date_to: str | None = None,
    as_of: Any = None,
    db: Any = None,
    identity_db: Any = None,
    limit: int = 8,
    offset: int = 0,
) -> dict[str, Any]:
    """Track stated targets or forward-looking disclosures chronologically for one company.

    Inventory mode (``words`` omitted/empty): returns coverage, bounded
    ``guidance_facts`` (``nature IN ('guidance','projection')``), and
    ``forward_slides`` for each PIT-visible presentation, oldest to newest.

    Topic mode (``words`` supplied): matches exact tokens and separated topic
    tokens across every PIT-visible presentation and applies strict coverage
    gating before returning ``no_longer_mentioned_in_later_read_decks``.
    """
    parsed_q = _parse_query(words)
    try:
        start = max(0, int(offset or 0))
        size = max(1, min(int(limit or 8), 50))
    except (TypeError, ValueError):
        raise ValueError("offset must be a non-negative integer and limit a positive integer")
    frm = da._date(date_from, "from")
    to = da._date(date_to, "to")

    con, path = st.connect(db)
    try:
        cut = st.cutoff(as_of)
        cat = st.catalog(con, path, identity_db)
        entry, view, err = da._resolve(con, path, company, cut, identity_db)
        if err:
            return _trim_to_fit({**err, "say": SAY_CAUTION, **st.identity_note(cat)})

        pcache: dict = {}
        rev_cache: dict = {}
        ps = st.presentations(con, entry, cut, pcache)
        company_brief = da._brief(view)
        ye = st.year_end_month(con, entry.get("store_isins") or entry.get("all_isins"))
        pm = da._period_meta(ye)

        if frm or to:
            ps = [p for p in ps if (frm is None or p["date"] >= frm) and (to is None or p["date"] <= to)]

        # Chronological: oldest -> newest (respecting known_at timestamp and sha256 tie-break).
        chron = sorted(ps, key=lambda p: (str(p.get("known_at") or ""), p["sha256"]))
        if not chron:
            return _trim_to_fit({
                "found": False,
                "company": company_brief,
                "tracking_status": "no_earlier_match" if parsed_q else "inventory",
                "presentations": [],
                "presentations_total": 0,
                "presentations_shown": 0,
                "later_decks_checked": [],
                "earliest_match": None,
                "latest_match": None,
                "message": (
                    f"not found: no presentation held on or before {da._asof_desc(cut)}"
                    + (" in the requested date range" if (frm or to) else "")
                ),
                "say": SAY_CAUTION,
                **pm,
                **st.identity_note(cat),
            })

        has_pages_col = _deck_has_pages_col(con)
        scanned = [_scan_deck(con, d, has_pages_col, parsed_q, cut, rev_cache, year_end=ye) for d in chron]

        # ---- Inventory mode ----
        if parsed_q is None:
            total = len(scanned)
            page_slice = scanned[start : start + size]
            pres_out = [_inventory_entry(info, year_end=ye) for info in page_slice]
            out: dict[str, Any] = {
                "found": True,
                "mode": "inventory",
                "tracking_status": "inventory",
                "company": company_brief,
                "presentations": pres_out,
                "presentations_total": total,
                "presentations_shown": len(pres_out),
                "message": (
                    f"showing {len(pres_out)} of {total} PIT-visible presentation(s) chronologically "
                    f"(oldest to newest) with coverage, guidance/projection facts, and forward-looking slides."
                ),
                "say": SAY_CAUTION,
                **pm,
                **st.identity_note(cat),
            }
            if start:
                out["presentations_offset"] = start
            if total > start + len(pres_out):
                out["presentations_truncated"] = da._trunc(
                    len(pres_out), total,
                    f"call track_targets with offset={start + len(pres_out)} and limit={size}",
                    remaining=total - start - len(pres_out),
                    next_offset=start + len(pres_out),
                )
            return _trim_to_fit(out)

        # ---- Topic mode ----
        exact_decks = [x for x in scanned if x["matched_all"]]
        related_decks = [x for x in scanned if x["related_all"]]

        if not exact_decks and not related_decks:
            return _trim_to_fit({
                "found": False,
                "mode": "topic",
                "query": parsed_q["raw"],
                "query_tokens": parsed_q["query_tokens"],
                "topic_tokens": parsed_q["topic_tokens"],
                "tracking_status": "no_earlier_match",
                "company": company_brief,
                "earliest_match": None,
                "latest_match": None,
                "later_decks_checked": [],
                "matches": [],
                "presentations_checked": [_deck_ref(x) for x in scanned],
                "presentations_total": len(scanned),
                "message": (
                    f"not found: no exact or related-topic match for {parsed_q['raw']!r} across "
                    f"{len(scanned)} presentation(s) ({_format_deck_names(scanned)})."
                ),
                "say": SAY_CAUTION,
                **pm,
                **st.identity_note(cat),
            })

        if not exact_decks:
            # No exact phrase/all-token match anywhere, but partial topic matches exist.
            page_slice = related_decks[start : start + size]
            matches_out = [_match_entry(x, key="related_all", m_cap=4) for x in page_slice]
            out = {
                "found": True,
                "mode": "topic",
                "query": parsed_q["raw"],
                "query_tokens": parsed_q["query_tokens"],
                "topic_tokens": parsed_q["topic_tokens"],
                "tracking_status": "possible_rewording_or_update",
                "company": company_brief,
                "earliest_match": None,
                "latest_match": None,
                "later_decks_checked": [_later_entry(x) for x in scanned],
                "matches": matches_out,
                "matches_total": len(related_decks),
                "matches_shown": len(matches_out),
                "presentations_total": len(scanned),
                "message": (
                    f"no exact match for all tokens of {parsed_q['raw']!r}, but related topic tokens appear in "
                    f"{len(related_decks)} presentation(s) ({_format_deck_names(related_decks)}); inspect those slides "
                    f"for possible rewording or update."
                ),
                "say": SAY_CAUTION,
                **pm,
                **st.identity_note(cat),
            }
            if start:
                out["matches_offset"] = start
            if len(related_decks) > start + len(matches_out):
                out["matches_truncated"] = da._trunc(
                    len(matches_out), len(related_decks),
                    f"call track_targets with offset={start + len(matches_out)} and limit={size}",
                    remaining=len(related_decks) - start - len(matches_out),
                    next_offset=start + len(matches_out),
                )
            return _trim_to_fit(out)

        earliest = exact_decks[0]
        latest = exact_decks[-1]
        later = [x for x in scanned if _is_strictly_later(x["known_at"], latest["known_at"])]
        later_with_related = [x for x in later if x["related_all"]]
        later_incomplete = [x for x in later if (not x["fully_read"]) or x.get("newer_revision_unread")]
        latest_unread_rev = bool(latest.get("newer_revision_unread"))
        no_topic_tokens = len(parsed_q["topic_tokens"]) == 0

        if not later:
            if len(exact_decks) >= 2:
                status = "mentioned"
                msg = (
                    f"target wording matched in {len(exact_decks)} presentation(s), including the latest held deck "
                    f"{latest['sha256'][:8]} ({latest['date']}, {latest['period'] or 'period unknown'})."
                )
            else:
                status = "cannot_tell_no_later_decks_held"
                msg = (
                    f"matched in {earliest['sha256'][:8]} ({earliest['date']}, {earliest['period'] or 'period unknown'}), "
                    f"with no later presentation held on or before {da._asof_desc(cut)}."
                )
            if latest_unread_rev:
                msg += (
                    f" Note: latest matched deck {latest['sha256']} has an unstored newer revision "
                    f"{latest.get('replaced_by') or 'unknown'}."
                )
        elif later_with_related:
            status = "possible_rewording_or_update"
            msg = (
                f"exact wording last matched in {latest['sha256'][:8]} ({latest['date']}), and related topic tokens "
                f"appear in {len(later_with_related)} later presentation(s) ({_format_deck_names(later_with_related)}); "
                f"read those slides and other_forward_slides to check for rewording or updated targets."
            )
            if later_incomplete or latest_unread_rev:
                inc_list = ([latest] if latest_unread_rev else []) + later_incomplete
                msg += f" Incomplete coverage in later deck(s): {_format_incomplete(inc_list)}."
        elif later_incomplete or latest_unread_rev:
            inc_list = ([latest] if latest_unread_rev else []) + later_incomplete
            status = "not_mentioned_in_read_slides_incomplete_coverage"
            msg = (
                f"not mentioned in the read slides of later deck(s) ({_format_deck_names(later)}), "
                f"but coverage is incomplete: {_format_incomplete(inc_list)}. "
                f"Cannot conclude it is no longer mentioned across all later decks."
            )
        elif no_topic_tokens:
            status = "cannot_verify_no_topic_tokens"
            msg = (
                f"query {parsed_q['raw']!r} contains only numbers, units, or period labels (no topic tokens); "
                f"cannot verify absence across {len(later)} later presentation(s) ({_format_deck_names(later)}). "
                f"Add a topic word (e.g. segment, product, or metric name) and inspect other_forward_slides."
            )
        else:
            status = "no_longer_mentioned_in_later_read_decks"
            msg = (
                f"no exact or related-topic match in {len(later)} fully read later presentation(s) checked: "
                f"{_format_deck_names(later)}."
            )

        page_slice = exact_decks[start : start + size]
        matches_out = [_match_entry(x, key="matched_all", m_cap=4) for x in page_slice]
        later_out = [_later_entry(x) for x in later]

        out = {
            "found": True,
            "mode": "topic",
            "query": parsed_q["raw"],
            "query_tokens": parsed_q["query_tokens"],
            "topic_tokens": parsed_q["topic_tokens"],
            "tracking_status": status,
            "company": company_brief,
            "earliest_match": _match_entry(earliest, key="matched_all", m_cap=4),
            "latest_match": _match_entry(latest, key="matched_all", m_cap=4),
            "later_decks_checked": later_out,
            "later_decks_total": len(later),
            "matches": matches_out,
            "matches_total": len(exact_decks),
            "matches_shown": len(matches_out),
            "presentations_total": len(scanned),
            "message": msg,
            "say": SAY_CAUTION,
            **pm,
            **st.identity_note(cat),
        }
        if no_topic_tokens:
            out["no_topic_tokens_warning"] = True
        inc_for_out = ([latest] if latest_unread_rev else []) + later_incomplete
        if inc_for_out:
            out["incomplete_later_decks"] = [_incomplete_entry(x) for x in inc_for_out]
        if start:
            out["matches_offset"] = start
        if len(exact_decks) > start + len(matches_out):
            out["matches_truncated"] = da._trunc(
                len(matches_out), len(exact_decks),
                f"call track_targets with offset={start + len(matches_out)} and limit={size}",
                remaining=len(exact_decks) - start - len(matches_out),
                next_offset=start + len(matches_out),
            )
        return _trim_to_fit(out)
    finally:
        con.close()
