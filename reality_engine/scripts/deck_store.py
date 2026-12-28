"""One SQLite store for all investor presentations: reader archives -> checks -> labels -> measure names -> catalogue.

`build` adds presentations to the store. A presentation whose readings and code are unchanged is skipped; a changed one
is replaced inside one transaction; nothing else is rewritten. `ask` returns the best slides of one presentation.
No model call. Archives, PDFs, the catalogue and the names file are only read. See docs/DECK_STORE.md.

  python -X utf8 -m reality_engine.scripts.deck_store build --trial T --out T/store/decks.db --catalogue C.csv --names N.csv
  python -X utf8 -m reality_engine.scripts.deck_store ask --db T/store/decks.db --sha SHA --question "..."
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import gzip
import hashlib
import inspect
import json
import os
import pickle
import re
import sqlite3
import subprocess
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import deck_answer_store as answers
from reality_engine.scripts import deck_catalogue
from reality_engine.scripts import deck_fiscal_years
from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_label_evidence as evidence_checks
from reality_engine.scripts import deck_reader_check as checks
from reality_engine.scripts.deck_measure_map import clean
from reality_engine.scripts.deck_store_lookup import best_pages, evidence, live_sha, ranked  # noqa: F401

FIELDS = "region metric amount unit currency period basis entity series qualifiers reader_status uncertainty evidence other".split()
LABELS = ("period_type period_start period_end period_base period_source period_reason ends_after_filing period_rule period_status "
          "basis_value basis_source basis_rule basis_status scope_value scope_name scope_source scope_reason scope_rule scope_status "
          "nature nature_source scale scale_source figure_kind "
          "hint_period_type hint_period_start hint_period_end hint_period_base hint_period_rule "
          "hint_basis hint_basis_rule hint_scale hint_scope_value hint_scope_name hint_scope_rule").split()
FACT = ["deck_id", "page", "read_id", *FIELDS, "check_result", "doubt", "not_a_fact", "figure_seen", *LABELS]
CATALOGUE = "isin company_name symbol exchange sector known_at quarter quarter_source quarter_certain group_id duplicate kind title fiscal_calendar".split()
# presentations written per transaction: the most a kill or a power cut can cost
BLOCK_NEW, BLOCK_ADD = 1000, 100  # first build of a file; later additions
PARALLEL_MIN = 8
SMALL = ("deck_label_chooser", "deck_label_chooser/v1_20261222", "local", "trial cpu.py / ocr.py")  # the small model

SCHEMA = f"""
-- one presentation's fact and page rows are each one unbroken run of ids, so rows carry a small deck number, not the hash
CREATE TABLE IF NOT EXISTS deck(id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE, {",".join(CATALOGUE)}, pages INTEGER, context, signature,
    added_at, fact_lo INTEGER, fact_hi INTEGER, page_lo INTEGER, page_hi INTEGER);
CREATE TABLE IF NOT EXISTS read(id INTEGER PRIMARY KEY, deck_id INTEGER, record_id, reader, read_model, read_gateway, read_harness,
    prompt_fp, read_at, first_page INTEGER, last_page INTEGER);
CREATE TABLE IF NOT EXISTS page(id INTEGER PRIMARY KEY, deck_id INTEGER, page INTEGER, source, read_id INTEGER, heading, slide_heading,
    check_note, text BLOB);
