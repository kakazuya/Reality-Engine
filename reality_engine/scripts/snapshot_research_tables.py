"""Research tables for the nightly DuckDB analysis snapshot (PIPELINE_TODO Q2, 2026-10-19).

build_truth_snapshot.py builds the price layer (identity, adjusted / total-return prices); this module adds every other
store to the same file, read-only from SQLite:

  reference   security_master, symbol_isin_history
  results     results_filings (+ trading_isin from filings_isin), results_facts (long), results_key (current quarter
              pivot of common concepts; consolidated and standalone kept apart)
  AR          ar_docs, ar_facts
  decks       deck_sources, deck_pages, deck_facts (facts + isin / known_at of their page), deck_chart_trends
  concalls    cc_docs (no raw JSON), cc_items, cc_item_checks
  telegram    tg_orders, tg_order_schedule, tg_pead_signals, tg_company_mentions
  events      bse_ann (market-wide BSE announcements), corporate_actions
  ownership   nse_insider, nse_sast, nse_pit_filings, bse_insider, nse_deals, bse_deals, nse_short
  flows       fii_dii_cash, nsdl_fpi_daily
  policy      policy_events, pib_releases (metadata only)
  events      one row per company event across all stores (isin, known_at_utc, kind, source_ref, summary)
  identity    isin_entity (every ISIN of a priced company -> entity_id, so old and new ISINs match one company)

Point in time: every table with a time it became public gets
  known_at_src        the original string, unchanged
  known_at_utc        TIMESTAMP in UTC
  known_at_precision  'second' / 'minute' / 'day' / 'unknown'
Source conventions (checked 2026-10-19): exchange / PIB / AR / deck / concall / results times are naive IST;
tg_orders.known_at and tg_*.post_ts_utc are UTC. A date-only value is taken as known at the END of that day IST
(23:59:59 IST = 18:29:59 UTC), so it can never leak into the same day's trading. NSDL FPI daily is published the next
business day: its known_at is date + 1 day end (an upper bound, conservative).

pit_report: per table, rows, source rows just before / after the copy (count_ok: snapshot within them), rows with
a source time, and rows whose source time did not parse (must be 0).
"""
import time
from pathlib import Path

import duckdb

from reality_engine.db.duck_sqlite import SqliteSources
from reality_engine.identity import CURRENT_ISIN_SQL, EQUITY_ISIN_RE

DATA = Path(__file__).resolve().parents[1] / "data"
ROOT = DATA.parents[1]
# BSE announcements: analysis/ where it exists, else data/ (user5 holds only data/bse_announcements.db).
ANN_DB = ROOT / "analysis" / "bse_announcements.db"
if not ANN_DB.exists():
    ANN_DB = DATA / "bse_announcements.db"
SOURCES = {
    "ei": DATA / "equity_intelligence.db",
    "rx": DATA / "results_xbrl.db",
    "ar": DATA / "ar_facts.db",
    "dk": DATA / "deck_figures.db",
    "cc": DATA / "concall_facts.db",
    "an": ANN_DB,
}


def sources_for(source_db: Path | None) -> dict:
    """SOURCES, or the same stores laid out around another checkout's equity_intelligence.db."""
    if source_db is None:
        return SOURCES
    data = Path(source_db).resolve().parent
    out = {alias: data / path.name for alias, path in SOURCES.items()}
    out["ei"] = Path(source_db).resolve()
    analysis = data.parents[1] / "analysis" / SOURCES["an"].name
    if analysis.is_file() or not out["an"].is_file():
        out["an"] = analysis
    return out


# Concepts pivoted into results_key (raw XBRL names; the metric ontology is Phase C).
KEY_CONCEPTS = ["RevenueFromOperations", "Income", "OtherIncome", "Expenses", "CostOfMaterialsConsumed",
                "EmployeeBenefitExpense", "FinanceCosts", "DepreciationDepletionAndAmortisationExpense",
                "ProfitBeforeExceptionalItemsAndTax", "ExceptionalItemsBeforeTax", "ProfitBeforeTax", "TaxExpense",
                "ProfitLossForPeriod", "ProfitOrLossAttributableToOwnersOfParent",
                "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                "PaidUpValueOfEquityShareCapital", "FaceValueOfEquityShareCapital",
                "InterestEarned", "InterestExpended", "OperatingProfitBeforeProvisionAndContingencies",
                "ProvisionsOtherThanTaxAndContingencies", "GrossNonPerformingAssets", "NetNonPerformingAssets",
                "PercentageOfGrossNpa", "PercentageOfNpa"]

ANN_COLS = ["NEWSID", "SCRIP_CD", "ATTACHMENTNAME", "NEWSSUB", "HEADLINE", "CATEGORYNAME", "SUBCATNAME", "NEWS_DT",
            "DT_TM", "News_submission_dt", "DissemDT", "QUARTER_ID", "Fld_Attachsize", "ANNOUNCEMENT_TYPE", "symbol"]

