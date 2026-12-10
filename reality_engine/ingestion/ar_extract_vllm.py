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

Contract v2 (T-313, ``docs/AR_ATOM_CONTRACT.md``): widened measures + NEW:
codes, per-row statement/period_end_date/fiscal_year_end/table_or_text,
script-computed value_inr and loader-stamped restated, widened page
buckets, a script-built ``atom_context`` table, a RECALL grade check, and
two-reader matching (``atoms``/``review_queue``) with a documented
confidence formula. Reader model is config: Qwen4-35B-A3B-FP8 preferred,
Qwen3-32B-AWQ fallback (``effective_model_id()``).

Selector round 2 (T-313 r2, 10 Dec 2026): the wide selector
(``fin20/cf8/notes12/audit6/op20`` + dedicated prose bucket top8, cap
120,000 chars) is the default; the v2 selector stays selectable by name
(``selector="v2"``: fin8/cf3/notes4/audit2/op8, no prose bucket, cap
52,000). Docs not assigned to Colab are read by the free Muse Ember
runner in ``reality_engine/ingestion/ar_extract_ember.py`` (same prompt,
same shard format, Ember provenance per row).

T4 second-reader profile (T-313, 10 Dec 2026): ``PROFILE="t4"`` in the
notebook serves ``Qwen/Qwen3-14B-AWQ`` (8B fallback) with ``dtype="half"``
on the shared Colab T4 (sm75) as a SECOND reader beside Ember-main, in a
background process with heartbeat/stop-file control, chunking the same
selected pages per request (``chunk_selected_pages`` + ``extract_documents``
``max_request_chars``), provenance gateway ``colab-t4`` and its own
fingerprint (``fingerprint_for_profile("t4")``; the A100 fingerprint is
unchanged). Pure helpers: ``profile_config``, ``t4_memory_plan``,
``check_t4_gpu``, ``estimate_t4_units``, ``write_heartbeat``,
``stop_requested``. Notebook built by ``colab/make_ar_extract_notebook.py``.

Bonsai second-reader profile (T-313, 10 Dec 2026): ``--model bonsai`` in
the L4 queue job serves Ternary Bonsai 2.5 27B Q2_0 GGUF via stock
llama-server (``bonsai_memory_plan`` slot/KV arithmetic,
``bonsai_server_command``) with provenance gateway ``llama.cpp`` and its
own fingerprint; qwen14b (profile ``l4``) is unchanged.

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
    "NOTEBOOK_VERSION", "MODEL_ID", "PREFERRED_MODEL_ID", "FALLBACK_MODEL_ID",
    "effective_model_id", "READER", "READ_GATEWAY", "READ_HARNESS",
    "PROMPT_VERSION", "GATE_DOC_TYPE", "MAX_MODEL_LEN", "MAX_TOKENS",
    "TEMPERATURE", "ENABLE_THINKING", "REASONING_EFFORT",
    "FINANCIAL_MEASURES", "BALANCE_SHEET_MEASURES", "CASH_FLOW_MEASURES",
    "PER_SHARE_MEASURES", "BANKING_MEASURES", "INSURANCE_MEASURES",
    "OPERATING_MEASURES", "SEGMENT_MEASURES", "GOVERNANCE_MEASURES",
    "RELATED_PARTY_MEASURES", "ALL_MEASURES", "TEXT_MEASURES", "STATEMENTS",
    "SUPPORTING_MEASURES", "PERIOD_KINDS", "SHARD_COLUMNS", "CONTEXT_COLUMNS",
    "MANIFEST_COLUMNS", "STORE_COLUMNS", "REMOTE_EXTRACT", "REMOTE_TRIAL",
    "REMOTE_TEXT_SHARDS", "W4_ROOT", "STORE_CAP_GB",
    "prompt_fingerprint", "prompt_fp", "score_pages", "select_pages",
    "SELECTOR_CONFIGS", "DEFAULT_SELECTOR_CONFIG", "PROSE_PATTERNS",
    "build_chunk", "build_messages", "parse_model_json",
    "parse_model_json_salvage", "ATOM_FIELDS", "atom_json_schema",
    "parse_value",
    "norm_text", "known_at_for", "validate_rows", "apply_arithmetic_flags",
    "value_inr_for", "apply_restated_flags", "build_atom_context_rows",
    "atom_context_rows_from_shards", "fetch_atom_context_lookups",
    "confidence_for", "merge_two_readers", "recall_verdict",
    "extract_documents", "order_documents", "load_text_shards",
    "docs_from_shards", "write_shard_pair", "discover_shards",
    "done_doc_ids", "grade_pass", "grade_verdict", "write_grade_marker",
    "check_grade_marker", "build_grade_pack", "export_seed_shards", "build_extract_store",
    "default_out", "pull_extract", "estimate_units", "main",
    "T4_MODEL_ID", "T4_FALLBACK_MODEL_ID", "T4_READ_GATEWAY", "T4_READER",
    "T4_READ_HARNESS", "T4_DTYPE", "T4_KV_CACHE_DTYPE", "T4_MAX_MODEL_LEN",
    "T4_MAX_TOKENS", "T4_MAX_NUM_SEQS", "T4_MAX_REQUEST_CHARS",
    "T4_OCR_RESERVE_BYTES", "T4_SAFETY_BYTES", "T4_ACTIVATION_GRAPH_BYTES",
    "KV_POOL_MARGIN_NUM", "KV_POOL_MARGIN_DEN", "KV_POOL_ROUND_TOKENS",
    "T4_WEIGHTS_EST_BYTES",
    "T4_KV_BYTES_PER_TOKEN", "T4_CHARS_PER_TOKEN", "T4_MIN_CHUNK_CHARS",
    "T4_MAX_VLLM_BYTES", "T4_PROMPT_TOKENS_S",
    "T4_DECODE_TOKENS_S", "T4_DERATE", "effective_t4_model_id", "profile_config",
    "fingerprint_for_profile", "prompt_fp_for", "t4_memory_plan",
    "check_t4_gpu", "chunk_selected_pages", "estimate_t4_units",
    "write_heartbeat", "stop_requested",
    "L4_MODEL_ID", "L4_FALLBACK_MODEL_ID", "L4_READ_GATEWAY", "L4_READER",
    "L4_READ_HARNESS", "L4_DTYPE", "L4_KV_CACHE_DTYPE", "L4_MAX_MODEL_LEN",
    "L4_MAX_TOKENS", "L4_MAX_NUM_SEQS", "L4_MAX_REQUEST_CHARS",
    "L4_OCR_RESERVE_BYTES", "L4_SAFETY_BYTES", "L4_ACTIVATION_GRAPH_BYTES",
    "effective_l4_model_id",
    "l4_memory_plan", "check_l4_gpu",
    "BONSAI_REPO_ID", "BONSAI_QUANT", "BONSAI_MODEL_ID", "BONSAI_READER",
    "BONSAI_READ_GATEWAY", "BONSAI_READ_HARNESS", "BONSAI_LLAMA_CPP_TAG",
    "BONSAI_GGUF_EST_BYTES", "BONSAI_WEIGHTS_EST_BYTES",
    "BONSAI_KV_BYTES_PER_TOKEN", "BONSAI_MAX_SLOT_CTX", "BONSAI_MAX_TOKENS",
    "BONSAI_MAX_REQUEST_CHARS", "BONSAI_MAX_SLOTS", "bonsai_memory_plan",
    "bonsai_server_command",
]

NOTEBOOK_VERSION = "ar_extract_vllm-2026-12-10.3"
# Reader model is a config (T-313 Addendum 1): Qwen4-35B-A3B-FP8 preferred,
# Qwen3-32B-AWQ fallback. A switch changes the fingerprint, so the trial +
# grade must be redone. Override only via env AR_EXTRACT_MODEL_ID.
PREFERRED_MODEL_ID = "Qwen/Qwen4-35B-A3B-FP8"
FALLBACK_MODEL_ID = "Qwen/Qwen3-32B-AWQ"
MODEL_ID = PREFERRED_MODEL_ID
READER = "ar-extract-vllm"
READ_GATEWAY = "colab-vllm"
READ_HARNESS = "colab/ar_extract_vllm.ipynb (vLLM offline LLM.chat)"
PROMPT_VERSION = "ar_extract_v2.2026-12-10"
GATE_DOC_TYPE = "ar_vllm_extract"
MAX_MODEL_LEN = 32768
MAX_TOKENS = 6144
TEMPERATURE = 0.0
ENABLE_THINKING = False  # non-thinking: direct JSON, no <think> spend
REASONING_EFFORT = "none"  # Qwen4 recipe spelling; notebook tries both spellings


def effective_model_id() -> str:
    """The model that will actually serve this run (env override wins)."""
    import os as _os
    return (_os.environ.get("AR_EXTRACT_MODEL_ID") or MODEL_ID).strip()

W4_ROOT = Path("D:/RealityEngine/w4_sources")
REMOTE_EXTRACT = "gdrive:InfoDiffusion_archive/colab/outputs/ar_extract"
REMOTE_TRIAL = "gdrive:InfoDiffusion_archive/colab/outputs/ar_extract_trial"
REMOTE_TEXT_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_text"
REMOTE_OCR_SHARDS = "gdrive:InfoDiffusion_archive/colab/outputs/ar_ocr"
STORE_CAP_GB = 300.0

# Measure lists (contract v2, docs/AR_ATOM_CONTRACT.md). other_income /
# tax_expense are supporting lines for the arithmetic flags. Off-list printed
# facts are kept ONLY as NEW:<words> codes (words from the printed label).
FINANCIAL_MEASURES = (
    "revenue_from_operations", "other_income", "total_income", "ebitda",
    "finance_cost", "depreciation_amortisation", "profit_before_tax",
    "tax_expense", "profit_after_tax", "total_equity", "total_borrowings",
    "exceptional_items",
)
SUPPORTING_MEASURES = ("other_income", "tax_expense")
BALANCE_SHEET_MEASURES = (
    "total_assets", "total_liabilities", "cash_and_cash_equivalents",
    "total_current_assets", "total_current_liabilities", "trade_receivables",
    "inventories", "trade_payables", "long_term_borrowings",
    "short_term_borrowings", "net_worth", "deferred_tax_liability",
    "deferred_tax_asset",
)
CASH_FLOW_MEASURES = (
    "net_cash_from_operating_activities", "net_cash_from_investing_activities",
    "net_cash_from_financing_activities", "capex",
    "cash_generated_from_operations", "free_cash_flow_printed",
)
PER_SHARE_MEASURES = (
    "eps_basic", "eps_diluted", "dividend_per_share", "dividend_total",
    "shares_outstanding", "face_value", "book_value_per_share",
)
BANKING_MEASURES = (
    "interest_earned", "interest_expended", "net_interest_income",
    "deposits_total", "advances_total", "gnpa_pct", "nnpa_pct",
    "provisions_contingencies", "casa_deposits", "car_pct", "tier1_car_pct",
    "aum", "disbursements",
)
INSURANCE_MEASURES = (
    "gross_written_premium", "net_written_premium", "combined_ratio_pct",
    "solvency_ratio", "claims_paid",
)
OPERATING_MEASURES = (
    "installed_capacity", "production_volume", "sales_volume",
    "capacity_utilisation", "order_book", "segment_revenue",
    "major_raw_material", "branch_count", "employee_count",
    "employee_benefits_expense", "raw_material_consumed", "rd_expense",
    "rd_capex", "exports_value", "imports_value", "planned_capex",
)
SEGMENT_MEASURES = (
    "segment_result", "segment_assets", "segment_liabilities",
)
GOVERNANCE_MEASURES = (
    "auditor_name", "auditor_opinion", "emphasis_of_matter",
    "going_concern_flag", "sick_company_flag",
)
RELATED_PARTY_MEASURES = (
    "related_party_transaction", "contingent_liabilities",
    "capital_commitments", "bank_guarantees_outstanding",
    "promoter_pledge_shares", "guarantees_given",
)
ALL_MEASURES = (FINANCIAL_MEASURES + BALANCE_SHEET_MEASURES + CASH_FLOW_MEASURES
                + PER_SHARE_MEASURES + BANKING_MEASURES + INSURANCE_MEASURES
                + OPERATING_MEASURES + SEGMENT_MEASURES + GOVERNANCE_MEASURES
                + RELATED_PARTY_MEASURES)
# Text facts: printed words, not numbers; unit may be "" (gate exception).
TEXT_MEASURES = frozenset(GOVERNANCE_MEASURES)
STATEMENTS = (
    "pnl", "balance_sheet", "cash_flow", "notes", "segment", "mdna",
    "directors_report", "auditor_report", "other",
)
STATEMENT_MEASURES = frozenset(FINANCIAL_MEASURES + BALANCE_SHEET_MEASURES
                               + CASH_FLOW_MEASURES)
STOCK_MEASURES = frozenset(BALANCE_SHEET_MEASURES) | {
    "total_equity", "total_borrowings", "shares_outstanding", "face_value",
    "book_value_per_share", "installed_capacity", "order_book",
    "employee_count", "branch_count", "contingent_liabilities",
    "capital_commitments", "bank_guarantees_outstanding",
    "promoter_pledge_shares", "guarantees_given", "aum", "deposits_total",
    "advances_total", "segment_assets", "segment_liabilities",
}
FLOW_MEASURES = frozenset(ALL_MEASURES) - STOCK_MEASURES
PERIOD_KINDS = (
    "current_year", "previous_year", "current_date", "previous_date", "not_stated",
)
MAX_PAGE_CHARS = 16000
# Wide selector cap (T-313 r2 default). The v2 cap stays as MAX_CHUNK_CHARS_V2
# and is reachable via SELECTOR_CONFIGS["v2"]; either way the cap is inside
# the fingerprint, so switching selector voids any grade marker.
MAX_CHUNK_CHARS = 120000
MAX_CHUNK_CHARS_V2 = 52000
# Named page-selector configs (T-313 check 1, item 3 proposal): bucket tops
# plus the character cap. "wide" = fin20/cf8/notes12/audit6/op20 + prose
# bucket top8 at cap 120,000 (pseudo-page sim 93/110 = 84.5%); "v2" = the
# original contract-v2 buckets fin8/cf3/notes4/audit2/op8, no prose bucket,
# cap 52,000 (48.6%). Explicit select_pages kwargs override the named config.
SELECTOR_CONFIGS = {
    "wide": {"fin_top": 20, "cf_top": 8, "notes_top": 12, "audit_top": 6,
             "op_top": 20, "prose_top": 8, "max_chars": MAX_CHUNK_CHARS},
    "v2": {"fin_top": 8, "cf_top": 3, "notes_top": 4, "audit_top": 2,
           "op_top": 8, "prose_top": 0, "max_chars": MAX_CHUNK_CHARS_V2},
}
DEFAULT_SELECTOR_CONFIG = "wide"
MAX_ROWS_PER_DOC = 120
NEW_MEASURE_RE = re.compile(r"^NEW:[a-z0-9][a-z0-9_ ]{2,60}$")