CREATE TABLE IF NOT EXISTS fact(id INTEGER PRIMARY KEY, {",".join(FACT)});
CREATE TABLE IF NOT EXISTS measure_name(metric TEXT PRIMARY KEY, measure_id, unit_family, how) WITHOUT ROWID;
-- an original presentation and the revised one that replaces it from its own filing time (from the catalogue)
CREATE TABLE IF NOT EXISTS replaced_by(sha256 TEXT PRIMARY KEY, new_sha256, from_known_at, why) WITHOUT ROWID;
-- figures of a replaced presentation that no later one prints again: live until `until` (null: still live)
CREATE TABLE IF NOT EXISTS still_live(fact_id INTEGER PRIMARY KEY, until);
-- filled by the totals check (branch deck-totals); a replaced presentation drops its rows
CREATE TABLE IF NOT EXISTS total_check(fact_id INTEGER, rule, result, note, code_version, checked_at, PRIMARY KEY(fact_id, rule)) WITHOUT ROWID;
-- worked out once at build (or by refresh-links); question time only reads these rows
CREATE TABLE IF NOT EXISTS possible_revision(sha256 TEXT NOT NULL, other_sha256 TEXT NOT NULL, other_known_at, why, PRIMARY KEY(sha256, other_sha256)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS deck_conflict(sha256 TEXT PRIMARY KEY, clusters TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS revision_change(older_sha256 TEXT NOT NULL, newer_sha256 TEXT NOT NULL, changes TEXT, PRIMARY KEY(older_sha256, newer_sha256)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS fact_fts USING fts5(body, content='', contentless_delete=1, tokenize='porter unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(body, content='', contentless_delete=1, tokenize='porter unicode61');
"""
INDEXES = """
CREATE INDEX IF NOT EXISTS deck_isin ON deck(isin);
CREATE INDEX IF NOT EXISTS page_deck ON page(deck_id, page);
CREATE INDEX IF NOT EXISTS replaced_by_new ON replaced_by(new_sha256);
-- what an investor or a second-order calculation may use: business facts, no unsettled figure; names as in DECK_SECOND_ORDER.md
CREATE VIEW IF NOT EXISTS presentation_fact_all AS SELECT f.id AS fact_id, d.isin, d.company_name, d.sha256 AS deck_sha256,
    substr(d.known_at, 1, 10) AS filed_date, d.known_at, d.title AS deck_header, d.quarter, d.quarter_certain, d.group_id,
    d.duplicate, d.kind, f.page, p.slide_heading, p.source AS read_source, f.metric, f.amount, f.unit, f.currency, f.period,
    f.basis, f.entity, f.series, f.region, f.qualifiers, f.figure_kind, x.new_sha256 AS replaced_by, CASE WHEN s.fact_id IS NULL THEN x.from_known_at ELSE s.until END AS live_until,
    CASE WHEN f.figure_kind IS NULL OR m.unit_family IN ('percent', 'ratio', 'bps') THEN m.measure_id END AS measure_id,
    CASE WHEN f.figure_kind IS NULL OR m.unit_family IN ('percent', 'ratio', 'bps') THEN m.unit_family ELSE 'percent' END AS unit_family,
    CASE WHEN f.figure_kind = 'growth' THEN m.measure_id END AS growth_of, m.how AS measure_how,
    f.period_type, f.period_start, f.period_end, f.period_base, f.period_source, f.ends_after_filing, f.period_rule, f.period_status,
    f.basis_value, f.basis_source, f.basis_rule, f.basis_status, f.scope_value, f.scope_name, f.scope_source, f.scope_rule, f.scope_status,
    f.nature, f.scale, f.scale_source, f.hint_period_type, f.hint_period_start, f.hint_period_end, f.hint_period_base, f.hint_period_rule,
    f.hint_basis, f.hint_basis_rule, f.hint_scale, f.hint_scope_value, f.hint_scope_name, f.hint_scope_rule,
    f.check_result, f.figure_seen, f.reader_status, f.uncertainty, f.other, r.reader, r.read_model, r.prompt_fp, r.read_at
  FROM fact f JOIN deck d ON d.id = f.deck_id AND f.id BETWEEN d.fact_lo AND d.fact_hi
  JOIN page p ON p.deck_id = f.deck_id AND p.page = f.page
  LEFT JOIN read r ON r.id = f.read_id LEFT JOIN measure_name m ON m.metric = f.metric
  LEFT JOIN replaced_by x ON x.sha256 = d.sha256 LEFT JOIN still_live s ON s.fact_id = f.id
  WHERE f.not_a_fact IS NULL AND f.doubt IS NULL;
-- today's figures: one that a later presentation prints again (same measure, basis, part and period) is not among them. For a past day t read presentation_fact_all
-- WHERE known_at <= t AND (live_until IS NULL OR live_until > t).
CREATE VIEW IF NOT EXISTS presentation_fact AS SELECT * FROM presentation_fact_all WHERE live_until IS NULL;
"""


def code_version() -> str:
    """Changes when code that decides stored rows changes: this file, the labels, the reader check, and the two things taken
    from deck_answer_store. Lookup code is left out."""
    h = hashlib.sha256()
    for m in (sys.modules[__name__], labels, checks, evidence_checks, deck_catalogue, deck_fiscal_years):
        h.update(Path(m.__file__).read_bytes().replace(b"\r\n", b"\n"))
    h.update((inspect.getsource(answers.heading) + repr(answers.KEYS)).replace("\r\n", "\n").encode())
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- inputs
def replies(folders: list[Path], pack: bool = False) -> dict[str, list[dict]]:
    """{sha256: parsed reader replies, oldest first}; the same record in two archive copies counts once.
    With pack=True, rows are kept as compressed JSON bytes until a worker unpacks them."""
    seen: dict[str, dict] = {}
    for kind in ("valid", "quarantine"):
        for f in sorted(f for d in folders for f in (d / kind).glob("*.gz")):
            try:
                with gzip.open(f, "rt", encoding="utf-8") as h:
                    for line in h:
                        if (r := _reply(line, kind, pack)) and r["record_id"] not in seen:
                            seen[r["record_id"]] = r
            except (EOFError, zlib.error):  # a copy taken while the reader was writing
                continue
    out: dict[str, list[dict]] = collections.defaultdict(list)
    for r in sorted(seen.values(), key=lambda r: (r["read_at"], r["record_id"])):
        out[r["sha256"]].append(r)
    return out


def _reply(line: str, kind: str, pack: bool = False) -> dict | None:
    try:
        r = json.loads(line)
        event = (json.loads(r["raw_final_event"]) if r.get("raw_final_event") else {}).get("response") or {}
        text = "".join(c.get("text", "") for o in event.get("output", ()) if o.get("type") == "message"
                       for c in o.get("content", ()) if c.get("type") == "output_text")
        rows = [[x.get(k) for k in answers.KEYS] if isinstance(x, dict) else x for x in json.loads(text)]
    except (ValueError, TypeError, KeyError):
        return None
    rows = [["" if c is None else str(c) for c in x] for x in rows if isinstance(x, list) and len(x) == 15]
    route = str((r.get("model") or {}).get("route") or "")
    gateway, _, model = route.rpartition("/")
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    return {"sha256": r["doc"]["sha256"], "record_id": r["record_id"], "kind": kind,
            "rows": zlib.compress(payload, 1) if pack else rows, "reader": "strong reader",
            "read_model": model, "read_gateway": gateway, "read_harness": "subq_deck_archive",
            "prompt_fp": (r.get("prompt") or {}).get("template_sha256"), "read_at": r.get("completed_at") or "",
            "first": r["pages"]["first"], "last": r["pages"]["last"],
            "fp": hashlib.sha256(payload).hexdigest()}


def choose(deck_replies: list[dict]) -> tuple[dict, dict]:
    """{page: (rows, reply)} of the valid replies (the fuller reading wins) and of the latest rejected one-page replies."""
    good: dict = {}
    failed: dict = {}
    for r in deck_replies:
        if r["kind"] == "valid":
            for p in range(r["first"], r["last"] + 1):
                mine = [x for x in r["rows"] if x[0].strip() == str(p)]
                if mine and len(mine) >= len(good.get(p, ((), 0))[0]):
                    good[p] = mine, r
        elif r["first"] == r["last"] and r["rows"]:  # one page asked: the request names it, the row's own number is not used
            failed[r["first"]] = r["rows"], r
    return good, {p: v for p, v in failed.items() if p not in good}


Catalogues = Path | list[Path] | None


def _catalogue_rows(paths: Catalogues) -> list[dict]:
    """Later files override earlier rows by hash, including for revision matching."""
    rows = {}
    for path in [paths] if isinstance(paths, Path) else paths or []:
        with path.open(encoding="utf-8-sig", newline="") as h:
            rows.update((r["sha256"], r) for r in csv.DictReader(h))
    return list(rows.values())


def catalogue(path: Catalogues, shas: set[str]) -> dict[str, dict]:
    return {r["sha256"]: {**r, "group_id": r.get("group")} for r in _catalogue_rows(path) if r["sha256"] in shas}


_REVISED = re.compile(r"(?i)\b(?:revised|revision|corrigendum|amended|rectified|re-?submission)\b")
_LINK_DAYS = 180  # a revision filed later than this after the original is not linked


def revisions(path: Catalogues) -> dict[str, tuple]:
    """{original sha256: (revised sha256, its known_at, why)} from the catalogue.

    A revised filing replaces the one earlier presentation of the same company, quarter and kind, with all its copies (one
    duplicate group). With no earlier one, or several different ones, nothing is linked: the catalogue does not say which.
    """
    rows = _catalogue_rows(path)
    same: dict = collections.defaultdict(list)
    for r in rows:
        if r.get("isin") and r.get("quarter") and r.get("known_at") and r.get("quarter_certain") == "yes":
            same[r["isin"], r["quarter"], r.get("kind")].append(r)
    out: dict = {}
    for group in same.values():
        live: list = []  # presentations of this company and quarter not yet replaced, oldest first
        for r in sorted(group, key=lambda r: r["known_at"]):
            one = len({x.get("group") or x["sha256"] for x in live}) == 1
            if _REVISED.search(r.get("title") or "") and one and _days(live[-1]["known_at"], r["known_at"]) <= _LINK_DAYS:
                for x in live:
                    if x["sha256"] != r["sha256"]:
                        out[x["sha256"]] = (r["sha256"], r["known_at"], "revised filing of the same quarter")
                live = []
            live.append(r)
    return out


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def measure_names(path: Path | None) -> dict[str, tuple]:
    """{cleaned printed name: (measure_id, unit_family, how)} of the approved list."""
    if not path:
        return {}
    with path.open(encoding="utf-8-sig", newline="") as h:
        rows = list(csv.DictReader(h))
    out = {}
    for r in rows:
        if r["measure_id"]:
            out.setdefault(clean(r["printed_name"]), (r["measure_id"], r["unit_family"], r["how"]))
    return out


def company_names(path: Path | None) -> dict[str, str]:
    """{isin: name} of the company list, for presentations the catalogue does not hold."""
    if not path:
        return {}
    db = connect_ro(path)
    try:
        return dict(db.execute("SELECT isin,company_name FROM master_companies"))
    finally:
        db.close()


# ---------------------------------------------------------------- one presentation
class _PageView:
    """One text parse per page; text and words come from one text page and are cached. The layout dictionary is the
    native ``page.get_text("dict")`` main uses, byte for byte (cached here only because heading and slide-heading
    both read it)."""
    __slots__ = ("_page", "_tp", "_cache")
    def __init__(self, page):
        self._page = page
        self._tp = page.get_textpage(flags=195)
        self._cache = {}
    @property
    def rect(self):
        return self._page.rect
    def get_text(self, mode="text", *args, **kwargs):
        if not args and not kwargs:
            if mode == "text":
                if "text" not in self._cache:
                    self._cache["text"] = self._tp.extractText()
                return self._cache["text"]
            if mode == "words":
                if "words" not in self._cache:
                    self._cache["words"] = self._tp.extractWORDS()
                return self._cache["words"]
            if mode == "dict":
                if "dict" not in self._cache:
                    self._cache["dict"] = self._page.get_text("dict")
                return self._cache["dict"]
        return self._page.get_text(mode, *args, **kwargs)
    def get_texttrace(self, *args, **kwargs):
        return self._page.get_texttrace(*args, **kwargs)
    def __getattr__(self, name):
        return getattr(self._page, name)


def _unpack_reply(r: dict) -> dict:
    if isinstance(r.get("rows"), (bytes, bytearray)):
        return {**r, "rows": json.loads(zlib.decompress(r["rows"]))}
    return r


def filed_calendar(meta: dict, years: dict) -> dict:
    """The company's year end from its filed results, which beats the catalogue's guess from titles. {} when unproved."""
    mine = years.get(meta.get("isin"))
    if not mine or not meta.get("known_at"):
        return {}
    title, known = str(meta.get("title") or ""), str(meta["known_at"])
    month, sure = deck_catalogue.filed_year_end(mine, deck_catalogue.title_period_day(title, known))
    name = {3: "Mar", 6: "Jun", 9: "Sep", 12: "Dec"}[month]
    if not sure or name == meta.get("fiscal_calendar"):
        return {}
    quarter, source, certain = deck_catalogue.quarter_for_title(title, known, meta.get("kind"), month)
    return {"fiscal_calendar": name, "quarter": quarter, "quarter_source": source, "quarter_certain": certain}


def filed_years(results_db: Path | None) -> dict:
    """{isin: [(first day, last day)]} of every accepted filed financial year."""
    if results_db is None:
        return {}
    con = connect_ro(str(results_db))
    try:
        records = con.execute(deck_fiscal_years.QUERY).fetchall()
    finally:
        con.close()
    by: dict = collections.defaultdict(collections.Counter)
    for isin, _symbol, start, end, filings, _example in records:
        by[isin][(start, end)] += filings
    out = {isin: [(date.fromisoformat(s), date.fromisoformat(e)) for s, e in deck_fiscal_years.accepted(v)]
           for isin, v in by.items()}
    return {isin: v for isin, v in out.items() if v}


def slide_quarter(meta: dict, facts: list[dict]) -> dict:
    """When the title does not state the quarter: the latest quarter column (3 or more sure facts, ended before filing)."""
    if meta.get("quarter_source") == "title":
        return {}
    filed = str(meta.get("known_at") or "")[:10]
    ends = collections.Counter(f["period_end"] for f in facts if f.get("period_type") == "quarter" and f.get("period_end")
                               and f.get("period_status") == "settled" and not f.get("period_reason"))
    latest = max((e for e, n in ends.items() if n >= 3 and e < filed), default=None)
    if not latest:
        return {}
    end = date.fromisoformat(latest)
    month = {"Mar": 3, "Jun": 6, "Sep": 9, "Dec": 12}.get(meta.get("fiscal_calendar") or "Mar", 3)
    quarter = deck_catalogue.label_period_date(end, month)
    if not quarter:
        return {}
    old = meta.get("quarter")
    source = "slides"
    if old and old not in (quarter, "unknown"):
        source = f"slides; {meta.get('quarter_source')} gave {old}"
    return {"quarter": quarter, "quarter_source": source}


def rows_of(sha: str, base: Path, deck: dict, deck_replies: list[dict]) -> dict:
    """Every page and row of one presentation, checked and labelled; nothing is written here."""
    import pymupdf

    def small(what: str) -> tuple[dict, str]:
        f = base / what / f"{sha}.json.gz"
        if not f.exists():
            return {}, ""
        at = datetime.fromtimestamp(f.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        return {p["page"]: p for p in json.loads(gzip.decompress(f.read_bytes())).get("pages", ())}, at

    (cpu, cpu_at), (ocr, ocr_at) = small("cpu"), small("ocr")
    if any(isinstance(r.get("rows"), (bytes, bytearray)) for r in deck_replies):
        deck_replies = [_unpack_reply(r) for r in deck_replies]
    good, failed = choose(deck_replies)
    pages, facts, reads, texts, rows_for_labels = [], [], {}, [], []

    def read_key(r: dict) -> str:
        reads[r["record_id"]] = r
        return r["record_id"]

    positions = {}
    with pymupdf.open(base / "pdf" / deck["drive"]) as pdf:
        for no, pg in enumerate(pdf, 1):
            pg = _PageView(pg)
            rows, key, source, doubt, note = None, None, "small model", set(), None
            if no in good:
                raw, r = good[no]
                rows, key, source, result = raw, read_key(r), "reader", "passed"
            elif no in failed:
                raw, r = failed[no]
                v = checks.check(raw, pg)
                if v["ok"]:
                    rows, key, source, result = raw, read_key(r), "reader, second look", "passed second look"
                    doubt = {a for a, _ in v["doubtful"]}
                else:
                    note = f"reader reply rejected: {len(v['missing'])} printed figures missing, {len(v['doubtful'])} doubtful"
            if rows is None:
                use_ocr = "rows" in ocr.get(no, {})
                found = (ocr if use_ocr else cpu).get(no, {}).get("rows") or ()
                rows = [["", "", y["metric"], str(y["v"]), y["unit"] or "", "", y["per"] or "", *[""] * 8] for y in found]
                result = "unchecked"
                if rows:
                    at = ocr_at if use_ocr else cpu_at
                    key = read_key({"record_id": "ocr" if use_ocr else "cpu", "reader": SMALL[0], "read_model": SMALL[1],
                                    "read_gateway": SMALL[2], "read_harness": SMALL[3], "prompt_fp": None, "read_at": at,
                                    "first": None, "last": None})
            if rows:
                positions[no] = pg.get_text("words")
            raw_text = pg.get_text()
            slide = checks.slide_numbers(raw_text)  # the slide's own text only, never our OCR of the picture
            texts.append(raw_text)
            text = raw_text if len(raw_text.split()) >= 20 else raw_text + " " + (ocr.get(no, {}).get("text") or "")
            pages.append({"page": no, "source": source, "read": key, "heading": answers.heading(pg),
                          "slide_heading": labels.slide_heading(pg), "check_note": note, "text": text})
            for x in rows:
                f = dict(zip(FIELDS, x[1:]))
                f.update(page=no, read=key, check_result=result, doubt=None,
                         not_a_fact=labels.set_aside(f) or None, figure_seen=checks.figure_seen(f["amount"], slide))
                if doubt and checks.figures(f["amount"]) & doubt:
                    f.update(check_result="doubtful", doubt=1)
                facts.append(f)

    heads = {p["page"]: p["slide_heading"] for p in pages}
    for f in facts:
        rows_for_labels.append({**{k: f[k] for k in FIELDS[:10]}, "sha": sha, "page": f["page"], "symbol": deck.get("symbol") or "",
                                "heading": heads[f["page"]], "company": deck.get("company_name") or "",
                                "filed": deck.get("known_at") or "", "doubt": f["doubt"],
                                "not_a_fact": f["not_a_fact"], "check_result": f["check_result"],
                                "evidence": f["evidence"]})
    parts = labels.learn_parts(rows_for_labels)
    supporting_pages = labels.part_pages(rows_for_labels)
    filed_year = labels.filed_year_from_calendar(deck.get("fiscal_calendar"))
    year = labels.learn_calendar(rows_for_labels, filed_year)
    context = labels.deck_context(texts, deck.get("title") or "", str(deck.get("known_at") or ""), year)
    page_periods = {p["page"]: [p["text"]] for p in pages}
    for row in rows_for_labels:
        row["context"] = context
        if not row["doubt"] and not row["not_a_fact"]:
            page_periods[row["page"]].extend(str(row[field] or "") for field in ("period", "series", "region"))
    calendars = {no: labels.slide_calendar(" ".join(items), year) for no, items in page_periods.items()}
    steps = labels.quarterly_pages(rows_for_labels)
    titled, noted = labels.title_basis(rows_for_labels), labels.note_basis(rows_for_labels)
    for f, row in zip(facts, rows_for_labels):
        no = row["page"]
        # For a bare quarter, a deck guess can supply a hint only. Explicit FY always uses the filed year.
        kind = year
        if labels.unmarked_period(row["period"] or row["series"]):
            kind = calendars[no] or year or "fy"
            row["calendar_unproven"] = not calendars[no]
        f.update(flatten(labels.label_row(row, parts, kind, no in steps, titled.get(no), noted.get(no))["labels"]))
    by_page = collections.defaultdict(list)
    for f in facts:
        by_page[f["page"]].append(f)
    page_texts = {p["page"]: p["text"] for p in pages}
    for no, group in by_page.items():
        evidence_checks.reconcile(group, positions[no], str(deck.get("known_at") or ""), year,
                                  calendar_kind=calendars[no], heading=heads[no], supporting_pages=supporting_pages,
                                  parts=parts, company=deck.get("company_name") or "", symbol=deck.get("symbol") or "",
                                  page_text=page_texts.get(no, ""))
    return {"pages": pages, "facts": facts, "reads": reads, "context": json.dumps(context, ensure_ascii=False)}


def flatten(got: dict) -> dict:
    """The label columns. A deck-wide default is only a hint: it goes to the hint_ columns and nowhere else."""
    period, basis, scope, nature, scale = (got[k] for k in ("period", "basis", "scope", "nature", "scale"))
    out = dict.fromkeys(LABELS)
    if period.get("source") == "deck_default":
        out.update(hint_period_type=period["type"], hint_period_start=period["start"], hint_period_end=period["end"],
                   hint_period_rule="deck_default", period_status="unsettled")
    else:
        base = period.get("base") or {}
        after = period.get("ends_after_filing")
        out.update(period_type=period["type"], period_start=period["start"], period_end=period["end"],
                   period_base=json.dumps(base) if base else None, period_source=period.get("source"),
                   period_reason=period.get("reason") or None, ends_after_filing=None if after is None else int(after),
                   period_rule=period.get("rule"),
                   period_status="settled" if (period["type"] or period["end"]) else None)
    if basis.get("source") == "deck_default":
        out.update(hint_basis=basis["value"], hint_basis_rule="deck_default", basis_status="unsettled")
    else:
        out.update(basis_value=basis["value"], basis_source=basis.get("source"), basis_rule=basis.get("rule"),
                   basis_status="settled" if basis.get("value") else None)
    if scale.get("source") == "deck_default":
        out["hint_scale"] = scale["value"]
    else:
        out.update(scale=scale["value"], scale_source=scale.get("source"))
    out.update(scope_reason=scope.get("reason") or None, nature_source=nature.get("source"))
    for k, empty in (("period_reason", "no period in row or heading"), ("scope_reason", "nothing names the scope"),
                     ("nature_source", "none said")):
        out[k] = None if out[k] == empty else out[k]
    out["figure_kind"] = got.get("figure_kind")
    if got.get("basis_hint") and not out["hint_basis"]:
        out["hint_basis"] = got["basis_hint"]["value"]
        out["hint_basis_rule"] = got["basis_hint"].get("rule") or "section_heading_basis"
        if not out["basis_value"]:
            out["basis_status"] = "unsettled"
    out.update(scope_value=scope["value"], scope_name=scope.get("name") or None, scope_source=scope.get("source"),
               scope_rule=scope.get("rule"), scope_status="settled" if scope["value"] else None, nature=nature["value"])
    return out


def remove(db: sqlite3.Connection, sha: str) -> None:
    deck, flo, fhi, plo, phi = db.execute("SELECT id,fact_lo,fact_hi,page_lo,page_hi FROM deck WHERE sha256=?", (sha,)).fetchone()
    db.execute("DELETE FROM total_check WHERE fact_id BETWEEN ? AND ?", (flo, fhi))
    for t, lo, hi in (("fact", flo, fhi), ("page", plo, phi)):
        db.execute(f"DELETE FROM {t}_fts WHERE rowid BETWEEN ? AND ?", (lo, hi))
        db.execute(f"DELETE FROM {t} WHERE id BETWEEN ? AND ?", (lo, hi))
    db.execute("DELETE FROM read WHERE id IN (SELECT id FROM read WHERE deck_id=?)", (deck,))
    db.execute("DELETE FROM deck WHERE id=?", (deck,))


def insert(db: sqlite3.Connection, sha: str, meta: dict, got: dict, signature: str) -> None:
    deck = db.execute(f"INSERT INTO deck(sha256,{','.join(CATALOGUE)},pages,context,signature,added_at) VALUES({','.join('?' * (len(CATALOGUE) + 5))})",
               (sha, *(meta.get(k) for k in CATALOGUE), len(got["pages"]), got["context"], signature,
                datetime.now().astimezone().isoformat(timespec="seconds"))).lastrowid
    fact_lo, page_lo = (db.execute(f"SELECT coalesce(max(id),0)+1 FROM {t}").fetchone()[0] for t in ("fact", "page"))
    ids = {}
    for key, r in got["reads"].items():
        ids[key] = db.execute("INSERT INTO read(deck_id,record_id,reader,read_model,read_gateway,read_harness,prompt_fp,read_at,first_page,last_page) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?)", (deck, r["record_id"], r["reader"], r["read_model"], r["read_gateway"],
                                                           r["read_harness"], r["prompt_fp"], r["read_at"], r["first"], r["last"])).lastrowid
    heads, statements = {}, collections.defaultdict(list)
    for p in got["pages"]:
        heads[p["page"]] = p["heading"]
    insert_fact = f"INSERT INTO fact({','.join(FACT)}) VALUES({','.join('?' * len(FACT))})"
    for f in got["facts"]:
        # a label reason that only repeats that nothing was found is left out
        row = {**f, "deck_id": deck, "read_id": ids.get(f["read"])}
        i = db.execute(insert_fact, [row[k] if row[k] != "" else None for k in FACT]).lastrowid
        if f["not_a_fact"] == "no figure" and f["check_result"] != "unchecked":  # statements are searched as page text
            statements[f["page"]].append(" ".join(f[k] for k in FIELDS[:10] if f[k]))
        if not f["not_a_fact"] and not f["doubt"]:
            body = [heads[f["page"]], f["region"], f["metric"], f["metric"], f["unit"], f["period"],
                    *(f[k] for k in ("basis", "entity", "series", "qualifiers"))]
            db.execute("INSERT INTO fact_fts(rowid,body) VALUES(?,?)", (i, " ".join(c for c in body if c)))
    for p in got["pages"]:
        text = "\n".join([p["text"], *statements[p["page"]]])
        i = db.execute("INSERT INTO page(deck_id,page,source,read_id,heading,slide_heading,check_note,text) VALUES(?,?,?,?,?,?,?,?)",
                       (deck, p["page"], p["source"], ids.get(p["read"]), p["heading"] or None, p["slide_heading"] or None,
                        p["check_note"], zlib.compress(text.encode("utf-8", "replace"), 6))).lastrowid
        db.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (i, text))
    db.execute("""UPDATE deck SET fact_lo=?, fact_hi=(SELECT max(id) FROM fact), page_lo=?, page_hi=(SELECT max(id) FROM page)
                  WHERE id=?""", (fact_lo, page_lo, deck))


def _revisions(db: sqlite3.Connection, links: dict) -> None:
    """Bring the small replaced_by table up to date; only changed rows are written."""
    have = {r[0]: r[1:] for r in db.execute("SELECT sha256,new_sha256,from_known_at,why FROM replaced_by")}
    for sha, want in links.items():
        if have.get(sha) != want:
            db.execute("INSERT OR REPLACE INTO replaced_by VALUES(?,?,?,?)", (sha, *want))
    for sha in have.keys() - links.keys():
        db.execute("DELETE FROM replaced_by WHERE sha256=?", (sha,))


# ---------------------------------------------------------------- build
_REQUIRED_DECK = {"sha256", "signature", "added_at", "fact_lo", "fact_hi", "page_lo", "page_hi"} | set(CATALOGUE)
_REQUIRED_VIEW = {"figure_seen", "reader_status", "uncertainty", "other"}


def _recover(path: Path) -> None:
    """Roll back a hot journal left by a killed build, before anything inspects the file. Errors propagate."""
    db = sqlite3.connect(path)
    try:
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        db.close()


def _schema_current(path: Path) -> bool:
    """Whether an existing SQLite file has every column/show column this build writes. An inspection error stops the
    run; it is never read as an old schema."""
    if not path.exists():
        return False
    _recover(path)
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        fact_cols = {r[1] for r in db.execute("PRAGMA table_info(fact)")}
        deck_cols = {r[1] for r in db.execute("PRAGMA table_info(deck)")}
        if not set(FACT) <= fact_cols or not _REQUIRED_DECK <= deck_cols:
            return False
        view_cols = [d[0] for d in db.execute("SELECT * FROM presentation_fact_all LIMIT 0").description]
        return _REQUIRED_VIEW <= set(view_cols)
    finally:
        db.close()


def _stored_shas(path: Path) -> set[str]:
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return {r[0] for r in db.execute("SELECT sha256 FROM deck")}
    finally:
        db.close()


_META_SQL = ("SELECT d.sha256, d.isin, d.known_at, "
             "CASE WHEN d.fact_lo IS NULL OR d.fact_hi IS NULL THEN 0 ELSE max(d.fact_hi - d.fact_lo + 1, 0) END, "
             "(SELECT count(*) FROM read r WHERE r.deck_id = d.id) FROM deck d")


def _stored_meta(path: Path) -> dict[str, tuple]:
    """{sha256: (isin, known_at, fact count, reply count)} of a store file, for the shrink guard."""
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return {r[0]: r[1:] for r in db.execute(_META_SQL)}
    finally:
        db.close()


def _read_fingerprint(meta_path: Path) -> str | None:
    try:
        return json.loads(meta_path.read_text(encoding="utf-8")).get("inputs")
    except (OSError, ValueError, AttributeError):
        return None


def _write_fingerprint(meta_path: Path, value: str) -> None:
    tmp = meta_path.with_name(meta_path.name + ".tmp")
    tmp.write_text(json.dumps({"inputs": value}), encoding="utf-8")
    os.replace(tmp, meta_path)


def _set_aside(building: Path, meta_path: Path) -> Path:
    """Move a `.building` file that does not belong to today's inputs aside under another name; never delete it."""
    n = 1
    while (dest := building.with_name(building.name + f".set-aside-{n}")).exists():
        n += 1
    os.replace(building, dest)
    for suffix in ("-journal", "-wal", "-shm"):
        src, dst = building.with_name(building.name + suffix), dest.with_name(dest.name + suffix)
        if src.exists():
            os.replace(src, dst)
    if meta_path.exists():
        os.replace(meta_path, meta_path.with_name(meta_path.name + f".set-aside-{n}"))
    return dest


@contextlib.contextmanager
def _build_lock(out: Path):
    """Serialize builds of one store path; a waiting build runs after the first finishes."""
    out.parent.mkdir(parents=True, exist_ok=True)
    lock_path = out.with_name(out.name + ".lock")
    f = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"\0")
                f.flush()
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            try:
                yield
            finally:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


CHILD_TIMEOUT = 600  # seconds for one presentation in its child process


def _pack(payload) -> bytes:
    return zlib.compress(pickle.dumps(payload, protocol=4), 1)


def _rows_child_main() -> int:
    """Child process entry: read one task (compressed pickle on stdin), write the rows or the error to stdout."""
    # PyMuPDF prints its messages to stdout; from here on they go to stderr, so only the result is on the pipe.
    pipe = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        sha, base, meta, mine = pickle.loads(zlib.decompress(sys.stdin.buffer.read()))
        payload = rows_of(sha, Path(base), meta, mine)
    except Exception as e:  # an ordinary error is reported, not hidden in a dying process
        payload = {"__error__": f"{type(e).__name__}: {e}"[:500]}
    with pipe:
        pipe.write(_pack(payload))
    return 1 if "__error__" in payload else 0


def _child_outcome(rc: int, data: bytes | None) -> tuple[dict | None, str | None]:
    """(rows, None) for a finished child, (None, reason) for a recorded error or a child that died."""
    payload = None
    if data:
        try:
            payload = pickle.loads(zlib.decompress(data))
        except Exception:
            payload = None
    if isinstance(payload, dict) and "__error__" in payload:
        return None, payload["__error__"]
    if rc == 0 and payload is not None:
        return payload, None
    if rc == 0:
        return None, "child process finished without a result"
    return None, f"child process died (exit {rc}); the PDF may crash the drawing program"


def _repo_root() -> Path:
    """The folder holding the reality_engine package, for child processes (the module may be loaded from a copy)."""
    for cand in (Path(__file__).resolve().parents[2], Path.cwd(), *[Path(p or ".") for p in sys.path]):
        if (cand / "reality_engine" / "scripts" / "deck_store.py").exists():
            return cand.resolve()
    return Path(__file__).resolve().parents[2]


def _run_rows_task(task) -> tuple[str, dict | None, str | None]:
    """Run one presentation in a child process of its own, so a native crash in the PDF program cannot end the build
    (the same reason ``deck_full_run.crashes`` asks in a separate process). A child that cannot even start
    (``OSError``, e.g. insufficient memory) is retried here a few times; a persistent failure propagates so the
    parent can reduce concurrency and finally mark the presentation."""
    sha = task[0]
    root = _repo_root()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    data = _pack(task)
    for attempt in range(3):
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "reality_engine.scripts.deck_store",
                                "_rows-one"],
                               input=data, capture_output=True, timeout=CHILD_TIMEOUT, cwd=str(root), env=env,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            break
        except subprocess.TimeoutExpired:
            return sha, None, f"child process timed out after {CHILD_TIMEOUT} s; the PDF may hang the drawing program"
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.5)
    got, reason = _child_outcome(r.returncode, r.stdout)
    return sha, got, reason


def _small_files(base: Path, sha: str) -> list:
    out = []
    for what in ("cpu", "ocr"):
        f = base / what / f"{sha}.json.gz"
        if f.exists():
            out.append([hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_mtime_ns])
    return out


def _signature(version: str, mine: list[dict], small: list, meta: dict) -> str:
    replies = [[r["record_id"], r["kind"], r["reader"], r["read_model"], r["read_gateway"], r["read_harness"],
                r["prompt_fp"], r["read_at"], r["first"], r["last"], r.get("fp")] for r in mine]
    return hashlib.sha256(json.dumps([version, replies, small, [meta.get(k) for k in CATALOGUE]],
                                     ensure_ascii=False).encode()).hexdigest()


def _worker_count(workers: int | None, items: int) -> int:
    if items < PARALLEL_MIN:
        return 1
    if workers is None:
        env = os.environ.get("DECK_BUILD_WORKERS", "")
        workers = int(env) if env.isdigit() and int(env) > 0 else min(os.cpu_count() or 1, 8)
    return max(1, min(int(workers), items))


def _deck_lists(trial: Path, only: set[str] | None) -> dict:
    """The trial's deck lists, read under the output lock by the caller. A missing list is never read as an empty
    one: the root list must be there, and a ``b`` folder that is there must hold its list too."""
    paths = [trial / "all.json"]
    if (trial / "b").is_dir():
        paths.append(trial / "b" / "all.json")
    decks: dict = {}
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"deck list missing: {path}; the store is untouched")
        for d in json.loads(path.read_text(encoding="utf-8")):
            decks[d["sha256"]] = (path.parent, d)
    if not decks:
        raise OSError(f"deck lists name no presentations: {', '.join(str(p) for p in paths)}; the store is untouched")
    if only is not None:
        decks = {sha: v for sha, v in decks.items() if sha in only}
        if not decks:
            raise OSError("the named decks are not in the deck lists; the store is untouched")
    return decks