MACROS = [
    # F22: canonical unit / basis / period normalization for AR and deck facts (mirrors
    # silo_fundamentals.unit_norm_py; keep the two in step).
    """CREATE OR REPLACE MACRO unit_norm(u) AS CASE
         WHEN u IS NULL OR trim(CAST(u AS VARCHAR)) IN ('', '-') THEN NULL
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%crore%' OR regexp_matches(lower(CAST(u AS VARCHAR)), '\\bcrs?\\b') THEN 'crore'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%lakh%' OR regexp_matches(lower(CAST(u AS VARCHAR)), '\\blacs?\\b') THEN 'lakh'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%million%' OR regexp_matches(lower(CAST(u AS VARCHAR)), '\\b(mn|mln|mio|mm)\\b') THEN 'million'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%billion%' OR regexp_matches(lower(CAST(u AS VARCHAR)), '\\bbn\\b') THEN 'billion'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%thousand%' OR CAST(u AS VARCHAR) LIKE '%000%' THEN 'thousand'
         WHEN CAST(u AS VARCHAR) LIKE '%\\%%' THEN 'percent'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%share%' THEN 'shares'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%pure%' THEN 'pure'
         WHEN lower(CAST(u AS VARCHAR)) LIKE '%rs%' OR lower(CAST(u AS VARCHAR)) LIKE '%inr%' OR lower(CAST(u AS VARCHAR)) LIKE '%rupee%' THEN 'INR'
         ELSE 'other' END""",
    """CREATE OR REPLACE MACRO scale_mult(u) AS CASE unit_norm(u)
         WHEN 'crore' THEN 1e7 WHEN 'lakh' THEN 1e5 WHEN 'million' THEN 1e6 WHEN 'billion' THEN 1e9
         WHEN 'thousand' THEN 1e3 WHEN 'INR' THEN 1.0 ELSE NULL END""",
    """CREATE OR REPLACE MACRO basis_norm(b) AS CASE
         WHEN b IS NULL THEN NULL
         WHEN lower(trim(CAST(b AS VARCHAR))) LIKE 'consolida%' THEN 'consolidated'
         WHEN lower(trim(CAST(b AS VARCHAR))) LIKE 'standalone%' THEN 'standalone'
         WHEN trim(CAST(b AS VARCHAR)) IN ('', '-') THEN 'standalone'
         ELSE 'other' END""",
    """CREATE OR REPLACE MACRO period_norm(p) AS CASE
         WHEN p IS NULL OR trim(CAST(p AS VARCHAR)) = '' THEN NULL
         WHEN regexp_extract(trim(CAST(p AS VARCHAR)), '\\d{4}\\s*[-–/]\\s*\\d{2,4}') <> ''
              THEN regexp_extract(trim(CAST(p AS VARCHAR)), '\\d{4}\\s*[-–/]\\s*\\d{2,4}')
         WHEN regexp_extract(trim(CAST(p AS VARCHAR)), '\\d{2}\\s*[-–/]\\s*\\d{4}') <> ''
              THEN regexp_extract(trim(CAST(p AS VARCHAR)), '\\d{2}\\s*[-–/]\\s*\\d{4}')
         WHEN regexp_matches(trim(CAST(p AS VARCHAR)), '(?i)fy\\s*''?\\s*(20)?\\d{2,4}')
              THEN upper(regexp_extract(trim(CAST(p AS VARCHAR)), '(?i)fy\\s*''?\\s*(20)?\\d{2,4}'))
         ELSE trim(CAST(p AS VARCHAR)) END""",
    # F17: XBRL filename carries the filing timestamp (IST) -- backfill known_at when
    # dissem/broadcast/filing timestamps are all NULL (325 rows on truth_2026-12-08).
    """CREATE OR REPLACE MACRO file_ist_utc(f) AS CASE
         WHEN f IS NULL OR regexp_extract(CAST(f AS VARCHAR), '(\\d{8})(\\d{6})') = '' THEN NULL
         ELSE CAST(try_strptime(regexp_extract(CAST(f AS VARCHAR), '(\\d{8})(\\d{6})'), '%Y%m%d%H%M%S') AS VARCHAR) END""",
    # naive IST string -> UTC; date-only -> end of that day IST
    """CREATE OR REPLACE MACRO ist_utc(s) AS CASE
         WHEN s IS NULL OR trim(CAST(s AS VARCHAR)) = '' THEN NULL
         WHEN length(trim(CAST(s AS VARCHAR))) <= 10 THEN CAST(try_cast(trim(CAST(s AS VARCHAR)) AS DATE) AS TIMESTAMP)
              + INTERVAL '18 hours 29 minutes 59 seconds'
         ELSE try_cast(replace(substr(trim(CAST(s AS VARCHAR)), 1, 23), 'T', ' ') AS TIMESTAMP) - INTERVAL 330 MINUTE END""",
    # UTC string (naive or +00:00) -> UTC
    """CREATE OR REPLACE MACRO utc_utc(s) AS CASE
         WHEN s IS NULL OR trim(CAST(s AS VARCHAR)) = '' THEN NULL
         ELSE try_cast(replace(substr(trim(CAST(s AS VARCHAR)), 1, 19), 'T', ' ') AS TIMESTAMP) END""",
    """CREATE OR REPLACE MACRO pit_prec(s) AS CASE
         WHEN s IS NULL OR trim(CAST(s AS VARCHAR)) = '' THEN 'unknown'
         WHEN length(trim(CAST(s AS VARCHAR))) <= 10 THEN 'day'
         WHEN length(trim(CAST(s AS VARCHAR))) <= 16 THEN 'minute' ELSE 'second' END""",
]


