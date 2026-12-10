"""Colab vLLM extraction of numbers from 2010-2020 annual-report texts (T-312, W8 item 4).

Shivam approved the remaining Colab units (about 120 of 199, A100, expiring
13 Dec 2026) for an open-weight model run over the AR texts produced by
``colab/ar_2010_2020_text.ipynb`` (T-308), because the free Muse Ember lanes
were hitting limits. This module is the laptop-tested mirror of the logic in
``colab/ar_extract_vllm.ipynb`` (keep the two in sync; a test checks the
sentinel constants):

- deterministic candidate-page selection (financial-statement and operating
  pages by keyword score, neighbours included, character-capped) so the model
  never reads a whole 200-page report;
- the extraction prompt (closed measure list, verbatim snippet required,
  unsure = no row), JSON parsing, and the deterministic gates that drop any
  row whose snippet is not verbatim on the cited page, whose value text is not
  inside the snippet, whose basis/unit is missing, or whose measure is not on
  the closed list;
- soft arithmetic flags (PBT - tax vs PAT, revenue + other income vs total
  income, EBITDA reconciliation) stored on the rows, never used to invent or
  correct a value;
- shard writing (rows + per-document manifest, resumable: terminal outcomes
  are skipped on the next run, ``parse_error``/``model_error`` are retried);
- ``build_extract_store``: the laptop loader. It rclone-pulls
  ``gdrive:InfoDiffusion_archive/colab/outputs/ar_extract`` (or reads a local
  ``--shards-dir``) and builds a NEW dated store by SSD Protocol A
  (``docs/SSD_WRITE_PROTOCOL.md`` section A) with a ``build_run`` row. Every
  loaded row is labelled ``status='unverified'``: these are model reads, not
  filed numbers, until an independent check matches them against filed
  results/XBRL within 1% (row contract).

Provenance on every row follows ``.claude/skills/read-provenance`` and
``.claude/skills/row-contract``: ``reader``, ``read_model``, ``read_gateway``,
``read_harness``, ``prompt_fp`` (``ar_vllm_extract:<12 hex>``, the same hash
``reality_engine.v2.read_gate.fingerprint("ar_vllm_extract")`` returns),
``read_at``/``extracted_at``, plus the task fields ``doc_id``, ``page``,
verbatim ``snippet``, model name/version, prompt version, and ``run_id``
(the Colab extraction run; the loader adds its own build ``run_id`` and keeps
the extraction one as ``extract_run_id``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import zlib
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from reality_engine.research.build_run import BuildRun

__all__ = [
    "NOTEBOOK_VERSION", "MODEL_ID", "READER", "READ_GATEWAY", "READ_HARNESS",
    "PROMPT_VERSION", "GATE_DOC_TYPE", "MAX_MODEL_LEN", "MAX_TOKENS",
    "TEMPERATURE", "ENABLE_THINKING", "FINANCIAL_MEASURES", "OPERATING_MEASURES",
    "ALL_MEASURES", "SUPPORTING_MEASURES", "PERIOD_KINDS", "SHARD_COLUMNS",
    "MANIFEST_COLUMNS", "STORE_COLUMNS", "REMOTE_EXTRACT", "REMOTE_TRIAL",
    "REMOTE_TEXT_SHARDS", "W4_ROOT", "STORE_CAP_GB",
    "prompt_fingerprint", "prompt_fp", "score_pages", "select_pages",
    "build_chunk", "build_messages", "parse_model_json", "parse_value",
    "norm_text", "known_at_for", "validate_rows", "apply_arithmetic_flags",
    "extract_documents", "order_documents", "load_text_shards",
    "docs_from_shards", "write_shard_pair", "discover_shards",
    "done_doc_ids", "grade_pass", "grade_verdict", "write_grade_marker",
    "check_grade_marker", "build_grade_pack", "export_seed_shards", "build_extract_store",
    "default_out", "pull_extract", "estimate_units", "main",
]

NOTEBOOK_VERSION = "ar_extract_vllm-2026-12-10.1"
MODEL_ID = "Qwen/Qwen3-32B-AWQ"
READER = "ar-extract-vllm"
READ_GATEWAY = "colab-vllm"
READ_HARNESS = "colab/ar_extract_vllm.ipynb (vLLM offline LLM.chat)"
PROMPT_VERSION = "ar_extract_v1.2026-12-10"
GATE_DOC_TYPE = "ar_vllm_extract"
MAX_MODEL_LEN = 16384
MAX_TOKENS = 6144
TEMPERATURE = 0.0
ENABLE_THINKING = False  # Qwen3 non-thinking mode: direct JSON, no <think> spend

W4_ROOT = Path("D:/RealityEngine/w4_sources")
REMOTE_EXTRACT = "gdrive:InfoDiffusion_archive/colab/outputs/ar_extract"
REMOTE_TRIAL = "gdrive:InfoDiffusion_archive/colab/outputs/ar_extract_trial"
REMOTE_TEXT_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_text"
REMOTE_OCR_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_ocr"
STORE_CAP_GB = 300.0

# Closed measure lists. other_income / tax_expense are supporting lines: the
# brief's list has no tax line, but PBT - tax ~= PAT is the named arithmetic
# gate example, so tax (and other income, for total income) are extracted too.
FINANCIAL_MEASURES = (
    "revenue_from_operations", "other_income", "total_income", "ebitda",
    "finance_cost", "depreciation_amortisation", "profit_before_tax",
    "tax_expense", "profit_after_tax", "total_equity", "total_borrowings",
)
SUPPORTING_MEASURES = ("other_income", "tax_expense")
OPERATING_MEASURES = (
    "installed_capacity", "production_volume", "sales_volume",
    "capacity_utilisation", "order_book", "segment_revenue",
    "major_raw_material",
)
ALL_MEASURES = FINANCIAL_MEASURES + OPERATING_MEASURES
FLOW_MEASURES = frozenset(FINANCIAL_MEASURES) - {"total_equity", "total_borrowings"}
PERIOD_KINDS = (
    "current_year", "previous_year", "current_date", "previous_date", "not_stated",
)
MAX_PAGE_CHARS = 16000
MAX_CHUNK_CHARS = 36000
MAX_ROWS_PER_DOC = 80

FIN_PATTERNS = (
    ("statement of profit and loss", 6), ("profit and loss statement", 6),
    ("balance sheet", 5), ("revenue from operations", 5), ("total income", 4),
    ("profit before tax", 4), ("profit after tax", 4), ("finance cost", 3),
    ("total equity", 3), ("shareholders' funds", 3), ("shareholders funds", 3),
    ("total borrowings", 4), ("ebitda", 3), ("net profit", 2),
    ("depreciation", 2), ("borrowings", 2),
)
OP_PATTERNS = (
    ("installed capacity", 5), ("capacity utilisation", 5),
    ("capacity utilization", 5), ("production capacity", 4),
    ("segment revenue", 4), ("sales volume", 4), ("order book", 4),
    ("order-book", 4), ("order intake", 3), ("raw material", 2),
    ("backlog", 2), ("capacity", 1), ("production", 1),
)

SYSTEM_PROMPT = (
    "You extract printed numbers from annual-report pages. You copy values "
    "exactly as printed. You never compute, convert, round, or guess. "
    "If a value is not certain, you omit it: unsure means no row."
)
USER_TEMPLATE_HEAD = """Extract printed values from the annual-report pages below.
Pages are marked <<<PAGE n>>>. Output ONE JSON array and nothing else (no markdown, no prose). An empty array [] is correct when nothing is certain. If you are unsure about any value, omit that row: unsure means no row.