FIN_PATTERNS = (
    ("statement of profit and loss", 6), ("profit and loss statement", 6),
    ("balance sheet", 5), ("revenue from operations", 5), ("total income", 4),
    ("profit before tax", 4), ("profit after tax", 4), ("finance cost", 3),
    ("total equity", 3), ("shareholders' funds", 3), ("shareholders funds", 3),
    ("total borrowings", 4), ("ebitda", 3), ("net profit", 2),
    ("depreciation", 2), ("borrowings", 2), ("total assets", 3),
    ("trade receivables", 3), ("inventories", 2), ("trade payables", 2),
    ("earnings per share", 4), ("dividend per share", 3),
    ("earnings per equity share", 3),
)
CF_PATTERNS = (
    ("cash flow statement", 6), ("cash flows from operating activities", 5),
    ("net cash from operating", 5), ("operating activities", 3),
    ("investing activities", 3), ("financing activities", 3),
    ("capital expenditure", 3), ("capex", 2),
    ("cash and cash equivalents", 2),
)
NOTES_PATTERNS = (
    ("contingent liabilities", 5), ("related party", 5),
    ("related parties", 4), ("commitments", 3), ("segment reporting", 4),
    ("segment revenue", 4), ("segment result", 4), ("segment assets", 3),
    ("bank guarantees", 3), ("guarantees given", 3), ("pledge", 3),
    ("auditors' remuneration", 3), ("payment to auditors", 2),
)
AUDIT_PATTERNS = (
    ("auditors' report", 6), ("auditor's report", 6),
    ("qualified opinion", 5), ("emphasis of matter", 5),
    ("going concern", 4), ("unmodified opinion", 4),
    ("internal financial controls", 4), ("we conducted our audit", 3),
    ("opinion", 2),
)
OP_PATTERNS = (
    ("installed capacity", 5), ("capacity utilisation", 5),
    ("capacity utilization", 5), ("production capacity", 4),
    ("segment revenue", 4), ("sales volume", 4), ("order book", 4),
    ("order-book", 4), ("order intake", 3), ("raw material", 2),
    ("backlog", 2), ("capacity", 1), ("production", 1),
    ("interest earned", 5), ("gross written premium", 5), ("gwp", 4),
    ("gross npa", 5), ("net npa", 5), ("capital adequacy", 4),
    ("disbursement", 3), ("deposits", 2), ("advances", 2),
    ("solvency ratio", 4), ("combined ratio", 4), ("aum", 3),
    ("assets under management", 3),
)
# Dedicated prose bucket (T-313 r2; check 1 item 3): directors'/MD&A/
# highlights/dividend pages carry gold facts at low financial scores, so
# they get their own bucket instead of competing with statement pages.
# Heading phrases weigh most; profit/dividend phrases rank pages within
# the bucket.
PROSE_PATTERNS = (
    ("directors' report", 6), ("directors report", 6),
    ("report of the directors", 6), ("board of directors report", 5),
    ("management discussion and analysis", 6),
    ("management discussion & analysis", 6), ("management discussion", 5),
    ("financial highlights", 5), ("highlights of the year", 5),
    ("highlights", 2),
    # Narrative signals of the directors'/MD&A sections. Generic financial
    # phrases (profit after tax, EPS, ...) are deliberately NOT here: every
    # statement page saturates them, which would fill the prose bucket with
    # pages the financial bucket already selected (measured on gold, T-313
    # r2: PAT-weighted prose patterns rescued nothing).
    ("your directors", 4), ("directors", 2), ("the board", 1),
    ("your company", 2), ("during the year under review", 3),
    ("dividend", 3),
)

SYSTEM_PROMPT = (
    "You extract printed values from annual-report pages. You copy values "
    "exactly as printed. You never compute, convert, round, or guess. "
    "If a value is not certain, you omit it: unsure means no row."
)
USER_TEMPLATE_HEAD = """Extract printed values from the annual-report pages below.
Pages are marked <<<PAGE n>>>. Output ONE JSON array and nothing else (no markdown, no prose). An empty array [] is correct when nothing is certain. If you are unsure about any value, omit that row: unsure means no row.

MEASURES (use only these codes, or NEW:<words> for a printed fact off the list):
P&L (standalone and consolidated separately; current and previous year separately): revenue_from_operations, other_income, total_income, ebitda (only when the page itself states EBITDA/PBDIT; never compute it), finance_cost, depreciation_amortisation, profit_before_tax, tax_expense, profit_after_tax, exceptional_items.
Balance sheet (as-at date, separately): total_equity (never add components), total_borrowings (never add components), total_assets, total_liabilities, cash_and_cash_equivalents, total_current_assets, total_current_liabilities, trade_receivables, inventories, trade_payables, long_term_borrowings, short_term_borrowings, net_worth, deferred_tax_liability, deferred_tax_asset.
Cash flow: net_cash_from_operating_activities, net_cash_from_investing_activities, net_cash_from_financing_activities, capex (capital expenditure as printed), cash_generated_from_operations, free_cash_flow_printed (only when the page itself prints free cash flow; never compute it).
Per-share/equity: eps_basic, eps_diluted, dividend_per_share, dividend_total, shares_outstanding, face_value, book_value_per_share.
Banks/NBFCs: interest_earned, interest_expended, net_interest_income, deposits_total, advances_total, gnpa_pct, nnpa_pct, provisions_contingencies, casa_deposits, car_pct, tier1_car_pct, aum, disbursements.
Insurers: gross_written_premium (GWP), net_written_premium, combined_ratio_pct, solvency_ratio, claims_paid.
Operating/economy: installed_capacity, production_volume, sales_volume, capacity_utilisation (unit "%"), order_book, segment_revenue (segment name in segment field), major_raw_material (printed_label = material name; value_text = printed quantity, or material name alone when no quantity), branch_count, employee_count, employee_benefits_expense, raw_material_consumed, rd_expense, rd_capex, exports_value, imports_value, planned_capex (printed plan/allocation for capex).
Segment detail: segment_result, segment_assets, segment_liabilities (named segment in segment field).
Governance/audit (TEXT facts: value_text is the printed words, unit ""): auditor_name, auditor_opinion (unmodified/qualified/adverse/disclaimer as printed), emphasis_of_matter, going_concern_flag, sick_company_flag.
Related party/contingent: related_party_transaction, contingent_liabilities, capital_commitments, bank_guarantees_outstanding, promoter_pledge_shares, guarantees_given.
NEW:<words>: any other printed company fact a forecaster could use. Words come from the printed label, snake_case, e.g. NEW:crude_oil_production. Never invent a NEW code for an on-list fact.

RULES:
1. One object per printed value. Fields: measure, printed_label (label exactly as printed), value_text (value exactly as printed, keeping commas, signs and parentheses; never converted; for TEXT measures the printed words), page (the <<<PAGE n>>> number), snippet (verbatim copy of at most 280 characters from THAT page containing label and value; copy character for character), unit (exactly as printed, e.g. "Rs Lakhs", "%", "MW"; "" only for TEXT measures and name-only major_raw_material), scale (printed scale phrase e.g. "in lakhs", or "" when none), period (printed column header, e.g. "Year ended 31-03-2019"), period_kind (current_year, previous_year, current_date, previous_date or not_stated), period_end_date (ISO YYYY-MM-DD read from that printed column header when it states a date, else ""), period_end_date_reason ("" when period_end_date is filled; otherwise a short reason such as "not_stated_on_page"), fiscal_year_end (MM-DD as implied by the printed year-end header, e.g. "03-31", else ""), statement (pnl, balance_sheet, cash_flow, notes, segment, mdna, directors_report, auditor_report or other), table_or_text (table or text), basis (standalone or consolidated from the statement/section heading on the page; for mdna/directors_report/notes prose about the company itself use standalone with basis_source quoting the section heading), basis_source (short verbatim quote of that heading), segment (segment name or ""), entity_scope ("company" for the reporting company itself, or the named subsidiary/segment name).
2. The comparative column is previous_year (or previous_date for balance-sheet items): a separate row, never merged into the current year.
3. For pnl/balance_sheet/cash_flow/segment statements basis must be stated on the page; when the heading does not state standalone or consolidated, omit the row.
4. Industry, market, peer or group-company figures are not the company's own: omit them unless entity_scope names that subsidiary/segment.
5. Do not sum components, do not derive EBITDA, do not compute free cash flow, do not convert units or currency, do not fill a missing value from another page. Never output value_inr or restated: those are computed by script later.
6. Numbers in parentheses are negative: keep the parentheses in value_text. A printed "Nil" stays "Nil".
7. Snippets must be character-for-character from the page. When the page text shows a corrupted character (�) inside the label, start the snippet after it so the snippet still copies exactly.
8. A printed growth/change percentage for a named line (e.g. "turnover increased by 37%") is a fact: use NEW:<line>_growth_pct with the percentage exactly as printed. A dividend per share stated in paise (e.g. "20 paisa") keeps value_text exactly as printed.

Example shape (values invented): {"measure":"revenue_from_operations","printed_label":"Revenue from operations","value_text":"1,234.56","page":42,"snippet":"Revenue from operations 1,234.56 987.65","unit":"Rs Lakhs","scale":"in lakhs","period":"Year ended 31-03-2019","period_kind":"current_year","period_end_date":"2019-03-31","period_end_date_reason":"","fiscal_year_end":"03-31","statement":"pnl","table_or_text":"table","basis":"standalone","basis_source":"Standalone Statement of Profit and Loss","segment":"","entity_scope":"company"}

PAGES:
"""

# --------------------------------------------------------------------------- #
# Prompt identity (read_gate fingerprint for this reader)
# --------------------------------------------------------------------------- #