def pit(expr, tz="ist"):
    f = "ist_utc" if tz == "ist" else "utc_utc"
    return (f"CAST({expr} AS VARCHAR) AS known_at_src, {f}({expr}) AS known_at_utc, "
            f"pit_prec({expr}) AS known_at_precision")


# T-307 (10 Dec 2026): rows read by these deck readers on 2026-12-10 failed the independent
# quality grade (checks/F20_check_1.md item 3: 52.5% right, 20% wrong values). They are marked
# not-final in deck_figures.db and must never enter a snapshot: deck_facts excludes them here.
DECK_FACTS_EXCLUDED_MODELS = ("gemini-3.1-flash-lite@", "gemma-4-31b@", "gemma-4-26b@")


# (table, select-from SQL, sort key or None). Sorted tables make per-company / per-time scans skip row groups.
def table_specs():
    deck_facts_where = " WHERE " + " AND ".join(
        f"f.model NOT LIKE '{m}%'" for m in DECK_FACTS_EXCLUDED_MODELS)
    key_cols = ", ".join(f"max(CASE WHEN x.concept = '{c}' THEN x.value END) AS \"{c}\"" for c in KEY_CONCEPTS)
    key_in = ", ".join(f"'{c}'" for c in KEY_CONCEPTS)
    return [
        ("security_master", "SELECT * FROM ei.security_master", None),
        ("symbol_isin_history", "SELECT * FROM ei.symbol_isin_history", None),
        ("results_filings",
         f"SELECT f.*, i.isin AS trading_isin, i.method AS trading_isin_method, i.same_issuer, "
         f"CASE WHEN lower(coalesce(f.audited,'')) LIKE '%unaudit%' OR lower(coalesce(f.audited,'')) LIKE 'un-audit%' THEN 'Unaudited' "
         f"WHEN lower(coalesce(f.audited,'')) = 'audited' THEN 'Audited' ELSE f.audited END AS audited_norm, "
         f"CASE WHEN f.consolidated IS NULL THEN NULL WHEN lower(f.consolidated) = 'consolidated' THEN 'Consolidated' ELSE 'Standalone' END AS consolidated_norm, "
         f"CASE f.reporting_quarter WHEN 'Fifth quarter' THEN 'Fourth quarter' WHEN 'Q3' THEN 'Third quarter' ELSE f.reporting_quarter END AS reporting_quarter_norm, "
         f"CASE WHEN f.taxonomy = 'IF' THEN 'INTEGRATED' ELSE f.taxonomy END AS taxonomy_norm, "
         f"{pit(f'coalesce(f.dissem_ts, f.broadcast_ts, f.filing_ts, file_ist_utc(f.file))')} "
         "FROM rx.filings f LEFT JOIN rx.filings_isin i ON i.file = f.file", "trading_isin, period_end"),
        # XBRL contexts: OneD = the quarter, FourD = year to date, OneI / FourI = balance at period end, PY_I = prior
        # year end. facts.period_start / period_end are blank before 2022 and, for FourD, wrongly carry the quarter's
        # dates (parse_nse_results_xbrl, seen 2026-10-19: TITAGARH Dec-2024 FourD revenue = 9 months under Oct-Dec),
        # so the context decides the period, never the stored dates.
        ("results_facts",
         "SELECT *, CASE context WHEN 'OneD' THEN 'quarter' WHEN 'FourD' THEN 'year_to_date' WHEN 'OneI' THEN "
         "'instant' WHEN 'FourI' THEN 'instant' WHEN 'PY_I' THEN 'prior_year_instant' ELSE 'other' END AS period_kind "
         "FROM rx.facts", "file, concept"),
        ("results_key",
         f"SELECT f.file, i.isin AS trading_isin, f.symbol, f.taxonomy, f.consolidated, f.audited, f.period_start, "
         f"f.period_end, f.fy_start, {pit(f'coalesce(f.dissem_ts, f.broadcast_ts, f.filing_ts, file_ist_utc(f.file))')}, {key_cols}, "
         "max(CASE WHEN y.concept = 'RevenueFromOperations' THEN y.value END) AS ytd_RevenueFromOperations, "
         "max(CASE WHEN y.concept = 'ProfitLossForPeriod' THEN y.value END) AS ytd_ProfitLossForPeriod, "
         "max(CASE WHEN lower(coalesce(f.audited,'')) LIKE '%unaudit%' OR lower(coalesce(f.audited,'')) LIKE 'un-audit%' THEN 'Unaudited' "
         "WHEN lower(coalesce(f.audited,'')) = 'audited' THEN 'Audited' ELSE f.audited END) AS audited_norm, "
         "max(CASE WHEN f.consolidated IS NULL THEN NULL WHEN lower(f.consolidated) = 'consolidated' THEN 'Consolidated' ELSE 'Standalone' END) AS consolidated_norm "
         "FROM rx.filings f LEFT JOIN rx.filings_isin i ON i.file = f.file "
         f"LEFT JOIN rx.facts x ON x.file = f.file AND x.context IN ('OneD', 'OneI') AND x.concept IN ({key_in}) "
         "LEFT JOIN rx.facts y ON y.file = f.file AND y.context = 'FourD' "
         "AND y.concept IN ('RevenueFromOperations', 'ProfitLossForPeriod') "
         "GROUP BY ALL", "trading_isin, period_end"),
        # F22: synthetic/test ISINs never enter the snapshot (ar_facts.db itself untouched).
        ("ar_docs", f"SELECT * EXCLUDE (path), {pit('filed_at')} FROM ar.ar_docs "
         "WHERE coalesce(isin,'') NOT LIKE 'INE_AUTO%' AND coalesce(isin,'') NOT LIKE 'PHASE5%' "
         "AND coalesce(isin,'') NOT LIKE 'DEMO%'", None),
        ("ar_facts", f"SELECT *, {pit('filed_at')}, unit_norm(unit) AS unit_norm, scale_mult(unit) AS scale_mult, "
         f"basis_norm(basis) AS basis_norm, period_norm(period) AS period_norm FROM ar.ar_facts "
         "WHERE coalesce(isin,'') NOT LIKE 'INE_AUTO%' AND coalesce(isin,'') NOT LIKE 'PHASE5%' "
         "AND coalesce(isin,'') NOT LIKE 'DEMO%'", "isin, fiscal_year"),
        ("deck_sources", f"SELECT * EXCLUDE (local_path), {pit('known_at')} FROM dk.deck_sources", "isin"),
        ("deck_pages", f"SELECT sha256, CAST(page_no AS INTEGER) AS page_no, prompt_version, doc_id, isin, symbol, doc_type, route, CAST(n_facts AS INTEGER) AS n_facts, status, "
                       f"{pit('known_at')} FROM dk.pages", "isin, sha256, page_no"),
        # T-307 (10 Dec 2026): the three free readers whose 2026-12-10 deck rows failed the independent
        # grade (checks/F20_check_1.md item 3: 52.5% right, 20% wrong values) never enter a snapshot.
        # Their live-store facts rows stay (marked is_final=0 by mark_failed) but are excluded here.
        ("deck_facts",
         f"SELECT p.isin, p.symbol, p.doc_type, f.*, {pit('p.known_at')}, unit_norm(f.unit) AS unit_norm, "
         f"scale_mult(f.unit) AS scale_mult, period_norm(f.period) AS period_norm FROM dk.facts f "
         "LEFT JOIN dk.pages p ON p.sha256 = f.sha256 AND p.page_no = f.page_no AND p.prompt_version = f.prompt_version"
         f"{deck_facts_where}",
         "isin, known_at_utc"),
        ("deck_chart_trends", f"SELECT *, {pit('known_at')} FROM dk.chart_trends", "isin"),
        ("cc_docs", f"SELECT * EXCLUDE (raw_json, checks_json), {pit('filed_at')} FROM cc.cc_docs", None),
        ("cc_items", f"SELECT * EXCLUDE (item_json), {pit('filed_at')} FROM cc.cc_items", "isin, filed_at"),
        ("cc_item_checks", "SELECT * FROM cc.cc_item_checks", None),
        ("tg_orders", f"SELECT *, {pit('known_at', 'utc')} FROM ei.tg_orders", None),
        ("tg_order_schedule", "SELECT * FROM ei.tg_order_schedule", None),
        ("tg_pead_signals", f"SELECT *, {pit('post_ts_utc', 'utc')} FROM ei.tg_pead_signals", None),
        ("tg_company_mentions", f"SELECT *, {pit('post_ts_utc', 'utc')} FROM ei.tg_company_mentions", None),
        # ann columns have no declared type in SQLite (DuckDB would read BLOB): cast each to text
        ("bse_ann", "SELECT " + ", ".join(f"CAST({c} AS VARCHAR) AS {c}" for c in ANN_COLS)
         + f", {pit('CAST(DissemDT AS VARCHAR)')} FROM an.ann", "SCRIP_CD, DissemDT"),
        ("corporate_actions", f"SELECT *, {pit('broadcast_date')} FROM ei.corporate_actions", None),
        ("board_meetings", f"SELECT *, {pit('intimated_at')} FROM ei.board_meetings", "isin, meeting_date"),
        ("index_tri", "SELECT * FROM ei.index_tri", "index_name, date"),
        ("circuit_hits", f"SELECT *, {pit('date')} FROM ei.circuit_hits", "symbol, date"),
        ("price_bands", f"SELECT *, {pit('date')} FROM ei.price_bands", "symbol, date"),
        ("tax_rules", "SELECT * FROM ei.tax_rules", None),
        ("etf_px", "SELECT * FROM ei.etf_px", "isin, date"),
        ("fund_nav", f"SELECT *, {pit('date')} FROM ei.fund_nav", "isin, date"),
        ("company_industry", "SELECT * FROM ei.company_industry", None),
        ("shp_index", f"SELECT *, {pit('broadcast_at')} FROM ei.shp_index", "isin, quarter_end"),
        ("nse_insider", f"SELECT *, {pit('disseminated_at')} FROM ei.mkt_nse_insider", "symbol"),
        ("nse_sast", f"SELECT * EXCLUDE (raw_json), {pit('disseminated_at')} FROM ei.mkt_nse_sast", None),
        ("nse_pit_filings", f"SELECT *, {pit('disseminated_at')} FROM ei.mkt_nse_pit_filings", None),
        ("nse_pit_xbrl_facts", "SELECT * FROM ei.mkt_nse_pit_xbrl_facts", "xml_file"),   # insider after May 2026
        ("bse_insider", "SELECT *, NULL::VARCHAR AS known_at_src, NULL::TIMESTAMP AS known_at_utc, "
                        "'unknown' AS known_at_precision FROM ei.mkt_bse_insider", None),
        ("nse_deals", f"SELECT *, {pit('date')} FROM ei.mkt_nse_deals", "date"),
        ("bse_deals", f"SELECT *, {pit('date')} FROM ei.mkt_bse_deals", "date"),
        ("nse_short", f"SELECT *, {pit('date')} FROM ei.mkt_nse_short", "date"),
        ("fii_dii_cash", f"SELECT *, {pit('date')} FROM ei.mkt_fii_dii_cash", "date"),
        ("nsdl_fpi_daily",
         "SELECT *, CAST(date AS VARCHAR) AS known_at_src, ist_utc(date) + INTERVAL 1 DAY AS known_at_utc, "
         "'day' AS known_at_precision FROM ei.mkt_nsdl_fpi_daily", "date"),
        ("policy_events", f"SELECT *, {pit('published_at')} FROM ei.policy_events", "published_at"),
        ("pib_releases", f"SELECT * EXCLUDE (body), {pit('coalesce(posted_at, release_date)')} FROM ei.pib_releases",
         "release_date"),
    ]