MEASURES (use only these codes):
Financial statement lines, standalone and consolidated separately, current year and previous (comparative) year separately:
- revenue_from_operations: "Revenue from operations" line as printed
- other_income: "Other income" line (supporting line)
- total_income: "Total income" line as printed
- ebitda: only when the page itself states EBITDA/PBDIT; never compute it
- finance_cost: finance cost / finance costs / interest expense as printed
- depreciation_amortisation: depreciation and amortisation as printed
- profit_before_tax: profit before tax as printed
- tax_expense: tax expense as printed (supporting line)
- profit_after_tax: profit after tax / net profit as printed
- total_equity: total equity / shareholders' funds total as printed; never add components yourself
- total_borrowings: total borrowings as printed; never add components yourself
Operating quantities (economy map):
- installed_capacity, production_volume, sales_volume, capacity_utilisation (unit "%"), order_book, segment_revenue (segment name in the segment field), major_raw_material (printed_label = material name; value_text = printed quantity, or the material name alone when no quantity is printed)

RULES:
1. One object per printed value. Fields: measure, printed_label (label exactly as printed), value_text (value exactly as printed, keeping commas, signs and parentheses; never converted), page (the <<<PAGE n>>> number), snippet (a verbatim copy of at most 280 characters from THAT page containing the label and the value; copy character for character), unit (exactly as printed, e.g. "Rs Lakhs", "%", "MW", "MT"; "" only for a name-only major_raw_material), scale (the printed scale phrase, e.g. "in lakhs", or "" when none is printed), period (the printed column header, e.g. "Year ended 31-03-2019"), period_kind (current_year, previous_year, current_date, previous_date or not_stated), basis (standalone or consolidated, from the statement heading or section heading on the page), basis_source (short verbatim quote of that heading), segment (segment name or ""), entity_scope ("company" for the reporting company itself, or the named subsidiary/segment name).
2. The comparative column is previous_year (or previous_date for balance-sheet items): a separate row, never merged into the current year.
3. Basis must be stated on the page for that statement. When the heading does not state standalone or consolidated, omit the row.
4. Industry, market, peer or group-company figures are not the company's own: omit them unless entity_scope names that subsidiary/segment.
5. Do not sum components, do not derive EBITDA, do not convert units or currency, do not fill a missing value from another page.
6. Numbers in parentheses are negative: keep the parentheses in value_text.

Example shape (values invented): {"measure":"revenue_from_operations","printed_label":"Revenue from operations","value_text":"1,234.56","page":42,"snippet":"Revenue from operations 1,234.56 987.65","unit":"Rs Lakhs","scale":"in lakhs","period":"Year ended 31-03-2019","period_kind":"current_year","basis":"standalone","basis_source":"Standalone Statement of Profit and Loss","segment":"","entity_scope":"company"}