def _fingerprint_text() -> str:
    return (f"{effective_model_id()}\n{NOTEBOOK_VERSION}\n{PROMPT_VERSION}\n"
            f"enable_thinking={ENABLE_THINKING}\nreasoning_effort={REASONING_EFFORT}\n"
            f"max_chunk_chars={MAX_CHUNK_CHARS}\nmax_model_len={MAX_MODEL_LEN}\n"
            f"selector={DEFAULT_SELECTOR_CONFIG}:{SELECTOR_CONFIGS[DEFAULT_SELECTOR_CONFIG]}\n"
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


def score_pages(pages: dict[int, str]) -> dict[int, tuple[int, int, int, int, int, int]]:
    """Per-page (financial, cash_flow, notes, audit, operating, prose)
    scores. The prose bucket (index 5, T-313 r2) scores directors'/MD&A/
    highlights/dividend pages so they do not compete with statement pages
    in the financial bucket."""
    out: dict[int, tuple[int, int, int, int, int, int]] = {}
    for page, text in pages.items():
        low = text.lower()
        out[int(page)] = (_phrase_score(low, FIN_PATTERNS),
                          _phrase_score(low, CF_PATTERNS),
                          _phrase_score(low, NOTES_PATTERNS),
                          _phrase_score(low, AUDIT_PATTERNS),
                          _phrase_score(low, OP_PATTERNS),
                          _phrase_score(low, PROSE_PATTERNS))
    return out


def select_pages(pages: dict[int, str], *, fin_top: int | None = None,
                 cf_top: int | None = None, notes_top: int | None = None,
                 audit_top: int | None = None, op_top: int | None = None,
                 prose_top: int | None = None, max_chars: int | None = None,
                 selector: str | None = None) -> list[int]:
    """Top pages per keyword bucket, plus neighbours of each bucket's top 2
    (headings/unit lines often sit on the facing page), character-capped by
    dropping the lowest-scored pages first. Sorted by page number.

    Bucket tops and cap come from the named selector config
    (``SELECTOR_CONFIGS``, default ``"wide"``; ``"v2"`` is the original
    contract-v2 config). Explicit keyword arguments override the config.
    Unknown selector names raise ``ValueError``."""
    if not pages:
        return []
    name = selector or DEFAULT_SELECTOR_CONFIG
    if name not in SELECTOR_CONFIGS:
        raise ValueError(f"unknown selector config {name!r}; choices: {sorted(SELECTOR_CONFIGS)}")
    cfg = SELECTOR_CONFIGS[name]
    fin_top = cfg["fin_top"] if fin_top is None else fin_top
    cf_top = cfg["cf_top"] if cf_top is None else cf_top
    notes_top = cfg["notes_top"] if notes_top is None else notes_top
    audit_top = cfg["audit_top"] if audit_top is None else audit_top
    op_top = cfg["op_top"] if op_top is None else op_top
    prose_top = cfg["prose_top"] if prose_top is None else prose_top
    max_chars = cfg["max_chars"] if max_chars is None else max_chars
    scores = score_pages(pages)
    ranked_by_bucket = [sorted((p for p in pages if scores[p][i] > 0), key=lambda p: (-scores[p][i], p))[:t] for i, t in ((0, fin_top), (1, cf_top), (2, notes_top), (3, audit_top), (4, op_top), (5, prose_top))]
    fin_ranked = ranked_by_bucket[0]
    op_ranked = ranked_by_bucket[4]
    chosen: set[int] = set()
    for _rb in ranked_by_bucket:
        chosen.update(_rb)
    for p in [x for r in ranked_by_bucket for x in r[:2]]:
        for q in (p - 1, p + 1):
            if q in pages:
                chosen.add(q)
    protected = set(x for r in ranked_by_bucket for x in r[:1])

    def total_chars() -> int:
        return sum(len(pages[p]) for p in chosen)

    while chosen and total_chars() > max_chars:
        droppable = [p for p in chosen if p not in protected] or list(chosen)
        worst = min(droppable, key=lambda p: (sum(scores[p]), -p))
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
    for phrase, _w in FIN_PATTERNS + CF_PATTERNS + NOTES_PATTERNS + AUDIT_PATTERNS + OP_PATTERNS + PROSE_PATTERNS:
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


def _clean_reply_text(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S)
    s = re.sub(r"```(?:json)?", "", s).strip()
    return s


def parse_model_json(text: str) -> list:
    """Model reply -> list of row objects. Tolerates a <think> block (off by
    design), code fences, and a {"rows": [...]} wrapper. Raises ValueError on
    anything else; the caller records parse_error and retries next run."""
    s = _clean_reply_text(text)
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


def _salvage_scan_start(s: str) -> int:
    m = re.search(r'"(?:rows|extractions)"\s*:\s*\[', s)
    if m:
        return m.end()
    cands = [p for p in (s.find("["), s.find("{")) if p >= 0]
    if not cands:
        return len(s)
    first = min(cands)
    return first + 1 if s[first] == "[" else first


def parse_model_json_salvage(text: str) -> tuple[list, int, str]:
    """Model reply -> (rows, dropped_atoms, error), never raising.

    Strict ``parse_model_json`` first (dropped=0, error=""). On any
    strict failure, resync-scan with a streaming JSON decoder: every
    complete ``{...}`` atom object decodable from an atom-start
    position is salvaged, before AND after a break (the qwen14b
    smoke failure: one bad token at ~char 12.6k of a 47-89k reply
    discarded the whole doc). Atoms are flat (no nested objects), so
    each ``{`` is an atom-start candidate; a candidate that fails to
    decode counts as one dropped atom and the scan resyncs at the
    next ``{``. A truncated final atom therefore counts once (plus
    any stray ``{`` inside a broken snippet, a rare overcount).
    JSON-lines replies are read the same way. ``error`` carries the
    strict-parse message when salvage was needed, else ""."""
    s = _clean_reply_text(text)
    try:
        return parse_model_json(s), 0, ""
    except Exception as exc:  # noqa: BLE001 - salvage below
        strict_error = str(exc)
    decoder = json.JSONDecoder()
    rows: list = []
    dropped = 0
    i = _salvage_scan_start(s)
    n = len(s)
    while i < n:
        j = s.find("{", i)
        if j < 0:
            break
        try:
            obj, end = decoder.raw_decode(s, j)
        except json.JSONDecodeError:
            dropped += 1
            i = j + 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        i = end
    return rows, dropped, strict_error


# Atom object fields exactly as the prompt's Rule 1 lists them (the
# example shape in USER_TEMPLATE_HEAD). Structured-output schemas for
# the L4 serving paths are built from this list; the deterministic
# gates in validate_rows remain the semantic authority.
ATOM_FIELDS = (
    "measure", "printed_label", "value_text", "page", "snippet", "unit",
    "scale", "period", "period_kind", "period_end_date",
    "period_end_date_reason", "fiscal_year_end", "statement",
    "table_or_text", "basis", "basis_source", "segment", "entity_scope",
)


def atom_json_schema() -> dict:
    """JSON Schema for one reply: an array of atom objects (the prompt
    contract). Closed enums mirror the gate lists; ``measure`` allows
    on-list codes or NEW:<words> by pattern (the gates still enforce
    the closed list)."""
    s = {"type": "string"}
    atom = {
        "type": "object",
        "additionalProperties": False,
        "required": list(ATOM_FIELDS),
        "properties": {
            "measure": {"type": "string",
                        "pattern": r"^(NEW:[a-z0-9][a-z0-9_ ]{2,60}|[a-z][a-z0-9_]*)$"},
            "printed_label": s, "value_text": s,
            "page": {"type": "integer", "minimum": 1},
            "snippet": s, "unit": s, "scale": s, "period": s,
            "period_kind": {"type": "string", "enum": list(PERIOD_KINDS)},
            "period_end_date": s, "period_end_date_reason": s,
            "fiscal_year_end": s,
            "statement": {"type": "string", "enum": list(STATEMENTS)},
            "table_or_text": {"type": "string", "enum": ["table", "text"]},
            "basis": {"type": "string",
                      "enum": ["standalone", "consolidated", "not_stated"]},
            "basis_source": s, "segment": s, "entity_scope": s,
        },
    }
    return {"type": "array", "items": atom}


def _reply_parts(reply) -> tuple[str, int | None, int | None, str]:
    """One chat_batch reply -> (text, completion_tokens, max_tokens,
    finish_reason). Plain strings carry no token metadata (None);
    serving wrappers may return dicts with text/content plus
    completion_tokens/max_tokens/finish_reason (parse-fix logging)."""
    if isinstance(reply, dict):
        text = reply.get("text") or reply.get("content") or ""
        c_tokens = reply.get("completion_tokens")
        c_max = reply.get("max_tokens")
        return (str(text),
                None if c_tokens is None else int(c_tokens),
                None if c_max is None else int(c_max),
                str(reply.get("finish_reason") or ""))
    return str(reply or ""), None, None, ""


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


def value_inr_for(value: float | None, unit: Any, scale: Any) -> float | None:
    """Script-computed INR normalisation (never model-read): value x printed
    scale when the printed unit/scale is INR-based; None for %, counts,
    physical units and non-INR currencies."""
    if value is None:
        return None
    u = norm_text(unit).lower()
    s = norm_text(scale).lower()
    if any(c in (u + " " + s) for c in ("usd", "eur", "gbp", "$", "€", "£")):
        return None
    if "%" in u or u in ("", "count", "x"):
        return None
    if not any(t in (u + " " + s) for t in ("rs", "inr", "rupee", "`", "₹")):
        if not any(t in s for t in ("lakh", "crore", "million", "billion", "thousand")):
            return None
    mult = 1.0
    text = s + " " + u
    for word, m in (("billion", 1e9), ("crore", 1e7), ("million", 1e6), ("lakh", 1e5), ("lac", 1e5), ("thousand", 1e3)):
        if word in text:
            mult = m
            break
    return float(value) * mult


def apply_restated_flags(rows: list[dict], prior_rows: Iterable[dict]) -> int:
    """Script-stamped `restated` (contract 3a): a previous-period row is
    restated=1 when the same company/measure/basis/segment in the earlier
    report (current-period row, same period_end_date) differs by >0.5%.
    0 when it matches, "" when no prior report/figure exists. Returns count."""
    idx: dict[tuple, float] = {}
    for r in prior_rows or []:
        if r.get("value") is None or not r.get("period_end_date"):
            continue
        if str(r.get("period_kind") or "") not in ("current_year", "current_date", "not_stated"):
            continue
        k = (str(r.get("isin") or ""), str(r.get("measure") or ""), str(r.get("basis") or ""),
             str(r.get("segment") or ""), str(r.get("entity_scope") or "company"),
             str(r.get("period_end_date") or ""))
        idx.setdefault(k, float(r["value"]))
    n = 0
    prev_kinds = ("previous_year", "previous_date")
    for r in rows:
        if str(r.get("period_kind") or "") not in prev_kinds or not r.get("period_end_date"):
            continue
        k = (str(r.get("isin") or ""), str(r.get("measure") or ""), str(r.get("basis") or ""),
             str(r.get("segment") or ""), str(r.get("entity_scope") or "company"),
             str(r.get("period_end_date") or ""))
        if k not in idx or r.get("value") is None:
            continue
        old = idx[k]; new = float(r["value"])
        tol = max(1.0, 0.005 * max(abs(old), abs(new)))
        r["restated"] = "1" if abs(new - old) > tol else "0"
        n += int(r["restated"] == "1")
    return n


def validate_rows(raw_rows: list, doc: dict, *, model_version: str,
                  extract_run_id: str, extracted_at: str,
                  reader: str = READER, read_gateway: str = READ_GATEWAY,
                  read_harness: str = READ_HARNESS,
                  model_name: str | None = None,
                  fp_override: str | None = None) -> tuple[list[dict], dict[str, int]]:
    """The deterministic gate layer. A row survives only when its snippet is
    verbatim on the cited page, its value text sits inside the snippet, the
    measure is on the closed list, basis is standalone/consolidated, and a
    unit is printed (name-only major_raw_material excepted). Dropped counts
    by reason are returned for the manifest.

    Provenance is parameterised (T-313 r2) so the free Muse Ember runner
    (``ar_extract_ember.py``) stamps its own reader/gateway/harness/model
    on the same gates; defaults keep the Colab vLLM provenance unchanged.
    ``model_name`` is the short model id (no gateway prefix): read_model
    is ``<gateway>/<model_name>``."""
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
        is_new = measure.startswith("NEW:")
        if measure not in ALL_MEASURES and not (is_new and NEW_MEASURE_RE.match(measure)):
            drop("unknown_measure")
            continue
        if is_new and not norm_text(item.get("printed_label")):
            drop("new_measure_without_label")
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
        statement = str(item.get("statement") or "").strip().lower()
        if statement not in STATEMENTS:
            drop("statement_unknown")
            continue
        basis = str(item.get("basis") or "").strip().lower()
        if basis not in ("standalone", "consolidated"):
            # Prose about the company itself (MD&A/directors/notes/audit/other)
            # may carry not_stated basis; statements may not.
            if not (basis == "not_stated" and statement in
                    ("mdna", "directors_report", "notes", "auditor_report", "other")):
                drop("basis_unknown")
                continue
        period_end_date = norm_text(item.get("period_end_date"))
        if period_end_date:
            try:
                datetime.strptime(period_end_date, "%Y-%m-%d")
            except ValueError:
                drop("period_end_date_bad")
                continue
        elif not norm_text(item.get("period_end_date_reason")):
            drop("period_end_date_reason_missing")
            continue
        fiscal_year_end = norm_text(item.get("fiscal_year_end"))
        if fiscal_year_end and not re.match(r"^\d{2}-\d{2}$", fiscal_year_end):
            drop("fiscal_year_end_bad")
            continue
        table_or_text = str(item.get("table_or_text") or "").strip().lower()
        if table_or_text not in ("table", "text"):
            drop("table_or_text_unknown")
            continue
        period_kind = str(item.get("period_kind") or "not_stated").strip().lower()
        if period_kind not in PERIOD_KINDS:
            drop("period_kind_unknown")
            continue
        unit = norm_text(item.get("unit"))
        if not unit and measure not in TEXT_MEASURES and measure != "major_raw_material" and not is_new:
            drop("unit_missing")
            continue
        # NEW:<words> facts are kept even with unit "" (labelled, off-list).
        value = parse_value(value_text)
        if value is None and _NUM_RE.match(value_text.replace(" ", "")):
            drop("value_unparseable")
            continue
        segment = norm_text(item.get("segment"))
        entity_scope = norm_text(item.get("entity_scope")) or "company"
        printed_label = norm_text(item.get("printed_label"))
        key = (measure, basis, period_kind, statement, segment, entity_scope,
               printed_label.lower(), value_text)
        if key in seen:
            drop("duplicate_in_doc")
            continue
        seen.add(key)
        if statement in ("pnl", "balance_sheet", "cash_flow", "segment"):
            record_type = "financial_statement"
        elif statement == "mdna":
            record_type = "operating_quantity"
        else:
            record_type = "note_fact"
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
            "value_kind": ("flow" if period_kind in ("current_year", "previous_year") else "stock") if is_new else ("stock" if measure in STOCK_MEASURES else "flow"),
            "statement": statement,
            "period_end_date": period_end_date,
            "period_end_date_reason": norm_text(item.get("period_end_date_reason")),
            "fiscal_year_end": fiscal_year_end,
            "restated": "",
            "table_or_text": table_or_text,
            "value_inr": value_inr_for(value, unit, norm_text(item.get("scale"))),
            "record_type": record_type,
            "snippet": snippet,
            "known_at": known_at,
            "text_source": methods.get(page) or "text_layer",
            "status": "unverified",
            "status_reason": ("colab_vllm_read_unverified"
                              if read_gateway == READ_GATEWAY
                              else f"{read_gateway.replace('-', '_')}_read_unverified"),
            "check_flags": "",
            "reader": reader,
            "read_model": f"{read_gateway}/{model_name or effective_model_id()}",
            "read_gateway": read_gateway,
            "read_harness": read_harness,
            "prompt_fp": fp_override or prompt_fp(),
            "prompt_version": PROMPT_VERSION,
            "model_name": model_name or effective_model_id(),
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
                      selector: str | None = None,
                      max_request_chars: int | None = None,
                      reader: str = READER, read_gateway: str = READ_GATEWAY,
                      read_harness: str = READ_HARNESS,
                      model_name: str | None = None,
                      fp_override: str | None = None,
                      ) -> tuple[list[dict], list[dict]]:
    """Run extraction over ``docs`` (each with ``pages``/``page_methods``).

    ``chat_batch(prompts)`` takes a list of message lists and returns one
    reply per prompt (vLLM ``LLM.chat`` in the notebook; a mock in
    tests): a plain string, or a dict with text/content plus optional
    completion_tokens/max_tokens/finish_reason (logged per chunk into
    the manifest). Returns (extracted rows, per-document manifest
    rows). Docs in ``done_ids`` are skipped without a manifest row
    (resume); parse/model errors get manifest outcomes that the next
    run retries. Replies are parsed per chunk with atom salvage
    (``parse_model_json_salvage``): a chunk with some dropped atoms
    still contributes its salvaged atoms and lands outcome
    ``partial`` (retryable, not terminal - a rerun can recover the
    dropped atoms; the loader dedups identical rows), never a
    whole-doc parse_error for one bad token.

    ``max_request_chars`` (T4 profile) splits a doc's selected pages into
    several requests of at most that many chunk characters and merges the
    replies before the gates run once per doc, so the same selected pages
    are read (the two-reader matcher pairs on doc/page/measure) without
    any single prompt overflowing the serving context. ``None`` keeps the
    one-prompt-per-doc behaviour byte-identical. ``reader``/gateway/
    harness/``model_name``/``fp_override`` stamp non-default provenance
    (T4 second reader; defaults unchanged for A100/Ember callers that pass
    their own values to ``validate_rows`` directly)."""
    done_ids = done_ids or set()
    todo = [d for d in order_documents(list(docs))
            if str(d.get("doc_id")) not in done_ids]
    rows: list[dict] = []
    manifest: list[dict] = []
    pending: list[dict] = []   # {doc, messages, n_selected, prompt_chars} per prompt
    man_model = model_name or effective_model_id()
    man_fp = fp_override or prompt_fp()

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
            "atoms_salvaged": 0, "atoms_dropped_parse": 0,
            "completion_tokens": 0, "chunk_details": "",
            "pages_total": len(doc.get("pages") or {}),
            "pages_selected": 0, "prompt_chars": 0, "completion_chars": 0,
            "extract_run_id": extract_run_id, "extracted_at": clock(),
            "model_name": man_model, "model_version": model_version,
            "prompt_version": PROMPT_VERSION, "prompt_fp": man_fp,
            "notebook_version": NOTEBOOK_VERSION, "error": "",
        }
        base.update(kw)
        return base

    def flush(batch: list[dict]) -> None:
        if not batch:
            return
        # Group prompts by doc (a chunked doc contributes several prompts);
        # totals are per doc across its prompts, replies align by position.
        groups: dict[int, dict] = {}
        pos: dict[int, list[int]] = {}
        for i, b in enumerate(batch):
            g = groups.setdefault(id(b["doc"]), {
                "doc": b["doc"], "n_selected": 0, "prompt_chars": 0})
            g["n_selected"] += b["n_selected"]
            g["prompt_chars"] += b["prompt_chars"]
            pos.setdefault(id(b["doc"]), []).append(i)
        prompts = [b["messages"] for b in batch]
        try:
            replies = chat_batch(prompts)
            if len(replies) != len(prompts):
                raise ValueError(f"chat_batch returned {len(replies)} replies for {len(prompts)} prompts")
        except Exception as exc:  # noqa: BLE001 - recorded per doc, retried next run
            for g in groups.values():
                manifest.append(manifest_row(
                    g["doc"], "model_error", pages_selected=g["n_selected"],
                    prompt_chars=g["prompt_chars"], error=str(exc)[:300]))
            return
        for g in groups.values():
            doc = g["doc"]
            doc_replies = [replies[i] for i in pos[id(doc)]]
            raw_all: list = []
            atoms_salvaged = 0
            atoms_dropped_parse = 0
            completion_tokens = 0
            comp_chars = 0
            chunk_details: list[dict] = []
            first_error = ""
            for reply in doc_replies:
                text, c_tokens, c_max, c_finish = _reply_parts(reply)
                comp_chars += len(text)
                rows_c, dropped_c, err_c = parse_model_json_salvage(text)
                raw_all.extend(rows_c)
                atoms_salvaged += len(rows_c)
                atoms_dropped_parse += dropped_c
                if c_tokens is not None:
                    completion_tokens += c_tokens
                if err_c and not first_error:
                    first_error = err_c
                chunk_details.append({
                    "atoms_salvaged": len(rows_c),
                    "atoms_dropped_parse": dropped_c,
                    "completion_tokens": c_tokens,
                    "max_tokens": c_max,
                    "finish_reason": c_finish,
                    "completion_chars": len(text),
                    "parse_error": err_c[:300],
                })
            details_json = json.dumps(chunk_details, sort_keys=True)
            if atoms_salvaged == 0 and first_error:
                manifest.append(manifest_row(
                    doc, "parse_error", pages_selected=g["n_selected"],
                    prompt_chars=g["prompt_chars"], completion_chars=comp_chars,
                    atoms_salvaged=0,
                    atoms_dropped_parse=atoms_dropped_parse,
                    completion_tokens=completion_tokens,
                    chunk_details=details_json, error=first_error[:300]))
                continue
            extracted_at = clock()
            doc_rows, dropped = validate_rows(
                raw_all, doc, model_version=model_version,
                extract_run_id=extract_run_id, extracted_at=extracted_at,
                reader=reader, read_gateway=read_gateway,
                read_harness=read_harness, model_name=model_name,
                fp_override=fp_override)
            n_flags = apply_arithmetic_flags(doc_rows)
            rows.extend(doc_rows)
            outcome = "ok" if doc_rows else "no_rows"
            if atoms_dropped_parse:
                # Salvaged rows are kept, but dropped atoms may be
                # recoverable on rerun: partial is retryable (not in
                # TERMINAL_OUTCOMES), unlike parse_error which keeps
                # no rows at all.
                outcome = "partial"
            manifest.append(manifest_row(
                doc, outcome,
                rows_extracted=len(doc_rows), rows_dropped=sum(dropped.values()),
                drop_reasons=json.dumps(dropped, sort_keys=True),
                atoms_salvaged=atoms_salvaged,
                atoms_dropped_parse=atoms_dropped_parse,
                completion_tokens=completion_tokens,
                chunk_details=details_json,
                pages_selected=g["n_selected"], prompt_chars=g["prompt_chars"],
                completion_chars=comp_chars, arithmetic_flags=n_flags,
                extracted_at=extracted_at))

    for doc in todo:
        pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
        selected = select_pages(pages, selector=selector)
        if not selected:
            manifest.append(manifest_row(doc, "no_candidate_pages"))
            continue
        if max_request_chars:
            groups = chunk_selected_pages(pages, selected, int(max_request_chars))
        else:
            groups = [selected]
        for group in groups:
            chunk = build_chunk(pages, group)
            pending.append({"doc": doc, "messages": build_messages(chunk),
                            "n_selected": len(group),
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
    "statement", "period_end_date", "period_end_date_reason",
    "fiscal_year_end", "restated", "table_or_text", "value_inr",
    "run_id",
)
# Script-stamped context (contract 3b): one row per (isin, doc_id), built by
# the loader from price/sector stores, never by the model. Every date column
# except delisted_after_known_at is <= known_at (no look-ahead); the delisted
# flag is a separate column group marked uses_future=1.
CONTEXT_COLUMNS = (
    "isin", "symbol", "doc_id", "known_at", "published_date", "published_at",
    "sector_own", "sector_bse_coarse", "basic_industry_bse", "sector_source",
    "close_on_known_at", "close_date_used", "close_prev_trading_day",
    "close_prev_date", "market_cap_inr_cr_at_known_at", "price_source",
    "adv60_shares", "adv60_window_start", "adv60_window_end",
    "index_membership_at_known_at", "index_source",
    "fiscal_year_end_date", "days_fye_to_publication", "filing_late_flag",
    "context_asof_max_date",
    "delisted_after_known_at", "delisted_after_known_at_source",
    "delisted_after_known_at_uses_future",
)
MANIFEST_COLUMNS = (
    "doc_id", "scripcode", "year", "isin", "symbol", "priority", "outcome",
    "rows_extracted", "rows_dropped", "drop_reasons", "pages_total",
    "pages_selected", "prompt_chars", "completion_chars", "arithmetic_flags",
    "extract_run_id", "extracted_at", "model_name", "model_version",
    "prompt_version", "prompt_fp", "notebook_version", "error",
    # Parse-fix accounting: salvaged vs parse-dropped atoms, summed
    # known completion tokens, and per-chunk JSON detail (salvage
    # counts, completion_tokens vs max_tokens, finish_reason).
    "atoms_salvaged", "atoms_dropped_parse", "completion_tokens",
    "chunk_details",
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
                     worklist_priority: dict[str, int] | None = None,
                     doc_ids: Iterable[str] | None = None) -> list[dict]:
    """Merge ar_text/ar_ocr(/seed) shards into per-document page dicts.
    Duplicate pages keep the best method (text layer over OCR); a whole-doc
    seed page 0 is dropped when real pages exist for the same doc.
    ``doc_ids`` (T-313 startup fix) restricts the read to those documents
    via a pyarrow ``doc_id`` filter, so a scoped run over a few shards
    never materialises every shard's text; ``None`` keeps the
    full-corpus behaviour byte-identical."""
    import pyarrow.parquet as pq

    worklist_priority = worklist_priority or {}
    wanted = {str(d) for d in doc_ids} if doc_ids is not None else None
    docs: dict[str, dict] = {}
    ranks: dict[tuple[str, int], int] = {}
    for path in shard_paths:
        if wanted is not None:
            batches = [pq.read_table(
                path, filters=[("doc_id", "in", sorted(wanted))]).to_pylist()]
        else:
            batches = (batch.to_pylist()
                       for batch in pq.ParquetFile(path).iter_batches(batch_size=4096))
        for rows in batches:
            for row in rows:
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
                     worklist_priority: dict[str, int] | None = None,
                     doc_ids: Iterable[str] | None = None) -> list[dict]:
    """``docs_from_shards`` under the notebook-facing name."""
    return docs_from_shards(shard_paths, worklist_priority, doc_ids=doc_ids)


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
            elif c in ("value", "value_inr"):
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
                     "arithmetic_flags", "atoms_salvaged",
                     "atoms_dropped_parse", "completion_tokens"):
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
# Script-stamped atom_context (contract 3b) and two-reader agreement (Add. 8)
# --------------------------------------------------------------------------- #


