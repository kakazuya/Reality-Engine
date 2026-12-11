"""Ember earnings-call transcript reader (T-326, concall_ember blueprint).

Reads BSE CONCALL_TRANSCRIPT filings with free Muse Ember 1.1 through
the generalised AR runner (``ar_extract_ember.run_ember_extraction``
with ``reader_kind`` = this module): statements, numbers and guidance
with speaker, page, ``known_at`` and read provenance. Contract:
``docs/CALL_EMBER_CONTRACT.md``; blueprint:
``D:/RealityEngine/blueprints/concall_ember/blueprint.md``.

The model only reads. Scripts stamp identity, time (``known_at`` from
``bse_dissem_ts`` only, 15:30 IST rule), char offsets, provenance and
status, and gate every object model-free: verbatim copy on the cited
page, speaker against the last turn label, junk/closed lists, number
agreement and guidance shape. Call numbers/guidance stay ``unverified``
(R-0015) until a held filing matches. Original PDFs are fetched
BSE-first then Drive-rclone, sha-verified where the filing sha is
known, and deleted after their shard (``CallPdfCache``); the chunk
text in the live store is never the reading source (lower-cased
tokenizer debris cannot carry verbatim quotes).

Outputs go to ``D:/RealityEngine/rebuild_2026-12/call_ember/`` only;
the AR runner's shards-dir guard refuses live-store paths. A watcher
thread shares Ember with the running AR bulk job: it throttles this
run when AR docs/h drops, grows slots only with headroom, and writes
the stop file on quality trips (blueprint section 6).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

from reality_engine.db.readonly import connect_ro
from reality_engine.ingestion import ar_extract_ember as ae
from reality_engine.ingestion import ar_extract_vllm as ext

__all__ = [
    "READER", "PROMPT_VERSION", "PROMPT_V1", "ASK", "PART_CAP_CHARS",
    "GATES_VERSION", "DEFAULT_MODEL_ID", "GATE_DOC_TYPE",
    "TERMINAL_OUTCOMES", "REDO_FILENAME", "MANIFEST_EXTRA",
    "CX_ROW_COLUMNS", "prompt_fingerprint", "prompt_fp",
    "build_worklist", "read_worklist_csv", "load_worklist_docs",
    "pdf_pages", "pdf_to_doc", "CallPdfFetcher", "CallPdfCache",
    "drive_path_for", "split_parts", "dedupe_rows", "select_pages",
    "build_chunk", "build_messages", "USER_TEMPLATE_HEAD",
    "parse_model_json", "validate_rows", "apply_arithmetic_flags",
    "order_documents", "write_shard_pair", "discover_shards",
    "read_manifest_rows", "read_shard_rows", "write_grade_marker",
    "check_grade_marker", "SlotLimiter", "watcher_tick", "start_watcher",
    "lane_share_report", "pick_trial_candidates", "pick_trial_docs",
    "build_grade_pack", "load_call_store", "run_call_extraction",
    "probe_go", "run_status", "main",
]

READER = "call-extract-ember"
PROMPT_VERSION = "call_extract_v1.2026-12-11"
GATE_DOC_TYPE = "concall_transcript"
DEFAULT_MODEL_ID = "muse-ember-1.1"
GATES_VERSION = "call_gates_v1"
PART_CAP_CHARS = 110_000
ASK = ("Reply with the requested JSON array only (or [] when unsure). "
       "Do not use any tools.")
USER_TEMPLATE_HEAD = ""  # replaced below, after PROMPT_V1 is defined

# Terminal outcomes are skipped on resume; parse_error/model_error retry.
TERMINAL_OUTCOMES = frozenset({
    "ok", "no_rows", "no_candidate_pages", "skip_cover_letter",
    "no_text_layer", "pdf_unavailable"})
REDO_FILENAME = "needs_text.jsonl"
MANIFEST_EXTRA: dict = {}

PROMPT_V1 = """You read one earnings-call transcript of an Indian listed company. Pages are marked
"=== PAGE n ===". Return ONLY a JSON array (no prose, no code fence). Each element is one object
with "kind" equal to "statement", "number" or "guidance". Unsure means leave it out.

Who counts: only the company's own management (directors, CEO/MD, CFO, business heads, the
company's own investor-relations officer when answering). Never the moderator/operator, an analyst,
or an outside IR-agency host. "speaker" is the name exactly as printed in the turn label before the
words (e.g. "Sanjiv Puri"), never "Management" or a title alone.

statement: a management sentence (1 to 3 consecutive sentences) that says something about the
business: a number, a direction (up/down/flat), a reason for a change, demand, pricing, costs,
margins, capacity, capex, order book, debt/cash, risks, one-offs, strategy, regulation, or any
forward view. Skip greetings, thanks, hand-overs, logistics, safe-harbour text, and repeats.
Fields: page, speaker, section ("prepared" or "qa"), question_context (copy up to 25 words of the
analyst question this answers, exactly as printed; "" in prepared remarks), analyst (the
questioner's name as printed, "" if none), statement (copied EXACTLY as printed on that one page;
if it runs onto the next page, stop at the page end), topic (one of: demand, pricing_competition,
margin_cost, capacity_capex, order_book, balance_sheet_cash, guidance_outlook, risks_headwinds,
one_offs, strategy, regulation_policy, other), direction ("up", "down", "flat", "mixed", "none"),
period_discussed (as said, e.g. "Q2FY24", "FY25", "" if none).

number: every figure management states about the company (its results, volumes, prices, margins,
order book, capacity, debt, capex, market share, segment figures). Fields: page, speaker,
label (words as said, e.g. "EBITDA margin"), value_text (exactly as printed, e.g. "18.5%",
"Rs. 1,240 crores"), value (plain number, no commas), unit ("%", "INR", "tonnes", "units", "bps",
"x", "days", or the printed unit), scale ("crore", "lakh", "million", "billion", "thousand", ""),
period (as said, "" if none), basis ("consolidated", "standalone", "" if not said), segment
("" if company-level), snippet (the exact printed words containing value_text, up to 40 words).

guidance: every forward target or range management gives (growth, margin, capex, volumes,
order intake, debt, NIM, credit cost, cost per tonne, dates of commissioning...). Fields: page,
speaker, metric (one of: revenue, revenue_growth, ebitda, ebitda_margin, gross_margin, pat,
pat_growth, volume, volume_growth, capex, capacity, utilisation, order_intake, order_book,
net_debt, debt, working_capital_days, tax_rate, dividend_payout, nim, credit_cost, aum_growth,
loan_growth, deposit_growth, gnpa, roe, roa, cost_to_income, ebitda_per_tonne, realisation,
cost_per_tonne, market_share, store_count, launches, commissioning_date, or "NEW:" followed by
the printed words when none fits), target_period (as said: "FY26", "H2FY25", "next 2-3 years"),
low and high (numbers; equal for a point target; null when the target has no number), unit,
direction ("increase", "decrease", "maintain", "range", "reach"), firmness ("target", "expect",
"aspire", "conditional"), quote (copied EXACTLY as printed, up to 60 words).