# Snapshot table -> SQLite source for the 1:1 copies (count check); results_key has one row per filing.
DIRECT = {"security_master": "ei.security_master", "symbol_isin_history": "ei.symbol_isin_history",
          "results_filings": "rx.filings", "results_facts": "rx.facts", "results_key": "rx.filings", "ar_docs": "ar.ar_docs",
          "ar_facts": "ar.ar_facts", "deck_sources": "dk.deck_sources", "deck_pages": "dk.pages",
          "deck_facts": "dk.facts", "deck_chart_trends": "dk.chart_trends", "cc_docs": "cc.cc_docs",
          "cc_items": "cc.cc_items", "cc_item_checks": "cc.cc_item_checks", "tg_orders": "ei.tg_orders",
          "tg_order_schedule": "ei.tg_order_schedule", "tg_pead_signals": "ei.tg_pead_signals",
          "tg_company_mentions": "ei.tg_company_mentions", "bse_ann": "an.ann",
          "corporate_actions": "ei.corporate_actions",
          "board_meetings": "ei.board_meetings", "index_tri": "ei.index_tri", "circuit_hits": "ei.circuit_hits", "price_bands": "ei.price_bands", "tax_rules": "ei.tax_rules",
          "etf_px": "ei.etf_px", "fund_nav": "ei.fund_nav", "company_industry": "ei.company_industry",
          "shp_index": "ei.shp_index", "nse_insider": "ei.mkt_nse_insider",
          "nse_sast": "ei.mkt_nse_sast", "nse_pit_filings": "ei.mkt_nse_pit_filings",
          "nse_pit_xbrl_facts": "ei.mkt_nse_pit_xbrl_facts",
          "bse_insider": "ei.mkt_bse_insider", "nse_deals": "ei.mkt_nse_deals", "bse_deals": "ei.mkt_bse_deals",
          "nse_short": "ei.mkt_nse_short", "fii_dii_cash": "ei.mkt_fii_dii_cash",
          "nsdl_fpi_daily": "ei.mkt_nsdl_fpi_daily", "policy_events": "ei.policy_events",
          "pib_releases": "ei.pib_releases"}