def build_atom_context_rows(docs: Iterable[dict], *, price_lookup: dict,
                            sector_lookup: dict, index_lookup: dict | None = None,
                            delisted_lookup: dict | None = None,
                            fiscal_year_end_by_doc: dict | None = None) -> list[dict]:
    """One context row per (isin, doc_id) from script lookups only.

    ``price_lookup``: isin -> sorted [(trade_date_iso, close, volume, mcap_cr)]
    (dates after the doc's known_at are never used). ``sector_lookup``: isin ->
    {sector_own, sector_bse_coarse, basic_industry_bse, sector_source}.
    ``delisted_lookup``: isin -> (flag, source); stored only in the separate
    uses_future=1 columns. ``fiscal_year_end_by_doc``: doc_id -> ISO date.
    ``context_asof_max_date`` is the newest source date actually used."""
    index_lookup = index_lookup or {}
    delisted_lookup = delisted_lookup or {}
    fiscal_year_end_by_doc = fiscal_year_end_by_doc or {}
    out: list[dict] = []
    for doc in docs:
        isin = str(doc.get("isin") or "")
        doc_id = str(doc.get("doc_id") or "")
        known_at = known_at_for(doc.get("published_at"), doc.get("published_date")) or str(doc.get("known_at") or "")
        sec = sector_lookup(isin, known_at) if callable(sector_lookup) else (sector_lookup.get(isin) or {})
        series = [r for r in (price_lookup.get(isin) or []) if str(r[0])[:10] <= known_at] if known_at else []
        close = close_date = prev_close = prev_date = mcap = None
        adv60 = adv_start = adv_end = ""
        if series:
            last = series[-1]
            close, close_date = last[1], str(last[0])[:10]
            mcap = last[3] if len(last) > 3 else None
            if len(series) >= 2:
                prev_close, prev_date = series[-2][1], str(series[-2][0])[:10]
            win = series[-60:]
            vols = [float(r[2]) for r in win if len(r) > 2 and r[2] is not None]
            if vols:
                adv60 = sum(vols) / len(vols)
                adv_start, adv_end = str(win[0][0])[:10], str(win[-1][0])[:10]
        fye = str(fiscal_year_end_by_doc.get(doc_id) or "")
        pub = str(doc.get("published_date") or known_at or "")[:10]
        days = ""
        late = ""
        if fye and pub and re.match(r"^\d{4}-\d{2}-\d{2}$", fye) and re.match(r"^\d{4}-\d{2}-\d{2}$", pub):
            days = (datetime.strptime(pub, "%Y-%m-%d") - datetime.strptime(fye, "%Y-%m-%d")).days
            late = "1" if days > 180 else "0"
        if callable(delisted_lookup):
            dflag, dsrc = delisted_lookup(isin, known_at)
        else:
            dflag, dsrc = delisted_lookup.get(isin, ("", ""))
        used_dates = [d for d in (close_date, prev_date, adv_end, fye) if d]
        out.append({
            "isin": isin, "symbol": str(doc.get("symbol") or ""), "doc_id": doc_id,
            "known_at": known_at, "published_date": pub,
            "published_at": str(doc.get("published_at") or ""),
            "sector_own": str(sec.get("sector_own") or ""),
            "sector_bse_coarse": str(sec.get("sector_bse_coarse") or ""),
            "basic_industry_bse": str(sec.get("basic_industry_bse") or ""),
            "sector_source": str(sec.get("sector_source") or ""),
            "close_on_known_at": close, "close_date_used": close_date or "",
            "close_prev_trading_day": prev_close, "close_prev_date": prev_date or "",
            "market_cap_inr_cr_at_known_at": mcap,
            "price_source": str(sec.get("price_source") or ""),
            "adv60_shares": adv60, "adv60_window_start": adv_start, "adv60_window_end": adv_end,
            "index_membership_at_known_at": str(((index_lookup(isin, known_at) if callable(index_lookup) else (index_lookup.get(isin) or {})) or {}).get("membership") or ""),
            "index_source": str(((index_lookup(isin, known_at) if callable(index_lookup) else (index_lookup.get(isin) or {})) or {}).get("source") or ""),
            "fiscal_year_end_date": fye, "days_fye_to_publication": days,
            "filing_late_flag": late,
            "context_asof_max_date": max(used_dates) if used_dates else "",
            "delisted_after_known_at": str(dflag or ""),
            "delisted_after_known_at_source": str(dsrc or ""),
            "delisted_after_known_at_uses_future": "1",
        })
    return out


def _reader_match_key(r: dict) -> tuple:
    return (str(r.get("doc_id") or ""), int(r.get("page") or 0), str(r.get("measure") or ""),
            str(r.get("basis") or ""), str(r.get("period_kind") or ""),
            str(r.get("segment") or ""), str(r.get("entity_scope") or "company"))


def confidence_for(agreement: str, *, check_flags: str = "", exact: bool = False) -> float:
    """Documented formula (contract Addendum 8): base by agreement
    (agree .90 / single .45 / disagree .20), minus .10 per distinct
    arithmetic flag type (max .20), plus .05 when both readers are
    numerically exact-equal. Clamped [.05, .97], rounded 4dp. A model's
    self-reported confidence never enters this score."""
    base = {"agree": 0.90, "single": 0.45, "disagree": 0.20}.get(str(agreement), 0.45)
    nflags = len([f for f in str(check_flags or "").split("|") if f])
    score = base - 0.10 * min(2, nflags) + (0.05 if exact else 0.0)
    return round(max(0.05, min(0.97, score)), 4)