PAGES:
"""

# --------------------------------------------------------------------------- #
# Prompt identity (read_gate fingerprint for this reader)
# --------------------------------------------------------------------------- #


def _fingerprint_text() -> str:
    return (f"{MODEL_ID}\n{NOTEBOOK_VERSION}\n{PROMPT_VERSION}\n"
            f"enable_thinking={ENABLE_THINKING}\n"
            f"{SYSTEM_PROMPT}\n{USER_TEMPLATE_HEAD}\n{','.join(ALL_MEASURES)}")


def prompt_fingerprint() -> str:
    """12-hex reader fingerprint: model + prompt template (see read_gate)."""
    return hashlib.sha256(_fingerprint_text().encode("utf-8")).hexdigest()[:12]


def prompt_fp() -> str:
    return f"{GATE_DOC_TYPE}:{prompt_fingerprint()}"


# --------------------------------------------------------------------------- #
# Candidate-page selection (deterministic, no model)
# --------------------------------------------------------------------------- #


def _phrase_score(text_lower: str, patterns) -> int:
    score = 0
    for phrase, weight in patterns:
        n = text_lower.count(phrase)
        if n:
            score += weight * min(n, 3)
    return score


def score_pages(pages: dict[int, str]) -> dict[int, tuple[int, int]]:
    """Per-page (financial_score, operating_score) from keyword hits."""
    out: dict[int, tuple[int, int]] = {}
    for page, text in pages.items():
        low = text.lower()
        out[int(page)] = (_phrase_score(low, FIN_PATTERNS),
                          _phrase_score(low, OP_PATTERNS))
    return out


def select_pages(pages: dict[int, str], *, fin_top: int = 6, op_top: int = 6,
                 max_chars: int = MAX_CHUNK_CHARS) -> list[int]:
    """Top financial + operating pages, plus neighbours of the top 3 in each
    list (headings/unit lines often sit on the facing page), character-capped
    by dropping the lowest-scored pages first. Sorted by page number."""
    if not pages:
        return []
    scores = score_pages(pages)
    fin_ranked = sorted((p for p in pages if scores[p][0] > 0),
                        key=lambda p: (-scores[p][0], p))[:fin_top]
    op_ranked = sorted((p for p in pages if scores[p][1] > 0),
                       key=lambda p: (-scores[p][1], p))[:op_top]
    chosen: set[int] = set(fin_ranked) | set(op_ranked)
    for p in fin_ranked[:3] + op_ranked[:3]:
        for q in (p - 1, p + 1):
            if q in pages:
                chosen.add(q)
    protected = set(fin_ranked[:1]) | set(op_ranked[:1])

    def total_chars() -> int:
        return sum(len(pages[p]) for p in chosen)

    while chosen and total_chars() > max_chars:
        droppable = [p for p in chosen if p not in protected] or list(chosen)
        worst = min(droppable, key=lambda p: (scores[p][0] + scores[p][1], -p))
        chosen.discard(worst)
        if chosen == protected:
            break
    return sorted(chosen)


def _window(text: str, max_chars: int = MAX_PAGE_CHARS) -> str:
    """One huge page (a whole-document seed page) cut to a window around the
    first scoring phrase hit, so the cited snippet still comes from it."""
    if len(text) <= max_chars:
        return text
    low = text.lower()
    best: int | None = None
    for phrase, _w in FIN_PATTERNS + OP_PATTERNS:
        i = low.find(phrase)
        if i >= 0 and (best is None or i < best):
            best = i
    if best is None:
        return text[:max_chars]
    start = max(0, best - max_chars // 3)
    return text[start:start + max_chars]


def build_chunk(pages: dict[int, str], selected: list[int]) -> str:
    parts = []
    for p in selected:
        parts.append(f"<<<PAGE {p}>>>\n{_window(pages[p])}\n<<<END PAGE {p}>>>")
    return "\n".join(parts)


def build_messages(chunk: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_TEMPLATE_HEAD + chunk}]


# --------------------------------------------------------------------------- #
# Parsing and deterministic validation gates
# --------------------------------------------------------------------------- #


def norm_text(text: Any) -> str:
    """Whitespace-collapsed text for verbatim checks (case preserved)."""
    s = "" if text is None else str(text)
    return re.sub(r"\s+", " ", s.replace("\r\n", "\n").replace("\r", "\n")).strip()


_NUM_RE = re.compile(r"^\(?-?[\d,]*\d[\d,]*(\.\d+)?\)?%?$")


def parse_value(value_text: Any) -> float | None:
    """Printed value -> float in the PRINTED unit (no conversion). Parentheses
    mean negative. A dash/nil or any non-numeric text gives None."""
    s = norm_text(value_text).replace("−", "-").replace("\u2212", "-")
    if not s or s in ("-", "—", "–", "Nil", "nil", "NIL"):
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
    s = s.rstrip("%").replace(",", "").replace(" ", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -abs(v) if negative else v


def parse_model_json(text: str) -> list:
    """Model reply -> list of row objects. Tolerates a <think> block (off by
    design), code fences, and a {"rows": [...]} wrapper. Raises ValueError on
    anything else; the caller records parse_error and retries next run."""
    s = str(text or "")
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S)
    s = re.sub(r"```(?:json)?", "", s).strip()
    start = s.find("[")
    obj_start = s.find("{")
    if obj_start >= 0 and (start < 0 or obj_start < start):
        start = obj_start
    if start < 0:
        raise ValueError("no JSON array/object in model reply")
    end = max(s.rfind("]"), s.rfind("}"))
    if end <= start:
        raise ValueError("unterminated JSON in model reply")
    data = json.loads(s[start:end + 1])
    if isinstance(data, dict):
        rows = data.get("rows") or data.get("extractions") or []
        if not isinstance(rows, list):
            raise ValueError("JSON object without a rows list")
        return rows
    if isinstance(data, list):
        return data
    raise ValueError(f"unexpected JSON type {type(data).__name__}")


def known_at_for(published_at: Any, published_date: Any) -> str:
    """Point in time (row contract): filed before 15:30 IST -> that day, after
    -> next day; date-only stamps keep their date. Empty when undated (never
    invented)."""
    raw = str(published_at or "").strip()
    date_part = str(published_date or "").strip()[:10]
    hh_mm = ""
    m = re.search(r"[T ](\d{2}):(\d{2})", raw)
    if m:
        hh_mm = f"{m.group(1)}:{m.group(2)}"
        date_part = raw[:10]
    if not re.match(r"\d{4}-\d{2}-\d{2}$", date_part or ""):
        return ""
    if hh_mm and hh_mm > "15:30":
        try:
            d = datetime.strptime(date_part, "%Y-%m-%d").date() + timedelta(days=1)
            return d.isoformat()
        except ValueError:
            return date_part
    return date_part


def validate_rows(raw_rows: list, doc: dict, *, model_version: str,
                  extract_run_id: str, extracted_at: str) -> tuple[list[dict], dict[str, int]]:
    """The deterministic gate layer. A row survives only when its snippet is
    verbatim on the cited page, its value text sits inside the snippet, the
    measure is on the closed list, basis is standalone/consolidated, and a
    unit is printed (name-only major_raw_material excepted). Dropped counts
    by reason are returned for the manifest."""
    pages: dict[int, str] = {int(k): v for k, v in (doc.get("pages") or {}).items()}
    methods: dict[int, str] = {int(k): v for k, v in (doc.get("page_methods") or {}).items()}
    norm_pages = {p: norm_text(t) for p, t in pages.items()}
    dropped: dict[str, int] = {}

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    rows: list[dict] = []
    seen: set[tuple] = set()
    known_at = known_at_for(doc.get("published_at"), doc.get("published_date"))
    for item in raw_rows:
        if not isinstance(item, dict):
            drop("invalid_item")
            continue
        measure = str(item.get("measure") or "").strip()
        if measure not in ALL_MEASURES:
            drop("unknown_measure")
            continue
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            drop("bad_page")
            continue
        if page not in pages:
            drop("bad_page")
            continue
        snippet = str(item.get("snippet") or "").strip()
        if not snippet or norm_text(snippet) not in norm_pages[page]:
            drop("snippet_not_verbatim")
            continue
        value_text = norm_text(item.get("value_text"))
        if not value_text or value_text not in norm_text(snippet):
            drop("value_not_in_snippet")
            continue
        basis = str(item.get("basis") or "").strip().lower()
        if basis not in ("standalone", "consolidated"):
            drop("basis_unknown")
            continue
        period_kind = str(item.get("period_kind") or "not_stated").strip().lower()
        if period_kind not in PERIOD_KINDS:
            drop("period_kind_unknown")
            continue
        unit = norm_text(item.get("unit"))
        if not unit and measure != "major_raw_material":
            drop("unit_missing")
            continue
        value = parse_value(value_text)
        if value is None and _NUM_RE.match(value_text.replace(" ", "")):
            drop("value_unparseable")
            continue
        segment = norm_text(item.get("segment"))
        entity_scope = norm_text(item.get("entity_scope")) or "company"
        printed_label = norm_text(item.get("printed_label"))
        key = (measure, basis, period_kind, segment, entity_scope,
               printed_label.lower(), value_text)
        if key in seen:
            drop("duplicate_in_doc")
            continue
        seen.add(key)
        record_type = ("financial_statement" if measure in FINANCIAL_MEASURES
                       else "operating_quantity")
        is_total = 0 if (segment or entity_scope != "company") else 1
        rows.append({
            "doc_id": str(doc.get("doc_id") or ""),
            "scripcode": doc.get("scripcode") or "",
            "year": str(doc.get("year") or ""),
            "file_key": str(doc.get("file_key") or ""),
            "isin": doc.get("isin") or "",
            "symbol": doc.get("symbol") or "",
            "page": page,
            "measure": measure,
            "printed_label": printed_label,
            "value": value,
            "value_text": value_text,
            "unit": unit,
            "scale": norm_text(item.get("scale")),
            "period": norm_text(item.get("period")),
            "period_kind": period_kind,
            "basis": basis,
            "basis_source": norm_text(item.get("basis_source")),
            "entity_scope": entity_scope,
            "segment": segment,
            "is_total": is_total,
            "value_kind": "flow" if measure in FLOW_MEASURES else "stock",
            "record_type": record_type,
            "snippet": snippet,
            "known_at": known_at,
            "text_source": methods.get(page) or "text_layer",
            "status": "unverified",
            "status_reason": "colab_vllm_read_unverified",
            "check_flags": "",
            "reader": READER,
            "read_model": f"{READ_GATEWAY}/{MODEL_ID}",
            "read_gateway": READ_GATEWAY,
            "read_harness": READ_HARNESS,
            "prompt_fp": prompt_fp(),
            "prompt_version": PROMPT_VERSION,
            "model_name": MODEL_ID,
            "model_version": model_version,
            "extracted_at": extracted_at,
            "read_at": extracted_at,
            "published_date": doc.get("published_date") or "",
            "published_at": doc.get("published_at") or "",
            "pdf_url": doc.get("pdf_url") or "",
            "priority": int(doc.get("priority") or 2),
            "run_id": extract_run_id,
        })
        if len(rows) >= MAX_ROWS_PER_DOC:
            break
    if len(rows) >= MAX_ROWS_PER_DOC:
        dropped["doc_row_cap"] = dropped.get("doc_row_cap", 0) + 1
    return rows, dropped


def _tol(*vals: float) -> float:
    return max(1.0, 0.02 * max((abs(v) for v in vals if v is not None), default=0.0))


def apply_arithmetic_flags(rows: list[dict]) -> int:
    """Soft flags only: PBT - tax vs PAT, revenue + other income vs total
    income, EBITDA vs PBT + finance + depreciation, per basis/period bucket
    on company-total rows. Returns the number of flags written. Consolidated
    PAT also carries minority/associate shares, so a flag is a prompt to
    check, never a deletion."""
    buckets: dict[tuple, dict[str, dict]] = {}
    for r in rows:
        if r.get("segment") or (r.get("entity_scope") or "company") != "company":
            continue
        if r.get("value") is None:
            continue
        key = (r["basis"], r["period_kind"])
        buckets.setdefault(key, {}).setdefault(r["measure"], r)
    n_flags = 0

    def flag(bucket: dict, measures: tuple[str, ...], name: str) -> None:
        nonlocal n_flags
        for m in measures:
            if m in bucket:
                r = bucket[m]
                flags = [f for f in (r.get("check_flags") or "").split("|") if f]
                if name not in flags:
                    flags.append(name)
                    r["check_flags"] = "|".join(flags)
                    r["status_reason"] = (r.get("status_reason") or "") + f";arith_flag:{name}"
                    n_flags += 1

    for bucket in buckets.values():
        def val(m: str):
            r = bucket.get(m)
            return None if r is None else r.get("value")

        pbt, tax, pat = val("profit_before_tax"), val("tax_expense"), val("profit_after_tax")
        if None not in (pbt, tax, pat) and abs(pat - (pbt - tax)) > _tol(pbt, tax, pat):
            flag(bucket, ("profit_before_tax", "tax_expense", "profit_after_tax"),
                 "pbt_minus_tax_ne_pat")
        rev, oth, tot = (val("revenue_from_operations"), val("other_income"),
                         val("total_income"))
        if None not in (rev, oth, tot) and abs(tot - (rev + oth)) > _tol(rev, oth, tot):
            flag(bucket, ("revenue_from_operations", "other_income", "total_income"),
                 "revenue_plus_other_ne_total_income")
        eb, fin, dep = val("ebitda"), val("finance_cost"), val("depreciation_amortisation")
        if None not in (pbt, eb, fin, dep) and abs(eb - (pbt + fin + dep)) > _tol(pbt, eb, fin, dep):
            flag(bucket, ("ebitda", "profit_before_tax", "finance_cost",
                          "depreciation_amortisation"), "ebitda_recon_gap_soft")
    return n_flags


# --------------------------------------------------------------------------- #
# Runner (model call injected; tests mock it, the notebook wraps vLLM)
# --------------------------------------------------------------------------- #


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def order_documents(docs: list[dict]) -> list[dict]:
    """Strategy universe first: worklist priority 0 (Nifty500/F&O) before 1
    (mapped, incl. seed docs with an ISIN) before 2 (unmapped)."""
    def key(d: dict):
        prio = d.get("priority")
        if prio is None:
            prio = 1 if d.get("isin") else 2
        return (int(prio), str(d.get("doc_id") or ""))
    return sorted(docs, key=key)


def extract_documents(docs: Iterable[dict], chat_batch: Callable,
                      *, extract_run_id: str, model_version: str,
                      batch_size: int = 16, done_ids: set | None = None,
                      clock: Callable[[], str] = _utc_now_iso,
                      ) -> tuple[list[dict], list[dict]]:
    """Run extraction over ``docs`` (each with ``pages``/``page_methods``).

    ``chat_batch(prompts)`` takes a list of message lists and returns one
    reply string per prompt (vLLM ``LLM.chat`` in the notebook; a mock in
    tests). Returns (extracted rows, per-document manifest rows). Docs in
    ``done_ids`` are skipped without a manifest row (resume); parse/model
    errors get manifest outcomes that the next run retries.
    """
    done_ids = done_ids or set()
    todo = [d for d in order_documents(list(docs))
            if str(d.get("doc_id")) not in done_ids]
    rows: list[dict] = []
    manifest: list[dict] = []
    pending: list[dict] = []   # {doc, messages, prompt_chars}

    def manifest_row(doc: dict, outcome: str, **kw) -> dict:
        base = {
            "doc_id": str(doc.get("doc_id") or ""),
            "scripcode": doc.get("scripcode") or "",
            "year": str(doc.get("year") or ""),
            "isin": doc.get("isin") or "",
            "symbol": doc.get("symbol") or "",
            "priority": int(doc.get("priority") or (1 if doc.get("isin") else 2)),
            "outcome": outcome,
            "rows_extracted": 0, "rows_dropped": 0, "drop_reasons": "",
            "pages_total": len(doc.get("pages") or {}),
            "pages_selected": 0, "prompt_chars": 0, "completion_chars": 0,
            "extract_run_id": extract_run_id, "extracted_at": clock(),
            "model_name": MODEL_ID, "model_version": model_version,
            "prompt_version": PROMPT_VERSION, "prompt_fp": prompt_fp(),
            "notebook_version": NOTEBOOK_VERSION, "error": "",
        }
        base.update(kw)
        return base

    def flush(batch: list[dict]) -> None:
        if not batch:
            return
        prompts = [b["messages"] for b in batch]
        try:
            replies = chat_batch(prompts)
            if len(replies) != len(prompts):
                raise ValueError(f"chat_batch returned {len(replies)} replies for {len(prompts)} prompts")
        except Exception as exc:  # noqa: BLE001 - recorded per doc, retried next run
            for b in batch:
                manifest.append(manifest_row(
                    b["doc"], "model_error", pages_selected=b["n_selected"],
                    prompt_chars=b["prompt_chars"], error=str(exc)[:300]))
            return
        for b, reply in zip(batch, replies):
            doc = b["doc"]
            comp_chars = len(str(reply or ""))
            try:
                raw = parse_model_json(str(reply or ""))
            except Exception as exc:  # noqa: BLE001
                manifest.append(manifest_row(
                    doc, "parse_error", pages_selected=b["n_selected"],
                    prompt_chars=b["prompt_chars"], completion_chars=comp_chars,
                    error=str(exc)[:300]))
                continue
            extracted_at = clock()
            doc_rows, dropped = validate_rows(
                raw, doc, model_version=model_version,
                extract_run_id=extract_run_id, extracted_at=extracted_at)
            n_flags = apply_arithmetic_flags(doc_rows)
            rows.extend(doc_rows)
            total_dropped = sum(dropped.values())
            manifest.append(manifest_row(
                doc, "ok" if doc_rows else "no_rows",
                rows_extracted=len(doc_rows), rows_dropped=total_dropped,
                drop_reasons=json.dumps(dropped, sort_keys=True),
                pages_selected=b["n_selected"], prompt_chars=b["prompt_chars"],
                completion_chars=comp_chars, arithmetic_flags=n_flags,
                extracted_at=extracted_at))

    for doc in todo:
        pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
        selected = select_pages(pages)
        if not selected:
            manifest.append(manifest_row(doc, "no_candidate_pages"))
            continue
        chunk = build_chunk(pages, selected)
        pending.append({"doc": doc, "messages": build_messages(chunk),
                        "n_selected": len(selected),
                        "prompt_chars": len(USER_TEMPLATE_HEAD) + len(chunk)})
        if len(pending) >= batch_size:
            flush(pending)
            pending = []
    flush(pending)
    return rows, manifest


# --------------------------------------------------------------------------- #
# Shards (Colab output contract) and input loading
# --------------------------------------------------------------------------- #

SHARD_COLUMNS = (
    "doc_id", "scripcode", "year", "file_key", "isin", "symbol", "page",
    "measure", "printed_label", "value", "value_text", "unit", "scale",
    "period", "period_kind", "basis", "basis_source", "entity_scope",
    "segment", "is_total", "value_kind", "record_type", "snippet",
    "known_at", "text_source", "status", "status_reason", "check_flags",
    "reader", "read_model", "read_gateway", "read_harness", "prompt_fp",
    "prompt_version", "model_name", "model_version", "extracted_at",
    "read_at", "published_date", "published_at", "pdf_url", "priority",
    "run_id",
)
MANIFEST_COLUMNS = (
    "doc_id", "scripcode", "year", "isin", "symbol", "priority", "outcome",
    "rows_extracted", "rows_dropped", "drop_reasons", "pages_total",
    "pages_selected", "prompt_chars", "completion_chars", "arithmetic_flags",
    "extract_run_id", "extracted_at", "model_name", "model_version",
    "prompt_version", "prompt_fp", "notebook_version", "error",
)
# Loader store: shard columns with run_id (the extraction run) renamed to
# extract_run_id, plus the loader build run_id and the W1 audit pair.
STORE_COLUMNS = tuple("extract_run_id" if c == "run_id" else c
                      for c in SHARD_COLUMNS) + ("run_id", "src_doc", "src_row")

TERMINAL_OUTCOMES = frozenset({"ok", "no_rows", "no_candidate_pages"})

_INPUT_METHOD_RANK = {"text_layer": 0}


def _method_rank(method: str) -> int:
    if method == "text_layer":
        return 0
    if str(method).startswith("ocr_"):
        return 1
    return 2


def docs_from_shards(shard_paths: Iterable[Path],
                     worklist_priority: dict[str, int] | None = None) -> list[dict]:
    """Merge ar_text/ar_ocr(/seed) shards into per-document page dicts.
    Duplicate pages keep the best method (text layer over OCR); a whole-doc
    seed page 0 is dropped when real pages exist for the same doc."""
    import pyarrow.parquet as pq

    worklist_priority = worklist_priority or {}
    docs: dict[str, dict] = {}
    ranks: dict[tuple[str, int], int] = {}
    for path in shard_paths:
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=4096):
            for row in batch.to_pylist():
                doc_id = str(row.get("doc_id") or "")
                if not doc_id:
                    continue
                blob = row.get("text_zlib")
                if blob is None:
                    continue
                text = zlib.decompress(bytes(blob)).decode("utf-8", "replace")
                page = int(row.get("page") or 0)
                method = str(row.get("method") or "")
                rank = _method_rank(method)
                key = (doc_id, page)
                if key in ranks and ranks[key] <= rank:
                    continue
                ranks[key] = rank
                doc = docs.setdefault(doc_id, {
                    "doc_id": doc_id,
                    "scripcode": row.get("scripcode") or "",
                    "year": str(row.get("year") or ""),
                    "file_key": str(row.get("file_key") or ""),
                    "isin": row.get("isin") or "",
                    "symbol": row.get("symbol") or "",
                    "published_date": row.get("published_date") or "",
                    "published_at": row.get("published_at") or "",
                    "pdf_url": row.get("pdf_url") or "",
                    "pages": {}, "page_methods": {},
                })
                doc["pages"][page] = text
                doc["page_methods"][page] = method or "unknown"
                for f in ("isin", "symbol", "published_date", "published_at", "pdf_url"):
                    if not doc.get(f) and row.get(f):
                        doc[f] = row[f]
    for doc in docs.values():
        if len(doc["pages"]) > 1 and 0 in doc["pages"]:
            del doc["pages"][0]
            doc["page_methods"].pop(0, None)
        if doc_id_priority := worklist_priority.get(doc["doc_id"]):
            doc["priority"] = int(doc_id_priority)
        elif doc["doc_id"] in worklist_priority:
            doc["priority"] = int(worklist_priority[doc["doc_id"]])
    return list(docs.values())


def load_text_shards(shard_paths: Iterable[Path],
                     worklist_priority: dict[str, int] | None = None) -> list[dict]:
    """``docs_from_shards`` under the notebook-facing name."""
    return docs_from_shards(shard_paths, worklist_priority)


def write_shard_pair(rows: list[dict], manifest_rows: list[dict], out_dir: str | Path,
                     index: int) -> tuple[Path, Path]:
    """Write one sorted rows shard + manifest shard (``shard_NNNNN`` /
    ``manifest_NNNNN``) into ``out_dir``. Rows are sorted by
    (doc_id, page, measure, basis, period_kind, segment) for the loader."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: (str(r.get("doc_id") or ""), int(r.get("page") or 0),
                                          str(r.get("measure") or ""), str(r.get("basis") or ""),
                                          str(r.get("period_kind") or ""),
                                          str(r.get("segment") or "")))
    columns: dict[str, list] = {c: [] for c in SHARD_COLUMNS}
    for r in ordered:
        for c in SHARD_COLUMNS:
            v = r.get(c)
            if c in ("page", "is_total", "priority"):
                columns[c].append(0 if v is None else int(v))
            elif c == "value":
                columns[c].append(v)
            else:
                columns[c].append("" if v is None else str(v))
    shard_path = out_dir / f"shard_{index:05d}.parquet"
    pq.write_table(pa.table(columns), shard_path)
    m_columns: dict[str, list] = {c: [] for c in MANIFEST_COLUMNS}
    for r in sorted(manifest_rows, key=lambda x: str(x.get("doc_id") or "")):
        for c in MANIFEST_COLUMNS:
            v = r.get(c)
            if c in ("priority", "rows_extracted", "rows_dropped", "pages_total",
                     "pages_selected", "prompt_chars", "completion_chars",
                     "arithmetic_flags"):
                m_columns[c].append(0 if v is None else int(v))
            else:
                m_columns[c].append("" if v is None else str(v))
    manifest_path = out_dir / f"manifest_{index:05d}.parquet"
    pq.write_table(pa.table(m_columns), manifest_path)
    return shard_path, manifest_path