Copy text exactly: same spelling, case, punctuation and numbers as the page. Every object names
the page it was copied from. At most 250 objects; if there is more, keep numbers and guidance
first, then the statements with the most business content."""

USER_TEMPLATE_HEAD = PROMPT_V1

parse_model_json = ext.parse_model_json


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------- fingerprint / lists #

def _fingerprint_text(model_id: str, prompt_text: str, part_cap: int,
                      gates_version: str) -> str:
    return "\n".join([str(model_id), PROMPT_VERSION, str(int(part_cap)),
                      str(gates_version), str(prompt_text)])


def prompt_fingerprint(*, model_id: str | None = None,
                       prompt_text: str | None = None,
                       part_cap: int | None = None,
                       gates_version: str | None = None) -> str:
    """12-hex reader fingerprint: model + prompt text/version + part cap +
    gates version (blueprint section 7). Any input change voids markers."""
    text = _fingerprint_text(
        DEFAULT_MODEL_ID if model_id is None else model_id,
        PROMPT_V1 if prompt_text is None else prompt_text,
        PART_CAP_CHARS if part_cap is None else part_cap,
        GATES_VERSION if gates_version is None else gates_version)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def prompt_fp() -> str:
    return prompt_fingerprint()


TOPICS = frozenset({
    "demand", "pricing_competition", "margin_cost", "capacity_capex",
    "order_book", "balance_sheet_cash", "guidance_outlook", "risks_headwinds",
    "one_offs", "strategy", "regulation_policy", "other"})
SECTIONS = frozenset({"prepared", "qa"})
STATEMENT_DIRECTIONS = frozenset({"up", "down", "flat", "mixed", "none"})
GUIDANCE_DIRECTIONS = frozenset({
    "increase", "decrease", "maintain", "range", "reach"})
FIRMNESS = frozenset({"target", "expect", "aspire", "conditional"})
METRICS = frozenset({
    "revenue", "revenue_growth", "ebitda", "ebitda_margin", "gross_margin",
    "pat", "pat_growth", "volume", "volume_growth", "capex", "capacity",
    "utilisation", "order_intake", "order_book", "net_debt", "debt",
    "working_capital_days", "tax_rate", "dividend_payout", "nim",
    "credit_cost", "aum_growth", "loan_growth", "deposit_growth", "gnpa",
    "roe", "roa", "cost_to_income", "ebitda_per_tonne", "realisation",
    "cost_per_tonne", "market_share", "store_count", "launches",
    "commissioning_date"})
SCALES = frozenset({"crore", "lakh", "million", "billion", "thousand", ""})
SCALE_MULT = {"crore": 1e7, "lakh": 1e5, "million": 1e6, "billion": 1e9,
              "thousand": 1e3, "": 1.0}
R0015_REASON = "R-0015 call figure, not matched to a filing"

CX_ROW_COLUMNS = (
    "doc_id", "corporate_doc_id", "isin", "symbol", "source_url",
    "pdf_sha256", "part", "known_at", "known_at_source", "filed_at",
    "call_date", "page", "char_start", "char_end", "text_source",
    "record_type", "speaker", "speaker_role", "section",
    "question_context", "analyst", "statement", "topic", "direction",
    "period_discussed", "label", "value_text", "value", "unit", "scale",
    "value_inr", "period", "basis", "segment", "snippet", "metric",
    "target_period", "low", "high", "firmness", "quote", "revision_key",
    "status", "status_reason", "reader", "read_model", "read_gateway",
    "read_harness", "model_name", "prompt_version", "prompt_fp",
    "read_at", "extracted_at", "extract_run_id")
_INT_COLUMNS = frozenset({"page", "char_start", "char_end", "part"})
_FLOAT_COLUMNS = frozenset({"value", "value_inr", "low", "high"})

_JUNK_PATTERNS = (
    re.compile(r"^(good\s+(morning|afternoon|evening)|hello|hi)\b[^.]{0,60}"
               r"\b(welcome|everyone)\b", re.I),
    re.compile(r"^welcome\b[^.]{0,60}\b(call|conference)\b", re.I),
    re.compile(r"^thank(s| you)\b", re.I),
    re.compile(r"\b(hand(s|ing)?|pass(ing)?)\b[^.]{0,20}\b(over|back)\b", re.I),
    re.compile(r"\bturn\b[^.]{0,20}\b(over|to you)\b", re.I),
    re.compile(r"safe\s+harbou?r|forward[- ]looking statements|"
               r"investors are cautioned|certain statements in this", re.I),
    re.compile(r"^(operator|moderator)\b[^.]{0,40}\b(unmute|state your|"
               r"please)\b", re.I),
)


def _is_junk(text: str) -> bool:
    words = str(text or "").split()
    if len(words) < 6:
        return True
    joined = " ".join(words)
    return any(p.search(joined) for p in _JUNK_PATTERNS)


# ------------------------------------------------------------------ worklist #

WORKLIST_COLUMNS = (
    "doc_id", "corporate_doc_id", "isin", "symbol", "source_url",
    "local_file_path", "sha256_hash", "bse_dissem_ts", "publication_date",
    "call_date", "known_at", "known_at_source", "filed_at", "priority",
    "band", "year")
EXCLUDED_COLUMNS = (
    "corporate_doc_id", "isin", "symbol", "reason", "known_at",
    "bse_dissem_ts", "publication_date", "call_date")
_BAND_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "F": 5}


def band_for(priority: int, year: int) -> str:
    """Blueprint section 8 bands: A P0 2021-25, B P0 <=2020, C P1 2021-25,
    D P1 <=2020, E P2 2016-25 (any other pre-2026 year), F 2026 any."""
    if year >= 2026:
        return "F"
    if year >= 2021:
        return "A" if priority == 0 else "C" if priority == 1 else "E"
    return "B" if priority == 0 else "D" if priority == 1 else "E"


def _priority_by_isin(assignment_path: str | Path | None) -> dict[str, int]:
    out: dict[str, int] = {}
    if not assignment_path:
        return out
    path = Path(assignment_path)
    if not path.is_file():
        return out
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            isin = str(row.get("isin") or "").strip()
            if not isin:
                continue
            try:
                prio = int(row.get("priority") or 2)
            except ValueError:
                continue
            if isin not in out or prio < out[isin]:
                out[isin] = prio
    return out


def build_worklist(db_path: str | Path, assignment_path: str | Path | None,
                   out_dir: str | Path) -> dict:
    """One row per BSE transcript filing with a provable publication time.

    Excludes (listed in ``excluded.csv`` with a reason): no
    ``bse_dissem_ts`` (``known_at`` cannot be proven; ``call_date`` is
    never used as ``known_at``) and duplicates (same ``sha256_hash`` or
    same ISIN on the same filing day; earliest filing kept). Order:
    bands A-F, newest year first, then a stable hash of ``doc_id``.
    Deterministic: building twice gives byte-identical CSVs."""
    prio_by_isin = _priority_by_isin(assignment_path)
    con = connect_ro(Path(db_path))
    try:
        cur = con.execute(
            "SELECT id, isin, symbol, bse_dissem_ts, publication_date,"
            " call_date, source_url, local_file_path, sha256_hash"
            " FROM corporate_documents WHERE doc_type='CONCALL_TRANSCRIPT'")
        if cur is None:
            raw = []
        else:
            col_names = [d[0] for d in (cur.description or [])]
            raw = [dict(zip(col_names, row)) for row in (cur.fetchall() or [])]
    finally:
        con.close()
    excluded: list[dict] = []
    candidates: list[dict] = []
    for r in raw:
        bse = str(r.get("bse_dissem_ts") or "").strip()
        base = {"corporate_doc_id": r["id"], "isin": r.get("isin") or "",
                "symbol": r.get("symbol") or "", "bse_dissem_ts": bse,
                "publication_date": r.get("publication_date") or "",
                "call_date": r.get("call_date") or "", "known_at": ""}
        if not bse:
            excluded.append({**base, "reason": "no_bse_dissem_ts"})
            continue
        known = ext.known_at_for(bse, r.get("publication_date"))
        if not known:
            excluded.append({**base, "reason": "no_bse_dissem_ts"})
            continue
        year_txt = bse[:4] if re.match(r"\d{4}", bse) else known[:4]
        try:
            year = int(year_txt)
        except ValueError:
            excluded.append({**base, "reason": "no_bse_dissem_ts"})
            continue
        priority = prio_by_isin.get(str(r.get("isin") or ""), 2)
        candidates.append({
            "doc_id": f"cc:{r['id']}", "corporate_doc_id": r["id"],
            "isin": r.get("isin") or "", "symbol": r.get("symbol") or "",
            "source_url": r.get("source_url") or "",
            "local_file_path": r.get("local_file_path") or "",
            "sha256_hash": r.get("sha256_hash") or "",
            "bse_dissem_ts": bse,
            "publication_date": r.get("publication_date") or "",
            "call_date": r.get("call_date") or "",
            "known_at": known, "known_at_source": "bse_dissem_ts",
            "filed_at": bse, "priority": priority,
            "band": band_for(priority, year), "year": year})
    candidates.sort(key=lambda c: (str(c["filed_at"]), int(c["corporate_doc_id"])))
    kept: list[dict] = []
    seen_sha: dict[str, int] = {}
    seen_isin_day: dict[tuple[str, str], int] = {}
    for c in candidates:
        sha = str(c["sha256_hash"] or "").strip()
        day_key = (str(c["isin"]), str(c["filed_at"])[:10])
        dup_of = None
        if sha and sha in seen_sha:
            dup_of = seen_sha[sha]
        elif day_key in seen_isin_day:
            dup_of = seen_isin_day[day_key]
        if dup_of is not None:
            excluded.append({
                "corporate_doc_id": c["corporate_doc_id"], "isin": c["isin"],
                "symbol": c["symbol"], "reason": f"duplicate_of:{dup_of}",
                "known_at": c["known_at"], "bse_dissem_ts": c["bse_dissem_ts"],
                "publication_date": c["publication_date"],
                "call_date": c["call_date"]})
            continue
        if sha:
            seen_sha[sha] = int(c["corporate_doc_id"])
        seen_isin_day[day_key] = int(c["corporate_doc_id"])
        kept.append(c)
    kept.sort(key=lambda c: (
        _BAND_ORDER[c["band"]], -int(c["year"]),
        hashlib.sha256(str(c["doc_id"]).encode("utf-8")).hexdigest()))
    excluded.sort(key=lambda e: int(e["corporate_doc_id"]))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "worklist.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(WORKLIST_COLUMNS),
                           lineterminator="\n")
        w.writeheader()
        for c in kept:
            w.writerow({k: c.get(k, "") for k in WORKLIST_COLUMNS})
    with open(out / "excluded.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(EXCLUDED_COLUMNS),
                           lineterminator="\n")
        w.writeheader()
        for e in excluded:
            w.writerow({k: e.get(k, "") for k in EXCLUDED_COLUMNS})
    bands = Counter(c["band"] for c in kept)
    return {"worklist": len(kept), "excluded": len(excluded),
            "bands": {b: int(bands.get(b, 0)) for b in "ABCDEF"}}


def read_worklist_csv(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def load_worklist_docs(path: str | Path) -> list[dict]:
    """Worklist CSV rows as runner doc dicts (pages filled from the PDF)."""
    docs = []
    for r in read_worklist_csv(path):
        doc = dict(r)
        doc["corporate_doc_id"] = int(r["corporate_doc_id"])
        doc["priority"] = int(r.get("priority") or 2)
        doc["year"] = str(r.get("year") or str(r.get("known_at") or "")[:4])
        doc["scripcode"] = str(r["corporate_doc_id"])
        doc["pages"] = {}
        doc["page_methods"] = {}
        doc["pdf_sha256"] = ""
        doc["part"] = 1
        docs.append(doc)
    return docs


# -------------------------------------------------------------- PDF reading #

_MONTHS = ("January|February|March|April|May|June|July|August|September|"
           "October|November|December")
_CALL_DATE_PATTERNS = (
    re.compile(rf"\b(?:{_MONTHS})\s+\d{{1,2}},?\s+\d{{4}}\b"),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\s+\d{{4}}\b"),
    re.compile(r"\b\d{1,2}[-/]\d{1,2}[-/]\d{4}\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
)


def pdf_pages(pdf_path: str | Path) -> dict[int, str]:
    """Verbatim page texts (case kept) via pymupdf's sorted text layer."""
    import fitz

    pages: dict[int, str] = {}
    with fitz.open(pdf_path) as doc:
        for i in range(len(doc)):
            pages[i + 1] = str(doc.load_page(i).get_text("text", sort=True))
    return pages


def _call_date_from_pages(pages: dict[int, str]) -> str:
    head = "\n".join(str(pages.get(p) or "") for p in (1, 2) if p in pages)
    for pat in _CALL_DATE_PATTERNS:
        m = pat.search(head)
        if m:
            return m.group(0)
    return ""


def pdf_to_doc(doc: dict, pdf_path: str | Path) -> tuple[dict, bool, str]:
    """Swap a doc's pages for its PDF text layer (reader-kind hook).

    Returns ``(doc, ok, reason)``: ``ok`` False with reason
    ``no_text_layer`` (no extractable text), ``skip_cover_letter``
    (under 4,000 characters: the filing only links to the transcript)
    or ``pdf_unavailable`` (unreadable PDF). Trial docs carrying
    ``_pages_dir`` also persist their page texts there for the grade
    pack (the PDFs themselves are deleted after the shard)."""
    out = dict(doc)
    try:
        pages = pdf_pages(pdf_path)
    except Exception:  # noqa: BLE001 - unreadable PDF is an outcome
        return out, False, "pdf_unavailable"
    out["pages"] = pages
    out["page_methods"] = {p: "pdf_text" for p in pages}
    out["text_source"] = "pdf_text"
    try:
        out["pdf_sha256"] = ae.sha256_file(pdf_path)
    except Exception:  # noqa: BLE001 - stamp what the doc already carries
        out["pdf_sha256"] = str(doc.get("pdf_sha256") or "")
    found_date = _call_date_from_pages(pages)
    if found_date:
        out["call_date"] = found_date
    pages_dir = doc.get("_pages_dir")
    if pages_dir:
        try:
            target = Path(pages_dir)
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{ae.safe_stem(str(doc.get('doc_id') or 'doc'))}.json").write_text(
                json.dumps({str(k): v for k, v in pages.items()}),
                encoding="utf-8")
        except Exception:  # noqa: BLE001 - grade-pack aid only, never fatal
            pass
    total = sum(len(t) for t in pages.values())
    stripped = sum(len(t.strip()) for t in pages.values())
    if stripped == 0:
        return out, False, "no_text_layer"
    # A cover letter (the filing only links to the transcript elsewhere)
    # is a one-page document under 4,000 characters; a multi-page short
    # transcript is still read.
    text_pages = sum(1 for t in pages.values() if t.strip())
    if total < 4000 and text_pages <= 1:
        return out, False, "skip_cover_letter"
    return out, True, ""