def _archive_folders(trial: Path, archives: list[Path] | None) -> list[Path]:
    if archives:
        for a in archives:
            if not Path(a).is_dir():
                raise FileNotFoundError(f"reader archive missing: {a}; the store is untouched")
        return list(archives)
    root = trial / "arc"
    found = sorted(p for p in root.glob("*/*/archive") if p.is_dir()) if root.is_dir() else []
    if not found:
        raise FileNotFoundError(f"no reader archive under {root}; the store is untouched")
    return found


def build(trial: Path, out: Path, catalogue_csv: Catalogues = None, names_csv: Path | None = None,
          archives: list[Path] | None = None, only: set[str] | None = None, companies_db: Path | None = None,
          workers: int | None = None, remove: set[str] | None = None, allow_shrink: bool = False,
          results_db: Path | None = None) -> dict:
    """Add every presentation of the trial's deck lists that is new or changed. Nothing is removed by absence:
    only the presentations named in ``remove`` leave the store. A presentation whose inputs shrank against the
    store (fewer replies or facts, a lost ISIN or filing time) is kept as stored and named in ``kept`` unless
    ``allow_shrink``. Returns counts; ``errors`` names the decks that failed (they are skipped and recorded,
    the rest are built)."""
    start = time.time()
    if results_db is None and companies_db is not None:
        beside = Path(companies_db).with_name("results_xbrl.db")
        results_db = beside if beside.exists() else None
    out.parent.mkdir(parents=True, exist_ok=True)
    with _build_lock(out):
        decks = _deck_lists(trial, only)
        return _build_locked(trial, out, decks, catalogue_csv, names_csv, archives, only, companies_db,
                             workers, start, set(remove or ()), allow_shrink, results_db)