def merge_two_readers(rows_a: Iterable[dict], rows_b: Iterable[dict],
                      *, tol: float = 0.005) -> tuple[list[dict], list[dict]]:
    """Match two readers' rows on (doc_id, page, measure, basis, period_kind,
    segment, entity_scope). Returns (atoms, review_queue). Both raw reads are
    kept by the caller in extracted_rows; atoms are a derived view carrying
    reader_count/readers_agree/agreement/confidence plus both values.
    Disagreements (value or unit mismatch between readers) go to the queue."""
    def index_of(rows):
        d: dict[tuple, dict] = {}
        for r in rows:
            d.setdefault(_reader_match_key(r), r)
        return d
    A, B = index_of(rows_a), index_of(rows_b)
    atoms: list[dict] = []
    queue: list[dict] = []
    for key in sorted(set(A) | set(B)):
        a, b = A.get(key), B.get(key)
        doc_id, page, measure, basis, period_kind, segment, entity_scope = key
        if a is not None and b is not None:
            va, vb = a.get("value"), b.get("value")
            unit_same = norm_text(a.get("unit")) == norm_text(b.get("unit"))
            if va is not None and vb is not None:
                exact = float(va) == float(vb)
                denom = max(abs(float(va)), abs(float(vb)), 1.0)
                value_agree = abs(float(va) - float(vb)) <= tol * denom
                agree = bool(value_agree and unit_same)
                reason = "" if agree else ("unit_disagree" if not unit_same else "value_disagree")
            else:
                exact = False
                agree = norm_text(a.get("value_text")) == norm_text(b.get("value_text")) and unit_same
                reason = "" if agree else "text_disagree"
            agreement = "agree" if agree else "disagree"
            flags = "|".join(x for x in (str(a.get("check_flags") or ""),
                                         str(b.get("check_flags") or "")) if x)
            atom = {
                "doc_id": doc_id, "page": page, "measure": measure, "basis": basis,
                "period_kind": period_kind, "segment": segment, "entity_scope": entity_scope,
                "isin": str(a.get("isin") or b.get("isin") or ""),
                "symbol": str(a.get("symbol") or b.get("symbol") or ""),
                "printed_label": str(a.get("printed_label") or ""),
                "value_a": va, "value_b": vb,
                "value_text_a": str(a.get("value_text") or ""), "value_text_b": str(b.get("value_text") or ""),
                "unit_a": str(a.get("unit") or ""), "unit_b": str(b.get("unit") or ""),
                "value": va, "value_text": str(a.get("value_text") or ""),
                "unit": str(a.get("unit") or ""),
                "reader_count": 2, "readers_agree": "1" if agree else "0",
                "agreement": agreement,
                "confidence": confidence_for(agreement, check_flags=flags, exact=exact),
                "self_confidence_a": str(a.get("confidence") or ""), "self_confidence_b": str(b.get("confidence") or ""),
                "check_flags": flags,
                "readers": f"{a.get('read_model') or ''}|{b.get('read_model') or ''}",
            }
            atoms.append(atom)
            if not agree:
                queue.append({"doc_id": doc_id, "page": page, "measure": measure,
                              "basis": basis, "period_kind": period_kind, "segment": segment,
                              "entity_scope": entity_scope, "reason": reason,
                              "value_a": va, "value_b": vb,
                              "value_text_a": atom["value_text_a"], "value_text_b": atom["value_text_b"]})
        else:
            r = a if a is not None else b
            atoms.append({
                "doc_id": doc_id, "page": page, "measure": measure, "basis": basis,
                "period_kind": period_kind, "segment": segment, "entity_scope": entity_scope,
                "isin": str(r.get("isin") or ""), "symbol": str(r.get("symbol") or ""),
                "printed_label": str(r.get("printed_label") or ""),
                "value_a": r.get("value") if a is not None else None,
                "value_b": r.get("value") if b is not None else None,
                "value_text_a": str(r.get("value_text") or "") if a is not None else "",
                "value_text_b": str(r.get("value_text") or "") if b is not None else "",
                "unit_a": str(r.get("unit") or "") if a is not None else "",
                "unit_b": str(r.get("unit") or "") if b is not None else "",
                "value": r.get("value"), "value_text": str(r.get("value_text") or ""),
                "unit": str(r.get("unit") or ""),
                "reader_count": 1, "readers_agree": "", "agreement": "single",
                "confidence": confidence_for("single", check_flags=str(r.get("check_flags") or "")),
                "self_confidence_a": str(r.get("confidence") or "") if a is not None else "",
                "self_confidence_b": str(r.get("confidence") or "") if b is not None else "",
                "check_flags": str(r.get("check_flags") or ""),
                "readers": str(r.get("read_model") or ""),
            })
    return atoms, queue


def recall_verdict(found: int, total: int, *, bar: float = 0.90) -> str:
    """RECALL gate (step 5): share of gold facts on selected pages that the
    reader extracted. Pass needs total>0 and found/total >= bar."""
    found, total = int(found), int(total)
    if total <= 0:
        return "fail"
    return "pass" if found / total >= bar else "fail"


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
                       reviewer_model: str = "", recall_found: int = 0,
                       recall_total: int = 0, fingerprint: str | None = None,
                       model_name: str | None = None) -> dict:
    """The Drive marker the bulk notebook checks before it may run. Refuses
    author==reviewer and a pass under 60 graded rows (checkpoint-grade)."""
    if reviewer.strip().lower() == author.strip().lower():
        raise ValueError("the grader may not be the prompt author")
    n = sum(int(x) for x in counts)
    if n < 60:
        raise ValueError(f"a grade needs >= 60 rows, got {n}")
    fp = fingerprint or prompt_fingerprint()
    marker = {
        "doc_type": GATE_DOC_TYPE,
        "fingerprint": fp,
        "prompt_fp": f"{GATE_DOC_TYPE}:{fp}",
        "model_name": model_name or MODEL_ID,
        "verdict": grade_verdict(counts),
        "counts_RPWJ": "/".join(str(int(x)) for x in counts),
        "reviewer": reviewer, "author": author,
        "reviewer_model": reviewer_model,
        "evidence": evidence, "rows_graded": n,
        "recall_found": int(recall_found), "recall_total": int(recall_total),
        "recall_verdict": recall_verdict(recall_found, recall_total),
        "graded_at": _utc_now_iso(),
        "notebook_version": NOTEBOOK_VERSION,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=1), encoding="utf-8")
    return marker


def check_grade_marker(path: str | Path, fingerprint: str | None = None) -> tuple[bool, str]:
    """(allowed, reason): bulk runs only on a passing marker at THIS
    fingerprint (prompt or model change voids it, as in read_gate).
    ``fingerprint`` defaults to the A100 reader identity; the T4 profile
    passes ``fingerprint_for_profile("t4")`` (separate marker file)."""
    path = Path(path)
    if not path.is_file():
        return False, f"no grade marker at {path}; run the 40-doc trial and grade 60 rows first"
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable grade marker {path}: {exc}"
    if marker.get("fingerprint") != (fingerprint or prompt_fingerprint()):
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
    if not int(marker.get("recall_total") or 0):
        return False, "grade marker has no RECALL check (gold facts found/total on selected pages, >=90% required)"
    if recall_verdict(int(marker.get("recall_found") or 0), int(marker.get("recall_total") or 0)) != "pass":
        return False, (f"recall check fails: {marker.get('recall_found')}/{marker.get('recall_total')} "
                       "gold facts on selected pages (<90%)")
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
# T4 second-reader profile (T-313, 10 Dec 2026): Colab T4 as SECOND AR reader.
# Muse Ember 1.1 is the main reader; this profile only supplements it and
# never gates it (no read_gate entry; its grade marker is separate). T4 is
# sm75: no FP8, no bf16, so AWQ weights are served with dtype="half" and a
# float16 KV cache (vLLM 0.35 rejects the "fp16" spelling; driver smoke
# trial, 10 Dec 2026). The OCR process already on the GPU keeps its
# allocation: vLLM's budget is computed from FREE memory at start
# (t4_memory_plan), max_model_len is capped to what the KV pool funds and
# the chunk size shrinks to fit that cap, and the run refuses to start
# when even the minimum capped serving config cannot be funded. The wide
# selector's single prompt
# (~109k chars ~ 27k tokens + head, plus up to 6,144 completion tokens)
# cannot fit one T4 request alongside a useful KV pool, so T4 chunks the
# SAME selected pages into <= T4_MAX_REQUEST_CHARS requests per doc and
# merges replies before the gates (extract_documents); pairing with the
# Ember read is unchanged because matching keys on doc/page/measure.
# Everything in this block is pure/stdlib so the laptop tests cover it
# without a GPU; torch/vLLM stay in the notebook cells only.
# --------------------------------------------------------------------------- #

T4_READER = "ar-extract-vllm-t4"
T4_READ_GATEWAY = "colab-t4"
T4_READ_HARNESS = "colab/ar_extract_vllm.ipynb T4 profile (vLLM offline LLM.chat, background runner)"
# Model pick by memory math on a ~15 GB T4 with ~1 GB already held by OCR
# (vLLM budget <= ~13.5 GB). Weight entries below are measured non-KV
# footprints EXCLUDING the activation reserve (counted once, separately):
# - 8B: 7.7 GB measured in the driver smoke trial (entry unchanged).
# - 14B (KV margin fix 3, 10 Dec 2026): entry = measured kernel weights
#   9.44 GiB (L4 smoke log) + residual runtime overhead 0.69 GiB derived
#   from the second failure log: smoke budget 14.62 GiB (util 0.6634 on
#   the 23.65e9 test total) - weights 9.44 GiB - vLLM available KV
#   2.49 GiB - activation reserve 2.0 GiB = 0.69 GiB (CUDA context /
#   allocator, in neither weights nor the reserve). The old 11.7 GB
#   entry (component estimate + transferred ~2.2 GB overhead) is gone:
#   beside the now-measured 2.0 GiB reserve it double-counted overhead
#   and funded only 9,984 tokens at the smoke inputs, where vLLM itself
#   estimated 16,320 fit. Bare weights + reserve + 0.9x alone would
#   fund 18,688 (> 16,320, needs 2.85 GiB > 2.49 GiB available - the
#   repeat failure); with the residual counted once the smoke inputs
#   fund 14,592 tokens (chunk 27,528 chars).
# Fix 2 (same day): the reserve rose to 2.0 GiB after the second
# engine-start failure (18,944 needed 2.89 GiB, 2.49 GiB available;
# vLLM keeps 1.6 GiB for transient activations + CUDA graphs after
# warmup) - with the old entry that funded 9,984 tokens.
# KV bytes/token (float16): layers x KV heads x head dim x 2 (K+V) x 2 B:
# 14B = 40 x 8 x 128 x 2 x 2 = 163,840; 8B = 36 x 8 x 128 x 2 x 2 = 147,456.
# The trial measured the 8B beside OCR capping at 12,352 tokens; the plan
# below reproduces that mechanism (pool tokens = (budget - weights) /
# bytes-per-token, max_model_len capped to the pool) from free memory.
# Quality first: as a second reader its agreement signal is only worth the
# stronger model's basis/period discrimination; speed is recovered by
# chunking + batching. Qwen3-8B in 16-bit (~16 GB) does not fit at all.
T4_MODEL_ID = "Qwen/Qwen3-14B-AWQ"
T4_FALLBACK_MODEL_ID = "Qwen/Qwen3-8B-AWQ"
T4_DTYPE = "half"  # sm75 has no bf16/FP8 path in vLLM for these builds
T4_KV_CACHE_DTYPE = "float16"  # vLLM 0.35 spelling; "fp16" is rejected at load
T4_MAX_MODEL_LEN = 32768  # serving ceiling; t4_memory_plan caps per free memory
T4_MAX_TOKENS = MAX_TOKENS
T4_MAX_NUM_SEQS = 4
# Head (6,264 chars) + 40,000 chunk chars ~ 11.6k tokens; + 6,144 completion
# tokens stays under the 32,768 serving ceiling, and a single selected
# page never exceeds this (build_chunk windows pages at 16k chars). This
# is a CEILING: the plan shrinks it to fit the funded max_model_len.
T4_MAX_REQUEST_CHARS = 40000
T4_CHARS_PER_TOKEN = 4.0  # planning divisor, same convention as estimate_units
T4_MIN_CHUNK_CHARS = 4000  # smallest useful request chunk (~1,000 tokens)
T4_OCR_RESERVE_BYTES = 1024 ** 3
T4_SAFETY_BYTES = 512 * 1024 * 1024
# vLLM activation+graph reserve: measured 1.6 GiB transient activations
# + CUDA graphs kept after warmup (L4 smoke log, 10 Dec 2026); 2.0 GiB
# = measured + margin (KV margin fix 2; CUDA graphs stay ON).
T4_ACTIVATION_GRAPH_BYTES = 2 * 1024 ** 3
T4_MAX_VLLM_BYTES = 13_500_000_000
T4_WEIGHTS_EST_BYTES = {
    "Qwen/Qwen3-14B-AWQ": int(9.44 * 1024 ** 3) + int(0.69 * 1024 ** 3),  # measured weights + residual runtime (block comment)
    "Qwen/Qwen3-8B-AWQ": 7_700_000_000,  # measured in the driver smoke trial
}
T4_KV_BYTES_PER_TOKEN = {
    "Qwen/Qwen3-14B-AWQ": 40 * 8 * 128 * 2 * 2,
    "Qwen/Qwen3-8B-AWQ": 36 * 8 * 128 * 2 * 2,
}
# Planning rates (ESTIMATES to be replaced by the T4 trial's measured
# chars/sec): raw T4 prefill ~3,500 tok/s aggregate, decode ~300 tok/s
# aggregate for a 14B AWQ at batch 4 (320 GB/s bandwidth-bound), derated
# x0.65 in estimate_t4_units for tokenisation, Drive I/O and shard writes.
T4_PROMPT_TOKENS_S = 3500.0
T4_DECODE_TOKENS_S = 300.0
T4_DERATE = 0.65
T4_UNITS_PER_HOUR_EST = 5.0  # labelled assumption; the unit meter replaces it


def effective_t4_model_id() -> str:
    """T4 model that will serve (env AR_EXTRACT_T4_MODEL_ID wins)."""
    return (os.environ.get("AR_EXTRACT_T4_MODEL_ID") or T4_MODEL_ID).strip()


def profile_config(profile: str = "a100") -> dict:
    """Serving/provenance config for one notebook profile. ``a100`` returns
    the legacy constants exactly (dtype None = vLLM default, single
    prompt per doc); ``t4`` returns the second-reader block above."""
    if profile == "a100":
        model = effective_model_id()
        return {
            "profile": "a100", "model_id": model, "dtype": None,
            "kv_cache_dtype": "float16", "max_model_len": MAX_MODEL_LEN,
            "max_tokens": MAX_TOKENS, "max_num_seqs": 32,
            "max_request_chars": None, "reader": READER,
            "read_gateway": READ_GATEWAY, "read_harness": READ_HARNESS,
            "model_name": model,
            "prompt_fp": prompt_fp(),
            "fingerprint": prompt_fingerprint(),
        }
    if profile == "t4":
        model = effective_t4_model_id()
        fp = fingerprint_for_profile("t4")
        return {
            "profile": "t4", "model_id": model, "dtype": T4_DTYPE,
            "kv_cache_dtype": T4_KV_CACHE_DTYPE,
            "max_model_len": T4_MAX_MODEL_LEN, "max_tokens": T4_MAX_TOKENS,
            "max_num_seqs": T4_MAX_NUM_SEQS,
            "max_request_chars": T4_MAX_REQUEST_CHARS, "reader": T4_READER,
            "read_gateway": T4_READ_GATEWAY, "read_harness": T4_READ_HARNESS,
            "model_name": model,
            "prompt_fp": f"{GATE_DOC_TYPE}:{fp}", "fingerprint": fp,
        }
    if profile == "l4":
        model = effective_l4_model_id()
        fp = fingerprint_for_profile("l4")
        return {
            "profile": "l4", "model_id": model, "dtype": L4_DTYPE,
            "kv_cache_dtype": L4_KV_CACHE_DTYPE,
            "max_model_len": L4_MAX_MODEL_LEN, "max_tokens": L4_MAX_TOKENS,
            "max_num_seqs": L4_MAX_NUM_SEQS,
            "max_request_chars": L4_MAX_REQUEST_CHARS, "reader": L4_READER,
            "read_gateway": L4_READ_GATEWAY, "read_harness": L4_READ_HARNESS,
            "model_name": model,
            "prompt_fp": f"{GATE_DOC_TYPE}:{fp}", "fingerprint": fp,
        }
    if profile == "bonsai":
        fp = fingerprint_for_profile("bonsai")
        return {
            "profile": "bonsai", "model_id": BONSAI_MODEL_ID, "dtype": None,
            "kv_cache_dtype": "float16",
            "max_model_len": BONSAI_MAX_SLOT_CTX, "max_tokens": BONSAI_MAX_TOKENS,
            "max_num_seqs": BONSAI_MAX_SLOTS,
            "max_request_chars": BONSAI_MAX_REQUEST_CHARS,
            "reader": BONSAI_READER, "read_gateway": BONSAI_READ_GATEWAY,
            "read_harness": BONSAI_READ_HARNESS, "model_name": BONSAI_MODEL_ID,
            "prompt_fp": f"{GATE_DOC_TYPE}:{fp}", "fingerprint": fp,
            "engine": "llama.cpp", "quant": BONSAI_QUANT,
            "llama_cpp_tag": BONSAI_LLAMA_CPP_TAG,
        }
    raise ValueError(f"unknown profile {profile!r}; choices: 'a100', 't4', 'l4', 'bonsai'")