def add_ar_item_index(con, log=print):
    """fact_id on ar_facts + DuckDB FTS over ar_facts.item, its term table sorted by termid.

    A market-wide ILIKE over 32M items takes ~3 s; reading the term table directly takes well under 1 s:
        SELECT f.* FROM ar_facts f SEMI JOIN (
            SELECT t.docid FROM fts_main_ar_facts.terms t JOIN fts_main_ar_facts.dict d USING (termid)
            WHERE d.term IN ('order', 'book') GROUP BY t.docid HAVING count(DISTINCT d.term) = 2) m
        ON m.docid = f.fact_id
    (terms are lower-case, no stemming, no stop words; match_bm25 also works but scores every row.)

    A speed index only: where the fts extension cannot load (Smart App Control, user5, 8 Dec 2026) fact_id is
    still added and the index is skipped with a log line; item searches then scan ar_facts. -> True when built."""
    t0 = time.time()
    con.execute("CREATE OR REPLACE TABLE ar_facts AS SELECT row_number() OVER () AS fact_id, * FROM ar_facts")
    try:
        con.execute("INSTALL fts; LOAD fts;")
    except duckdb.Error as e:
        log(f"  ar_facts item index SKIPPED: fts extension unavailable ({str(e).splitlines()[0][:160]})")
        return False
    con.execute("PRAGMA create_fts_index('ar_facts', 'fact_id', 'item', stemmer='none', stopwords='none', "
                "lower=1, overwrite=1)")
    con.execute("CREATE OR REPLACE TABLE fts_main_ar_facts.terms AS SELECT * FROM fts_main_ar_facts.terms ORDER BY termid")
    log(f"  ar_facts item index: {time.time() - t0:.0f}s")
    return True