def drive_path_for(doc: dict) -> str:
    """Drive mirror path for a filing's original PDF (blueprint sec. 1)."""
    symbol = str(doc.get("symbol") or "").strip()
    base = os.path.basename(
        str(doc.get("local_file_path") or "").replace("\\", "/"))
    return (f"gdrive:InfoDiffusion_archive/pdfs/{symbol}"
            f"/CONCALL_TRANSCRIPT/{base}")


def _default_drive_fetcher(remote_path: str, dest: str | Path) -> int:
    """``rclone copyto`` one Drive object to ``dest``; returns bytes."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["rclone", "copyto", str(remote_path), str(dest)],
        capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise ae.PdfFetchError(
            f"rclone copyto failed for {remote_path}: "
            f"{(proc.stderr or proc.stdout or '').strip()[-300:]}",
            transient=True)
    return dest.stat().st_size


class CallPdfFetcher:
    """BSE-first then Drive PDF fetch, sha-verified where known.

    Fetchers are injectable ``(source, dest) -> bytes`` callables: the
    BSE default streams the filing URL (``ae.default_pdf_fetcher``);
    the Drive default shells out to ``rclone copyto``. A sha mismatch
    on either source rejects those bytes and falls through; both
    failing raises ``ae.PdfFetchError`` (runner outcome
    ``pdf_unavailable``, listed in ``needs_text.jsonl``)."""

    def __init__(self, *, bse_fetcher: Callable | None = None,
                 drive_fetcher: Callable | None = None):
        self.bse_fetcher = bse_fetcher or ae.default_pdf_fetcher
        self.drive_fetcher = drive_fetcher or _default_drive_fetcher

    def drive_path_for(self, doc: dict) -> str:
        return drive_path_for(doc)

    def fetch(self, doc: dict, dest_dir: str | Path) -> Path:
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{ae.safe_stem(str(doc.get('doc_id') or 'doc'))}.pdf"
        expected = str(doc.get("sha256_hash")
                       or doc.get("expected_sha256") or "").strip().lower()
        attempts: list[tuple[str, str, Callable]] = []
        url = str(doc.get("source_url") or "").strip()
        if url:
            attempts.append(("bse", url, self.bse_fetcher))
        symbol = str(doc.get("symbol") or "").strip()
        base = os.path.basename(
            str(doc.get("local_file_path") or "").replace("\\", "/"))
        if symbol and base:
            attempts.append(("drive", drive_path_for(doc), self.drive_fetcher))
        errors: list[str] = []
        for name, source, fn in attempts:
            try:
                fn(source, dest)
            except Exception as exc:  # noqa: BLE001 - fall through to Drive
                errors.append(f"{name}: {exc}")
                dest.unlink(missing_ok=True)
                continue
            if not dest.is_file() or dest.stat().st_size == 0:
                errors.append(f"{name}: empty download")
                dest.unlink(missing_ok=True)
                continue
            if expected and ae.sha256_file(dest).lower() != expected:
                errors.append(f"{name}: sha256 mismatch")
                dest.unlink(missing_ok=True)
                continue
            return dest
        raise ae.PdfFetchError(
            f"pdf unavailable for {doc.get('doc_id')}: "
            f"{'; '.join(errors) or 'no source URL or Drive mirror'}",
            transient=False)


class CallPdfCache:
    """Bounded streaming cache with the AR runner's cache interface.

    ``get(doc)`` fetches through the BSE-then-Drive fetcher (serialised
    fetches, polite by construction), pins the entry (refcount) until
    the runner's ``release`` after the shard is written deletes it.
    ``start_prefetch`` warms the cache ahead of the workers without
    pinning. Committed bytes are capped at ``max_bytes`` (oldest
    unpinned entries evicted first)."""

    def __init__(self, cache_dir: str | Path, *,
                 max_bytes: int = 1_000_000_000,
                 fetcher: CallPdfFetcher | None = None):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = int(max_bytes)
        self.fetcher = fetcher or CallPdfFetcher()
        self.prefetch_ahead: int | None = None
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._entries: dict[str, dict] = {}   # doc_id -> path/bytes/seq
        self._refs: dict[str, int] = {}
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _result(self, doc: dict, status: str, *, path: Path | None = None,
                nbytes: int = 0, seconds: float = 0.0, error: str = "",
                actual: str = "") -> dict:
        return {"status": status,
                "path": str(path) if path else "",
                "bytes": int(nbytes), "seconds": round(float(seconds), 3),
                "error": str(error)[:300], "actual_sha256": str(actual or ""),
                "expected_sha256": str(doc.get("sha256_hash") or "")}

    def _evict_locked(self, incoming: int) -> None:
        total = sum(e["bytes"] for e in self._entries.values())
        victims = sorted(
            (d for d in self._entries if self._refs.get(d, 0) <= 0),
            key=lambda d: self._entries[d]["seq"])
        for victim in victims:
            if total + incoming <= self.max_bytes:
                break
            entry = self._entries.pop(victim)
            total -= int(entry["bytes"])
            Path(entry["path"]).unlink(missing_ok=True)

    def _fetch_or_hit(self, doc: dict) -> dict:
        doc_id = str(doc.get("doc_id") or "")
        t0 = time.monotonic()
        with self._lock:
            entry = self._entries.get(doc_id)
            if entry and Path(entry["path"]).is_file():
                return self._result(doc, "cached", path=Path(entry["path"]),
                                    nbytes=int(entry["bytes"]),
                                    seconds=time.monotonic() - t0)
        with self._fetch_lock:
            with self._lock:
                entry = self._entries.get(doc_id)
                if entry and Path(entry["path"]).is_file():
                    return self._result(doc, "cached", path=Path(entry["path"]),
                                        nbytes=int(entry["bytes"]),
                                        seconds=time.monotonic() - t0)
            try:
                path = self.fetcher.fetch(doc, self.cache_dir)
            except Exception as exc:  # noqa: BLE001 - outcome, not a crash
                return self._result(doc, "failed",
                                    seconds=time.monotonic() - t0,
                                    error=str(exc))
            nbytes = path.stat().st_size if path.is_file() else 0
            try:
                actual = ae.sha256_file(path)
            except Exception:  # noqa: BLE001
                actual = ""
            with self._lock:
                self._evict_locked(nbytes)
                self._seq += 1
                self._entries[doc_id] = {"path": str(path), "bytes": nbytes,
                                         "seq": self._seq}
            return self._result(doc, "downloaded", path=path, nbytes=nbytes,
                                seconds=time.monotonic() - t0, actual=actual)

    def get(self, doc: dict) -> dict:
        result = self._fetch_or_hit(doc)
        if result["status"] in ("downloaded", "cached"):
            doc_id = str(doc.get("doc_id") or "")
            with self._lock:
                self._refs[doc_id] = self._refs.get(doc_id, 0) + 1
        return result

    def start_prefetch(self, docs: Iterable[dict], *,
                       ahead: int | None = None) -> None:
        self.prefetch_ahead = int(ahead) if ahead else None

        def _run() -> None:
            for d in docs:
                if self._stop.is_set():
                    break
                self._fetch_or_hit(d)

        self._thread = threading.Thread(
            target=_run, name="call-pdf-prefetch", daemon=True)
        self._thread.start()

    def release(self, doc_id: str) -> None:
        with self._lock:
            refs = self._refs.get(doc_id, 0) - 1
            if refs > 0:
                self._refs[doc_id] = refs
                return
            self._refs.pop(doc_id, None)
            entry = self._entries.pop(str(doc_id), None)
        if entry:
            Path(entry["path"]).unlink(missing_ok=True)

    def release_all(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
            self._refs.clear()
        for entry in entries:
            Path(entry["path"]).unlink(missing_ok=True)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def stats(self) -> dict:
        with self._lock:
            total = sum(int(e["bytes"]) for e in self._entries.values())
            n = len(self._entries)
        return {"enabled": True, "cache_dir": str(self.cache_dir),
                "cache_bytes": total, "cache_docs": n,
                "max_bytes": self.max_bytes}


# ------------------------------------------------------------ parts / prompt #

def split_parts(doc: dict) -> list[dict]:
    """Split a transcript into prompt-sized parts at page boundaries.

    Transcripts over ``PART_CAP_CHARS`` split into parts of at most
    110,000 characters of content pages; every part after the first
    starts with the first two pages (participant list) plus one
    overlap page (the previous part's last page). Identical rows from
    the overlap are dropped later by ``dedupe_rows``."""
    pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
    if not pages:
        return [doc]
    ordered = sorted(pages)
    total = sum(len(pages[p]) for p in ordered)
    methods = {int(k): str(v)
               for k, v in (doc.get("page_methods") or {}).items()}
    if total <= PART_CAP_CHARS:
        out = dict(doc)
        out["pages"] = pages
        out["page_methods"] = {p: methods.get(p, "pdf_text") for p in pages}
        out["part"] = int(doc.get("part") or 1)
        return [out]
    roster = [p for p in (1, 2) if p in pages]
    parts: list[dict] = []
    cursor = 0
    part_no = 1
    prev_last: int | None = None
    while cursor < len(ordered):
        content: list[int] = []
        chars = 0
        if part_no > 1 and prev_last is not None:
            content.append(prev_last)
            chars += len(pages[prev_last])
        while cursor < len(ordered):
            p = ordered[cursor]
            if content and chars + len(pages[p]) > PART_CAP_CHARS:
                break
            content.append(p)
            chars += len(pages[p])
            cursor += 1
        part_pages: dict[int, str] = {}
        if part_no > 1:
            for r in roster:
                part_pages[r] = pages[r]
        for p in content:
            part_pages[p] = pages[p]
        part = dict(doc)
        part["pages"] = part_pages
        part["page_methods"] = {p: methods.get(p, "pdf_text")
                                for p in part_pages}
        part["part"] = part_no
        parts.append(part)
        prev_last = content[-1] if content else None
        part_no += 1
    return parts


def _dedupe_key(row: dict) -> tuple:
    kind = str(row.get("record_type") or "")
    head = (str(row.get("doc_id") or ""), int(row.get("page") or 0), kind)
    if kind == "statement":
        body = ext.norm_text(row.get("statement")).lower()
    elif kind == "number":
        body = (str(row.get("label") or "").lower(),
                str(row.get("value_text") or ""),
                str(row.get("unit") or ""), str(row.get("scale") or ""),
                str(row.get("period") or ""))
    elif kind == "guidance":
        body = (str(row.get("metric") or ""), str(row.get("target_period") or ""),
                row.get("low"), row.get("high"),
                ext.norm_text(row.get("quote")).lower())
    else:
        body = json.dumps({k: row.get(k) for k in
                           ("speaker", "statement", "label", "value_text",
                            "metric", "quote") if row.get(k) is not None},
                          sort_keys=True, default=str)
    return (*head, body)


def dedupe_rows(rows: list[dict]) -> list[dict]:
    """Drop exact-duplicate rows (e.g. from the split overlap), keep first."""
    seen: set[tuple] = set()
    out: list[dict] = []
    for r in rows:
        key = _dedupe_key(r)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def select_pages(pages: dict, selector: str | None = None, **_kw) -> list[int]:
    """Every page with text, in order (the whole transcript is read)."""
    return sorted(int(k) for k, v in pages.items() if str(v or "").strip())


def build_chunk(pages: dict, selected: list[int]) -> str:
    return "\n".join(f"=== PAGE {p} ===\n{pages[p]}"
                     for p in selected if p in pages)


def build_messages(chunk: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": PROMPT_V1},
            {"role": "user", "content": chunk}]


def apply_arithmetic_flags(rows: list[dict]) -> int:
    """Call rows carry no statement arithmetic to flag (gates already ran)."""
    return 0


def order_documents(docs: list[dict]) -> list[dict]:
    """Worklist order is the reading order (bands A-F, newest first)."""
    return list(docs)


# -------------------------------------------------------------------- gates #

# Turn label: line start, a name of 2-6 words, then ":" or " - "/" – "/" — "
# and role/utterance text (blueprint section 4, gate 2).
_LABEL_RE = re.compile(
    r"^([A-Z][A-Za-z.'’-]*(?:\s+[A-Z][A-Za-z.'’-]*){1,5})"
    r"\s*(?::| - | – | — )\s*(\S.{0,120})$")
_ROSTER_RE = re.compile(
    r"^(?:Mr\.|Mrs\.|Ms\.|Dr\.|Shri|Shri\.)?\s*"
    r"([A-Z][A-Za-z.'’-]*(?:\s+[A-Z][A-Za-z.'’-]*){1,5})"
    r"\s*(?:[-–—:,]\s*(.{0,100}))?$")
_NUMBER_TOKEN_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _surname(name: str) -> str:
    words = str(name or "").strip().strip(".,").split()
    return words[-1].strip(".,") if words else ""


def _labels_by_page(pages: dict[int, str]) -> dict[int, list[tuple[int, str]]]:
    """page -> [(line_start_offset, speaker name)] for every turn label."""
    out: dict[int, list[tuple[int, str]]] = {}
    for page in sorted(pages):
        text = str(pages[page] or "")
        found: list[tuple[int, str]] = []
        offset = 0
        for line in text.splitlines(keepends=True):
            m = _LABEL_RE.match(line.strip())
            if m:
                found.append((offset, m.group(1).strip()))
            offset += len(line)
        out[page] = found
    return out


def _roster(pages: dict[int, str]) -> tuple[dict[str, str], set[str]]:
    """Participant-list roles from pages 1-2: surname -> role text, plus
    surnames listed with an analyst role (never management speakers)."""
    roles: dict[str, str] = {}
    analysts: set[str] = set()
    for page in (1, 2):
        text = str(pages.get(page) or "")
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if len(line) < 3 or len(line) > 160:
                continue
            m = _ROSTER_RE.match(line)
            if not m:
                continue
            name = m.group(1).strip()
            role = (m.group(2) or "").strip()
            # Skip prose lines that merely start with capitalised words:
            # a roster line has a separator role or is short.
            if not role and len(name.split()) < 2:
                continue
            key = _surname(name).lower()
            if not key:
                continue
            roles.setdefault(key, role)
            if "analyst" in role.lower():
                analysts.add(key)
    return roles, analysts


def _find_verbatim(page_text: str, copy: str) -> tuple[int, int] | None:
    """(start, end) of ``copy`` in the original page text, or None.

    Whitespace normalisation only (case and punctuation must match);
    offsets point into the original text."""
    needle = ext.norm_text(copy)
    if not needle:
        return None
    norm_chars: list[str] = []
    index_map: list[int] = []
    pending_space: int | None = None
    for i, ch in enumerate(str(page_text or "")):
        if ch.isspace():
            if norm_chars and pending_space is None:
                pending_space = i
            continue
        if pending_space is not None and norm_chars:
            norm_chars.append(" ")
            index_map.append(pending_space)
        pending_space = None
        norm_chars.append(ch)
        index_map.append(i)
    pos = "".join(norm_chars).find(needle)
    if pos < 0:
        return None
    start = index_map[pos]
    end = index_map[pos + len(needle) - 1] + 1
    return start, end


def _verbatim_span(pages: dict[int, str], page: int,
                   copy: str) -> tuple[tuple[int, int] | None, str]:
    """Span on the cited page, else (None, 'wrong_page'|'not_verbatim')."""
    found = _find_verbatim(pages.get(page) or "", copy)
    if found is not None:
        return found, ""
    for other in sorted(pages):
        if other != page and _find_verbatim(pages[other], copy) is not None:
            return None, "wrong_page"
    return None, "not_verbatim"


def _last_label_before(labels_by_page: dict[int, list[tuple[int, str]]],
                       pages: dict[int, str], page: int,
                       char_start: int) -> str:
    own = [name for off, name in labels_by_page.get(page, [])
           if off < char_start]
    if own:
        return own[-1]
    for prev in (page - 1, page - 2):
        if prev in pages and labels_by_page.get(prev):
            return labels_by_page[prev][-1][1]
    return ""


def _speaker_verdict(speaker: str, page: int, char_start: int,
                     pages: dict[int, str],
                     labels_by_page: dict[int, list[tuple[int, str]]],
                     has_labels: bool,
                     roster_analysts: set[str]) -> str:
    """'ok' | 'speaker_unchecked' | 'drop:<reason>' (blueprint gate 2)."""
    spk = str(speaker or "").strip()
    low = spk.lower()
    if (low == "management" or low in ("moderator", "operator")
            or low.startswith(("moderator", "operator"))):
        return "drop:not_management"
    if not spk:
        return "drop:speaker_mismatch"
    surname = _surname(spk).lower()
    if surname and surname in roster_analysts:
        return "drop:not_management"
    if not has_labels:
        return "speaker_unchecked"
    label = _last_label_before(labels_by_page, pages, page, char_start)
    if not label:
        return "drop:speaker_mismatch"
    label_words = {w.strip(".,").lower() for w in label.split()}
    if surname not in label_words:
        return "drop:speaker_mismatch"
    return "ok"


def _parse_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(",", "").replace("₹", "").strip()
    s = s.rstrip("%").strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    try:
        return float(s)
    except ValueError:
        return None


def _number_from_text(value_text: str) -> float | None:
    s = str(value_text or "")
    m = _NUMBER_TOKEN_RE.search(s)
    if not m:
        return None
    try:
        v = float(m.group(0).replace(",", ""))
    except ValueError:
        return None
    if s[:m.start()].rstrip().endswith("("):
        v = -abs(v)
    return v


def _agrees(value: float, text_value: float) -> bool:
    """Printed-value agreement within rounding (gate 5)."""
    tol = max(1e-9, 0.005 * abs(text_value))
    return abs(value - text_value) <= tol


def _norm_period(text: str) -> str:
    return "".join(str(text or "").split()).upper()


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def validate_rows(raw_rows: list, doc: dict, *, model_version: str,
                  extract_run_id: str, extracted_at: str,
                  reader: str = READER, read_gateway: str = "",
                  read_harness: str = "", model_name: str | None = None
                  ) -> tuple[list[dict], dict]:
    """Gate model objects into shard rows (blueprint section 4).

    Scripts stamp identity, time, offsets, provenance and status;
    model-emitted ``status``/``known_at``/``confidence``/``read_model``
    fields are ignored. A failing object drops with a counted reason
    (``not_verbatim``, ``wrong_page``, ``speaker_mismatch``,
    ``not_management``, ``junk``, ``off_list``, ``bad_number``,
    ``bad_guidance``). Statements pass ``verified`` only when verbatim
    and speaker checks pass; numbers/guidance always stay
    ``unverified`` (R-0015)."""
    pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
    labels_by_page = _labels_by_page(pages)
    has_labels = any(labels_by_page.values())
    roster_roles, roster_analysts = _roster(pages)
    rows: list[dict] = []
    dropped: Counter = Counter()
    base_identity = {
        "doc_id": str(doc.get("doc_id") or ""),
        "corporate_doc_id": str(doc.get("corporate_doc_id") or ""),
        "isin": str(doc.get("isin") or ""),
        "symbol": str(doc.get("symbol") or ""),
        "source_url": str(doc.get("source_url") or ""),
        "pdf_sha256": str(doc.get("pdf_sha256") or ""),
        "part": int(doc.get("part") or 1),
        "known_at": str(doc.get("known_at") or ""),
        "known_at_source": str(doc.get("known_at_source") or "bse_dissem_ts"),
        "filed_at": str(doc.get("filed_at") or ""),
        "call_date": str(doc.get("call_date") or ""),
        "text_source": str(doc.get("text_source") or "pdf_text"),
        "reader": READER,
        "read_model": f"{read_gateway}/{model_name}" if model_name else "",
        "read_gateway": str(read_gateway or ""),
        "read_harness": str(read_harness or ""),
        "model_name": str(model_name or ""),
        "prompt_version": PROMPT_VERSION,
        "prompt_fp": prompt_fingerprint(),
        "read_at": extracted_at, "extracted_at": extracted_at,
        "extract_run_id": extract_run_id,
    }

    def blank() -> dict:
        row: dict[str, object] = {c: "" for c in CX_ROW_COLUMNS}
        for c in _FLOAT_COLUMNS:
            row[c] = None
        row.update(base_identity)
        return row

    def speaker_gate(obj: dict, page: int, char_start: int) -> tuple[str, str]:
        verdict = _speaker_verdict(str(obj.get("speaker") or ""), page,
                                   char_start, pages, labels_by_page,
                                   has_labels, roster_analysts)
        if verdict.startswith("drop:"):
            return "", verdict[len("drop:"):]
        return verdict, ""

    for obj in raw_rows or []:
        if not isinstance(obj, dict):
            dropped["off_list"] += 1
            continue
        kind = str(obj.get("kind") or obj.get("record_type") or "").strip().lower()
        if kind not in ("statement", "number", "guidance"):
            dropped["off_list"] += 1
            continue
        page = _as_int(obj.get("page"))
        if page is None or page not in pages:
            dropped["wrong_page"] += 1
            continue
        if kind == "statement":
            topic = str(obj.get("topic") or "").strip()
            section = str(obj.get("section") or "").strip()
            direction = str(obj.get("direction") or "").strip()
            text = str(obj.get("statement") or "")
            if (topic not in TOPICS or section not in SECTIONS
                    or direction not in STATEMENT_DIRECTIONS):
                dropped["off_list"] += 1
                continue
            if _is_junk(text):
                dropped["junk"] += 1
                continue
            span, why = _verbatim_span(pages, page, text)
            if span is None:
                dropped[why] += 1
                continue
            verdict, why = speaker_gate(obj, page, span[0])
            if why:
                dropped[why] += 1
                continue
            row = blank()
            row.update({
                "record_type": "statement", "page": page,
                "char_start": span[0], "char_end": span[1],
                "speaker": str(obj.get("speaker") or "").strip(),
                "speaker_role": roster_roles.get(
                    _surname(str(obj.get("speaker") or "")).lower(), ""),
                "section": section,
                "question_context": str(obj.get("question_context") or "").strip(),
                "analyst": str(obj.get("analyst") or "").strip(),
                "statement": text.strip(), "topic": topic,
                "direction": direction,
                "period_discussed": str(obj.get("period_discussed") or "").strip(),
                "status": "verified" if verdict == "ok" else "unverified",
                "status_reason": "" if verdict == "ok" else "speaker_unchecked",
            })
            rows.append(row)
        elif kind == "number":
            row, why = _gate_number(obj, pages, page, blank, speaker_gate)
            if why or row is None:
                dropped[why or "bad_number"] += 1
                continue
            rows.append(row)
        else:
            row, why = _gate_guidance(obj, pages, page, blank, speaker_gate,
                                      base_identity["isin"])
            if why or row is None:
                dropped[why or "bad_guidance"] += 1
                continue
            rows.append(row)
    return dedupe_rows(rows), {k: int(v) for k, v in dropped.items()}


def _gate_number(obj: dict, pages: dict[int, str], page: int, blank,
                 speaker_gate) -> tuple[dict | None, str]:
    label = str(obj.get("label") or "").strip()
    value_text = str(obj.get("value_text") or "").strip()
    unit = str(obj.get("unit") or "").strip()
    scale = str(obj.get("scale") or "").strip().lower()
    basis = str(obj.get("basis") or "").strip().lower()
    snippet = str(obj.get("snippet") or "")
    value = _parse_float(obj.get("value"))
    if (not label or not value_text or value is None or not unit
            or scale not in SCALES
            or (basis and basis not in ("consolidated", "standalone"))):
        return None, "bad_number"
    if not snippet or ext.norm_text(value_text) not in ext.norm_text(snippet):
        return None, "bad_number"
    text_value = _number_from_text(value_text)
    if text_value is None or not _agrees(value, text_value):
        return None, "bad_number"
    span, why = _verbatim_span(pages, page, snippet)
    if span is None:
        return None, why
    verdict, why = speaker_gate(obj, page, span[0])
    if why:
        return None, why
    row = blank()
    value_inr = None
    if unit.strip().upper() in ("INR", "RS", "RS.", "₹"):
        value_inr = float(value) * SCALE_MULT.get(scale, 1.0)
    row.update({
        "record_type": "number", "page": page,
        "char_start": span[0], "char_end": span[1],
        "speaker": str(obj.get("speaker") or "").strip(),
        "label": label, "value_text": value_text, "value": float(value),
        "unit": unit, "scale": scale, "value_inr": value_inr,
        "period": str(obj.get("period") or "").strip(), "basis": basis,
        "segment": str(obj.get("segment") or "").strip(),
        "snippet": snippet.strip(),
        "status": "unverified", "status_reason": R0015_REASON,
    })
    _ = verdict
    return row, ""


def _gate_guidance(obj: dict, pages: dict[int, str], page: int, blank,
                   speaker_gate, isin: str) -> tuple[dict | None, str]:
    metric = str(obj.get("metric") or "").strip()
    firmness = str(obj.get("firmness") or "").strip()
    direction = str(obj.get("direction") or "").strip()
    if ((metric not in METRICS
         and not (metric.startswith("NEW:") and len(metric) > 4))
            or firmness not in FIRMNESS
            or direction not in GUIDANCE_DIRECTIONS):
        return None, "off_list"
    target_period = str(obj.get("target_period") or "").strip()
    unit = str(obj.get("unit") or "").strip()
    low_raw, high_raw = obj.get("low"), obj.get("high")
    low = _parse_float(low_raw) if low_raw is not None else None
    high = _parse_float(high_raw) if high_raw is not None else None
    if (low_raw is not None and low is None) or (high_raw is not None and high is None):
        return None, "bad_guidance"
    if not target_period:
        return None, "bad_guidance"
    if low is not None and high is not None and low > high:
        return None, "bad_guidance"
    if (low is not None or high is not None) and not unit:
        return None, "bad_guidance"
    quote = str(obj.get("quote") or "")
    span, why = _verbatim_span(pages, page, quote)
    if span is None:
        return None, why
    verdict, why = speaker_gate(obj, page, span[0])
    if why:
        return None, why
    row = blank()
    row.update({
        "record_type": "guidance", "page": page,
        "char_start": span[0], "char_end": span[1],
        "speaker": str(obj.get("speaker") or "").strip(),
        "metric": metric, "target_period": target_period,
        "low": low, "high": high, "unit": unit, "direction": direction,
        "firmness": firmness, "quote": quote.strip(),
        "revision_key": f"{isin}|{metric}|{_norm_period(target_period)}",
        "status": "unverified", "status_reason": R0015_REASON,
    })
    _ = verdict
    return row, ""


# ------------------------------------------------------------------- shards #

def write_shard_pair(rows: list[dict], manifest_rows: list[dict],
                     out_dir: str | Path, index: int) -> tuple[Path, Path]:
    """Write one ``shard_NNNNN`` (call columns) + ``manifest_NNNNN``
    (the AR ``MANIFEST_COLUMNS``, so resume works unchanged) pair."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: (str(r.get("doc_id") or ""),
                                          int(r.get("page") or 0),
                                          str(r.get("record_type") or "")))
    columns: dict[str, list] = {c: [] for c in CX_ROW_COLUMNS}
    for r in ordered:
        for c in CX_ROW_COLUMNS:
            v = r.get(c)
            if c in _INT_COLUMNS:
                columns[c].append(0 if v is None else int(v))
            elif c in _FLOAT_COLUMNS:
                columns[c].append(None if v is None else float(v))
            else:
                columns[c].append("" if v is None else str(v))
    shard_path = out_dir / f"shard_{index:05d}.parquet"
    pq.write_table(pa.table(columns), shard_path)
    m_columns: dict[str, list] = {c: [] for c in ext.MANIFEST_COLUMNS}
    for r in sorted(manifest_rows, key=lambda x: str(x.get("doc_id") or "")):
        for c in ext.MANIFEST_COLUMNS:
            v = r.get(c)
            if c in ("priority", "rows_extracted", "rows_dropped",
                     "pages_total", "pages_selected", "prompt_chars",
                     "completion_chars", "arithmetic_flags"):
                m_columns[c].append(0 if v is None else int(v))
            else:
                m_columns[c].append("" if v is None else str(v))
    manifest_path = out_dir / f"manifest_{index:05d}.parquet"
    pq.write_table(pa.table(m_columns), manifest_path)
    return shard_path, manifest_path