def _build_locked(trial: Path, out: Path, decks: dict, catalogue_csv: Catalogues, names_csv: Path | None,
                  archives: list[Path] | None, only: set[str] | None, companies_db: Path | None,
                  workers: int | None, start: float, remove_shas: set[str], allow_shrink: bool,
                  results_db: Path | None = None) -> dict:
    # Every input is checked before the store is touched; a missing input stops the build with the store intact.
    folders = _archive_folders(trial, archives)
    for p in ([catalogue_csv] if isinstance(catalogue_csv, Path) else catalogue_csv or []):
        if not Path(p).exists():
            raise FileNotFoundError(f"catalogue missing: {p}; the store is untouched")
    for p, what in ((names_csv, "names file"), (companies_db, "companies database"), (results_db, "filed results database")):
        if p is not None and not Path(p).exists():
            raise FileNotFoundError(f"{what} missing: {p}; the store is untouched")
    read = replies(folders, pack=True)
    known = catalogue(catalogue_csv, set(decks))
    names = company_names(companies_db)
    years = filed_years(results_db)
    version = code_version()
    entries = []
    for sha in sorted(decks):
        if sha in remove_shas:
            continue
        base, deck = decks[sha]
        meta = {**deck, "company_name": deck.get("company_name") or names.get(deck.get("isin")),
                **dict.fromkeys(("quarter", "quarter_certain", "group_id", "duplicate", "kind"), "unknown"), **known.get(sha, {})}
        meta.update(filed_calendar(meta, years))
        mine = read.get(sha, [])
        signature = _signature(version, mine, _small_files(base, sha), meta)
        entries.append((sha, base, deck, meta, mine, signature))
    fingerprint = hashlib.sha256(json.dumps([[sha, sig] for sha, _, _, _, _, sig in entries]).encode()).hexdigest()
    old_schema, stored = False, set()
    if out.exists():
        old_schema = not _schema_current(out)  # recovers a hot journal first; inspection errors propagate
        stored = _stored_shas(out)
    if old_schema and only is not None:
        raise RuntimeError("subset build refused: the store has an older schema, so a selection would replace the "
                           "whole store; run a full build to rebuild every presentation")
    if only is None and (gone := sorted(stored - set(decks) - remove_shas)):
        raise OSError(f"deck list is shorter: {len(gone)} stored presentation(s) are no longer listed "
                      f"({', '.join(gone[:3])}); name them with --remove to remove them; the store is untouched")
    rebuild = (not out.exists()) or old_schema
    building = out.with_name(out.name + ".building")
    meta_path = out.with_name(out.name + ".building.meta.json")
    fresh = True
    if rebuild and building.exists():
        _recover(building)
        if _read_fingerprint(meta_path) == fingerprint and _schema_current(building):
            fresh = False  # resumed only when its recorded inputs are the same as today's
        else:
            _set_aside(building, meta_path)
    path = building if rebuild else out
    block = BLOCK_NEW if rebuild else BLOCK_ADD
    db = sqlite3.connect(path, isolation_level=None)
    n: collections.Counter = collections.Counter()
    errors: list[dict] = []
    try:
        db.execute("PRAGMA journal_mode=TRUNCATE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA cache_size=-262144")
        db.execute("PRAGMA temp_store=MEMORY")
        db.executescript(SCHEMA)
        db.executescript(INDEXES)  # ssd-ok: two small indexes, keys arrive in ascending order; replacing and resuming need them
        if rebuild and fresh:
            _write_fingerprint(meta_path, fingerprint)
        have = dict(db.execute("SELECT sha256,signature FROM deck"))
        target_meta = {r[0]: r[1:] for r in db.execute(_META_SQL)}
        old_meta = _stored_meta(out) if old_schema else {}

        def shrink_why(entry, ref: dict) -> str | None:
            sha, _, _, meta, mine, _ = entry
            old = ref.get(sha)
            if not old:
                return None
            why = []
            if len(mine) < old[3]:
                why.append(f"replies {old[3]}->{len(mine)}")
            if old[0] and not meta.get("isin"):
                why.append("ISIN lost")
            if old[1] and not meta.get("known_at"):
                why.append("filing time lost")
            return "; ".join(why) or None

        plan, kept_pre = [], []
        kept_old = False
        for e in entries:
            if have.get(e[0]) == e[5]:
                continue
            why = None if allow_shrink else shrink_why(e, target_meta)
            why_old = None if allow_shrink else shrink_why(e, old_meta)
            if why or why_old:
                kept_pre.append((e, why or why_old))
                kept_old = kept_old or why_old is not None
            else:
                plan.append(e)
        n["skipped"] = len(entries) - len(plan) - len(kept_pre)
        kept: list[dict] = []
        has_error_table = [db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='build_error'").fetchone() is not None]

        def note(sha: str, reason: str, lst: list, key: str) -> None:
            db.execute("CREATE TABLE IF NOT EXISTS build_error(sha256 TEXT PRIMARY KEY, reason TEXT, at TEXT) WITHOUT ROWID")
            has_error_table[0] = True
            db.execute("INSERT OR REPLACE INTO build_error VALUES(?,?,?)",
                       (sha, reason[:500], datetime.now().astimezone().isoformat(timespec="seconds")))
            lst.append({"sha256": sha, "reason": reason[:500]})
            n[key] += 1
            db.execute("COMMIT")
            db.execute("BEGIN")

        def record_error(sha: str, reason: str) -> None:
            """A failed presentation is skipped, recorded in the store and reported; the others are built."""
            note(sha, reason, errors, "failed")

        def record_kept(sha: str, reason: str) -> None:
            """A presentation whose inputs shrank keeps its stored rows; it is named in the result."""
            note(sha, reason, kept, "kept")

        db.execute("BEGIN")
        for sha in sorted(set(have) & remove_shas):
            remove(db, sha)
            n["removed"] += 1
        for e, why in kept_pre:
            record_kept(e[0], f"kept, input shrank: {why}")
        wc = _worker_count(workers, len(plan))
        tasks = [(sha, str(base), {**meta, "drive": deck["drive"]}, mine)
                 for sha, base, deck, meta, mine, _ in plan]
        width = wc
        ex = ThreadPoolExecutor(max_workers=width) if plan else None
        futures: dict[int, object] = {}
        i = 0
        try:
            while i < len(plan):
                sha, base, deck, meta, mine, signature = plan[i]
                # Keep only a bounded window of children ahead of the writer, and insert in plan order.
                for j in range(i, min(len(plan), i + width * 2 + 1)):
                    if j not in futures:
                        futures[j] = ex.submit(_run_rows_task, tasks[j])
                try:
                    _, got, reason = futures.pop(i).result()
                except OSError as e:  # a child could not start (e.g. insufficient memory): fewer workers, down to one
                    if width > 1:
                        ex.shutdown(wait=False, cancel_futures=True)
                        width -= 1
                        ex = ThreadPoolExecutor(max_workers=width)
                        futures.clear()
                        continue
                    record_error(sha, f"worker could not start: {type(e).__name__}: {e}")
                    i += 1
                    continue
                if got is None:
                    record_error(sha, reason or "unknown error")
                    i += 1
                    continue
                if not allow_shrink:
                    shrank = None
                    for ref, is_old in ((target_meta, False), (old_meta, True)):
                        old = ref.get(sha)
                        if old and len(got["facts"]) < old[2]:
                            shrank = f"kept, input shrank: facts {old[2]}->{len(got['facts'])}"
                            kept_old = kept_old or is_old
                            break
                    if shrank:
                        record_kept(sha, shrank)
                        i += 1
                        continue
                if sha in have:
                    remove(db, sha)
                insert(db, sha, {**meta, **slide_quarter(meta, got["facts"])}, got, signature)
                if has_error_table[0]:  # a presentation that now succeeds loses its old error
                    db.execute("DELETE FROM build_error WHERE sha256=?", (sha,))
                n["replaced" if sha in have else "added"] += 1
                n["pages"] += len(got["pages"])
                n["rows"] += len(got["facts"])
                if (n["added"] + n["replaced"]) % block == 0:
                    db.execute("COMMIT")
                    db.execute("BEGIN")
                i += 1
        finally:
            if ex is not None:
                ex.shutdown(wait=True, cancel_futures=True)
        _names(db, measure_names(names_csv))
        from reality_engine.scripts import deck_ask_store as _ask_store

        links = revisions(catalogue_csv) if catalogue_csv else {}
        plan = _ask_store.plan_metadata(db, links)
        _ask_store.apply_metadata(db, plan)
        db.execute("COMMIT")
    finally:
        db.close()
    published = True
    if rebuild:
        # An upgrade that would lose a presentation the old store holds publishes nothing: the old store stays and the
        # .building is kept for retry. A PDF that never could be read was not in the old store and does not block it.
        if old_schema and (kept_old or any(e["sha256"] in old_meta for e in errors)):
            published = False
        else:
            path.replace(out)
            meta_path.unlink(missing_ok=True)
    return {"decks": len(decks), **n, "seconds": round(time.time() - start, 1), "bytes": out.stat().st_size,
            "code_version": version, "workers": wc, "rebuilt": old_schema, "published": published,
            "errors": errors, "kept": kept}


def _names(db: sqlite3.Connection, names: dict) -> None:
    """Bring the small name table up to date; only changed rows are written. No presentation is touched."""
    if not names:
        return
    have = {r[0]: r[1:] for r in db.execute("SELECT metric,measure_id,unit_family,how FROM measure_name")}
    for metric, in db.execute("SELECT DISTINCT metric FROM fact WHERE metric IS NOT NULL").fetchall():
        want = names.get(clean(metric))
        if want and have.get(metric) != want:
            db.execute("INSERT OR REPLACE INTO measure_name VALUES(?,?,?,?)", (metric, *want))
        elif not want and metric in have:
            db.execute("DELETE FROM measure_name WHERE metric=?", (metric,))


def _live_store_path(path: Path) -> bool:
    p = path.resolve()
    live_roots = [Path.cwd() / "out", _repo_root() / "out", _repo_root() / "reality_engine" / "data",
                  Path("C:/Users/user1/Downloads/Info_Diffusion_Model"), Path("C:/RE")]
    if any(p == r or r in p.parents for r in live_roots):
        return True
    return p.name.lower() == "exam.db"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--trial", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--catalogue", action="append", type=Path)
    b.add_argument("--names", type=Path)
    b.add_argument("--companies", type=Path, help="company list database, for decks the catalogue does not hold")
    b.add_argument("--results", type=Path, help="filed results database that proves year ends; default results_xbrl.db beside --companies")
    b.add_argument("--archive", type=Path, action="append", help="folder holding valid/ and quarantine/; repeatable")
    b.add_argument("--decks", type=Path, help="JSON list of deck sha256 values; default all")
    b.add_argument("--remove", type=Path, help="JSON list of deck sha256 values to remove; the only way decks leave")
    b.add_argument("--allow-shrink", action="store_true",
                   help="allow a presentation to lose replies, facts, its ISIN or its filing time against the store")
    b.add_argument("--workers", type=int, help="parallel child processes, one per presentation (default CPU count capped at 8)")
    sub.add_parser("_rows-one", help="child process: compute one presentation (compressed pickle on stdin/stdout)")
    a = sub.add_parser("ask")
    a.add_argument("--db", type=Path, required=True)
    a.add_argument("--sha", required=True)
    a.add_argument("--question", required=True)
    a.add_argument("--pages", type=int, default=5)
    a.add_argument("--as-of", help="date or time; a revision filed later is not used")
    r = sub.add_parser("refresh-links", help="refresh stored revision links, possible revisions and conflicts (dry run unless --write)")
    r.add_argument("--db", type=Path, required=True)
    r.add_argument("--write", action="store_true", help="write only to this --db store; live stores are refused")
    o = p.parse_args(argv)
    if o.cmd == "_rows-one":
        return _rows_child_main()
    if o.cmd == "refresh-links":
        if not o.db.exists():
            print(json.dumps({"error": f"store not found: {o.db}"}))
            return 2
        if o.write and _live_store_path(o.db):
            print(json.dumps({"error": "refusing to write a live store; copy it and pass the copy"}))
            return 2
        from reality_engine.scripts import deck_ask_store as _ask_store

        result = _ask_store.refresh_store(o.db, write=o.write)
        print(json.dumps(result))
        return 0
    if o.cmd == "build":
        only = set(json.loads(o.decks.read_text(encoding="utf-8"))) if o.decks else None
        remove_shas = set(json.loads(o.remove.read_text(encoding="utf-8"))) if o.remove else None
        result = build(o.trial, o.out, o.catalogue, o.names, o.archive, only, o.companies, o.workers,
                       remove_shas, o.allow_shrink, o.results)
        print(json.dumps(result))
        return 1 if result.get("errors") or result.get("kept") or not result.get("published", True) else 0
    db = sqlite3.connect(f"file:{o.db.as_posix()}?mode=ro", uri=True)
    e = evidence(db, o.question, o.sha, o.pages, as_of=o.as_of)
    db.close()
    if e.get("newer_revision_unread"):
        print("A newer revision exists and has not been read yet.")
    for no in e["pages"]:
        t = e["text"][no]
        print(f"\n== page {no} | {t['heading']} | read by: {t['source']}")
        for x in e["facts"]:
            if x["page"] == no:
                print("  - " + " | ".join(f"{c}: {v}" for c, v in x.items() if v is not None and c not in ("fact_id", "page")))
        print("  text: " + " ".join(t["text"].split())[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