def discover_shards(*dirs: str | Path) -> tuple[list[Path], list[Path]]:
    """(row shards, manifest shards) under the given folders, sorted."""
    rows: list[Path] = []
    manifests: list[Path] = []
    for d in dirs:
        if not d:
            continue
        base = Path(d)
        if base.is_dir():
            rows.extend(sorted(base.rglob("shard_*.parquet")))
            manifests.extend(sorted(base.rglob("manifest_*.parquet")))
        elif base.is_file():
            rows.append(base)
    return sorted(rows), sorted(manifests)


def done_doc_ids(manifest_paths: Iterable[Path]) -> set[str]:
    """Doc ids with a terminal outcome in existing manifests (resume)."""
    import pyarrow.parquet as pq

    done: set[str] = set()
    for path in manifest_paths:
        for row in pq.read_table(path).to_pylist():
            if str(row.get("outcome") or "") in TERMINAL_OUTCOMES:
                done.add(str(row.get("doc_id") or ""))
    return done


# --------------------------------------------------------------------------- #
# Quality gate (40-document trial, 60-row non-author grade)
# --------------------------------------------------------------------------- #


def grade_verdict(counts: tuple[int, int, int, int]) -> str:
    """Checkpoint-grade bar on (R, P, W, J): >= 70% R and <= 5% W+J."""
    r, p, w, j = (int(x) for x in counts)
    n = r + p + w + j
    if n <= 0:
        return "fail"
    if r / n >= 0.70 and (w + j) / n <= 0.05:
        return "pass"
    return "fail"