def discover_shards(*dirs: str | Path) -> tuple[list[Path], list[Path]]:
    """(row shards, manifest shards) — same naming as the AR runner."""
    return ext.discover_shards(*dirs)


def read_shard_rows(shards_dir: str | Path) -> list[dict]:
    import pyarrow.parquet as pq

    rows: list[dict] = []
    for path in discover_shards(shards_dir)[0]:
        rows.extend(pq.read_table(path).to_pylist())
    return rows


def read_manifest_rows(shards_dir: str | Path) -> list[dict]:
    import pyarrow.parquet as pq

    mans: list[dict] = []
    for path in discover_shards(shards_dir)[1]:
        mans.extend(pq.read_table(path).to_pylist())
    mans.sort(key=lambda m: (str(m.get("extracted_at") or ""),
                             str(m.get("doc_id") or "")))
    return mans


# ------------------------------------------------------------- grade marker #

def write_grade_marker(path: str | Path, counts: tuple[int, int, int, int],
                       *, grader: str, recall_num: tuple[int, int] = (0, 0),
                       recall_stmt: tuple[int, int] = (0, 0),
                       verdict: str = "pass", author: str = "") -> dict:
    """Record a non-author trial grade at the current fingerprint."""
    marker = {
        "doc_type": GATE_DOC_TYPE,
        "fingerprint": prompt_fingerprint(),
        "prompt_fp": prompt_fp(),
        "prompt_version": PROMPT_VERSION,
        "model_name": DEFAULT_MODEL_ID,
        "verdict": str(verdict),
        "counts_RPWJ": "/".join(str(int(x)) for x in counts),
        "rows_graded": sum(int(x) for x in counts),
        "grader": str(grader), "author": str(author or ""),
        "recall_num_found": int(recall_num[0]),
        "recall_num_total": int(recall_num[1]),
        "recall_stmt_found": int(recall_stmt[0]),
        "recall_stmt_total": int(recall_stmt[1]),
        "graded_at": _utc_now_iso(),
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(marker, indent=1), encoding="utf-8")
    return marker