EVENTS_SQL = """
CREATE OR REPLACE TABLE events AS
WITH cur AS (""" + CURRENT_ISIN_SQL + """),   -- symbol / code sources give the company's current ISIN (WF-01)
     nse_map AS (SELECT symbol, isin, CAST(first_date AS DATE) f, CAST(last_date AS DATE) l FROM symbol_isin_history
                 WHERE exchange = 'NSE'),
     bse_map AS (SELECT symbol AS code, isin, CAST(first_date AS DATE) f, CAST(last_date AS DATE) l FROM symbol_isin_history
                 WHERE exchange = 'BSE'),
by_sym AS (   -- symbol-keyed sources: ISIN valid on the event's IST date
    SELECT 'insider' kind, symbol, known_at_utc, CAST(did AS VARCHAR) source_ref,
           concat_ws(' ', transaction_type, person_category, CAST(securities_value AS VARCHAR)) summary FROM nse_insider
    UNION ALL SELECT 'sast', symbol, known_at_utc, rec_key, concat_ws(' ', sale_or_acq, acquisition_mode) FROM nse_sast
    UNION ALL SELECT 'deal_nse', symbol, known_at_utc, concat_ws('|', date, deal_type, CAST(seq AS VARCHAR)),
           concat_ws(' ', deal_type, buy_sell, client_name) FROM nse_deals
    UNION ALL SELECT 'circuit_hit', symbol, known_at_utc, concat_ws('|', date, series), high_low FROM circuit_hits
    UNION ALL SELECT 'board_meeting_intimation', symbol, known_at_utc, concat_ws('|', meeting_date, purpose),
           concat_ws(' ', 'meeting', meeting_date, purpose) FROM board_meetings
),
sym_ev AS (
    SELECT b.kind, coalesce(m.isin, b2.isin) at_isin, b.known_at_utc, b.source_ref, b.summary
      FROM by_sym b
      LEFT JOIN nse_map m ON m.symbol = b.symbol
           AND CAST(b.known_at_utc + INTERVAL 330 MINUTE AS DATE) BETWEEN m.f AND m.l
      LEFT JOIN (SELECT symbol, arg_max(isin, l) isin FROM nse_map GROUP BY 1) b2 ON b2.symbol = b.symbol
),
code_ev AS (
    SELECT 'announcement' kind, coalesce(m.isin, b2.isin) at_isin, a.known_at_utc, a.NEWSID source_ref,
           concat_ws(' / ', a.CATEGORYNAME, a.SUBCATNAME, a.HEADLINE) summary
      FROM bse_ann a
      LEFT JOIN bse_map m ON m.code = a.SCRIP_CD AND CAST(a.known_at_utc + INTERVAL 330 MINUTE AS DATE) BETWEEN m.f AND m.l
      LEFT JOIN (SELECT code, arg_max(isin, l) isin FROM bse_map GROUP BY 1) b2 ON b2.code = a.SCRIP_CD
    UNION ALL
    SELECT 'deal_bse', coalesce(m.isin, b2.isin), d.known_at_utc, concat_ws('|', d.date, d.deal_type, CAST(d.seq AS VARCHAR)),
           concat_ws(' ', d.deal_type, d.buy_sell, d.client_name)
      FROM bse_deals d
      LEFT JOIN bse_map m ON m.code = d.sc_code AND CAST(d.date AS DATE) BETWEEN m.f AND m.l
      LEFT JOIN (SELECT code, arg_max(isin, l) isin FROM bse_map GROUP BY 1) b2 ON b2.code = d.sc_code
),
isin_ev AS (
    SELECT 'results' kind, trading_isin isin, known_at_utc, file source_ref,
           concat_ws(' ', period_end, consolidated, audited) summary FROM results_filings
    UNION ALL SELECT 'concall', isin, known_at_utc, CAST(doc_id AS VARCHAR), concat_ws(' ', status, period_discussed) FROM cc_docs
    UNION ALL SELECT 'deck', isin, known_at_utc, concat_ws('|', source, source_id), title FROM deck_sources
    UNION ALL SELECT 'annual_report', isin, known_at_utc, CAST(doc_id AS VARCHAR), fiscal_year FROM ar_docs
    UNION ALL SELECT 'order_alert', isin, known_at_utc, order_id,
           concat_ws(' ', kind, customer, CAST(value_cr AS VARCHAR), 'cr') FROM tg_orders
    UNION ALL SELECT 'pead_post', isin, known_at_utc, post_id, label FROM tg_pead_signals WHERE CAST(is_test_post AS VARCHAR) = '0'
    UNION ALL SELECT 'shareholding', isin, known_at_utc, record_id,
           concat_ws(' ', quarter_end, 'promoter', CAST(promoter_pct AS VARCHAR)) FROM shp_index
)
SELECT isin, known_at_utc, kind, source_ref, summary FROM isin_ev
UNION ALL SELECT coalesce(c.isin, e.at_isin), e.known_at_utc, e.kind, e.source_ref, e.summary
      FROM (SELECT kind, at_isin, known_at_utc, source_ref, summary FROM sym_ev
            UNION ALL SELECT kind, at_isin, known_at_utc, source_ref, summary FROM code_ev) e
      LEFT JOIN cur c ON c.issuer = substr(e.at_isin, 1, 7)
ORDER BY isin, known_at_utc
"""