def grade_pass(counts: tuple[int, int, int, int]) -> bool:
    return grade_verdict(counts) == "pass"


def write_grade_marker(path: str | Path, counts: tuple[int, int, int, int], *,
                       reviewer: str, author: str, evidence: str,
                       reviewer_model: str = "") -> dict:
    """The Drive marker the bulk notebook checks before it may run. Refuses
    author==reviewer and a pass under 60 graded rows (checkpoint-grade)."""
    if reviewer.strip().lower() == author.strip().lower():
        raise ValueError("the grader may not be the prompt author")
    n = sum(int(x) for x in counts)
    if n < 60:
        raise ValueError(f"a grade needs >= 60 rows, got {n}")
    marker = {
        "doc_type": GATE_DOC_TYPE,
        "fingerprint": prompt_fingerprint(),
        "prompt_fp": prompt_fp(),
        "model_name": MODEL_ID,
        "verdict": grade_verdict(counts),
        "counts_RPWJ": "/".join(str(int(x)) for x in counts),
        "reviewer": reviewer, "author": author,
        "reviewer_model": reviewer_model,
        "evidence": evidence, "rows_graded": n,
        "graded_at": _utc_now_iso(),
        "notebook_version": NOTEBOOK_VERSION,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=1), encoding="utf-8")
    return marker