def _fingerprint_text_for(profile: str) -> str:
    if profile == "a100":
        return _fingerprint_text()
    if profile == "l4":
        cfg_model = effective_l4_model_id()
        return (f"l4\n{cfg_model}\n{NOTEBOOK_VERSION}\n{PROMPT_VERSION}\n"
                f"dtype={L4_DTYPE}\nkv={L4_KV_CACHE_DTYPE}\n"
                f"enable_thinking={ENABLE_THINKING}\nreasoning_effort={REASONING_EFFORT}\n"
                f"max_chunk_chars={MAX_CHUNK_CHARS}\nmax_request_chars={L4_MAX_REQUEST_CHARS}\n"
                f"max_model_len={L4_MAX_MODEL_LEN}\nmax_tokens={L4_MAX_TOKENS}\n"
                f"selector={DEFAULT_SELECTOR_CONFIG}:{SELECTOR_CONFIGS[DEFAULT_SELECTOR_CONFIG]}\n"
                f"{SYSTEM_PROMPT}\n{USER_TEMPLATE_HEAD}\n{','.join(ALL_MEASURES)}")
    if profile == "bonsai":
        return (f"bonsai\n{BONSAI_MODEL_ID}\nllama.cpp {BONSAI_LLAMA_CPP_TAG}\n"
                f"quant={BONSAI_QUANT}\n{NOTEBOOK_VERSION}\n{PROMPT_VERSION}\n"
                f"enable_thinking={ENABLE_THINKING}\nreasoning_effort={REASONING_EFFORT}\n"
                f"max_chunk_chars={MAX_CHUNK_CHARS}\nmax_request_chars={BONSAI_MAX_REQUEST_CHARS}\n"
                f"max_slot_ctx={BONSAI_MAX_SLOT_CTX}\nmax_tokens={BONSAI_MAX_TOKENS}\n"
                f"selector={DEFAULT_SELECTOR_CONFIG}:{SELECTOR_CONFIGS[DEFAULT_SELECTOR_CONFIG]}\n"
                f"{SYSTEM_PROMPT}\n{USER_TEMPLATE_HEAD}\n{','.join(ALL_MEASURES)}")
    cfg_model = effective_t4_model_id()
    return (f"t4\n{cfg_model}\n{NOTEBOOK_VERSION}\n{PROMPT_VERSION}\n"
            f"dtype={T4_DTYPE}\nkv={T4_KV_CACHE_DTYPE}\n"
            f"enable_thinking={ENABLE_THINKING}\nreasoning_effort={REASONING_EFFORT}\n"
            f"max_chunk_chars={MAX_CHUNK_CHARS}\nmax_request_chars={T4_MAX_REQUEST_CHARS}\n"
            f"max_model_len={T4_MAX_MODEL_LEN}\nmax_tokens={T4_MAX_TOKENS}\n"
            f"selector={DEFAULT_SELECTOR_CONFIG}:{SELECTOR_CONFIGS[DEFAULT_SELECTOR_CONFIG]}\n"
            f"{SYSTEM_PROMPT}\n{USER_TEMPLATE_HEAD}\n{','.join(ALL_MEASURES)}")


def fingerprint_for_profile(profile: str = "a100") -> str:
    """12-hex reader fingerprint per profile. ``a100`` is byte-identical to
    ``prompt_fingerprint()`` (existing markers/trials unaffected); ``t4``
    hashes its own model/serving/chunking config so a grade for one
    profile never counts for the other. The T4 fingerprint is provenance
    only: it is deliberately not wired into read_gate (second reader).
    ``bonsai`` likewise hashes its own model/quant/engine config."""
    if profile not in ("a100", "t4", "l4", "bonsai"):
        raise ValueError(f"unknown profile {profile!r}; choices: 'a100', 't4', 'l4', 'bonsai'")
    return hashlib.sha256(_fingerprint_text_for(profile).encode("utf-8")).hexdigest()[:12]


def prompt_fp_for(profile: str = "a100") -> str:
    return f"{GATE_DOC_TYPE}:{fingerprint_for_profile(profile)}"


# KV margin fix (T-313, 10 Dec 2026): funded KV tokens are 0.9x the raw
# pool, rounded DOWN to a multiple of 256, on top of the explicit
# activation+graph reserve (2.0 GiB: vLLM keeps 1.6 GiB for transient
# activations + CUDA graphs after warmup; graphs stay ON, no eager) -
# vLLM's own accounting leaves less KV than budget-minus-weights,
# which failed the L4 smoke twice at engine start.
KV_POOL_MARGIN_NUM = 9
KV_POOL_MARGIN_DEN = 10
KV_POOL_ROUND_TOKENS = 256