def check_grade_marker(path: str | Path,
                       fingerprint: str | None = None) -> tuple[bool, str]:
    """(allowed, reason): bulk gate mirroring ``ext.check_grade_marker``
    with this reader's fingerprint and bars (R >= 42/60, W+J <= 3,
    number+guidance recall >= 90%, statement recall >= 75%)."""
    p = Path(path)
    if not p.is_file():
        return False, (f"no grade marker at {p}; run the trial and grade "
                       "60 rows with a non-author grader first")
    try:
        marker = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable grade marker {p}: {exc}"
    want_fp = fingerprint or prompt_fingerprint()
    if marker.get("fingerprint") != want_fp:
        return False, ("grade marker fingerprint does not match this "
                       "prompt/model; re-run the trial and re-grade")
    if marker.get("verdict") != "pass":
        return False, "grade marker verdict is not pass"
    grader = str(marker.get("grader") or "").strip().lower()
    author = str(marker.get("author") or "").strip().lower()
    if grader and author and grader == author:
        return False, "grader is the prompt author; a non-author must grade"
    try:
        counts = tuple(int(x) for x in str(marker.get("counts_RPWJ") or "").split("/"))
    except ValueError:
        return False, f"bad grade counts {marker.get('counts_RPWJ')!r}"
    if len(counts) != 4:
        return False, f"bad grade counts {marker.get('counts_RPWJ')!r}"
    r, _p, w, j = counts
    if sum(counts) != 60:
        return False, f"a grade needs 60 rows, got {sum(counts)}"
    if r < 42:
        return False, f"grade R={r} below 70% of 60 (42)"
    if w + j > 3:
        return False, f"grade W+J={w + j} above 5% of 60 (3)"
    rn_f, rn_t = (int(marker.get("recall_num_found") or 0),
                  int(marker.get("recall_num_total") or 0))
    if rn_t <= 0 or rn_f / rn_t < 0.90:
        return False, (f"numbers+guidance recall {rn_f}/{rn_t} below 90%")
    rs_f, rs_t = (int(marker.get("recall_stmt_found") or 0),
                  int(marker.get("recall_stmt_total") or 0))
    if rs_t <= 0 or rs_f / rs_t < 0.75:
        return False, (f"statement recall {rs_f}/{rs_t} below 75%")
    return True, (f"pass recorded by {marker.get('grader')} "
                  f"on {marker.get('graded_at')}")