def add_events(con, log=print):
    """events: one row per company event across stores (isin, known_at_utc, kind, source_ref, summary); source_ref points to
    the source table's key. Symbol / BSE-code sources take the ISIN valid on the event's IST date."""
    t0 = time.time()
    con.execute(EVENTS_SQL)
    r = con.execute("SELECT count(*), count(isin), count(known_at_utc) FROM events").fetchone()
    log(f"  events: {r[0]:,} rows, {r[1]:,} with isin, {r[2]:,} with time ({time.time() - t0:.0f}s)")
    return r


# Every column a reader maps to a company. isin_entity covers the ISINs found in the ones the snapshot holds.
ISIN_COLUMNS = [("px_daily", "isin"), ("security_master", "isin"), ("symbol_isin_history", "isin"),
                ("nse_symbol_isin", "isin"), ("bse_code_isin", "isin"), ("results_filings", "trading_isin"),
                ("shp_index", "isin"), ("company_industry", "isin"), ("ar_docs", "isin"), ("ar_facts", "isin"),
                ("deck_sources", "isin"), ("cc_docs", "isin"), ("events", "isin")]


def add_isin_entity(con, log=print):
    """isin_entity (isin, entity_id): every ISIN of a priced company -> that company, matched by issuer code only.

    px_daily holds only the ISINs that traded in it, so a pre-split ISIN would otherwise join to nothing."""
    t0 = time.time()
    have = set(con.execute("SELECT table_name, column_name FROM information_schema.columns").fetchall())
    union = " UNION ".join(f"SELECT {c} AS isin FROM {t}" for t, c in ISIN_COLUMNS if (t, c) in have)
    con.execute(f"""
    CREATE OR REPLACE TABLE isin_entity AS
    WITH priced AS (SELECT isin, any_value(entity_id) AS entity_id FROM px_daily WHERE isin IS NOT NULL GROUP BY isin),
         company AS (SELECT DISTINCT entity_id FROM px_daily WHERE entity_id IS NOT NULL),
         other AS (SELECT isin FROM ({union}) WHERE regexp_matches(isin, '{EQUITY_ISIN_RE}')
                   AND substr(isin, 8, 2) = '01' AND isin <> 'INE111111111'
                   EXCEPT SELECT isin FROM priced)
    SELECT isin, entity_id FROM priced
    UNION ALL
    SELECT o.isin, c.entity_id FROM other o JOIN company c ON c.entity_id = substr(o.isin, 1, 7)
    ORDER BY isin
    """)
    n = con.execute("SELECT count(*) FROM isin_entity").fetchone()[0]
    log(f"  isin_entity: {n:,} ISINs ({time.time() - t0:.0f}s)")
    return n


def _copy_table(con, sources, name, sql, order, log):
    """Create one snapshot table -> (copy_mode, source rows before, after)."""
    src = DIRECT.get(name)
    q = f"CREATE OR REPLACE TABLE {name} AS {sql}" + (f" ORDER BY {order}" if order else "")
    if not sources.native:
        sources.load_for(q)
        con.execute(q)
        mixed = any(c.rsplit(".", 1)[0] == src for c in sources.text_columns)
        return ("varchar" if mixed else "typed"), *sources.counts.get(src, (None, None))
    count = lambda: con.execute(f"SELECT count(*) FROM {src}").fetchone()[0] if src else None   # noqa: E731
    before = count()
    try:
        con.execute("SET sqlite_all_varchar = false")
        con.execute(q)
        mode = "typed"
    except Exception as e:   # noqa: BLE001 - SQLite columns with mixed types: copy as text, report it
        log(f"  {name}: typed copy failed ({str(e)[:120]}); copying as text")
        con.execute("SET sqlite_all_varchar = true")
        con.execute(q)
        con.execute("SET sqlite_all_varchar = false")
        mode = "varchar"
    return mode, before, count()