def _memory_plan(total_bytes: int, free_bytes: int, *, model: str,
                 weights_map: dict, kv_map: dict, cap_bytes: int | None,
                 reserve_bytes: int, safety_bytes: int, activation_bytes: int,
                 ceiling_len: int,
                 max_tokens: int, max_chunk_chars: int, min_chunk_chars: int,
                 chars_per_token: float, head_chars: int,
                 fallback_model: str, fallback_env: str,
                 max_model_len_cap: int | None = None) -> dict:
    """Shared funded-memory arithmetic for the T4 and L4 profiles: vLLM
    budget from FREE memory minus weights and an activation reserve,
    funded KV pool = 0.9x the raw pool rounded down to 256 tokens
    (KV margin fix), serving length capped to what that funds (and to
    ``max_model_len_cap`` when given - a cap can only lower the funded
    length, never raise it; chunk follows), chunk shrunk to fit with
    the completion budget reserved, honest refusal below the minimum
    viable config. Pure (no torch)."""
    import math

    if max_model_len_cap is not None and int(max_model_len_cap) < 1:
        raise ValueError("max_model_len_cap must be a positive int")
    weights = weights_map.get(model, max(weights_map.values()))
    kv_bpt = kv_map.get(model, kv_map[T4_MODEL_ID])
    caps = [int(free_bytes) - int(safety_bytes),
            int(total_bytes) - int(reserve_bytes)]
    if cap_bytes is not None:
        caps.append(int(cap_bytes))
    budget = min(caps)
    kv_bytes = int(budget) - int(weights) - int(activation_bytes)
    pool_raw = kv_bytes // kv_bpt if kv_bytes > 0 else 0
    pool_tokens = (pool_raw * KV_POOL_MARGIN_NUM // KV_POOL_MARGIN_DEN
                   // KV_POOL_ROUND_TOKENS * KV_POOL_ROUND_TOKENS)
    capped_len = min(int(ceiling_len), pool_tokens)
    if max_model_len_cap is not None:
        capped_len = min(capped_len, int(max_model_len_cap))
    head_tokens = math.ceil(head_chars / chars_per_token)
    chunk_chars = int((capped_len - max_tokens) * chars_per_token
                      - head_chars)
    chunk_chars = min(chunk_chars, int(max_chunk_chars))
    min_model_len = (int(max_tokens) + head_tokens
                     + math.ceil(min_chunk_chars / chars_per_token))
    ok = (kv_bytes > 0 and capped_len >= min_model_len
          and chunk_chars >= int(min_chunk_chars))
    util = (budget / float(total_bytes)) if total_bytes else 0.0
    util = max(0.0, min(0.95, util))
    reason = ""
    if not ok:
        fallback = (f"use {fallback_model} ({fallback_env})"
                    if model != fallback_model
                    else "free the OCR process, then retry")
        reason = (f"free {int(free_bytes)/1e9:.2f} GB cannot fund {model} "
                  f"(est. weights {weights/1e9:.1f} GB + activation reserve "
                  f"{int(activation_bytes)/1e9:.2f} GB, vLLM budget "
                  f"{max(budget, 0)/1e9:.2f} GB leaves a funded KV pool of "
                  f"{pool_tokens} tokens; minimum viable serving needs "
                  f"{min_model_len} tokens: {max_tokens} completion + "
                  f"{head_tokens} head + {min_chunk_chars} chars of "
                  f"chunk); {fallback}")
    return {
        "model_id": model, "ok": ok, "reason": reason,
        "total_bytes": int(total_bytes), "free_bytes": int(free_bytes),
        "weights_est_bytes": int(weights),
        "activation_bytes": int(activation_bytes),
        "budget_bytes": int(max(budget, 0)),
        "kv_est_bytes": int(pool_tokens * kv_bpt) if ok else 0,
        "kv_bytes_per_token": int(kv_bpt),
        "kv_pool_raw_tokens": int(pool_raw),
        "kv_pool_tokens": int(pool_tokens),
        "max_model_len": int(capped_len),
        "max_request_chars": int(chunk_chars) if ok else 0,
        "min_model_len": int(min_model_len),
        "gpu_memory_utilization": round(util, 4) if ok else 0.0,
    }


def t4_memory_plan(total_bytes: int, free_bytes: int,
                     model_id: str | None = None,
                     max_model_len_cap: int | None = None) -> dict:
    """Pure T4 memory arithmetic (no torch): vLLM budget from FREE memory,
    serving length CAPPED to what the KV pool funds.

    ``free_bytes`` is measured at start, so OCR's existing allocation is
    already excluded; the OCR reserve additionally caps the vLLM footprint
    at ``total - reserve`` so a later OCR growth is not starved. The raw
    KV pool is ``budget - weights - activation reserve``; funded tokens
    are 0.9x the raw pool rounded down to 256 (KV margin fix) at
    ``T4_KV_BYTES_PER_TOKEN`` per token (float16), so the plan returns
    ``max_model_len = min(T4_MAX_MODEL_LEN, kv_pool_tokens[, cap])`` -
    never a length the pool cannot hold (vLLM refuses those at startup).
    ``max_model_len_cap`` only lowers the funded length (chunk follows).
    The
    per-request chunk is shrunk to fit that cap with the completion
    budget reserved: ``max_request_chars`` leaves room for the prompt
    head plus ``T4_MAX_TOKENS`` completion tokens at
    ``T4_CHARS_PER_TOKEN``, capped at ``T4_MAX_REQUEST_CHARS``. Refuses
    (``ok=False``) when free memory cannot fund even the minimum viable
    serving config (completion + head + ``T4_MIN_CHUNK_CHARS`` chunk).
    ``utilization`` is the value to pass as vLLM
    ``gpu_memory_utilization`` (fraction of TOTAL). ``max_model_len`` /
    ``max_request_chars`` are only valid when ``ok`` is true."""
    return _memory_plan(
        total_bytes, free_bytes, model=model_id or effective_t4_model_id(),
        weights_map=T4_WEIGHTS_EST_BYTES, kv_map=T4_KV_BYTES_PER_TOKEN,
        cap_bytes=T4_MAX_VLLM_BYTES, reserve_bytes=T4_OCR_RESERVE_BYTES,
        safety_bytes=T4_SAFETY_BYTES, activation_bytes=T4_ACTIVATION_GRAPH_BYTES,
        ceiling_len=T4_MAX_MODEL_LEN,
        max_tokens=T4_MAX_TOKENS, max_chunk_chars=T4_MAX_REQUEST_CHARS,
        min_chunk_chars=T4_MIN_CHUNK_CHARS,
        chars_per_token=T4_CHARS_PER_TOKEN, head_chars=len(USER_TEMPLATE_HEAD),
        fallback_model=T4_FALLBACK_MODEL_ID,
        fallback_env="AR_EXTRACT_T4_MODEL_ID",
        max_model_len_cap=max_model_len_cap)


def check_t4_gpu(name: str, major: int, minor: int) -> tuple[bool, str]:
    """T4 profile precondition: a Tesla T4 (sm75) and nothing else. The
    notebook prints name/capability/free memory first, then aborts via
    this check (dtype/serving assumptions above hold only there)."""
    label = str(name or "")
    if "t4" not in label.lower():
        return False, f"profile t4 requires a T4 GPU, got {label!r}; pick the T4 runtime or set PROFILE=\"a100\""
    if (int(major), int(minor)) != (7, 5):
        return False, f"profile t4 requires sm75, got sm{int(major)}{int(minor)} ({label}); pick the T4 runtime or set PROFILE=\"a100\""
    return True, f"{label} sm{major}{minor} ok for profile t4"


def chunk_selected_pages(pages: dict[int, str], selected: list[int],
                         max_chars: int) -> list[list[int]]:
    """Split ordered selected pages into request groups whose summed page
    text stays within ``max_chars`` (page markers added later by
    build_chunk). A single page larger than the cap forms its own group
    (build_chunk windows it). Order and coverage are preserved, so chunked
    T4 reads deliver exactly the pages the selector chose."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    groups: list[list[int]] = []
    cur: list[int] = []
    cur_chars = 0
    for p in selected:
        n = len(str(pages.get(p) or ""))
        if cur and cur_chars + n > max_chars:
            groups.append(cur)
            cur, cur_chars = [], 0
        cur.append(int(p))
        cur_chars += n
    if cur:
        groups.append(cur)
    return groups


def estimate_t4_units(documents: int, avg_prompt_chars: float,
                      avg_completion_chars: float, *,
                      units_per_hour: float = T4_UNITS_PER_HOUR_EST) -> dict:
    """T4 wall-time/units estimate (labelled planning estimate): the A100
    estimator at T4 token rates. ``avg_prompt_chars`` should include the
    repeated head per chunk request; prefix caching reuses it, so this
    stays conservative. Adds ``est_docs_per_hour``."""
    est = estimate_units(documents, avg_prompt_chars, avg_completion_chars,
                         prompt_tokens_s=T4_PROMPT_TOKENS_S * T4_DERATE,
                         decode_tokens_s=T4_DECODE_TOKENS_S * T4_DERATE,
                         units_per_hour=units_per_hour)
    est["est_docs_per_hour"] = (round(documents / (est["est_minutes"] / 60.0), 1)
                                if est["est_minutes"] else 0.0)
    est["profile"] = "t4"
    est["note"] = "estimate; replace with trial-measured chars/sec and the unit meter"
    return est


def write_heartbeat(path: str | Path, **fields: Any) -> dict:
    """Progress heartbeat for the background T4 runner: JSON written
    atomically (tmp + replace) so a driver polling Drive never reads a
    torn file. Returns the dict written (plus ``updated_at``)."""
    state = dict(fields)
    state["updated_at"] = _utc_now_iso()
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, out)
    return state


def stop_requested(stop_path: str | Path) -> bool:
    """True when the driver has dropped the stop file for the T4 runner."""
    return Path(stop_path).is_file()


# --------------------------------------------------------------------------- #
# L4 queue-job profile (T-313, 10 Dec 2026): the same second-reader machinery
# as T4 over the Drive job queue. An L4 (sm89, ~23 GB) usually already runs
# the OCR worker (~7 GB on the card), so the vLLM budget keeps a 7 GiB OCR
# reserve: budget = min(free - 0.5 GiB safety, total - 7 GiB reserve) with
# NO hard cap like the T4's 13.5 GB. Same model and measured weights/KV
# arithmetic as T4 (14B-AWQ entry = 9.44 GiB measured weights + 0.69 GiB
# residual runtime, activation reserve separate; 163,840 B/token
# float16 KV) - the L4 simply funds a larger pool.
# Serving length is capped to the funded pool and the per-request chunk
# shrunk to fit, exactly as T4; below the minimum viable config the plan
# refuses. Ember stays the main reader; L4 is a second reader (no
# read_gate entry), reading the SAME selected pages chunked.
# --------------------------------------------------------------------------- #

L4_READER = "ar-extract-vllm-l4"
L4_READ_GATEWAY = "colab-l4"
L4_READ_HARNESS = "reality_engine/colab/jobs/ar_extract_l4.py (vLLM offline LLM.chat, Drive queue job)"
L4_MODEL_ID = "Qwen/Qwen3-14B-AWQ"
L4_FALLBACK_MODEL_ID = "Qwen/Qwen3-8B-AWQ"
L4_DTYPE = "half"  # brief-mandated; matches the T4 serving config
L4_KV_CACHE_DTYPE = "float16"  # vLLM 0.35 spelling; "fp16" is rejected at load
L4_MAX_MODEL_LEN = 32768  # serving ceiling; l4_memory_plan caps per free memory
L4_MAX_TOKENS = MAX_TOKENS
L4_MAX_NUM_SEQS = 4
L4_MAX_REQUEST_CHARS = 40000  # ceiling; the plan shrinks it to fit the cap
L4_OCR_RESERVE_BYTES = 7 * 1024 ** 3  # ~7 GB stays free for the OCR process
L4_SAFETY_BYTES = 512 * 1024 * 1024
L4_ACTIVATION_GRAPH_BYTES = 2 * 1024 ** 3  # measured 1.6 GiB + margin (see T4_ACTIVATION_GRAPH_BYTES)


def effective_l4_model_id() -> str:
    """L4 model that will serve (env AR_EXTRACT_L4_MODEL_ID wins)."""
    return (os.environ.get("AR_EXTRACT_L4_MODEL_ID") or L4_MODEL_ID).strip()


def l4_memory_plan(total_bytes: int, free_bytes: int,
                   model_id: str | None = None,
                   max_model_len_cap: int | None = None) -> dict:
    """Pure L4 memory arithmetic (no torch), via the shared ``_memory_plan``:
    budget from FREE memory with total-7 GiB as the cap (no hard byte cap),
    minus weights and the activation reserve; funded KV = 0.9x raw pool
    rounded down to 256 (KV margin fix);
    ``max_model_len = min(L4_MAX_MODEL_LEN, kv_pool_tokens[, cap])``, chunk
    shrunk to fit with the completion budget reserved, honest refusal
    below the minimum viable config. ``gpu_memory_utilization`` is the
    value to pass to vLLM (fraction of TOTAL); len/chunk are valid only
    when ``ok``."""
    return _memory_plan(
        total_bytes, free_bytes, model=model_id or effective_l4_model_id(),
        weights_map=T4_WEIGHTS_EST_BYTES, kv_map=T4_KV_BYTES_PER_TOKEN,
        cap_bytes=None, reserve_bytes=L4_OCR_RESERVE_BYTES,
        safety_bytes=L4_SAFETY_BYTES, activation_bytes=L4_ACTIVATION_GRAPH_BYTES,
        ceiling_len=L4_MAX_MODEL_LEN,
        max_tokens=L4_MAX_TOKENS, max_chunk_chars=L4_MAX_REQUEST_CHARS,
        min_chunk_chars=T4_MIN_CHUNK_CHARS,
        chars_per_token=T4_CHARS_PER_TOKEN, head_chars=len(USER_TEMPLATE_HEAD),
        fallback_model=L4_FALLBACK_MODEL_ID,
        fallback_env="AR_EXTRACT_L4_MODEL_ID",
        max_model_len_cap=max_model_len_cap)


def check_l4_gpu(name: str, major: int, minor: int) -> tuple[bool, str]:
    """L4 profile precondition: an NVIDIA L4 (sm89) and nothing else. The
    job prints name/capability/free memory first, then aborts via this
    check (the funded-memory assumptions above hold only there)."""
    label = str(name or "")
    if "l4" not in label.lower():
        return False, f"profile l4 requires an L4 GPU, got {label!r}; pick the L4 runtime"
    if (int(major), int(minor)) != (8, 9):
        return False, f"profile l4 requires sm89, got sm{int(major)}{int(minor)} ({label}); pick the L4 runtime"
    return True, f"{label} sm{major}{minor} ok for profile l4"


# --------------------------------------------------------------------------- #
# Bonsai profile (T-313, 10 Dec 2026): Ternary Bonsai 2.5 27B (PrismML,
# Qwen3.8-27B base, ternary ~1.76 bit, Apache-2.0) served by STOCK
# llama.cpp (llama-server, OpenAI-compatible endpoint) on the same L4
# card as a second reader beside Qwen3-14B-AWQ (``--model bonsai`` in
# ``reality_engine/colab/jobs/ar_extract_l4.py``). Only the Q2_0 GGUF
# (~5.9 GB) runs on stock llama.cpp >= b11556; the smaller quants need
# PrismML's fork and are deliberately not used. Vendor coding/agentic
# benchmarks are unverified: the same-5-docs smoke + the non-author
# grade decide. Same prompt/selector/chunking as qwen14b; the serving
# difference (slots x per-slot context) changes the fingerprint, so a
# grade for one model never counts for the other. Ember stays the main
# reader; Bonsai is a second reader (no read_gate entry). Pure helpers
# only here (no torch, no server, no network): the download, build and
# process lifecycle live in the queue job.
# --------------------------------------------------------------------------- #

BONSAI_REPO_ID = "prism-ml/Ternary-Bonsai-27B-gguf"
BONSAI_QUANT = "Q2_0"
BONSAI_MODEL_ID = f"{BONSAI_REPO_ID}:{BONSAI_QUANT}"  # provenance model string
BONSAI_READER = "ar-extract-bonsai-l4"
BONSAI_READ_GATEWAY = "llama.cpp"
BONSAI_LLAMA_CPP_TAG = "b11556"  # pinned stock release; Q2_0 needs >= b11556
BONSAI_READ_HARNESS = (f"reality_engine/colab/jobs/ar_extract_l4.py --model bonsai "
                       f"(llama-server {BONSAI_LLAMA_CPP_TAG}, OpenAI-compatible "
                       f"/v1/chat/completions, Drive queue job)")
BONSAI_GGUF_EST_BYTES = 5_900_000_000  # Q2_0 file size estimate (brief: ~5.9 GB)
# + ~1 GB compute buffers / graph overhead (estimate; the funded plan
# refuses when free memory cannot cover it plus the OCR reserve).
BONSAI_WEIGHTS_EST_BYTES = BONSAI_GGUF_EST_BYTES + 1_000_000_000
# fp16 KV estimate from the sibling 27B/32B Qwen shape: 64 layers x 8 KV
# heads x 128 head dim x 2 (K+V) x 2 B = 262,144 B/token. llama.cpp
# allocates KV from the GGUF metadata at load; the plan stays
# conservative and the server start refuses honestly when it cannot fit.
BONSAI_KV_BYTES_PER_TOKEN = 64 * 8 * 128 * 2 * 2
BONSAI_MAX_SLOT_CTX = 32768  # per-slot serving ceiling
BONSAI_MAX_TOKENS = MAX_TOKENS
BONSAI_MAX_REQUEST_CHARS = 40000  # ceiling; the plan shrinks it to fit the slot
BONSAI_MAX_SLOTS = 4
BONSAI_CTX_ROUND = 1024


def _ceil_multiple(value: int, multiple: int) -> int:
    return -(-int(value) // int(multiple)) * int(multiple)


def bonsai_memory_plan(total_bytes: int, free_bytes: int, *,
                       max_slots: int = BONSAI_MAX_SLOTS) -> dict:
    """Pure Bonsai slot/KV arithmetic (no torch, no server): the same
    funded budget as L4 (``free - 0.5 GiB`` capped at ``total - 7 GiB``
    OCR reserve) funds GGUF weights plus llama-server KV for
    ``slots`` parallel sequences. The desired per-slot context funds
    head + a full ``BONSAI_MAX_REQUEST_CHARS`` chunk + the completion
    budget (rounded up to 1,024); ``slots`` is how many such slots the
    funded KV pool holds (at most ``max_slots``). When not even one
    desired slot fits, a single slot takes the whole funded context
    and the chunk shrinks to fit; below the minimum viable slot
    (completion + head + ``T4_MIN_CHUNK_CHARS`` of chunk) the plan
    refuses honestly. ``total_ctx`` (``slots x per_slot_ctx``) is the
    ``--ctx-size`` total to pass to llama-server; len/chunk/slots are
    valid only when ``ok``."""
    import math

    if int(max_slots) < 1:
        raise ValueError("max_slots must be at least 1")
    total = int(total_bytes)
    free = int(free_bytes)
    budget = max(min(free - L4_SAFETY_BYTES,
                     total - L4_OCR_RESERVE_BYTES), 0)
    kv_bytes = budget - BONSAI_WEIGHTS_EST_BYTES
    pool_tokens = kv_bytes // BONSAI_KV_BYTES_PER_TOKEN if kv_bytes > 0 else 0
    pool_tokens = min(pool_tokens, int(max_slots) * BONSAI_MAX_SLOT_CTX)
    head_tokens = math.ceil(len(USER_TEMPLATE_HEAD) / T4_CHARS_PER_TOKEN)
    desired_slot = _ceil_multiple(
        head_tokens + BONSAI_MAX_TOKENS
        + math.ceil(BONSAI_MAX_REQUEST_CHARS / T4_CHARS_PER_TOKEN),
        BONSAI_CTX_ROUND)
    min_slot = _ceil_multiple(
        BONSAI_MAX_TOKENS + head_tokens
        + math.ceil(T4_MIN_CHUNK_CHARS / T4_CHARS_PER_TOKEN),
        BONSAI_CTX_ROUND)
    slots = min(int(max_slots), pool_tokens // desired_slot)
    if slots >= 1:
        per_slot = desired_slot
    elif pool_tokens >= min_slot:
        slots = 1
        per_slot = (pool_tokens // BONSAI_CTX_ROUND) * BONSAI_CTX_ROUND
    else:
        slots, per_slot = 0, 0
    chunk_chars = 0
    if per_slot:
        chunk_chars = int((per_slot - BONSAI_MAX_TOKENS) * T4_CHARS_PER_TOKEN
                          - len(USER_TEMPLATE_HEAD))
        chunk_chars = min(chunk_chars, BONSAI_MAX_REQUEST_CHARS)
    ok = bool(per_slot >= min_slot and chunk_chars >= T4_MIN_CHUNK_CHARS)
    reason = ""
    if not ok:
        reason = (f"free {free / 1e9:.2f} GB cannot fund Bonsai Q2_0 "
                  f"(est. weights {BONSAI_WEIGHTS_EST_BYTES / 1e9:.1f} GB, "
                  f"budget {budget / 1e9:.2f} GB leaves a KV pool of "
                  f"{pool_tokens} tokens; minimum viable slot needs "
                  f"{min_slot} tokens: {BONSAI_MAX_TOKENS} completion + "
                  f"{head_tokens} head + {T4_MIN_CHUNK_CHARS} chars of "
                  f"chunk); free the OCR process (~7 GB), then retry")
    return {
        "model_id": BONSAI_MODEL_ID, "quant": BONSAI_QUANT,
        "llama_cpp_tag": BONSAI_LLAMA_CPP_TAG, "ok": ok, "reason": reason,
        "total_bytes": total, "free_bytes": free,
        "weights_est_bytes": int(BONSAI_WEIGHTS_EST_BYTES),
        "budget_bytes": int(budget),
        "kv_est_bytes": int(max(kv_bytes, 0)) if ok else 0,
        "kv_bytes_per_token": int(BONSAI_KV_BYTES_PER_TOKEN),
        "kv_pool_tokens": int(pool_tokens),
        "slots": int(slots) if ok else 0,
        "per_slot_ctx": int(per_slot) if ok else 0,
        "total_ctx": int(slots * per_slot) if ok else 0,
        "desired_slot_ctx": int(desired_slot),
        "min_slot_ctx": int(min_slot),
        "max_request_chars": int(chunk_chars) if ok else 0,
    }


def bonsai_server_command(binary, model_path, *, total_ctx: int, slots: int,
                          host: str = "127.0.0.1", port: int = 18080,
                          gpu_layers: int = 999) -> list[str]:
    """Stock llama-server argv (pure): all layers on the GPU, ``slots``
    parallel sequences, loopback only. In llama-server ``--ctx-size``
    is the TOTAL context across slots (each slot gets
    ``total_ctx / slots``), so callers pass the plan's allocated
    ``total_ctx`` together with its ``slots``. Temperature/max_tokens
    ride per-request on the OpenAI-compatible endpoint, not the CLI."""
    if int(slots) < 1:
        raise ValueError("slots must be at least 1")
    if int(total_ctx) < 1:
        raise ValueError("total_ctx must be at least 1")
    return [str(binary), "--model", str(model_path),
            "--host", str(host), "--port", str(int(port)),
            "--ctx-size", str(int(total_ctx)),
            "--parallel", str(int(slots)),
            "--gpu-layers", str(int(gpu_layers)),
            "--alias", BONSAI_MODEL_ID]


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
    pdf_url TEXT, priority INTEGER,
    statement TEXT, period_end_date TEXT, period_end_date_reason TEXT,
    fiscal_year_end TEXT, restated TEXT, table_or_text TEXT, value_inr REAL,
    extract_run_id TEXT,
    run_id TEXT NOT NULL, src_doc TEXT NOT NULL, src_row TEXT NOT NULL
)"""

_CREATE_CONTEXT = """CREATE TABLE atom_context (
    isin TEXT NOT NULL, symbol TEXT, doc_id TEXT NOT NULL, known_at TEXT,
    published_date TEXT, published_at TEXT,
    sector_own TEXT, sector_bse_coarse TEXT, basic_industry_bse TEXT,
    sector_source TEXT,
    close_on_known_at REAL, close_date_used TEXT,
    close_prev_trading_day REAL, close_prev_date TEXT,
    market_cap_inr_cr_at_known_at REAL, price_source TEXT,
    adv60_shares REAL, adv60_window_start TEXT, adv60_window_end TEXT,
    index_membership_at_known_at TEXT, index_source TEXT,
    fiscal_year_end_date TEXT, days_fye_to_publication INTEGER,
    filing_late_flag TEXT, context_asof_max_date TEXT,
    delisted_after_known_at TEXT, delisted_after_known_at_source TEXT,
    delisted_after_known_at_uses_future TEXT
)"""

_CREATE_ATOMS = """CREATE TABLE atoms (
    doc_id TEXT NOT NULL, page INTEGER NOT NULL, measure TEXT NOT NULL,
    basis TEXT, period_kind TEXT, segment TEXT, entity_scope TEXT,
    isin TEXT, symbol TEXT, printed_label TEXT,
    value REAL, value_text TEXT, unit TEXT,
    value_a REAL, value_b REAL, value_text_a TEXT, value_text_b TEXT,
    unit_a TEXT, unit_b TEXT,
    reader_count INTEGER, readers_agree TEXT, agreement TEXT,
    confidence REAL, self_confidence_a TEXT, self_confidence_b TEXT,
    check_flags TEXT, readers TEXT
)"""

_CREATE_REVIEW = """CREATE TABLE review_queue (
    doc_id TEXT NOT NULL, page INTEGER, measure TEXT, basis TEXT,
    period_kind TEXT, segment TEXT, entity_scope TEXT, reason TEXT,
    value_a REAL, value_b REAL, value_text_a TEXT, value_text_b TEXT
)"""

_CREATE_OUTCOMES = """CREATE TABLE doc_outcomes (
    doc_id TEXT NOT NULL, scripcode TEXT, year TEXT, isin TEXT, symbol TEXT,
    priority INTEGER, outcome TEXT, rows_extracted INTEGER, rows_dropped INTEGER,
    drop_reasons TEXT, pages_total INTEGER, pages_selected INTEGER,
    prompt_chars INTEGER, completion_chars INTEGER, arithmetic_flags INTEGER,
    extract_run_id TEXT, extracted_at TEXT, model_name TEXT, model_version TEXT,
    prompt_version TEXT, prompt_fp TEXT, notebook_version TEXT, error TEXT,
    atoms_salvaged INTEGER, atoms_dropped_parse INTEGER,
    completion_tokens INTEGER, chunk_details TEXT,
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


def fetch_atom_context_lookups(snapshot_path: str | Path, shard_paths: Iterable[Path]):
    """Real lookups from a truth snapshot (read-only DuckDB): prices from
    ``px_daily`` (isin, date<=known_at handled by the builder), PIT sector
    from ``company_industry`` (sector_ours = decision-8 own label, bse_sector,
    basic_industry; effective_from/to or known_at window), index membership
    from ``index_membership_pit`` ONLY where the row is genuinely PIT for the
    doc date (current-only rows stamp "" honestly), delisted flag (callable,
    uses_future) from ``security_master_clean`` last_trade/status. Missing
    snapshot/tables -> empty lookups, never invented values. Market cap is
    left empty here (px_daily has no shares column); the builder accepts an
    mcap 4th tuple element when a caller supplies shares."""
    import duckdb
    rows = _read_shard_rows([Path(p) for p in shard_paths])
    docs: dict[str, dict] = {}
    for r in rows:
        did = str(r.get("doc_id") or "")
        docs.setdefault(did, {"isin": str(r.get("isin") or "")})
    isins = sorted({d["isin"] for d in docs.values() if d["isin"]})
    price_lookup: dict[str, list] = {}
    sector_rows: dict[str, list] = {}
    index_rows: dict[str, list] = {}
    delisted_rows: dict[str, tuple] = {}
    if not isins or not Path(snapshot_path).is_file():
        return price_lookup, sector_rows, index_rows, delisted_rows
    con = duckdb.connect(str(snapshot_path), read_only=True)
    try:
        ph = ",".join("?" * len(isins))
        for isin, dt, close, vol in con.execute(
                f"SELECT isin, date, close, volume FROM px_daily WHERE isin IN ({ph}) ORDER BY isin, date",
                isins).fetchall():
            price_lookup.setdefault(str(isin), []).append(
                (str(dt)[:10], close, vol, None))
        for row in con.execute(
                f"SELECT isin, sector_ours, bse_sector, basic_industry, effective_from, effective_to, known_at "
                f"FROM company_industry WHERE isin IN ({ph})", isins).fetchall():
            sector_rows.setdefault(str(row[0]), []).append(row[1:])
        try:
            for row in con.execute(
                    f"SELECT isin, index_name, effective_from, effective_to, pit_guard, source "
                    f"FROM index_membership_pit WHERE isin IN ({ph})", isins).fetchall():
                index_rows.setdefault(str(row[0]), []).append(row[1:])
        except Exception:  # noqa: BLE001 - table optional in older snapshots
            index_rows = {}
        for isin, status, last_trade in con.execute(
                f"SELECT isin, bse_status, last_trade FROM security_master_clean WHERE isin IN ({ph})",
                isins).fetchall():
            delisted_rows[str(isin)] = (str(status or ""), str(last_trade or "")[:10])
    finally:
        con.close()
    src = f"truth snapshot {Path(snapshot_path).name}: px_daily/company_industry/index_membership_pit/security_master_clean"

    def sector_lookup(isin: str, known_at: str) -> dict:
        best = None
        for r in sector_rows.get(isin, []):
            own, bse, basic, eff_from, eff_to, k_at = r
            frm = str(eff_from or k_at or "")[:10]
            to = str(eff_to or "")[:10]
            if frm and known_at and frm > known_at:
                continue
            if to and known_at and to < known_at:
                continue
            best = r
        if best is None:
            return {"sector_own": "", "sector_bse_coarse": "", "basic_industry_bse": "",
                    "sector_source": src, "price_source": src}
        return {"sector_own": str(best[0] or ""), "sector_bse_coarse": str(best[1] or ""),
                "basic_industry_bse": str(best[2] or ""), "sector_source": src, "price_source": src}

    def index_lookup(isin: str, known_at: str) -> dict:
        names = []
        source = ""
        for r in index_rows.get(isin, []):
            name, eff_from, eff_to, guard, s = r
            if "current_only" in str(guard or ""):
                continue  # not PIT-historical: stamp nothing (honest gap)
            frm = str(eff_from or "")[:10]; to = str(eff_to or "")[:10]
            if frm and known_at and frm > known_at: continue
            if to and known_at and to < known_at: continue
            names.append(str(name)); source = str(s or src)
        return {"membership": ",".join(sorted(names)), "source": source or src}

    def delisted_lookup(isin: str, known_at: str) -> tuple:
        status, last_trade = delisted_rows.get(isin, ("", ""))
        if last_trade and known_at and last_trade > known_at and "delist" in status.lower():
            return "1", f"security_master_clean last_trade={last_trade} status={status} ({src})"
        return "", ""

    return price_lookup, sector_lookup, index_lookup, delisted_lookup


def atom_context_rows_from_shards(shard_paths: Iterable[Path], *, price_lookup: dict | None = None,
                                  sector_lookup: dict | None = None, index_lookup: dict | None = None,
                                  delisted_lookup: dict | None = None) -> list[dict]:
    """Loader wiring for --atom-context: unique docs from the shards, fiscal
    year-end = max current-period period_end_date per doc, then the pure
    builder. Empty lookups yield honest empty context columns (source named
    in the contract), never invented values."""
    rows = _read_shard_rows([Path(p) for p in shard_paths])
    docs: dict[str, dict] = {}
    fye: dict[str, str] = {}
    for r in rows:
        did = str(r.get("doc_id") or "")
        docs.setdefault(did, {"doc_id": did, "isin": r.get("isin") or "",
                              "symbol": r.get("symbol") or "",
                              "published_date": r.get("published_date") or "",
                              "published_at": r.get("published_at") or ""})
        ped = str(r.get("period_end_date") or "")
        if ped and str(r.get("period_kind") or "").startswith("current"):
            if ped > fye.get(did, ""):
                fye[did] = ped
    return build_atom_context_rows(docs.values(), price_lookup=price_lookup or {},
                                   sector_lookup=sector_lookup or {},
                                   index_lookup=index_lookup,
                                   delisted_lookup=delisted_lookup,
                                   fiscal_year_end_by_doc=fye)


def build_extract_store(out: str | Path, shard_paths: Iterable[Path],
                        manifest_paths: Iterable[Path] = (), *,
                        run: BuildRun | None = None, notes: str = "",
                        second_reader_shard_paths: Iterable[Path] = (),
                        atom_context_rows: Iterable[dict] | None = None) -> dict:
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
    rows_a = _read_shard_rows(shard_paths)
    second_reader_shard_paths = [Path(p) for p in (second_reader_shard_paths or [])]
    rows_b = _read_shard_rows(second_reader_shard_paths) if second_reader_shard_paths else []
    raw_rows = rows_a + rows_b
    # Sort by the main index key, then dedupe identical extraction keys.
    raw_rows.sort(key=lambda r: (str(r.get("isin") or ""), str(r.get("doc_id") or ""),
                                 int(r.get("page") or 0), str(r.get("measure") or ""),
                                 str(r.get("basis") or ""), str(r.get("period_kind") or ""),
                                 str(r.get("segment") or "")))
    if "restated" not in (raw_rows[0] if raw_rows else {}):
        for _r in raw_rows:
            _r.setdefault("restated", "")
    stats = {"rows": 0, "duplicates_dropped": 0, "outcomes": 0, "restated": 0}
    stats["restated"] = apply_restated_flags(raw_rows, raw_rows)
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
        db.execute(_CREATE_CONTEXT)
        db.execute(_CREATE_ATOMS)
        db.execute(_CREATE_REVIEW)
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
                   str(r.get("entity_scope") or ""), str(r.get("value_text") or ""),
                   str(r.get("read_model") or ""), str(r.get("prompt_fp") or ""))
            if key in seen:
                stats["duplicates_dropped"] += 1
                continue
            seen.add(key)
            reason = str(r.get("status_reason") or "")
            if "_read_unverified" not in reason:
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
                elif c in ("value", "value_inr"):
                    v = r.get(c)
                    values.append(None if v is None else float(v))
                else:
                    v = r.get(c)
                    values.append("" if v is None else str(v))
            batch.append(tuple(values))
            if len(batch) >= _BATCH_ROWS:
                flush()
        flush()
        # Script-stamped atom_context (never model-read) when supplied.
        ctx_rows = list(atom_context_rows) if atom_context_rows is not None else []
        if ctx_rows:
            db.executemany(
                f"INSERT INTO atom_context ({', '.join(CONTEXT_COLUMNS)}) VALUES ({', '.join('?' * len(CONTEXT_COLUMNS))})",
                [tuple((None if r.get(c) in (None, "") and c in ("close_on_known_at", "close_prev_trading_day", "market_cap_inr_cr_at_known_at", "adv60_shares") else r.get(c, "")) for c in CONTEXT_COLUMNS) for r in ctx_rows])
            db.commit()
        stats["atom_context"] = len(ctx_rows)
        # Two-reader atoms + review queue (both raw reads stay in extracted_rows).
        stats["atoms"] = 0
        stats["review_queue"] = 0
        if rows_b:
            atoms, queue = merge_two_readers(rows_a, rows_b)
            acols = ("doc_id", "page", "measure", "basis", "period_kind", "segment",
                     "entity_scope", "isin", "symbol", "printed_label", "value",
                     "value_text", "unit", "value_a", "value_b", "value_text_a",
                     "value_text_b", "unit_a", "unit_b", "reader_count",
                     "readers_agree", "agreement", "confidence",
                     "self_confidence_a", "self_confidence_b", "check_flags", "readers")
            db.executemany(
                f"INSERT INTO atoms ({', '.join(acols)}) VALUES ({', '.join('?' * len(acols))})",
                [tuple(r.get(c) for c in acols) for r in atoms])
            qcols = ("doc_id", "page", "measure", "basis", "period_kind", "segment",
                     "entity_scope", "reason", "value_a", "value_b", "value_text_a", "value_text_b")
            db.executemany(
                f"INSERT INTO review_queue ({', '.join(qcols)}) VALUES ({', '.join('?' * len(qcols))})",
                [tuple(r.get(c) for c in qcols) for r in queue])
            db.commit()
            stats["atoms"], stats["review_queue"] = len(atoms), len(queue)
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
                                   "completion_chars", "arithmetic_flags",
                                   "atoms_salvaged", "atoms_dropped_parse",
                                   "completion_tokens"):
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
        db.execute("CREATE INDEX idx_context_isin ON atom_context (isin, known_at)")
        db.execute("CREATE INDEX idx_atoms_doc ON atoms (doc_id, page, measure)")
        db.execute("CREATE INDEX idx_atoms_agree ON atoms (agreement)")
        db.execute("CREATE INDEX idx_review_doc ON review_queue (doc_id)")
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
    ap.add_argument("--second-reader-dir", default="",
                    help="folder of second-reader (Ember) extraction shards; loader writes atoms + review_queue")
    ap.add_argument("--atom-context", action="store_true",
                    help="stamp script atom_context rows from --truth-snapshot PIT tables")
    ap.add_argument("--truth-snapshot", default="D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb",
                    help="truth DuckDB snapshot for atom_context lookups (px_daily, company_industry, ...)")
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
        second_shards = discover_shards(args.second_reader_dir)[0] if args.second_reader_dir else []
        ctx_rows = None
        if args.atom_context:
            try:
                _pl, _sl, _il, _dl = fetch_atom_context_lookups(args.truth_snapshot, shards)
            except Exception:  # noqa: BLE001 - honest empty lookups, named in contract
                _pl, _sl, _il, _dl = {}, {}, {}, {}
            ctx_rows = atom_context_rows_from_shards(shards, price_lookup=_pl,
                                                     sector_lookup=_sl, index_lookup=_il,
                                                     delisted_lookup=_dl)
        stats = build_extract_store(out, shards, manifests,
                                    second_reader_shard_paths=second_shards,
                                    atom_context_rows=ctx_rows)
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