def check_grade_marker(path: str | Path) -> tuple[bool, str]:
    """(allowed, reason): bulk runs only on a passing marker at THIS
    fingerprint (prompt or model change voids it, as in read_gate)."""
    path = Path(path)
    if not path.is_file():
        return False, f"no grade marker at {path}; run the 40-doc trial and grade 60 rows first"
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable grade marker {path}: {exc}"
    if marker.get("fingerprint") != prompt_fingerprint():
        return False, ("grade marker fingerprint does not match this prompt/model; "
                       "re-run the trial and re-grade")
    if marker.get("verdict") != "pass":
        return False, "grade marker verdict is not pass"
    if str(marker.get("reviewer") or "").strip().lower() == \
            str(marker.get("author") or "").strip().lower():
        return False, "grader is the prompt author; a non-author must grade"
    counts = tuple(int(x) for x in str(marker.get("counts_RPWJ") or "").split("/"))
    if len(counts) != 4 or not grade_pass(counts):  # type: ignore[arg-type]
        return False, f"grade counts {marker.get('counts_RPWJ')} do not pass (>=70% R, <=5% W+J)"
    return True, f"pass recorded by {marker.get('reviewer')} on {marker.get('graded_at')}"


def build_grade_pack(extract_db: str | Path, text_db: str | Path, out_path: str | Path,
                     *, seed: int = 312, n: int = 60) -> int:
    """Seeded 60-row grade pack for the non-author trial grade: extracted
    rows (at most 2 per document where possible) with the cited page's full
    text and the sibling values of the same doc/basis/period bucket (for the
    arithmetic checks), written as JSONL. Returns rows written."""
    import random

    from reality_engine.db.readonly import connect_ro

    con = connect_ro(Path(extract_db))
    try:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT * FROM extracted_rows")]
    finally:
        con.close()
    rng = random.Random(seed)
    rng.shuffle(rows)
    picked: list[dict] = []
    per_doc: dict[str, int] = {}
    for r in rows:
        if len(picked) >= n:
            break
        doc_id = str(r.get("doc_id") or "")
        if per_doc.get(doc_id, 0) >= 2:
            continue
        per_doc[doc_id] = per_doc.get(doc_id, 0) + 1
        picked.append(r)
    if len(picked) < n:  # fill past the per-doc cap when the trial is small
        seen = {id(r) for r in picked}
        for r in rows:
            if len(picked) >= n:
                break
            if id(r) not in seen:
                picked.append(r)
    # sibling arithmetic context per (doc, basis, period_kind)
    buckets: dict[tuple, dict[str, str]] = {}
    for r in rows:
        key = (str(r.get("doc_id") or ""), str(r.get("basis") or ""),
               str(r.get("period_kind") or ""))
        buckets.setdefault(key, {})[str(r.get("measure") or "")] = str(r.get("value_text") or "")
    page_texts: dict[tuple[str, int], str] = {}
    tcon = connect_ro(Path(text_db))
    try:
        want = {(str(r.get("doc_id") or ""), int(r.get("page") or 0)) for r in picked}
        for doc_id, page in want:
            got = tcon.execute(
                "SELECT text_zlib FROM page_texts WHERE doc_id=? AND page=?",
                (doc_id, page)).fetchone()
            if got is None and page != 0:  # seed whole-doc rows cite page 0
                got = tcon.execute(
                    "SELECT text_zlib FROM page_texts WHERE doc_id=? AND page=0",
                    (doc_id,)).fetchone()
            if got is not None and got[0] is not None:
                page_texts[(doc_id, page)] = zlib.decompress(bytes(got[0])).decode(
                    "utf-8", "replace")
    finally:
        tcon.close()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for r in picked:
            doc_id = str(r.get("doc_id") or "")
            page = int(r.get("page") or 0)
            key = (doc_id, str(r.get("basis") or ""), str(r.get("period_kind") or ""))
            fh.write(json.dumps({
                "row": r,
                "page_text": page_texts.get((doc_id, page), ""),
                "bucket_values": buckets.get(key, {}),
                "grade": "", "reason": "",
            }, ensure_ascii=False, default=str) + "\n")
    return len(picked)


def estimate_units(documents: int, avg_prompt_chars: float, avg_completion_chars: float,
                   *, prompt_tokens_s: float = 12000, decode_tokens_s: float = 4000,
                   units_per_hour: float = 12.0) -> dict:
    """Rough A100 wall-time/units from trial-measured token rates (chars/4 ~
    tokens). Prefill and decode overlap under continuous batching, so the
    estimate takes the larger of the two plus 25% overhead, not their sum.
    Defaults are planning numbers to be replaced by the trial's own rates."""
    prompt_tokens = documents * avg_prompt_chars / 4.0
    completion_tokens = documents * avg_completion_chars / 4.0
    prefill_s = prompt_tokens / prompt_tokens_s
    decode_s = completion_tokens / decode_tokens_s
    seconds = max(prefill_s, decode_s) * 1.25
    return {
        "documents": int(documents),
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "est_minutes": round(seconds / 60.0, 1),
        "est_units": round(seconds / 3600.0 * units_per_hour, 1),
        "binding": "prefill" if prefill_s >= decode_s else "decode",
    }


# --------------------------------------------------------------------------- #
# Seed texts (T-303): optional Drive copy of the 2,740 already-read reports
# --------------------------------------------------------------------------- #


def export_seed_shards(ar_db: str | Path, out_dir: str | Path, *,
                       docs_per_shard: int = 250, limit: int = 0) -> dict:
    """Export T-303 ``ar_texts`` (status ok) as standard text shards so the
    Colab notebook can read the 2,740 seed texts when no Drive copy exists.
    T-303 stored pages joined with newlines (no page boundaries), so each
    seed doc becomes one page-0 row with ``method='seed_whole_doc'``: the
    page number is honestly unknown and rows cite page 0."""
    from reality_engine.db.readonly import connect_ro

    con = connect_ro(Path(ar_db))
    try:
        rows = con.execute(
            "SELECT scripcode, year, file_key, isin, symbol, published_date, "
            "published_at, pdf_url, text_zlib, fetched_at, src_doc FROM ar_texts "
            "WHERE status LIKE 'ok%' ORDER BY scripcode, year, file_key"
        ).fetchall()
    finally:
        con.close()
    if limit:
        rows = rows[:limit]
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = ("doc_id", "scripcode", "year", "file_key", "isin", "symbol", "page",
            "text_zlib", "method", "pdf_sha256", "pdf_url", "fetched_at",
            "published_date", "published_at", "notebook_version")
    written = 0
    for start in range(0, len(rows), docs_per_shard):
        table_cols: dict[str, list] = {c: [] for c in cols}
        for (scripcode, year, file_key, isin, symbol, pub_date, pub_at,
             pdf_url, blob, fetched_at, src_doc) in rows[start:start + docs_per_shard]:
            if blob is None:
                continue
            doc_id = f"{scripcode}|{year}|{file_key}"
            for c, v in zip(cols, (doc_id, scripcode, str(year), file_key,
                                   isin or "", symbol or "", 0, bytes(blob),
                                   "seed_whole_doc", "", pdf_url or src_doc or "",
                                   fetched_at or "", pub_date or "", pub_at or "",
                                   "ar_seed_export-2026-12-10.1")):
                table_cols[c].append(v)
            written += 1
        pq.write_table(pa.table(table_cols),
                       out_dir / f"shard_{start // docs_per_shard + 1:05d}.parquet")
    return {"documents": written, "out_dir": str(out_dir)}