def add_research_tables(con, log=print, only=None, native=None, source_db=None):
    out = con.execute("SELECT path FROM duckdb_databases() WHERE database_name = current_database()").fetchone()
    sources = SqliteSources(con, Path(out[0]).parent / "duckdb_tmp" if out and out[0] else None, log, native)
    try:
        for alias, path in sources_for(source_db).items():
            sources.attach(alias, path)
        return _add_research_tables(con, sources, log, only)
    finally:
        sources.close()


def _add_research_tables(con, sources, log, only):
    for m in MACROS:
        con.execute(m)
    report = []
    for name, sql, order in table_specs():
        if only and name not in only:
            continue
        t0 = time.time()
        src = DIRECT.get(name)
        mode, before, after = _copy_table(con, sources, name, sql, order, log)
        n = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        count_ok = None if src is None else before <= n <= after
        cols = [r[0] for r in con.execute(f"DESCRIBE {name}").fetchall()]
        if "known_at_utc" in cols:
            with_src, bad, lo, hi = con.execute(
                f"SELECT count(known_at_src), count(*) FILTER (WHERE known_at_src IS NOT NULL AND trim(known_at_src) <> '' "
                f"AND known_at_utc IS NULL), min(known_at_utc), max(known_at_utc) FROM {name}").fetchone()
        else:
            with_src, bad, lo, hi = None, None, None, None
        report.append((name, n, before, after, count_ok, mode, with_src, bad, str(lo) if lo else None, str(hi) if hi else None,
                       round(time.time() - t0, 1)))
        log(f"  {name}: {n:,} rows (source {before}..{after} ok={count_ok}; {mode}, {time.time() - t0:.0f}s) pit src {with_src} unparsed {bad} {lo} .. {hi}")
    if not only or "ar_facts" in only:
        add_ar_item_index(con, log)
    if not only:
        add_events(con, log)
        add_isin_entity(con, log)
    con.execute("CREATE OR REPLACE TABLE pit_report (table_name VARCHAR, n_rows BIGINT, src_rows_before BIGINT, "
                "src_rows_after BIGINT, count_ok BOOLEAN, copy_mode VARCHAR, "
                "n_with_time BIGINT, n_time_unparsed BIGINT, min_known_at_utc VARCHAR, max_known_at_utc VARCHAR, "
                "seconds DOUBLE)")
    con.executemany("INSERT INTO pit_report VALUES (?,?,?,?,?,?,?,?,?,?,?)", report)
    add_freshness(con, log)
    return report


def add_freshness(con, log=print, run_id=None, source="snapshot_research_tables:add_freshness"):
    """freshness: max known_at_utc per table with known_at_utc, lag vs the newest (F20).

    Written on every snapshot build so a lagging research table (results,
    shareholding, AR/decks, announcements) is visible before the panel is built on
    it. Catch-up commands per table are listed in docs/research/REBUILD_2026-12.md.
    Every row carries run_id and source (B_check defect 4): builders pass their
    BuildRun id; without one, the latest build_run row in the file is used, else
    'unknown' (never silently absent).
    """
    if run_id is None:
        try:
            got = con.execute("SELECT run_id FROM build_run LIMIT 1").fetchone()
            run_id = got[0] if got else "unknown"
        except Exception:
            run_id = "unknown"
    rows = []
    for (t,) in con.execute("""
        SELECT table_name FROM information_schema.columns
        WHERE table_catalog = current_database() AND table_schema='main' AND column_name='known_at_utc'
        ORDER BY table_name""").fetchall():
        n, mx = con.execute(f'SELECT count(*), max(known_at_utc) FROM "{t}"').fetchone()
        if mx is not None and getattr(mx, "tzinfo", None) is not None:  # TIMESTAMPTZ vs TIMESTAMP mix
            from datetime import timezone
            mx = mx.astimezone(timezone.utc).replace(tzinfo=None)
        rows.append((t, n, mx))
    newest = max((mx for _, _, mx in rows if mx is not None), default=None)
    con.execute("CREATE OR REPLACE TABLE freshness (table_name VARCHAR, n_rows BIGINT, "
                "max_known_at_utc TIMESTAMP, lag_days BIGINT, run_id VARCHAR, source VARCHAR)")
    for t, n, mx in rows:
        lag = (newest - mx).days if mx is not None and newest is not None else None
        con.execute("INSERT INTO freshness VALUES (?,?,?,?,?,?)", [t, n, mx, lag, str(run_id), source])
        if lag is not None and lag > 30:
            log(f"  freshness LAG {t}: max known {mx} ({lag}d behind newest {newest}) -- catch-up ingestion needed")
    return rows