# ------------------------------------------------------------ lane sharing #

class SlotLimiter:
    """Dynamically resizable semaphore: the watcher lowers/raises the
    live concurrency the runner acquires around each doc."""

    def __init__(self, initial: int = 1, max_workers: int | None = None):
        self._cond = threading.Condition()
        self.max_workers = (int(max_workers) if max_workers
                            else max(1, int(initial)))
        self._limit = max(1, min(int(initial), self.max_workers))
        self._in_use = 0

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    def set_limit(self, n: int) -> None:
        with self._cond:
            self._limit = max(1, min(int(n), self.max_workers))
            self._cond.notify_all()

    def acquire(self) -> None:
        with self._cond:
            while self._in_use >= self._limit:
                self._cond.wait()
            self._in_use += 1

    def release(self) -> None:
        with self._cond:
            self._in_use = max(0, self._in_use - 1)
            self._cond.notify_all()


def _parse_ts(text) -> datetime | None:
    s = str(text or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ar_entry_times(ar_log_path: str | Path) -> list[datetime]:
    times: list[datetime] = []
    path = Path(ar_log_path)
    if not path.is_file():
        return times
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            ts = _parse_ts(entry.get("logged_at"))
            if ts is not None:
                times.append(ts)
    return sorted(times)


def _speaker_unchecked_docs(mans: list[dict]) -> int:
    n = 0
    for m in mans:
        try:
            reasons = json.loads(str(m.get("drop_reasons") or "{}"))
        except ValueError:
            reasons = {}
        if int(reasons.get("speaker_unchecked_rows") or 0) > 0:
            n += 1
    return n


def watcher_tick(*, ar_log_path: str | Path, shards_dir: str | Path,
                 limiter: SlotLimiter, state: dict, now: datetime,
                 stop_file: str | Path, lane_share_path: str | Path,
                 max_workers: int) -> str:
    """One watcher decision (blueprint section 6); returns the action.

    Quality trips over the trailing 100 call docs (from 30 docs) write
    the stop file first; then AR trailing-2h docs throttle (<240:
    halve, second consecutive breach at 1 slot stops ``ar_starved``),
    grow (>=275 with <5% lane errors over the last 50 and >=2 h since
    the last grow), or hold. A silent AR log for 2 h holds slots
    (``ar_log_stale``). Every decision appends to ``lane_share.jsonl``.
    """
    state.setdefault("consecutive_breaches", 0)
    state.setdefault("last_grow_at", None)
    mans = read_manifest_rows(shards_dir)
    window_start = now - timedelta(hours=2)
    call_times = [t for t in (_parse_ts(m.get("extracted_at")) for m in mans)
                  if t is not None and window_start <= t <= now]
    call_rate = len(call_times) / 2.0

    def _log(action: str, ar_2h: int) -> None:
        line = {"time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "ar_docs_2h": int(ar_2h),
                "call_docs_per_hour": round(call_rate, 2),
                "slots": limiter.limit, "action": action}
        path = Path(lane_share_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _stop(reason: str, ar_2h: int) -> str:
        target = Path(stop_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{reason}\n", encoding="utf-8")
        state["stopped"] = reason
        _log(f"stop:{reason}", ar_2h)
        return f"stop:{reason}"

    last100 = mans[-100:]
    if len(last100) >= 30:
        n = len(last100)
        parse_rate = sum(1 for m in last100
                         if m.get("outcome") == "parse_error") / n
        model_rate = sum(1 for m in last100
                         if m.get("outcome") == "model_error") / n
        emitted = sum(int(m.get("rows_extracted") or 0)
                      + int(m.get("rows_dropped") or 0) for m in last100)
        dropped_n = sum(int(m.get("rows_dropped") or 0) for m in last100)
        drop_rate = (dropped_n / emitted) if emitted else 0.0
        pdf_rate = sum(1 for m in last100 if m.get("outcome") in
                       ("pdf_unavailable", "no_text_layer")) / n
        speaker_rate = _speaker_unchecked_docs(last100) / n
        for rate, bar, reason in ((parse_rate, 0.05, "parse_error"),
                                  (model_rate, 0.10, "model_error"),
                                  (drop_rate, 0.40, "gate_drops"),
                                  (pdf_rate, 0.25, "pdf_unavailable"),
                                  (speaker_rate, 0.15, "speaker_unchecked")):
            if rate > bar:
                return _stop(reason, 0)
    entries = [t for t in _ar_entry_times(ar_log_path) if t <= now]
    if not entries or entries[-1] < window_start:
        _log("ar_log_stale", 0)
        return "ar_log_stale"
    ar_2h = sum(1 for t in entries if t >= window_start)
    if ar_2h < 240:
        state["consecutive_breaches"] = int(state["consecutive_breaches"]) + 1
        if limiter.limit <= 1 and state["consecutive_breaches"] >= 2:
            return _stop("ar_starved", ar_2h)
        limiter.set_limit(max(1, limiter.limit // 2))
        _log("throttle", ar_2h)
        return "throttle"
    state["consecutive_breaches"] = 0
    last50 = mans[-50:]
    lane_err = (sum(1 for m in last50 if m.get("outcome") in
                    ("parse_error", "model_error")) / len(last50)
                if last50 else 0.0)
    last_grow = state.get("last_grow_at")
    can_grow = (ar_2h >= 275 and lane_err < 0.05
                and limiter.limit < int(max_workers)
                and (last_grow is None
                     or (now - last_grow) >= timedelta(hours=2)))
    if can_grow:
        limiter.set_limit(limiter.limit + 1)
        state["last_grow_at"] = now
        _log("grow", ar_2h)
        return "grow"
    _log("hold", ar_2h)
    return "hold"


def start_watcher(*, ar_log_path: str | Path, shards_dir: str | Path,
                  limiter: SlotLimiter, stop_file: str | Path,
                  lane_share_path: str | Path, max_workers: int,
                  interval_s: float = 900.0, state: dict | None = None
                  ) -> tuple[threading.Thread, threading.Event, dict]:
    """Watcher thread (no model calls): ticks every ``interval_s``."""
    state = state if state is not None else {}
    stop_event = threading.Event()

    def _loop() -> None:
        while not stop_event.wait(float(interval_s)):
            try:
                watcher_tick(ar_log_path=ar_log_path, shards_dir=shards_dir,
                             limiter=limiter, state=state,
                             now=datetime.now(timezone.utc),
                             stop_file=stop_file,
                             lane_share_path=lane_share_path,
                             max_workers=max_workers)
            except Exception:  # noqa: BLE001 - watcher must never kill the run
                continue

    thread = threading.Thread(target=_loop, name="call-lane-watcher",
                              daemon=True)
    thread.start()
    return thread, stop_event, state


def lane_share_report(ar_log_path: str | Path, shards_dir: str | Path,
                      now: datetime | None = None) -> dict:
    """AR docs/h before and during the call run, beside call docs/h."""
    now = now or datetime.now(timezone.utc)
    entries = [t for t in _ar_entry_times(ar_log_path) if t <= now]
    mans = read_manifest_rows(shards_dir)
    call_times = sorted(
        t for t in (_parse_ts(m.get("extracted_at")) for m in mans)
        if t is not None and t <= now)

    def _per_hour(times: list[datetime], start: datetime,
                  end: datetime) -> float:
        hours = (end - start).total_seconds() / 3600.0
        if hours <= 0:
            return 0.0
        return sum(1 for t in times if start <= t < end) / hours

    windows: list[dict] = []
    if call_times:
        first = call_times[0]
        before = _per_hour(entries, first - timedelta(hours=6), first)
        cursor = first
        while cursor < now:
            nxt = min(now, cursor + timedelta(hours=2))
            windows.append({
                "start": cursor.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": nxt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "ar_docs_per_hour": round(_per_hour(entries, cursor, nxt), 2),
                "call_docs_per_hour": round(
                    _per_hour(call_times, cursor, nxt), 2)})
            cursor = nxt
    else:
        before = _per_hour(entries, now - timedelta(hours=6), now)
    slots = None
    share_path = Path(shards_dir) / "lane_share.jsonl"
    if share_path.is_file():
        lines = [x for x in share_path.read_text(
            encoding="utf-8").splitlines() if x.strip()]
        if lines:
            try:
                slots = json.loads(lines[-1]).get("slots")
            except ValueError:
                slots = None
    return {
        "ar_docs_per_hour_6h_before": round(before, 2),
        "windows": windows,
        "call_docs_per_hour_last_2h": round(
            _per_hour(call_times, now - timedelta(hours=2), now), 2),
        "call_docs_total": len(mans),
        "slots": slots,
    }


# ------------------------------------------------------- trial and grading #

def _seeded_key(seed: int, doc_id: str) -> str:
    return hashlib.sha256(f"{seed}:{doc_id}".encode("utf-8")).hexdigest()


def pick_trial_candidates(rows: list[dict], seed: int = 326) -> list[dict]:
    """Ordered trial pool: bands A/B only, at most one per ISIN, the
    first 20 guaranteeing at least 3 calls from 2016-2020 (band B).
    Deterministic for a seed; the tail is the redraw pool."""
    pool = [r for r in rows if str(r.get("band") or "") in ("A", "B")]
    b_rows = sorted((r for r in pool if str(r.get("band")) == "B"),
                    key=lambda r: _seeded_key(seed, str(r.get("doc_id") or "")))
    rest = sorted((r for r in pool if str(r.get("band")) != "B"),
                  key=lambda r: _seeded_key(seed, str(r.get("doc_id") or "")))
    ordered: list[dict] = []
    seen_isin: set[str] = set()

    def _take(cands: list[dict], cap: int | None = None) -> None:
        taken = 0
        for r in cands:
            if cap is not None and taken >= cap:
                return
            isin = str(r.get("isin") or "")
            if isin in seen_isin:
                continue
            seen_isin.add(isin)
            ordered.append(r)
            taken += 1

    _take(b_rows, cap=3)
    _take(rest)
    _take(b_rows)
    return ordered


def pick_trial_docs(rows: list[dict], seed: int = 326, n: int = 20) -> list[dict]:
    return pick_trial_candidates(rows, seed=seed)[: int(n)]


def _page_texts_for(shards: Path, doc_id: str) -> dict[str, str]:
    path = shards / "pages" / f"{ae.safe_stem(doc_id)}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def build_grade_pack(shards_dir: str | Path, out_dir: str | Path,
                     seed: int = 326,
                     quotas: dict[str, int] | None = None,
                     per_doc_kind_cap: int = 2) -> dict:
    """Seeded precision pack: 30 statements / 20 numbers / 10 guidance
    (at most ``per_doc_kind_cap`` per doc per kind), each row with the
    cited page text attached. A kind with too few rows is reported in
    ``pack_meta.json`` shortfall instead of padded. Deterministic."""
    quotas = quotas or {"statement": 30, "number": 20, "guidance": 10}
    shards = Path(shards_dir)
    rows = read_shard_rows(shards)
    rng = random.Random(seed)
    picked: list[dict] = []
    selected: dict[str, int] = {}
    available: dict[str, int] = {}
    shortfall: dict[str, str] = {}
    per_doc_kind: Counter = Counter()
    for kind in ("statement", "number", "guidance"):
        quota = int(quotas.get(kind, 0))
        cands = [r for r in rows if str(r.get("record_type") or "") == kind]
        available[kind] = len(cands)
        rng.shuffle(cands)
        got = 0
        for r in cands:
            if got >= quota:
                break
            key = (str(r.get("doc_id") or ""), kind)
            if per_doc_kind[key] >= int(per_doc_kind_cap):
                continue
            per_doc_kind[key] += 1
            picked.append(r)
            got += 1
        selected[kind] = got
        if got < quota:
            shortfall[kind] = (f"requested {quota}, available {len(cands)} "
                               f"({got} taken under the per-doc cap)")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pages_cache: dict[str, dict[str, str]] = {}
    with open(out / "grade_pack.jsonl", "w", encoding="utf-8") as fh:
        for r in picked:
            doc_id = str(r.get("doc_id") or "")
            if doc_id not in pages_cache:
                pages_cache[doc_id] = _page_texts_for(shards, doc_id)
            entry = {
                "record_type": str(r.get("record_type") or ""),
                "row": {k: r.get(k) for k in CX_ROW_COLUMNS},
                "page_text": pages_cache[doc_id].get(str(r.get("page") or ""), ""),
                "grade": "", "reason": "",
            }
            if entry["record_type"] == "statement":
                entry["qc"] = ""
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    selected["total"] = len(picked)
    meta = {"seed": int(seed), "quotas": {k: int(v) for k, v in quotas.items()},
            "selected": selected, "available": available,
            "shortfall": shortfall, "per_doc_kind_cap": int(per_doc_kind_cap),
            "prompt_version": PROMPT_VERSION,
            "prompt_fp": prompt_fingerprint()}
    (out / "pack_meta.json").write_text(
        json.dumps(meta, indent=1, sort_keys=True), encoding="utf-8")
    return meta


# -------------------------------------------------------------------- loader #

_COMMON_COLS = (
    "doc_id", "corporate_doc_id", "isin", "symbol", "source_url",
    "pdf_sha256", "part", "known_at", "known_at_source", "filed_at",
    "call_date", "page", "char_start", "char_end", "text_source",
    "record_type", "speaker", "speaker_role", "status", "status_reason",
    "reader", "read_model", "read_gateway", "read_harness", "model_name",
    "prompt_version", "prompt_fp", "read_at", "extracted_at",
    "extract_run_id")
_TABLE_COLS = {
    "call_statement": _COMMON_COLS + (
        "section", "question_context", "analyst", "statement", "topic",
        "direction", "period_discussed"),
    "call_number": _COMMON_COLS + (
        "label", "value_text", "value", "unit", "scale", "value_inr",
        "period", "basis", "segment", "snippet"),
    "call_guidance": _COMMON_COLS + (
        "metric", "target_period", "low", "high", "unit", "direction",
        "firmness", "quote", "revision_key", "revision_of"),
}
_TABLE_INT = {"part", "page", "char_start", "char_end", "revision_of"}
_TABLE_FLOAT = {"value", "value_inr", "low", "high"}


def _col_type(table: str, col: str) -> str:
    if table == "call_guidance" and col == "revision_of":
        return "INTEGER"
    if col in _TABLE_INT:
        return "INTEGER"
    if col in _TABLE_FLOAT:
        return "REAL"
    return "TEXT"


def load_call_store(shards_dir: str | Path, out_db: str | Path) -> dict:
    """Load shards into a NEW SQLite store; refuses an existing target.

    Tables ``call_statement``/``call_number``/``call_guidance`` (with
    ``revision_of`` linked by ``revision_key`` in ``known_at`` order),
    ``call_doc`` (manifests) and ``build_run``. Built beside the target
    and moved into place only on success; an existing target is refused
    without writing."""
    out = Path(out_db)
    if out.exists():
        raise FileExistsError(f"load target already exists, refusing: {out}")
    rows = read_shard_rows(shards_dir)
    mans = read_manifest_rows(shards_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / (out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    counts = {"call_statement": 0, "call_number": 0, "call_guidance": 0}
    con = sqlite3.connect(tmp)
    try:
        for table, cols in _TABLE_COLS.items():
            coldefs = ", ".join(
                ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
                + [f"{c} {_col_type(table, c)}" for c in cols])
            con.execute(f"CREATE TABLE {table} ({coldefs})")
        man_int = {"priority", "rows_extracted", "rows_dropped",
                   "pages_total", "pages_selected", "prompt_chars",
                   "completion_chars", "arithmetic_flags"}
        man_cols = list(ext.MANIFEST_COLUMNS)
        con.execute("CREATE TABLE call_doc (" + ", ".join(
            f"{c} {'INTEGER' if c in man_int else 'TEXT'}"
            for c in man_cols) + ")")
        con.execute(
            "CREATE TABLE build_run (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " extract_run_id TEXT, built_at TEXT, shards_dir TEXT,"
            " statement_rows INTEGER, number_rows INTEGER,"
            " guidance_rows INTEGER, docs INTEGER)")

        def _insert(table: str, row: dict, extra: dict | None = None) -> int:
            cols = list(_TABLE_COLS[table])
            vals = []
            src = {**row, **(extra or {})}
            for c in cols:
                v = src.get(c)
                if c in _TABLE_FLOAT:
                    vals.append(None if v is None else float(v))
                elif c in _TABLE_INT and c != "revision_of":
                    vals.append(0 if v is None else int(v))
                else:
                    vals.append(v)
            cur = con.execute(
                f"INSERT INTO {table} ({', '.join(cols)})"
                f" VALUES ({', '.join('?' * len(cols))})", vals)
            return int(cur.lastrowid or 0)

        by_kind = {"statement": [], "number": [], "guidance": []}
        for r in rows:
            kind = str(r.get("record_type") or "")
            if kind in by_kind:
                by_kind[kind].append(r)
        for r in by_kind["statement"]:
            _insert("call_statement", r)
            counts["call_statement"] += 1
        for r in by_kind["number"]:
            _insert("call_number", r)
            counts["call_number"] += 1
        guidance_sorted = sorted(
            by_kind["guidance"],
            key=lambda r: (str(r.get("known_at") or ""),
                           str(r.get("extracted_at") or r.get("read_at") or ""),
                           str(r.get("doc_id") or ""),
                           int(r.get("page") or 0)))
        last_by_key: dict[str, int] = {}
        for r in guidance_sorted:
            key = str(r.get("revision_key") or "")
            new_id = _insert("call_guidance", r,
                             {"revision_of": last_by_key.get(key)})
            if key:
                last_by_key[key] = new_id
            counts["call_guidance"] += 1
        for m in mans:
            con.execute(
                f"INSERT INTO call_doc ({', '.join(man_cols)})"
                f" VALUES ({', '.join('?' * len(man_cols))})",
                [m.get(c) for c in man_cols])
        run_ids = sorted({str(m.get("extract_run_id") or "") for m in mans})
        con.execute(
            "INSERT INTO build_run (extract_run_id, built_at, shards_dir,"
            " statement_rows, number_rows, guidance_rows, docs)"
            " VALUES (?,?,?,?,?,?,?)",
            [",".join(run_ids), _utc_now_iso(), str(shards_dir),
             counts["call_statement"], counts["call_number"],
             counts["call_guidance"], len(mans)])
        con.commit()
    except Exception:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    con.close()
    os.replace(tmp, out)
    return {**counts, "call_doc": len(mans), "out": str(out)}


# ------------------------------------------------------------- run / probe #

def run_call_extraction(docs: list[dict], *, shards_dir: str | Path,
                        transports: dict, marker: str | Path | None = None,
                        lanes=None, workers: int = 3,
                        per_lane_ceiling: int = 3,
                        extract_run_id: str = "call-ember",
                        stop_file: str | Path | None = None, slots=None,
                        pdf_cache=None, clock=None) -> dict:
    """Run the AR runner with this reader kind. When ``marker`` is
    given (the bulk path), the grade gate refuses before any model
    call unless it passes at the current fingerprint."""
    if marker is not None:
        allowed, reason = check_grade_marker(marker)
        if not allowed:
            raise ValueError(reason)
    kwargs: dict = {}
    if clock is not None:
        kwargs["clock"] = clock
    return ae.run_ember_extraction(
        docs, shards_dir=shards_dir, transports=transports,
        workers=int(workers), per_lane_ceiling=int(per_lane_ceiling),
        extract_run_id=extract_run_id, reader_kind=sys.modules[__name__],
        lanes=lanes, stop_file=stop_file, slots=slots, pdf_cache=pdf_cache,
        **kwargs)


def probe_go(timeout_s: int = 120) -> bool:
    """One tiny Go-lane prompt under a hard cap (blueprint section 6)."""
    lane = next(l for l in ae.LANES if l.name == "go")
    transport = ae.OpencodeCliTransport(timeout_s=int(timeout_s))
    try:
        reply = transport(lane, [{"role": "user",
                                  "content": "Reply with OK only."}],
                          {"doc_id": "go-probe"})
    except Exception as exc:  # noqa: BLE001 - probe outcome is the answer
        print(f"GO_DOWN {type(exc).__name__}: {str(exc)[:300]}")
        return False
    print("GO_OK " + str(reply or "")[:200].replace("\n", " "))
    return True


def run_status(shards_dir: str | Path) -> dict:
    mans = read_manifest_rows(shards_dir)
    rows = read_shard_rows(shards_dir)
    outcomes = Counter(str(m.get("outcome") or "") for m in mans)
    kinds = Counter(str(r.get("record_type") or "") for r in rows)
    elapsed: list[float] = []
    log_path = Path(shards_dir) / "ember_run_log.jsonl"
    if log_path.is_file():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            try:
                elapsed.append(float(json.loads(line).get("elapsed_s") or 0))
            except (ValueError, TypeError):
                continue
    seconds_per_call = (round(sum(elapsed) / len(elapsed), 2)
                        if elapsed else 0.0)
    times = sorted(t for t in (_parse_ts(m.get("extracted_at"))
                               for m in mans) if t is not None)
    span_hours = ((times[-1] - times[0]).total_seconds() / 3600.0
                  if len(times) > 1 else 0.0)
    return {
        "docs": len(mans), "rows": len(rows),
        "outcomes": dict(sorted(outcomes.items())),
        "rows_by_kind": dict(sorted(kinds.items())),
        "seconds_per_call_mean": seconds_per_call,
        "calls_per_hour_span": (round(len(times) / span_hours, 2)
                                if span_hours > 0 else 0.0),
        "docs_in_log": len(elapsed),
    }


# ------------------------------------------------------------------------ CLI #

def _parse_counts(text: str) -> tuple[int, int, int, int]:
    parts = [int(x) for x in str(text or "").split("/")]
    if len(parts) != 4:
        raise ValueError(f"--counts needs R/P/W/J, got {text!r}")
    return tuple(parts)  # type: ignore[return-value]


def _parse_ratio(text: str) -> tuple[int, int]:
    parts = [int(x) for x in str(text or "").split("/")]
    if len(parts) != 2:
        raise ValueError(f"recall needs FOUND/TOTAL, got {text!r}")
    return parts[0], parts[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Ember call-transcript reader (T-326, concall_ember)")
    ap.add_argument("--make-worklist", action="store_true",
                    help="build worklist.csv + excluded.csv and exit")
    ap.add_argument("--db", default="",
                    help="equity_intelligence.db (read-only)")
    ap.add_argument("--assignment", default="",
                    help="AR assignment CSV (priority by ISIN)")
    ap.add_argument("--out-dir", default="", help="worklist output dir")
    ap.add_argument("--out", default="", help="grade-pack dir or load target")
    ap.add_argument("--probe-go", action="store_true",
                    help="one tiny Go-lane prompt (120 s cap) and exit")
    ap.add_argument("--probe-timeout-s", type=int, default=120)
    ap.add_argument("--trial", type=int, default=0,
                    help="read N trial calls (seeded, bands A/B)")
    ap.add_argument("--bulk", action="store_true",
                    help="read the whole worklist (needs a passing marker)")
    ap.add_argument("--worklist", default="", help="worklist.csv")
    ap.add_argument("--shards-dir", default="", help="output shard folder")
    ap.add_argument("--pdf-cache-dir", default="",
                    help="streaming PDF cache dir (deleted after shard)")
    ap.add_argument("--pdf-cache-max-gb", type=float, default=1.0)
    ap.add_argument("--lanes", default="muse-code",
                    help="comma-separated lanes (default: muse-code)")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-workers", type=int, default=0,
                    help="watcher slot ceiling (default = workers)")
    ap.add_argument("--per-lane-ceiling", type=int, default=0,
                    help="default = workers")
    ap.add_argument("--seed", type=int, default=326)
    ap.add_argument("--ar-log", default="", help="AR ember_run_log.jsonl")
    ap.add_argument("--stop-file", default="", help="watcher/runner stop file")
    ap.add_argument("--marker", default="", help="grade marker JSON (bulk)")
    ap.add_argument("--extract-run-id", default="call-ember")
    ap.add_argument("--go-timeout-s", type=int, default=300)
    ap.add_argument("--muse-timeout-s", type=int, default=1200)
    ap.add_argument("--grade-pack", action="store_true",
                    help="build the 60-row precision pack and exit")
    ap.add_argument("--record-grade", action="store_true",
                    help="write the grade marker from --counts/--recall-*")
    ap.add_argument("--counts", default="", help="R/P/W/J, e.g. 45/12/3/0")
    ap.add_argument("--recall-num", default="", help="FOUND/TOTAL")
    ap.add_argument("--recall-stmt", default="", help="FOUND/TOTAL")
    ap.add_argument("--grader", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--verdict", default="pass")
    ap.add_argument("--status", action="store_true",
                    help="print shard counts/timings for --shards-dir")
    ap.add_argument("--lane-share-report", action="store_true",
                    help="AR vs call docs/h from --ar-log + --shards-dir")
    ap.add_argument("--load", action="store_true",
                    help="load shards into a NEW store at --out")
    args = ap.parse_args(argv)
    if args.lanes:
        try:
            ae.resolve_lanes(args.lanes)
        except ValueError as exc:
            ap.error(str(exc))

    if args.make_worklist:
        if not (args.db and args.out_dir):
            ap.error("--make-worklist needs --db and --out-dir")
        counts = build_worklist(args.db, args.assignment or None, args.out_dir)
        print(json.dumps(counts, indent=1))
        return 0
    if args.probe_go:
        return 0 if probe_go(timeout_s=args.probe_timeout_s) else 1
    if args.grade_pack:
        if not (args.shards_dir and args.out):
            ap.error("--grade-pack needs --shards-dir and --out")
        meta = build_grade_pack(args.shards_dir, args.out, seed=args.seed)
        print(json.dumps(meta, indent=1))
        return 0
    if args.record_grade:
        if not (args.marker and args.counts and args.grader):
            ap.error("--record-grade needs --marker, --counts and --grader")
        try:
            marker = write_grade_marker(
                args.marker, _parse_counts(args.counts), grader=args.grader,
                recall_num=_parse_ratio(args.recall_num) if args.recall_num else (0, 0),
                recall_stmt=_parse_ratio(args.recall_stmt) if args.recall_stmt else (0, 0),
                verdict=args.verdict, author=args.author)
        except ValueError as exc:
            ap.error(str(exc))
        print(json.dumps(marker, indent=1))
        return 0
    if args.status:
        if not args.shards_dir:
            ap.error("--status needs --shards-dir")
        print(json.dumps(run_status(args.shards_dir), indent=1))
        return 0
    if args.lane_share_report:
        if not (args.ar_log and args.shards_dir):
            ap.error("--lane-share-report needs --ar-log and --shards-dir")
        print(json.dumps(lane_share_report(args.ar_log, args.shards_dir),
                         indent=1))
        return 0
    if args.load:
        if not (args.shards_dir and args.out):
            ap.error("--load needs --shards-dir and --out")
        try:
            stats = load_call_store(args.shards_dir, args.out)
        except FileExistsError as exc:
            print(f"load refused: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(stats, indent=1))
        return 0
    if not (args.trial or args.bulk):
        ap.error("pass a mode: --make-worklist, --probe-go, --trial N, "
                 "--bulk, --grade-pack, --record-grade, --status, "
                 "--lane-share-report or --load")
    if not (args.worklist and args.shards_dir and args.pdf_cache_dir):
        ap.error("--trial/--bulk need --worklist, --shards-dir and "
                 "--pdf-cache-dir")
    if args.bulk:
        if not args.marker:
            print("bulk refused: --marker is required (a passing "
                  "non-author grade at the current fingerprint)",
                  file=sys.stderr)
            return 2
        allowed, reason = check_grade_marker(args.marker)
        if not allowed:
            print(f"bulk refused: {reason}", file=sys.stderr)
            return 2
    docs = load_worklist_docs(args.worklist)
    lanes_list = [lane.name for lane in ae.resolve_lanes(args.lanes)]
    transports = ae.default_transports(
        go_timeout_s=args.go_timeout_s, muse_timeout_s=args.muse_timeout_s,
        work_dir=str(Path(args.shards_dir) / "cli_prompts"), lanes=lanes_list)
    pdf_cache = CallPdfCache(
        args.pdf_cache_dir,
        max_bytes=int(float(args.pdf_cache_max_gb) * 1_000_000_000))
    workers = max(1, int(args.workers))
    max_workers = int(args.max_workers) if args.max_workers else workers
    ceiling = int(args.per_lane_ceiling) if args.per_lane_ceiling else workers
    limiter = SlotLimiter(workers, max_workers)
    stop_file = args.stop_file or str(Path(args.shards_dir) / "STOP")
    watcher = None
    if args.ar_log:
        watcher = start_watcher(
            ar_log_path=args.ar_log, shards_dir=args.shards_dir,
            limiter=limiter, stop_file=stop_file,
            lane_share_path=str(Path(args.shards_dir) / "lane_share.jsonl"),
            max_workers=max_workers)
    try:
        if args.bulk:
            stats = run_call_extraction(
                docs, shards_dir=args.shards_dir, transports=transports,
                marker=args.marker, lanes=lanes_list, workers=workers,
                per_lane_ceiling=ceiling,
                extract_run_id=args.extract_run_id, stop_file=stop_file,
                slots=limiter, pdf_cache=pdf_cache)
            print(json.dumps(stats, indent=1, default=str))
            return 0
        # Trial: seeded A/B sample, redrawn on unreadable PDFs.
        candidates = pick_trial_candidates(docs, seed=args.seed)
        want = int(args.trial)
        selected = candidates[:want]
        pages_dir = str(Path(args.shards_dir) / "pages")
        for d in docs:
            d["_pages_dir"] = pages_dir
        tried: set[str] = set()
        last_stats = None
        while True:
            run_docs = [d for d in selected
                        if str(d["doc_id"]) not in tried]
            if not run_docs:
                break
            last_stats = run_call_extraction(
                run_docs, shards_dir=args.shards_dir, transports=transports,
                lanes=lanes_list, workers=workers, per_lane_ceiling=ceiling,
                extract_run_id=args.extract_run_id, stop_file=stop_file,
                slots=limiter, pdf_cache=pdf_cache)
            tried.update(str(d["doc_id"]) for d in run_docs)
            mans = {str(m.get("doc_id") or ""): str(m.get("outcome") or "")
                    for m in read_manifest_rows(args.shards_dir)}
            readable = [d for d in selected
                        if mans.get(str(d["doc_id"])) in ("ok", "no_rows")]
            if len(readable) >= want:
                break
            ok_isins = {str(d.get("isin") or "") for d in readable}
            need = want - len(readable)
            fresh = [c for c in candidates
                     if str(c["doc_id"]) not in tried
                     and str(c.get("isin") or "") not in ok_isins]
            if not fresh:
                break
            added: list[dict] = []
            for c in fresh:
                if len(added) >= need:
                    break
                if str(c.get("isin") or "") in ok_isins:
                    continue
                added.append(c)
                ok_isins.add(str(c.get("isin") or ""))
            if not added:
                break
            selected.extend(added)
        summary = {"requested": want, "tried": len(tried),
                   "selected": [str(d["doc_id"]) for d in selected],
                   "redraws": len(selected) - want,
                   "status": run_status(args.shards_dir)}
        print(json.dumps({"summary": summary, "last_run": last_stats},
                         indent=1, default=str))
        return 0
    finally:
        if watcher is not None:
            _thread, stop_event, _state = watcher
            stop_event.set()
            _thread.join(timeout=5.0)


if __name__ == "__main__":
    raise SystemExit(main())