# --------------------------------------------------------------------------- #
# Laptop loader: shards -> NEW dated store (SSD Protocol A)
# --------------------------------------------------------------------------- #

_CREATE_ROWS = """CREATE TABLE extracted_rows (
    doc_id TEXT NOT NULL, scripcode TEXT, year TEXT, file_key TEXT, isin TEXT,
    symbol TEXT, page INTEGER NOT NULL, measure TEXT NOT NULL,
    printed_label TEXT, value REAL, value_text TEXT NOT NULL, unit TEXT,
    scale TEXT, period TEXT, period_kind TEXT, basis TEXT, basis_source TEXT,
    entity_scope TEXT, segment TEXT, is_total INTEGER, value_kind TEXT,
    record_type TEXT, snippet TEXT NOT NULL, known_at TEXT, text_source TEXT,
    status TEXT NOT NULL, status_reason TEXT, check_flags TEXT,
    reader TEXT, read_model TEXT, read_gateway TEXT, read_harness TEXT,
    prompt_fp TEXT, prompt_version TEXT, model_name TEXT, model_version TEXT,
    extracted_at TEXT, read_at TEXT, published_date TEXT, published_at TEXT,
    pdf_url TEXT, priority INTEGER, extract_run_id TEXT,
    run_id TEXT NOT NULL, src_doc TEXT NOT NULL, src_row TEXT NOT NULL
)"""

_CREATE_OUTCOMES = """CREATE TABLE doc_outcomes (
    doc_id TEXT NOT NULL, scripcode TEXT, year TEXT, isin TEXT, symbol TEXT,
    priority INTEGER, outcome TEXT, rows_extracted INTEGER, rows_dropped INTEGER,
    drop_reasons TEXT, pages_total INTEGER, pages_selected INTEGER,
    prompt_chars INTEGER, completion_chars INTEGER, arithmetic_flags INTEGER,
    extract_run_id TEXT, extracted_at TEXT, model_name TEXT, model_version TEXT,
    prompt_version TEXT, prompt_fp TEXT, notebook_version TEXT, error TEXT,
    run_id TEXT NOT NULL, src_doc TEXT NOT NULL, src_row TEXT NOT NULL
)"""

_INSERT_ROW = (f"INSERT INTO extracted_rows ({', '.join(STORE_COLUMNS)}) "
               f"VALUES ({', '.join('?' * len(STORE_COLUMNS))})")
_OUTCOME_COLUMNS = MANIFEST_COLUMNS + ("run_id", "src_doc", "src_row")
_INSERT_OUTCOME = (f"INSERT INTO doc_outcomes ({', '.join(_OUTCOME_COLUMNS)}) "
                   f"VALUES ({', '.join('?' * len(_OUTCOME_COLUMNS))})")

_BATCH_ROWS = 50_000


def _guard_out_path(out: Path) -> None:
    data_dir = (Path(__file__).resolve().parents[1] / "data").resolve()
    resolved = out.resolve()
    if resolved == data_dir or data_dir in resolved.parents:
        raise ValueError(f"refusing to write an extraction store into the live data dir: {out}")
    if resolved.name in ("ar_2010_2020.db", "ar_2010_2020_text.db"):
        raise ValueError(f"refusing to overwrite the source store {resolved.name}")


def _drop_sidecars(tmp: Path) -> None:
    for stale in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"),
                  Path(str(tmp) + "-shm")):
        stale.unlink(missing_ok=True)


def _read_shard_rows(shard_paths: list[Path]) -> list[dict]:
    import pyarrow.parquet as pq

    rows: list[dict] = []
    for path in shard_paths:
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=8192):
            rows.extend(batch.to_pylist())
    return rows


def build_extract_store(out: str | Path, shard_paths: Iterable[Path],
                        manifest_paths: Iterable[Path] = (), *,
                        run: BuildRun | None = None, notes: str = "") -> dict:
    """Protocol-A build of ``extracted_rows`` + ``doc_outcomes`` (+
    ``build_run``) from Colab extraction shards into a NEW file ``out``.
    Rows are sorted by (isin, doc_id, page, measure, basis, period_kind,
    segment), inserted in 50,000-row batches with indexes created after the
    load. Duplicate extraction keys keep the first row. Every row is loaded
    as ``unverified`` whatever the shard claimed."""
    out = Path(out)
    _guard_out_path(out)
    shard_paths = [Path(p) for p in shard_paths]
    if not shard_paths:
        raise ValueError("no extraction shards to load")
    out.parent.mkdir(parents=True, exist_ok=True)
    if run is None:
        run = BuildRun.start(
            method="ar_extract_vllm loader Colab AR vLLM extraction shards",
            script=__file__,
            reason=f"T-312 AR 2010-2020 vLLM extraction load, {len(shard_paths)} shards",
            input_files=shard_paths,
            model=MODEL_ID, gateway=READ_GATEWAY, harness="python")
    raw_rows = _read_shard_rows(shard_paths)
    # Sort by the main index key, then dedupe identical extraction keys.
    raw_rows.sort(key=lambda r: (str(r.get("isin") or ""), str(r.get("doc_id") or ""),
                                 int(r.get("page") or 0), str(r.get("measure") or ""),
                                 str(r.get("basis") or ""), str(r.get("period_kind") or ""),
                                 str(r.get("segment") or "")))
    stats = {"rows": 0, "duplicates_dropped": 0, "outcomes": 0}
    tmp = Path(str(out) + ".tmp")
    _drop_sidecars(tmp)
    db = sqlite3.connect(str(tmp))
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-500000")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(_CREATE_ROWS)
        db.execute(_CREATE_OUTCOMES)
        batch: list[tuple] = []
        seen: set[tuple] = set()

        def flush() -> None:
            nonlocal batch
            if batch:
                db.executemany(_INSERT_ROW, batch)
                db.commit()
                stats["rows"] += len(batch)
                batch = []

        for r in raw_rows:
            key = (str(r.get("doc_id") or ""), int(r.get("page") or 0),
                   str(r.get("measure") or ""), str(r.get("basis") or ""),
                   str(r.get("period_kind") or ""), str(r.get("segment") or ""),
                   str(r.get("entity_scope") or ""), str(r.get("value_text") or ""))
            if key in seen:
                stats["duplicates_dropped"] += 1
                continue
            seen.add(key)
            reason = str(r.get("status_reason") or "")
            if not reason.startswith("colab_vllm_read_unverified"):
                reason = ("colab_vllm_read_unverified;loader_forced_unverified"
                          + (f";{reason}" if reason else ""))
            values = []
            for c in STORE_COLUMNS:
                if c == "extract_run_id":
                    values.append(r.get("run_id") or "")
                elif c == "run_id":
                    values.append(run.run_id)
                elif c == "src_doc":
                    values.append(str(r.get("pdf_url") or r.get("doc_id") or ""))
                elif c == "src_row":
                    values.append(str(r.get("doc_id") or ""))
                elif c == "status":
                    values.append("unverified")
                elif c == "status_reason":
                    values.append(reason)
                elif c in ("page", "is_total", "priority"):
                    v = r.get(c)
                    values.append(0 if v is None else int(v))
                elif c == "value":
                    v = r.get(c)
                    values.append(None if v is None else float(v))
                else:
                    v = r.get(c)
                    values.append("" if v is None else str(v))
            batch.append(tuple(values))
            if len(batch) >= _BATCH_ROWS:
                flush()
        flush()
        # Manifest outcomes (may be empty for a rows-only pull).
        import pyarrow.parquet as pq

        obatch: list[tuple] = []
        for path in manifest_paths:
            for batch_rows in pq.ParquetFile(Path(path)).iter_batches(batch_size=8192):
                for r in batch_rows.to_pylist():
                    vals = []
                    for c in _OUTCOME_COLUMNS:
                        if c == "run_id":
                            vals.append(run.run_id)
                        elif c == "src_doc":
                            vals.append(str(r.get("doc_id") or ""))
                        elif c == "src_row":
                            vals.append(str(r.get("doc_id") or ""))
                        elif c in ("priority", "rows_extracted", "rows_dropped",
                                   "pages_total", "pages_selected", "prompt_chars",
                                   "completion_chars", "arithmetic_flags"):
                            v = r.get(c)
                            vals.append(0 if v is None else int(v))
                        else:
                            v = r.get(c)
                            vals.append("" if v is None else str(v))
                    obatch.append(tuple(vals))
                    if len(obatch) >= _BATCH_ROWS:
                        db.executemany(_INSERT_OUTCOME, obatch)
                        db.commit()
                        stats["outcomes"] += len(obatch)
                        obatch = []
        if obatch:
            db.executemany(_INSERT_OUTCOME, obatch)
            db.commit()
            stats["outcomes"] += len(obatch)
        meta = "; ".join(p for p in (
            notes,
            f"shards={len(shard_paths)} rows={stats['rows']} "
            f"dup_dropped={stats['duplicates_dropped']} "
            f"outcomes={stats['outcomes']}") if p)
        run.write(db)
        db.execute("CREATE INDEX idx_rows_isin_measure ON extracted_rows (isin, measure, period_kind)")
        db.execute("CREATE INDEX idx_rows_doc_page ON extracted_rows (doc_id, page)")
        db.execute("CREATE INDEX idx_rows_symbol_measure ON extracted_rows (symbol, measure)")
        db.execute("CREATE INDEX idx_rows_status ON extracted_rows (status)")
        db.execute("CREATE UNIQUE INDEX ux_outcomes_doc ON doc_outcomes (doc_id, extract_run_id)")
        db.execute("ANALYZE")
        try:
            run.finish(db, bytes_written=tmp.stat().st_size, notes=meta)
        except OSError:
            run.finish(db, notes=meta)
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
    except Exception:
        db.close()
        _drop_sidecars(tmp)
        raise
    db.close()
    os.replace(tmp, out)
    stats["size_bytes"] = out.stat().st_size
    stats["run_id"] = run.run_id
    stats["shards"] = len(shard_paths)
    return stats


def default_out(today: str | None = None) -> Path:
    """NEW dated store path (never a live store, never a source store)."""
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return W4_ROOT / f"ar_extract_vllm_2010_2020_{day}.db"


def pull_extract(remote: str, dest_dir: Path) -> tuple[list[Path], list[Path]]:
    """``rclone copy`` one Drive extraction folder into ``dest_dir``."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["rclone", "copy", remote, str(dest_dir),
             "--include", "shard_*.parquet", "--include", "manifest_*.parquet"],
            capture_output=True, text=True, timeout=3600)
    except FileNotFoundError as exc:
        raise RuntimeError("rclone not found on PATH; install rclone or pass --shards-dir") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"rclone copy {remote} -> {dest_dir} failed: {proc.stderr[-500:]}")
    return discover_shards(dest_dir)


def _total_queried_gb(out: Path) -> tuple[float, float]:
    sizes = 0.0
    repo_data = Path(__file__).resolve().parents[1] / "data"
    for d in (repo_data, out.parent):
        if d.is_dir():
            sizes += sum(p.stat().st_size for p in d.glob("*.db"))
    new_gb = out.stat().st_size / 1e9 if out.is_file() else 0.0
    return sizes / 1e9, new_gb


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="AR 2010-2020 Colab vLLM extraction loader (T-312, SSD "
                    "Protocol A; builds a NEW dated store, rows unverified)")
    ap.add_argument("--out", default="", help="output store (default: new dated file in W4_ROOT)")
    ap.add_argument("--shards-dir", default="",
                    help="local folder of extraction shards (recursive); default: pull from Drive")
    ap.add_argument("--remote", default=REMOTE_EXTRACT, help="Drive folder (use REMOTE_TRIAL for a trial load)")
    ap.add_argument("--keep-shards", action="store_true", help="keep the temp folder holding shards pulled from Drive")
    ap.add_argument("--limit-shards", type=int, default=0, help="load at most N shards (0 = all)")
    ap.add_argument("--export-seed-shards", default="",
                    help="export T-303 seed texts from --seed-db into this folder and exit")
    ap.add_argument("--seed-db", default=str(W4_ROOT / "ar_2010_2020.db"))
    ap.add_argument("--grade-pack", default="",
                    help="write a seeded 60-row grade pack (JSONL) from --extract-db + --text-db and exit")
    ap.add_argument("--extract-db", default="", help="trial extraction store for --grade-pack")
    ap.add_argument("--text-db", default=str(W4_ROOT / "ar_2010_2020_text.db"))
    ap.add_argument("--seed", type=int, default=312)
    args = ap.parse_args(argv)

    if args.export_seed_shards:
        result = export_seed_shards(args.seed_db, args.export_seed_shards)
        print(f"seed shards: documents={result['documents']} dir={result['out_dir']}")
        print("upload with: rclone copy <dir> gdrive:InfoDiffusion_archive/colab/inputs/ar_text_seed")
        return 0

    if args.grade_pack:
        if not args.extract_db:
            raise ValueError("--grade-pack needs --extract-db (the trial extraction store)")
        n = build_grade_pack(args.extract_db, args.text_db, args.grade_pack, seed=args.seed)
        print(f"grade pack: {n} rows -> {args.grade_pack} (grade R/P/W/J per docs/grading/number_rubric.md)")
        return 0

    out = Path(args.out) if args.out else default_out()
    tmp_holder: tempfile.TemporaryDirectory | None = None
    keep_dir: Path | None = None
    try:
        if args.shards_dir:
            shards, manifests = discover_shards(args.shards_dir)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp_holder = tempfile.TemporaryDirectory(prefix="ar_extract_", dir=str(out.parent))
            base = Path(tmp_holder.name)
            shards, manifests = pull_extract(args.remote, base)
            keep_dir = base
        if args.limit_shards > 0:
            shards = shards[:args.limit_shards]
        if not shards:
            raise ValueError("no shard_*.parquet found; run the Colab notebook first")
        stats = build_extract_store(out, shards, manifests)
    finally:
        if tmp_holder is not None and not args.keep_shards:
            tmp_holder.cleanup()
    if keep_dir is not None and args.keep_shards:
        print(f"kept pulled shards in {keep_dir}")
    total_gb, new_gb = _total_queried_gb(out)
    print(f"ar_extract_vllm: run_id={stats['run_id']} shards={stats['shards']} "
          f"rows={stats['rows']} dup_dropped={stats['duplicates_dropped']} "
          f"outcomes={stats['outcomes']} out={out}")
    print(f"size: {stats['size_bytes']} bytes ({new_gb:.3f} GB); "
          f"queried stores total {total_gb:.2f} GB of the {STORE_CAP_GB:.0f} GB cap; "
          f"rows are status=unverified until checked against filed numbers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
