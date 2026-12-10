"""One-time W1 assembly (T-307): rebuilt snapshot truth_2026-12-10.duckdb from the four silos.

Reads the finished silo files plus truth_2026-12-08.duckdb (read-only, never overwritten) and
writes ONE new snapshot file. Rule (docs/research/REBUILD_2026-12.md): a silo table replaces the
old-snapshot table of the same name (silo schema wins wholesale -- columns only added by the silo,
plus run_id/src_row); a table no silo owns is carried from the old snapshot with its values
unchanged and an assembly-provenance note. Every copied/carried table ends with run_id + src_row.
One new build_run row records the assembly; the silos' own build_run rows are unioned in.

Silo ownership (probed from the built files, 10 Dec 2026):
  A prices (build_truth_snapshot --silo prices): px_*, corp_action*, factors, entity,
    nse/bse masters + symbol/code maps, truth_report, delisting_events, trading_calendar,
    missing_nse_sessions, unexplained_jumps. A's isin_entity is the priced subset only;
    assembly merges it OVER C's full map: every ISIN Silo A assigns to a (segment) entity
    maps to that entity, C keeps the rest (F40 segment relisting joins -- C's issuer-prefix
    map would collapse e.g. Piramal Finance back onto delisted DHFL's entity).
  B fundamentals: results_*, ar_docs/ar_facts, deck_*, share_counts_clean, freshness
    (partial: B tables only -- assembly recomputes it over every known_at_utc table, F20),
    identity_quarantine, quarantine_log, value_accept_log.
  C holdings: company_industry, isin_entity (full map), symbol_isin_history (rebuilt),
    insider_trades_v2/unresolved, shp_index_clean/events, reg30_*, corporate_action_known_at,
    bse_insider_known_at, policy_events_clean/reject, security_master_clean,
    tg_order_schedule_clean, bulk_block_deals_clean, index_membership_pit,
    mkt_*_clean/fix, daily_price_delivery_synth_fix, unlabelled_entities.
  D hygiene (SQLite clean copies): cc_docs/cc_items/cc_item_checks replace the snapshot copies
    (cc_items is the F35-gated served set: value_in_quote=1 AND direction_supported=1);
    reading_flags tables (deck_furniture_flags, page_evidence_flags, pib_flags, policy_flags)
    are added. pilot3_clean.db and results_notes_clean.db are standalone clean stores with no
    snapshot counterpart (F24/F37) -- they are NOT copied into the snapshot; dry-run lists them.
Assembly-owned: build_run (union of silo rows + assembly row), assembly_provenance (new),
events (rebuilt by snapshot_research_tables.add_events from the assembled tables incl. C's
symbol_isin_history -- REBUILD Silo C note; copied from old only if a source table is missing),
freshness (recomputed), pit_report + snapshot_meta (rewritten for the assembled file).

Optional 2010+ history (T-307 assembly prep, 10 Dec 2026):
  --index-history <parquet>: index_tri = official old-snapshot rows where held, else the
    parquet rows (six FRAMEWORK indices 2010+, kind/proxy/source kept); assembly refuses
    when overlap rows disagree by >0.01%.
  --history-stores <db>...: 2010-2020 history stores (results_2010_2020.db,
    shp_2015_2020.db) copied as hist_<store> tables with entity_id via the segment-aware
    map ('isin:'||isin when unmapped, never dropped; no survivor filter), known_at_utc
    from the filing time (fallback rule marked per row), run_id, src_row.
    TODO: ar_2010_2020.db (AR 2010-2020) is not copied -- its extraction was not ready.

Forward panel: REBUILD step 3 is "one assembly into truth_<date>.duckdb plus panel". The panel
is forward_fundamentals_store.build(snapshot, out_dir) (assemble() inside it). Pass
--panel-out <dir> to run it in this invocation right after the snapshot rename; without the
flag the panel is the immediate next step on the assembled snapshot, not part of the copy.

SSD protocol A (docs/SSD_WRITE_PROTOCOL.md): new .building file only, journal off equivalent
(single new DuckDB file, nothing edited in place), rows sorted by the table key on copy,
indexes after load (the snapshot contract carries no indexes -- verified 0 in truth_2026-12-08
and every silo -- so the post-load index step is an explicit empty list), rename at the end.

    python -m reality_engine.research.assemble_snapshot \
        --silo-a D:/RealityEngine/rebuild_2026-12/prices_2026-12-09 \
        --silo-b D:/RealityEngine/rebuild_2026-12/fundamentals_2026-12-10/silo.duckdb \
        --silo-c D:/RealityEngine/rebuild_2026-12/holdings_2026-12-10_r5/silo.duckdb \
        --silo-d D:/RealityEngine/rebuild_2026-12/hygiene_2026-12-10 \
        --old-snapshot <truth_2026-12-08.duckdb> \
        --out D:/RealityEngine/rebuild_2026-12/truth_2026-12-10.duckdb --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from reality_engine.identity import entity_for_isin, segment_windows
from reality_engine.research.build_run import BuildRun
from reality_engine.scripts.snapshot_research_tables import add_events, add_freshness

SILO_A_TABLES = ["px_nse", "px_bse", "px_nse_adj", "px_bse_adj", "px_daily", "px_primary_raw",
                 "corp_action_raw", "corp_action", "corp_action_exceptions", "adj_factor", "div_factor",
                 "adj_factor_cum", "div_factor_cum", "unexplained_jumps", "entity",
                 "delisting_events", "trading_calendar", "missing_nse_sessions",
                 "nse_master", "bse_master", "nse_symbol_isin", "bse_code_isin", "truth_report"]
SILO_B_TABLES = ["results_key", "results_facts", "results_filings", "ar_docs", "ar_facts",
                 "deck_sources", "deck_pages", "deck_facts", "deck_chart_trends", "share_counts_clean",
                 "identity_quarantine", "quarantine_log", "value_accept_log"]
SILO_C_TABLES = ["company_industry", "unlabelled_entities", "isin_entity", "insider_trades_v2",
                 "insider_unresolved", "shp_index_clean", "shp_index_events", "reg30_entity_map",
                 "reg30_announcements", "symbol_isin_history", "corporate_action_known_at",
                 "bse_insider_known_at", "policy_events_reject", "bulk_block_deals_clean",
                 "daily_price_delivery_synth_fix", "index_membership_pit", "mkt_bse_delivery_daily_fix",
                 "mkt_bse_eq_daily_isin_fix", "mkt_nse_index_daily_clean", "mkt_nse_sme_daily_clean",
                 "policy_events_clean", "security_master_clean", "tg_order_schedule_clean"]
# Silo D: SQLite clean copies. Only these files/tables enter the snapshot (see module docstring).
SILO_D_IMPORT = {"concall_facts_clean.db": ["cc_docs", "cc_items", "cc_item_checks"],
                 "reading_flags.db": ["deck_furniture_flags", "page_evidence_flags", "pib_flags", "policy_flags"]}
SILO_D_STANDALONE = {"pilot3_clean.db": ["company", "kpi_series", "transcript_statement"],
                     "results_notes_clean.db": ["docs", "notes"]}
# Tables with more than one claimant, resolved before planning (REBUILD notes).
MULTI_OWNER = {  # table -> (winning silo, why)
    "isin_entity": ("assembly", "A wins for priced ISINs (segment-aware F40 assignments); C's full map keeps the rest, equity-filtered (F15)"),
    "freshness": ("assembly", "B's freshness covers B tables only; assembly recomputes over all known_at_utc tables (F20)"),
    "build_run": ("assembly", "union of every silo build_run row plus one assembly row"),
    "events": ("assembly", "rebuilt by add_events from assembled tables incl. C's symbol_isin_history (REBUILD Silo C)"),
    "pit_report": ("assembly", "rewritten for the assembled file (old pit_report describes the old copy step)"),
    "snapshot_meta": ("assembly", "rewritten for the assembled file"),
}
ASSEMBLY_NEW_TABLES = ["assembly_provenance"]
EVENTS_SOURCES = ["nse_insider", "nse_sast", "nse_deals", "circuit_hits", "board_meetings", "bse_ann",
                  "bse_deals", "results_filings", "cc_docs", "deck_sources", "ar_docs", "tg_orders",
                  "tg_pead_signals", "shp_index", "symbol_isin_history", "px_daily"]
SORT_PRIORITY = ["entity_id", "isin", "file", "sha256", "doc_id", "symbol", "sc_code", "id", "fact_id"]
SORT_SECONDARY = ["date", "ex_date", "period_end", "page_no", "known_at_utc", "quarter_end"]
POST_LOAD_INDEXES: list[str] = []  # snapshot contract: no indexes (verified 0 in old snapshot + silos)
DEFAULT_RECONCILE = Path("D:/RealityEngine/rebuild_2026-12/checks/assembly_reconcile.md")
BUILD_RUN_COLS = ["run_id", "method", "script_path", "git_commit", "git_dirty", "model", "gateway",
                  "harness", "started_at", "finished_at", "reason", "input_files", "bytes_written", "notes"]

# Why each table's count/schema differs from truth_2026-12-08 (REBUILD_2026-12.md findings).
REASONS = {
    "px_nse": "F15 equity-only + F14 backfilled sessions; -RE/non-equity rows out (see reconcile)",
    "px_bse": "F15 equity-only; delivery impossibilities nulled (F23)",
    "px_nse_adj": "derived from rebuilt px_nse + F02 factors", "px_bse_adj": "derived from rebuilt px_bse + F02 factors",
    "px_daily": "F15 (-RE/non-equity out), F02 adjusted closes, F23 quality_flag added",
    "px_primary_raw": "derived from rebuilt px_nse/px_bse", "corp_action_raw": "parsed actions incl. demergers/rights (F02)",
    "corp_action": "F02 demerger/rights factors inferred; residual filter widened",
    "corp_action_exceptions": "NEW (F02): accepted non-equity-bonus residuals listed, not silently unfactored",
    "adj_factor": "F02 inferred demerger/rights factors added", "div_factor": "rebuilt dividend factors",
    "adj_factor_cum": "cumulative of rebuilt adj_factor", "div_factor_cum": "cumulative of rebuilt div_factor",
    "unexplained_jumps": "F02: inferred jumps leave this table (gap+volume eligibility narrowed)",
    "entity": "rebuilt from rebuilt px_daily (F15 universe)", "delisting_events": "NEW (F11): entities that stopped trading, exit_kind evidence-based",
    "trading_calendar": "NEW (F14): sessions per exchange from px_daily", "missing_nse_sessions": "NEW (F14): held-unreadable/not-held sessions listed",
    "nse_master": "master file size/mtime now in truth_report (F15)", "bse_master": "ditto",
    "nse_symbol_isin": "F15 '01'-only windows + listing windows", "bse_code_isin": "F15 '01'-only windows",
    "truth_report": "rebuilt report (F15 master counts, F02/F11/F23 counts)",
    "results_key": "F01 causal basis + F08 bitemporal revisions + F20 catch-up filings; *_raw + clean cols added",
    "results_facts": "F09 suspect/value_clean per fact; quarantine flags",
    "results_filings": "F17 clean trading ISIN + *_norm labels; F20 catch-up filings",
    "ar_docs": "F22 synthetic-ISIN exclusion (already in old spec); run_id/src_row added",
    "ar_facts": "F22/F39: synthetic-ISIN rows out, unit/basis/period norms added",
    "deck_sources": "run_id/src_row added", "deck_pages": "run_id/src_doc/src_page added",
    "deck_facts": "F22/F39 norms added; run_id/src_doc/src_page added", "deck_chart_trends": "run_id/src_row added",
    "share_counts_clean": "NEW (F19): cleaned share counts (pu/fv, last-verified fallback bounded 400d)",
    "identity_quarantine": "NEW (F17/B_check): filings whose ISIN could not be resolved, never fiat-True",
    "quarantine_log": "NEW (F09): unit-scale quarantined values audit log", "value_accept_log": "NEW (F09): accepted-after-quarantine values audit log",
    "company_industry": "F04/F25: decision-8 labels (own segment first, BSE separate), effective dates, PIT flags; 2,055 -> 3,987 rows; T-307: +F40 segment entities from their own ISINs",
    "unlabelled_entities": "NEW (F04): equity ISINs with no label, reason per row (T-307: segment entities with no own-ISIN label carry reason f40_segment_unlabelled)",
    "isin_entity": "segment-aware merge: Silo A assignments win for priced ISINs (F40 relisting segments; 11 ISINs reused after delisting keep both segment rows with disjoint px windows), Silo C full map keeps the rest, filtered at assembly to F15 equity ISINs ('01', plus '13' lines of an issuer with a '01' row; dummy/synthetic/non-equity out)",
    "index_tri": "official rows where held, else --index-history parquet rows (2010+; kind/proxy kept, source column distinguishes); overlap >0.01% disagreement refuses assembly",
    "insider_trades_v2": "NEW canonical PIT insider (F05 renames, F06 scale quarantine, F10 dedup+revision supersession)",
    "insider_unresolved": "NEW (F05/R3): insider rows in no symbol window, reason per row",
    "shp_index_clean": "NEW (F13): quarterly-only shareholding, ISIN resolved, scale quarantined (old shp_index also carried)",
    "shp_index_events": "NEW (F13): mid-quarter/quarantined/unresolved shareholding filings",
    "reg30_entity_map": "NEW (F16): every priced entity -> announcement source (BSE scrip or NSE feed); T-307: +F40 segment entities from their own ISINs' codes in window",
    "reg30_announcements": "NEW (F16/R6): fetched NSE announcements (151 symbols) classified, veto tags",
    "symbol_isin_history": "rebuilt windows incl. BSE history extension (F21); n_days dropped, run_id/src_row added",
    "corporate_action_known_at": "NEW (F21/C3_check_3): served known_at = ex-date fallback for every action; tier-1 candidates informational only",
    "bse_insider_known_at": "NEW (F21): BSE insider known_at parsed from depository date in raw_json",
    "policy_events_clean": "NEW corrected copy (F30): ISO effective dates; old policy_events also carried",
    "policy_events_reject": "NEW (F30/D7): rows whose dates no held format parses, reason per row",
    "security_master_clean": "NEW corrected copy (F30): ISO listing dates; old security_master also carried",
    "tg_order_schedule_clean": "NEW corrected copy (F30); old tg_order_schedule also carried",
    "bulk_block_deals_clean": "NEW corrected copy (F30, synthetic ISINs out); no old counterpart in snapshot",
    "index_membership_pit": "NEW (F30): current-only membership flagged pit_guard, never backdated",
    "mkt_nse_index_daily_clean": "NEW (F26): DD/MM/YYYY dates normalised, raw kept", "mkt_nse_sme_daily_clean": "NEW (F26): header rows out",
    "mkt_bse_eq_daily_isin_fix": "NEW (F26): code->ISIN+window fix for 11.5M NULL-ISIN legacy rows",
    "mkt_bse_delivery_daily_fix": "NEW (F26): >100% delivery rows clamped in fix table",
    "daily_price_delivery_synth_fix": "NEW (F30): 46,165 synthetic-ISIN keys listed",
    "cc_docs": "D clean copy: period_flag added, run_id/src_row added (snapshot's raw_json exclusion lifted by silo schema)",
    "cc_items": "F18 dedup + F35 gate (value_in_quote=1 AND direction_supported=1): served set only until NULL checks re-run",
    "cc_item_checks": "D clean copy with run_id/src_row; values unchanged",
    "deck_furniture_flags": "NEW (F36): deck page/agenda furniture facts flagged",
    "page_evidence_flags": "NEW (F39): page-evidence/garbled flags (full ar/deck join done in D build)",
    "pib_flags": "NEW (F38): empty-body PIB flag", "policy_flags": "NEW (F38): label/amount-in-quote flags",
    "events": "rebuilt from assembled tables (C symbol_isin_history); attribution changes, sources mostly carried",
    "freshness": "NEW (F20): max known_at_utc + lag per table, recomputed at assembly",
    "build_run": "NEW (T-274): union of silo batch rows + assembly row", "assembly_provenance": "NEW (T-307): per-table source/count/schema record",
    "pit_report": "rewritten for assembled file", "snapshot_meta": "rewritten for assembled file",
}
CARRIED_REASON = "no silo owner: carried verbatim from truth_2026-12-08 (values unchanged; assembly run_id/src_row stamped)"


def resolve_silo_file(path: Path, silo: str) -> Path:
    """A/B/C accept a silo.duckdb file or its folder; D accepts a folder of clean .db files or one .db."""
    if path.is_file():
        return path
    if path.is_dir():
        if silo == "D":
            return path
        cand = path / "silo.duckdb"
        if cand.exists():
            return cand
        duck = sorted(path.glob("*.duckdb"))
        if len(duck) == 1:
            return duck[0]
    raise FileNotFoundError(f"silo {silo}: no DuckDB file at or under {path} (expected silo.duckdb)")


_DUCK_TABLES_CACHE: dict[tuple, dict] = {}


def duck_tables(path: Path) -> dict[str, list[tuple[str, str]]]:
    """{table: [(column, data_type), ...]} for one DuckDB file, read-only (cached per file version)."""
    st = path.stat()
    cache_key = (str(path), st.st_mtime_ns, st.st_size)
    if cache_key in _DUCK_TABLES_CACHE:
        return _DUCK_TABLES_CACHE[cache_key]
    con = duckdb.connect(str(path), read_only=True)
    try:
        out: dict[str, list[tuple[str, str]]] = {}
        for tbl, col, typ in con.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema='main' ORDER BY table_name, ordinal_position").fetchall():
            out.setdefault(tbl, []).append((col, typ))
        _DUCK_TABLES_CACHE[cache_key] = out
        return out
    finally:
        con.close()


def duck_count(path: Path, table: str) -> int:
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    finally:
        con.close()


NON_EQUITY_ISIN_TYPES = ("03", "04", "07", "08", "09", "10", "11", "20", "23", "25")


def equity_isin_where(table_ref: str) -> str:
    """F15 equity-only predicate over an ``isin_entity`` table reference (qualified name).

    Keeps type '01' rows, plus type '13' rows whose issuer prefix (first 7 chars)
    also has a '01' row in the same table; excludes the dummy/synthetic ISINs and
    every non-equity type.
    """
    types = ",".join(f"'{t}'" for t in NON_EQUITY_ISIN_TYPES)
    return (f"isin IS NOT NULL AND isin <> 'INE111111111' AND isin NOT LIKE 'INE_AUTO%' "
            f"AND substr(isin, 8, 2) NOT IN ({types}) "
            f"AND (substr(isin, 8, 2) = '01' OR (substr(isin, 8, 2) = '13' "
            f"AND substr(isin, 1, 7) IN (SELECT substr(isin, 1, 7) FROM {table_ref} "
            f"WHERE substr(isin, 8, 2) = '01')))")


def duck_isin_entity_equity_count(path: Path) -> int | None:
    """Equity-only row count of ``isin_entity`` in one DuckDB file (None if absent/unusable)."""
    cols = [c for c, _ in duck_tables(path).get("isin_entity", [])]
    if "isin" not in cols:
        return duck_count(path, "isin_entity") if cols else None
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(
            'SELECT count(*) FROM "isin_entity" WHERE ' + equity_isin_where('"isin_entity"')
        ).fetchone()[0]
    finally:
        con.close()


def duck_merged_isin_entity(a_path: Path, c_path: Path) -> dict:
    """Merged isin_entity size + provenance counts (read-only; Silo A wins for priced ISINs).

    Priced side = Silo A ``isin_entity`` rows (== its px_daily distinct (isin, entity_id)
    pairs, F40). Rest = Silo C equity-filtered rows whose ISIN A does not assign. An ISIN
    Silo A assigns to two segment entities (reused after delisting, disjoint px windows)
    keeps both rows, so the count is pair-based, not ISIN-based.
    """
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{a_path.as_posix()}' AS sa (READ_ONLY)")
        con.execute(f"ATTACH '{c_path.as_posix()}' AS sc (READ_ONLY)")
        a_pairs = set(con.execute('SELECT isin, entity_id FROM sa."isin_entity"').fetchall())
        a_isins = {i for i, _ in a_pairs}
        c_pairs = set(con.execute(
            'SELECT isin, entity_id FROM sc."isin_entity" WHERE '
            + equity_isin_where('sc."isin_entity"')).fetchall())
        c_map = dict(con.execute('SELECT isin, entity_id FROM sc."isin_entity"').fetchall())
        rest = {(i, e) for i, e in c_pairs if i not in a_isins}
        a_by_isin: dict[str, set] = {}
        for i, e in a_pairs:
            a_by_isin.setdefault(i, set()).add(e)
        conflicts = sorted(i for i in a_isins if i in c_map and c_map[i] not in a_by_isin[i])
        return {"rows": len(a_pairs | rest), "a_pairs": len(a_pairs), "a_isins": len(a_isins),
                "c_rest": len(rest), "conflicts": len(conflicts), "conflict_isins": conflicts}
    finally:
        con.close()


INDEX_HISTORY_TOL = 0.0001  # overlap disagreement above 0.01% refuses assembly


def index_history_overlap(old_snapshot: Path, parquet: Path) -> dict:
    """Parquet vs official index_tri overlap (read-only): counts + worst relative diff."""
    pq = f"read_parquet('{parquet.as_posix().replace(chr(39), chr(39) * 2)}')"
    con = duckdb.connect()
    try:
        if "index_tri" not in duck_tables(old_snapshot):
            n_new = con.execute(f"SELECT count(*) FROM {pq}").fetchone()[0]
            return {"n_overlap": 0, "n_new": int(n_new), "max_rel_diff": 0.0, "n_bad": 0,
                    "new_total": int(n_new)}
        con.execute(f"ATTACH '{old_snapshot.as_posix()}' AS old_snap (READ_ONLY)")
        n_ov, max_rel, n_bad = con.execute(
            f"SELECT count(*), max(abs(p.value - o.tri) / abs(o.tri)), "
            f"sum(CASE WHEN o.tri = 0 OR abs(p.value - o.tri) / abs(o.tri) > {INDEX_HISTORY_TOL} "
            f"THEN 1 ELSE 0 END) FROM {pq} p JOIN old_snap.\"index_tri\" o "
            f"ON o.index_name = p.index_name AND o.date = CAST(p.date AS VARCHAR) "
            f"WHERE p.value IS NOT NULL AND o.tri IS NOT NULL").fetchone()
        n_new = con.execute(
            f"SELECT count(*) FROM {pq} p WHERE NOT EXISTS (SELECT 1 FROM old_snap.\"index_tri\" o "
            f"WHERE o.index_name = p.index_name AND o.date = CAST(p.date AS VARCHAR))").fetchone()[0]
        n_old = con.execute('SELECT count(*) FROM old_snap."index_tri"').fetchone()[0]
        return {"n_overlap": int(n_ov or 0), "n_new": int(n_new),
                "max_rel_diff": float(max_rel or 0.0), "n_bad": int(n_bad or 0),
                "new_total": int(n_old + n_new)}
    finally:
        con.close()


# --history-stores: 2010-2020 stores copied as hist_<store> snapshot tables.
HIST_PRIMARY_TABLES = {"quarterly_results", "shp_history"}
HIST_SKIP_TABLES = {"build_run", "w4_build_meta"}
# TODO(T-307): ar_2010_2020.db (annual reports 2010-2020) is NOT copied -- not ready.


def resolve_history_stores(paths) -> list[Path]:
    """--history-stores args (files, or a folder of them) -> .db files; ar_* skipped (TODO above)."""
    out: list[Path] = []
    for p in paths or []:
        p = Path(p)
        if p.is_dir():
            for f in sorted(p.glob("*.db")):
                if f.name.startswith("ar_"):
                    print(f"warning: skipping {f.name} (AR 2010-2020 store not ready; see TODO in assemble_snapshot.py)")
                    continue
                out.append(f)
        elif p.is_file():
            out.append(p)
        else:
            raise FileNotFoundError(f"history store not found: {p}")
    return out


def history_snapshot_tables(db_path: Path) -> list[tuple[str, str]]:
    """[(snapshot_table, source_table)] for one history store (primary table keeps the short name)."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name").fetchall()]
    finally:
        con.close()
    return [(f"hist_{db_path.stem}" if t in HIST_PRIMARY_TABLES else f"hist_{db_path.stem}_{t}", t)
            for t in tables if t not in HIST_SKIP_TABLES]


def _history_isins(con: sqlite3.Connection, table: str, cols: list[str]) -> set:
    """Distinct non-empty ISINs of one history table (``isin`` col, else first of ``isins_json``)."""
    if "isin" in cols:
        return {r[0] for r in con.execute(
            f'SELECT DISTINCT isin FROM "{table}" WHERE isin IS NOT NULL AND isin <> \'\'').fetchall()}
    if "isins_json" in cols:
        out = set()
        for (raw,) in con.execute(f'SELECT DISTINCT isins_json FROM "{table}"').fetchall():
            try:
                vals = json.loads(raw) if raw else []
            except (TypeError, ValueError):
                continue
            if isinstance(vals, list) and vals and vals[0]:
                out.add(str(vals[0]))
        return out
    return set()


def history_store_counts(history_dbs, silo_a: Path) -> dict[str, dict]:
    """Per hist table: rows, distinct ISINs, ISINs with no Silo A price, ISINs last priced before 2021."""
    con = duckdb.connect(str(silo_a), read_only=True)
    try:
        last = {i: d for i, d in con.execute(
            "SELECT isin, max(date) FROM px_daily WHERE isin IS NOT NULL GROUP BY isin").fetchall()}
    finally:
        con.close()
    from datetime import date as _date
    cutoff = _date(2021, 1, 1)
    out: dict[str, dict] = {}
    for db in history_dbs:
        src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            for snap_name, table in history_snapshot_tables(db):
                cols = [r[1] for r in src.execute(f"PRAGMA table_info('{table}')").fetchall()]
                isins = _history_isins(src, table, cols)
                out[snap_name] = {
                    "db": db.name, "src_table": table,
                    "rows": sqlite_count(db, table), "distinct_isins": len(isins),
                    "no_silo_a_price": sum(1 for i in isins if i not in last),
                    "last_price_before_2021": sum(1 for i in isins if i in last and last[i] < cutoff)}
        finally:
            src.close()
    return out


def duck_counts(path: Path, tables) -> dict[str, int]:
    """Row counts for many tables over one read-only connection."""
    con = duckdb.connect(str(path), read_only=True)
    try:
        return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        con.close()


def sqlite_tables(path: Path) -> dict[str, list[str]]:
    """{table: [column, ...]} for one SQLite file, read-only (sqlite_stat1/sequence excluded)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        out = {}
        for (tbl,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            out[tbl] = [r[1] for r in con.execute(f"PRAGMA table_info('{tbl}')").fetchall()]
        return out
    finally:
        con.close()


def sqlite_count(path: Path, table: str) -> int:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    finally:
        con.close()


def sort_key(cols: list[str]) -> str:
    first = next((c for c in SORT_PRIORITY if c in cols), None)
    second = next((c for c in SORT_SECONDARY if c in cols and c != first), None)
    if first and second:
        return f'"{first}", "{second}"'
    if first:
        return f'"{first}"'
    return f'"{cols[0]}"' if cols else "1"


KEYED_FLAG_TABLES = {"pib_flags", "policy_flags"}  # run_id + key column, no src_row by design (F38)


def _entry(table, source, kind, silo_file=None, old_n=None, new_n=None, added=None, dropped=None,
           type_changes=None, clashes=None, warnings=None, reason=""):
    return {"table": table, "source": source, "kind": kind, "silo_file": silo_file, "old_n": old_n,
            "new_n": new_n, "cols_added": added or [], "cols_dropped": dropped or [],
            "type_changes": type_changes or [], "clashes": clashes or [], "warnings": warnings or [],
            "reason": reason or REASONS.get(table, CARRIED_REASON if kind == "carry" else "")}


def _cols_diff(old_cols: list[tuple[str, str]], new_cols: list[tuple[str, str]]):
    old_d, new_d = dict(old_cols), dict(new_cols)
    added = [c for c, _ in new_cols if c not in old_d]
    dropped = [c for c, _ in old_cols if c not in new_d]
    changed = [f"{c}: {old_d[c]} -> {new_d[c]}" for c in old_d.keys() & new_d.keys() if old_d[c] != new_d[c]]
    return added, dropped, sorted(changed)


def build_plan(silo_paths: dict[str, Path], old_snapshot: Path, *,
               index_history: Path | None = None, history_stores: list[Path] | None = None) -> list[dict]:
    """Read-only plan: one entry per output table (plus unlisted/standalone notices). Counts included."""
    old_tables = duck_tables(old_snapshot)
    old_counts = duck_counts(old_snapshot, old_tables)
    silo_tables: dict[str, dict[str, Path]] = {}   # silo -> file
    silo_cols: dict[str, dict[str, list[tuple[str, str]]]] = {}
    silo_counts: dict[str, dict[str, int]] = {}
    for silo in ("A", "B", "C"):
        f = resolve_silo_file(silo_paths[silo], silo)
        silo_tables[silo] = {"duck": f}
        silo_cols[silo] = duck_tables(f)
        silo_counts[silo] = duck_counts(f, silo_cols[silo])
    d_root = silo_paths["D"]
    d_files = {p.name: p for p in ([d_root] if d_root.is_file() else sorted(d_root.glob("*.db")))}
    if not d_files:
        raise FileNotFoundError(f"silo D: no .db files at {d_root}")
    d_cols_all: dict[str, dict[str, list[str]]] = {}
    for name, f in d_files.items():
        d_cols_all[name] = sqlite_tables(f)

    plan: list[dict] = []
    owned: dict[str, tuple[str, Path, list[tuple[str, str]]]] = {}  # table -> (silo, file, cols)
    for silo, tables in (("A", SILO_A_TABLES + ["isin_entity"]), ("B", SILO_B_TABLES), ("C", SILO_C_TABLES)):
        for t in tables:
            owned.setdefault(t, (silo, silo_tables[silo]["duck"], silo_cols[silo].get(t, [])))
    for fname, tables in SILO_D_IMPORT.items():
        if fname not in d_files:
            plan.append(_entry(fname, "D", "standalone", silo_file=str(d_files.get(fname, "")),
                               clashes=[f"expected Silo D file {fname} not found under {d_root}"]))
            continue
        for t in tables:
            cols = [(c, "") for c in d_cols_all[fname].get(t, [])]
            owned.setdefault(t, ("D", d_files[fname], cols))

    for table in sorted(owned):
        silo, f, cols = owned[table]
        if table == "isin_entity":
            a_file = silo_tables["A"]["duck"]
            c_file = silo_tables["C"]["duck"]
            merged = duck_merged_isin_entity(a_file, c_file) if cols else None
            plan.append(_entry(table, "assembly", "replace",
                               silo_file=f"{a_file};{c_file}", old_n=old_counts.get(table),
                               new_n=merged["rows"] if merged else None,
                               warnings=[f"segment-aware merge (F40): A wins for {merged['a_isins']} priced ISINs "
                                         f"({merged['a_pairs']} pairs; {merged['conflicts']} ISINs where C's prefix "
                                         f"map disagreed), C equity map keeps {merged['c_rest']} unpriced rows"
                                         ] if merged else ["isin_entity missing in silo A -- assembly merge impossible"]))
            continue
        if not cols:
            plan.append(_entry(table, silo, "replace", silo_file=str(f), old_n=old_counts.get(table),
                               clashes=[f"expected in silo {silo} ({f}) but missing -- assembly would silently keep the old table"]))
            continue
        if table in old_tables:
            added, dropped, changed = _cols_diff(old_tables[table], cols)
            if silo == "D":  # SQLite declared types are not comparable to DuckDB types
                changed = []
            kind = "replace"
        else:
            added, dropped, changed, kind = [c for c, _ in cols], [], [], "add"
        names = [c for c, _ in cols]
        audit_warn = []
        if "run_id" not in names:
            audit_warn.append("clash:missing run_id")
        elif not ({"src_row", "src_doc"} & set(names)) and table not in KEYED_FLAG_TABLES:
            audit_warn.append("clash:missing src_row/src_doc")
        clashes = [f"audit trail defect in silo {silo}: {w.replace('clash:', '')}" for w in audit_warn]
        e = _entry(table, silo, kind, silo_file=str(f), old_n=old_counts.get(table),
                   new_n=silo_counts[silo].get(table) if silo != "D" else None,
                   added=added, dropped=dropped, type_changes=changed, clashes=clashes)
        if silo == "D":
            e["new_n"] = sqlite_count(f, table)
        plan.append(e)

    if index_history is not None:
        ov = index_history_overlap(old_snapshot, index_history)
        old_cols = [c for c, _ in old_tables.get("index_tri", [])]
        added = [c for c in ("kind", "proxy") if c not in old_cols]
        e = _entry("index_tri", "assembly", "replace", silo_file=str(index_history),
                   old_n=old_counts.get("index_tri"), new_n=ov["new_total"], added=added,
                   warnings=[f"--index-history: {ov['n_overlap']} overlap rows vs official index_tri, "
                             f"max rel diff {ov['max_rel_diff']:.2e}, {ov['n_new']} parquet rows added "
                             f"(official rows kept where held)"])
        if ov["n_bad"]:
            e["clashes"] = [f"index-history overlap disagrees on {ov['n_bad']} rows by >0.01% -- assembly refused"]
        plan.append(e)
    for db in history_stores or []:
        for snap_name, src_table in history_snapshot_tables(db):
            e = _entry(snap_name, "history", "add", silo_file=str(db), old_n=None,
                       new_n=sqlite_count(db, src_table),
                       reason=f"2010-2020 history store {db.name} table {src_table} copied at assembly: "
                              f"entity_id via segment-aware map ('isin:'||isin if unmapped, never dropped, "
                              f"no survivor filter), known_at_utc = filing time (fallback rule marked per row)")
            e["src_table"] = src_table
            plan.append(e)

    handled = set(owned) | {"build_run", "freshness", "events", "pit_report", "snapshot_meta"}
    if index_history is not None:
        handled.add("index_tri")
    for table in sorted(set(old_tables) - handled):
        added = [c for c in ("run_id", "src_row") if c not in dict(old_tables[table])]
        plan.append(_entry(table, "old", "carry", silo_file=str(old_snapshot), old_n=old_counts[table],
                           new_n=old_counts[table], added=added))
    # Unlisted tables sitting in silo files: never imported silently.
    listed = {"A": set(SILO_A_TABLES) | {"isin_entity", "build_run"},
              "B": set(SILO_B_TABLES) | {"freshness", "build_run"},
              "C": set(SILO_C_TABLES) | {"build_run"}}
    for silo in ("A", "B", "C"):
        for t in sorted(set(silo_cols[silo]) - listed[silo]):
            plan.append(_entry(t, silo, "unlisted", silo_file=str(silo_tables[silo]["duck"]),
                               warnings=[f"present in silo {silo} but not in the T-307 ownership map -- NOT imported; extend the map to include it"]))
    return _finish_plan(plan, silo_tables, silo_cols, silo_counts, d_files, d_cols_all, old_counts)


def _finish_plan(plan, silo_tables, silo_cols, silo_counts, d_files, d_cols_all, old_counts) -> list[dict]:
    run_rows = sum(silo_counts[s].get("build_run", 0) for s in ("A", "B", "C"))
    for f in d_files.values():
        if "build_run" in sqlite_tables(f):
            run_rows += sqlite_count(f, "build_run")
    b_fresh = silo_counts["B"].get("freshness")
    out = list(plan)
    out.append(_entry("build_run", "assembly", "assembly", old_n=0, new_n=run_rows + 1,
                      warnings=["union of A/B/C/D build_run rows (A carries an extra src_row column) + 1 assembly row"]))
    out.append(_entry("freshness", "assembly", "assembly", old_n=None, new_n=None,
                      warnings=[f"B freshness ({b_fresh} rows, B tables only) superseded: recomputed over every known_at_utc table (F20)"]))
    out.append(_entry("events", "assembly", "assembly", old_n=old_counts.get("events"), new_n=None,
                      warnings=["rebuilt by add_events from assembled tables incl. C symbol_isin_history; new count known only after build"]))
    out.append(_entry("pit_report", "assembly", "assembly", old_n=old_counts.get("pit_report"), new_n=None))
    out.append(_entry("snapshot_meta", "assembly", "assembly", old_n=old_counts.get("snapshot_meta"), new_n=1))
    out.append(_entry("assembly_provenance", "assembly", "assembly", old_n=None, new_n=None))
    for fname, tables in SILO_D_STANDALONE.items():
        if fname in d_files:
            for t in tables:
                if t in d_cols_all.get(fname, {}):
                    out.append(_entry(t, "D", "standalone", silo_file=str(d_files[fname]),
                                      new_n=sqlite_count(d_files[fname], t),
                                      warnings=[f"{fname} is a standalone clean store with no snapshot counterpart (F24/F37) -- NOT copied into the snapshot"]))
    # pit_report: one row per replaced/added/carried table. Provenance: those plus the other
    # assembly-owned tables (build_run, freshness, events, pit_report, snapshot_meta).
    pit_n = len([e for e in out if e["kind"] in ("replace", "add", "carry")])
    for e in out:
        if e["table"] == "pit_report":
            e["new_n"] = pit_n
        if e["table"] == "assembly_provenance":
            e["new_n"] = pit_n + 5
    return sorted(out, key=lambda e: (e["kind"] == "unlisted", e["table"]))


def _fmt_n(v) -> str:
    return "-" if v is None else f"{v:,}"


def print_plan(plan: list[dict], old_snapshot: Path, out: Path, log=print) -> int:
    """Dry-run report: per table source, old/new counts, columns added/dropped, clashes. Returns error count."""
    errors = 0
    log(f"assembly plan: {old_snapshot} -> {out}")
    log(f"{'table':34s} {'src':8s} {'kind':10s} {'old rows':>14s} {'new rows':>14s}  delta")
    for e in plan:
        delta = "-" if e["old_n"] is None or e["new_n"] is None else f"{e['new_n'] - e['old_n']:+,}"
        log(f"{e['table']:34s} {e['source']:8s} {e['kind']:10s} {_fmt_n(e['old_n']):>14s} {_fmt_n(e['new_n']):>14s}  {delta}")
        if e["cols_added"]:
            log(f"    columns added ({len(e['cols_added'])}): {', '.join(e['cols_added'])}")
        if e["cols_dropped"]:
            log(f"    columns dropped ({len(e['cols_dropped'])}): {', '.join(e['cols_dropped'])}")
        for tc in e["type_changes"]:
            log(f"    TYPE CHANGE: {tc}")
        for w in e["warnings"]:
            log(f"    note: {w}")
        for c in e["clashes"]:
            errors += 1
            log(f"    CLASH: {c}")
    log(f"tables: {len(plan)} plan entries; clashes/errors: {errors}")
    return errors


def reconcile_markdown(plan: list[dict], old_snapshot: Path, out: Path, *, actual: bool,
                       history_counts: dict | None = None) -> str:
    """Old vs new counts per table with the finding behind each difference (T-307 deliverable 2)."""
    mode = "ACTUAL (built file)" if actual else "PLANNED (dry-run; real build not run yet)"
    lines = [f"# Assembly reconcile: truth_2026-12-08 -> {out.name} ({mode})", "",
             f"Old snapshot: `{old_snapshot}`. New snapshot: `{out}`. Mode: {mode}.",
             "Generated by `reality_engine/research/assemble_snapshot.py --reconcile`.", "",
             "| table | source | old rows | new rows | delta | why |",
             "|---|---|---:|---:|---:|---|"]
    for e in plan:
        if e["kind"] in ("unlisted", "standalone"):
            continue
        delta = "-" if e["old_n"] is None or e["new_n"] is None else f"{e['new_n'] - e['old_n']:+,}"
        lines.append(f"| {e['table']} | {e['source']} ({e['kind']}) | {_fmt_n(e['old_n'])} | {_fmt_n(e['new_n'])} | {delta} | {e['reason']} |")
    extra = [e for e in plan if e["kind"] in ("unlisted", "standalone")]
    if extra:
        lines += ["", "## Not imported", ""]
        for e in extra:
            lines.append(f"- `{e['table']}` (silo {e['source']}, {e['kind']}): "
                         + "; ".join(e["warnings"] or e["clashes"]))
    clash = [e for e in plan if e["clashes"]]
    if clash:
        lines += ["", "## Clashes", ""]
        for e in clash:
            lines.append(f"- `{e['table']}`: " + "; ".join(e["clashes"]))
    if history_counts:
        lines += ["", "## History stores 2010-2020 (no survivor filter)", "",
                  "| snapshot table | source db.table | rows | distinct ISINs | ISINs with no Silo A price | ISINs last priced before 2021 |",
                  "|---|---|---:|---:|---:|---:|"]
        for name in sorted(history_counts):
            h = history_counts[name]
            lines.append(f"| {name} | {h['db']}.{h['src_table']} | {h['rows']:,} | {h['distinct_isins']:,} "
                         f"| {h['no_silo_a_price']:,} | {h['last_price_before_2021']:,} |")
        lines.append("")
    changed = [e for e in plan if e["old_n"] is not None and e["new_n"] is not None and e["new_n"] != e["old_n"]
              and e["kind"] in ("replace", "add", "carry")]
    lines += ["", f"Tables with a count change: {len(changed)} "
              f"(of {len([e for e in plan if e['kind'] in ('replace', 'add', 'carry')])} replaced/added/carried). "
              "Schema changes (columns added/dropped) are in the dry-run report; "
              "the built file's own record is its `assembly_provenance` table.", ""]
    return "\n".join(lines)


def check_guards(silo_paths: dict[str, Path], old_snapshot: Path, out: Path, *, dry_run: bool,
                 extra_inputs=()) -> list[str]:
    """Refusals that protect the old snapshot and the silos. Empty list = safe to proceed."""
    problems = []
    if not old_snapshot.exists():
        problems.append(f"old snapshot not found: {old_snapshot}")
    out_r = out.resolve()
    if out_r == old_snapshot.resolve():
        problems.append("refusing: --out is the old snapshot (never overwrite truth_2026-12-08)")
    silo_files = []
    for silo in ("A", "B", "C"):
        try:
            silo_files.append(resolve_silo_file(silo_paths[silo], silo))
        except FileNotFoundError as e:
            problems.append(str(e))
    seen = set()
    for f in silo_files:
        if f.resolve() in seen:
            problems.append(f"refusing: silo file given twice: {f}")
        seen.add(f.resolve())
        if out_r == f.resolve():
            problems.append("refusing: --out is a silo file")
        if out_r == old_snapshot.resolve():
            pass
    if len(seen) != len(silo_files):
        problems.append("refusing: A/B/C must be three distinct silo files")
    for f in extra_inputs:
        if out_r == Path(f).resolve():
            problems.append(f"refusing: --out is an input file: {f}")
    if out.exists() and not dry_run:
        problems.append(f"refusing: --out already exists ({out}); the assembly writes one new file -- delete or rename it first")
    if out.exists() and dry_run:
        problems.append(f"note: --out already exists ({out}); dry-run is read-only, the real build will refuse until it is moved")
    return problems


def _main_tables(con) -> set:
    """Tables in the output database only (attached silo/old catalogs must not count)."""
    return {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='main' "
        "AND table_catalog = current_database()").fetchall()}


def _ensure_pit_columns(con, table: str, source_col: str = "filed_at") -> None:
    """Re-derive known_at_* from filed_at exactly as snapshot_research_tables.pit() did (cc_* from Silo D)."""
    cols = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()]
    if "known_at_utc" in cols or source_col not in cols:
        return
    con.execute(f"ALTER TABLE {table} ADD COLUMN known_at_src VARCHAR")
    con.execute(f"ALTER TABLE {table} ADD COLUMN known_at_utc TIMESTAMP")
    con.execute(f"ALTER TABLE {table} ADD COLUMN known_at_precision VARCHAR")
    con.execute(f"UPDATE {table} SET known_at_src = CAST({source_col} AS VARCHAR), "
                f"known_at_utc = ist_utc(CAST({source_col} AS VARCHAR)), "
                f"known_at_precision = pit_prec(CAST({source_col} AS VARCHAR))")


def _copy_duck_table(con, alias: str, table: str, cols: list[str]) -> None:
    con.execute(f'CREATE TABLE "{table}" AS SELECT * FROM {alias}."{table}" ORDER BY {sort_key(cols)}')


def _copy_duck_isin_entity(con, alias: str, cols: list[str]) -> None:
    """Copy Silo C ``isin_entity`` equity-only (F15); verbatim copy kept the non-equity ISINs."""
    ref = f'{alias}."isin_entity"'
    where = equity_isin_where(ref) if "isin" in cols else "TRUE"
    con.execute(f'CREATE TABLE "isin_entity" AS SELECT * FROM {ref} WHERE {where} ORDER BY {sort_key(cols)}')


def _stamp_isin_entity_windows(con) -> None:
    """valid_from/valid_to on isin_entity = the Silo A px window of each (isin, entity_id) pair.

    T-307 r2: panel merges pick the segment whose window holds the filing date
    (identity.entity_for_isin), so the assembled map carries the windows. Pairs with no
    Silo A px rows (C-only unpriced ISINs) stay NULL = open-ended.
    """
    cols = [r[0] for r in con.execute('DESCRIBE "isin_entity"').fetchall()]
    for col in ("valid_from", "valid_to"):
        if col not in cols:
            con.execute(f'ALTER TABLE "isin_entity" ADD COLUMN "{col}" DATE')
    a_tables = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='main' "
        "AND table_catalog='silo_a' AND table_name='px_daily'").fetchall()}
    if a_tables:
        con.execute(
            'UPDATE "isin_entity" i SET valid_from = w.lo, valid_to = w.hi FROM ('
            'SELECT isin, entity_id, min(CAST(date AS DATE)) AS lo, max(CAST(date AS DATE)) AS hi '
            'FROM silo_a."px_daily" WHERE isin IS NOT NULL GROUP BY isin, entity_id) w '
            'WHERE w.isin = i.isin AND w.entity_id = i.entity_id')


def _build_merged_isin_entity(con) -> None:
    """Segment-aware isin_entity (F40): Silo A assignments win for priced ISINs, C keeps the rest.

    Both sides F15 equity-filtered. Reused ISINs (Silo A assigns two segment entities,
    disjoint px windows) keep both pairs; exact (isin, entity_id) duplicates collapse.
    Column universe = Silo C's; a priced row missing a column gets NULL there.
    valid_from/valid_to (T-307 r2) stamp each pair's Silo A px window for the panel's
    time-aware pick.
    """
    silo_tables_seen = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='main' "
        "AND table_catalog='silo_a'").fetchall()}
    if "isin_entity" not in silo_tables_seen:
        cols = [r[0] for r in con.execute('DESCRIBE silo_c."isin_entity"').fetchall()]
        _copy_duck_isin_entity(con, "silo_c", cols)
        _stamp_isin_entity_windows(con)
        return
    c_cols = [r[0] for r in con.execute('DESCRIBE silo_c."isin_entity"').fetchall()]
    a_cols = {r[0] for r in con.execute('DESCRIBE silo_a."isin_entity"').fetchall()}
    sel_a = ", ".join(f'"{c}"' if c in a_cols else f'NULL AS "{c}"' for c in c_cols)
    sel_c = ", ".join(f'"{c}"' for c in c_cols)
    aw = equity_isin_where('silo_a."isin_entity"') if "isin" in a_cols else "TRUE"
    cw = equity_isin_where('silo_c."isin_entity"') if "isin" in c_cols else "TRUE"
    con.execute(
        f'CREATE TABLE "isin_entity" AS SELECT {", ".join(c_cols)} FROM ('
        f'SELECT *, row_number() OVER (PARTITION BY isin, entity_id ORDER BY isin) AS _rn FROM ('
        f'SELECT {sel_a} FROM silo_a."isin_entity" WHERE {aw} '
        f'UNION ALL SELECT {sel_c} FROM silo_c."isin_entity" WHERE {cw} '
        f'AND isin NOT IN (SELECT isin FROM silo_a."isin_entity"))) '
        f'WHERE _rn = 1 ORDER BY {sort_key(c_cols)}')
    _stamp_isin_entity_windows(con)


SEGMENT_LABEL_TABLES = ("reg30_entity_map", "company_industry", "unlabelled_entities")


def _main_cols(con, table: str) -> list[str]:
    """Columns of a main-database table ([] when absent)."""
    if table not in _main_tables(con):
        return []
    return [r[0] for r in con.execute(f'DESCRIBE "{table}"').fetchall()]


def _to_date(v):
    from datetime import date, datetime
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _seg_isins_and_windows(con, entity_id: str) -> tuple[list[str], dict]:
    """Segment ISINs (merged isin_entity, else px_daily) + per-ISIN px windows for one entity."""
    isins: list[str] = []
    if {"isin", "entity_id"} <= set(_main_cols(con, "isin_entity")):
        isins = [r[0] for r in con.execute(
            'SELECT DISTINCT isin FROM "isin_entity" WHERE entity_id = ? AND isin IS NOT NULL ORDER BY isin',
            [entity_id]).fetchall()]
    windows: dict[str, tuple] = {}
    if {"entity_id", "isin", "date"} <= set(_main_cols(con, "px_daily")):
        for isin, lo, hi in con.execute(
            'SELECT isin, min(CAST(date AS DATE)), max(CAST(date AS DATE)) FROM "px_daily" '
            'WHERE entity_id = ? AND isin IS NOT NULL GROUP BY isin', [entity_id]).fetchall():
            windows[isin] = (_to_date(lo), _to_date(hi))
        if not isins:
            isins = sorted(windows)
    for isin in isins:
        windows.setdefault(isin, (None, None))
    return isins, windows


def _pick_segment_code(con, entity_id: str, isins: list[str], windows: dict, kind: str):
    """(code, src_detail) for one segment from its OWN ISINs only (never a prefix sibling's code).

    kind 'symbol' sources: nse_symbol_isin, symbol_isin_history(NSE), px_daily.symbol, security_master.
    kind 'scrip' sources: bse_code_isin, symbol_isin_history(BSE), security_master.
    Rows valid in the segment's px window win; otherwise the latest row for the ISIN (same ISIN,
    so still this company's own code -- held master windows are observation windows).
    """
    if not isins:
        return None, ""
    ph = ", ".join("?" * len(isins))

    def best(rows):
        def key(r):
            code, isin, first, last, _sr = r
            lo, hi = windows.get(isin, (None, None))
            f, l = _to_date(first), _to_date(last)
            overlap = 1 if (hi is None or f is None or f <= hi) and (lo is None or l is None or l >= lo) else 0
            return (overlap, f or lo or _to_date("1900-01-01"), l or hi or _to_date("1900-01-01"), str(code))
        if not rows:
            return None, ""
        code, isin, first, last, sr = max(rows, key=key)
        return str(code), (sr or f"{isin}:{code}:{first}")

    if kind == "symbol":
        srcs = [("nse_symbol_isin", "symbol", f"SELECT symbol, isin, first_date, last_date, src_row "
                  f'FROM "nse_symbol_isin" WHERE isin IN ({ph})'),
                ("symbol_isin_history", "symbol", f"SELECT symbol, isin, first_date, last_date, src_row "
                  f"FROM \"symbol_isin_history\" WHERE exchange='NSE' AND isin IN ({ph})")]
    else:
        srcs = [("bse_code_isin", "sc_code", f"SELECT sc_code, isin, first_date, last_date, src_row "
                  f'FROM "bse_code_isin" WHERE isin IN ({ph})'),
                ("symbol_isin_history", "symbol", f"SELECT symbol, isin, first_date, last_date, src_row "
                  f"FROM \"symbol_isin_history\" WHERE exchange='BSE' AND isin IN ({ph})")]
    for table, code_col, sql in srcs:
        cols = set(_main_cols(con, table))
        need = {code_col, "isin"} | ({"exchange"} if table == "symbol_isin_history" else set())
        if not need <= cols:
            continue
        full = ", ".join([code_col, "isin",
                          "first_date" if "first_date" in cols else "NULL",
                          "last_date" if "last_date" in cols else "NULL",
                          "src_row" if "src_row" in cols else "NULL"])
        q = sql.replace(f"SELECT {code_col}, isin, first_date, last_date, src_row", f"SELECT {full}")
        rows = con.execute(q, isins).fetchall()
        rows = [r for r in rows if r[0] is not None and str(r[0]).strip() != ""]
        got = best(rows)
        if got[0]:
            return got
    if kind == "symbol" and {"entity_id", "symbol"} <= set(_main_cols(con, "px_daily")):
        r = con.execute(
            'SELECT CAST(symbol AS VARCHAR), count(*) c FROM "px_daily" WHERE entity_id = ? '
            "AND symbol IS NOT NULL AND trim(CAST(symbol AS VARCHAR)) <> '' "
            "GROUP BY 1 ORDER BY c DESC, 1 LIMIT 1", [entity_id]).fetchone()
        if r:
            return str(r[0]), f"px_daily:{entity_id}:{r[0]}"
    sm_cols = set(_main_cols(con, "security_master"))
    sm_col = "nse_symbol" if kind == "symbol" else "bse_code"
    if {"isin", sm_col} <= sm_cols:
        r = con.execute(
            f'SELECT CAST("{sm_col}" AS VARCHAR) FROM "security_master" WHERE isin IN ({ph}) '
            f"AND \"{sm_col}\" IS NOT NULL LIMIT 1", isins).fetchone()
        if r and str(r[0]).strip():
            return str(r[0]), f"security_master:{isins[0]}:{r[0]}"
    return None, ""


def _segment_code_sources_exist(con) -> bool:
    """True when at least one derivation source table has its usable columns (real silos do; stubs skip)."""
    for table, cols in (("nse_symbol_isin", {"symbol", "isin"}), ("bse_code_isin", {"sc_code", "isin"}),
                        ("symbol_isin_history", {"symbol", "isin", "exchange"}),
                        ("px_daily", {"entity_id", "symbol"})):
        if cols <= set(_main_cols(con, table)):
            return True
    return False


def _segment_reg30_rows(con, run_id: str) -> list[dict]:
    """reg30 rows for priced entities Silo C never wrote (F40 segment entities, T-307)."""
    px_entities = sorted({r[0] for r in con.execute(
        'SELECT DISTINCT entity_id FROM "px_daily" WHERE entity_id IS NOT NULL').fetchall()})
    have = {r[0] for r in con.execute('SELECT entity_id FROM "reg30_entity_map"').fetchall()}
    ann_ents: set = set()
    if "entity_id" in _main_cols(con, "reg30_announcements"):
        ann_ents = {r[0] for r in con.execute(
            'SELECT DISTINCT entity_id FROM "reg30_announcements"').fetchall()}
    rows = []
    for ent in px_entities:
        if ent in have:
            continue
        isins, windows = _seg_isins_and_windows(con, ent)
        symbol, sym_src = _pick_segment_code(con, ent, isins, windows, "symbol")
        scrip, scrip_src = _pick_segment_code(con, ent, isins, windows, "scrip")
        if scrip:
            source = "bse_ann"
        elif ent in ann_ents:
            source = "nse_announcements"
        elif symbol:
            source = "nse_missing"
        else:
            source = "none_in_window"
        detail = "|".join(x for x in (sym_src, scrip_src) if x) or "no_code_for_segment_isins"
        rows.append({
            "entity_id": ent, "isins": isins, "nse_symbol": symbol, "bse_scrip_cd": scrip,
            "has_bse_mapping": bool(scrip), "announcement_source": source,
            "src_row": f"reg30_entity_map_segment:{ent}|{detail}", "run_id": run_id})
    return rows


def _segment_sector_rows(con, run_id: str) -> tuple[list[dict], list[dict]]:
    """(label copies, unlabelled rows) for priced entities in neither sector table (T-307).

    A label copy keeps the segment ISIN's OWN company_industry row (same ISIN, entity corrected
    to the segment) -- never a same-prefix different-ISIN label, except a type-'13' DVR line whose
    ordinary same-issuer '01' line supplies the label (row carries the '01' ISIN).
    """
    px_entities = sorted({r[0] for r in con.execute(
        'SELECT DISTINCT entity_id FROM "px_daily" WHERE entity_id IS NOT NULL').fetchall()})
    labelled = {r[0] for r in con.execute('SELECT DISTINCT entity_id FROM "company_industry"').fetchall()}
    unlab = {r[0] for r in con.execute('SELECT DISTINCT entity_id FROM "unlabelled_entities"').fetchall()}
    ci_cols = _main_cols(con, "company_industry")
    px_end: dict = {}
    if {"isin", "date"} <= set(_main_cols(con, "px_daily")):
        px_end = {r[0]: _to_date(r[1]) for r in con.execute(
            'SELECT isin, max(CAST(date AS DATE)) FROM "px_daily" WHERE isin IS NOT NULL GROUP BY isin').fetchall()}
    labels_out, unlab_out = [], []
    for ent in px_entities:
        if ent in labelled or ent in unlab:
            continue
        isins, windows = _seg_isins_and_windows(con, ent)
        if not isins:
            continue
        own01 = [i for i in isins if str(i)[7:9] == "01"]
        cand = []
        if own01:
            qph = ", ".join("?" * len(own01))
            cur = con.execute(
                f'SELECT {", ".join(chr(34) + c + chr(34) for c in ci_cols)} FROM "company_industry" '
                f"WHERE isin IN ({qph})", own01)
            cand = [dict(zip(ci_cols, r)) for r in cur.fetchall()]
            cand.sort(key=lambda d: (px_end.get(d["isin"]) or _to_date("1900-01-01"),
                                     int(d.get("label_pit") or 0), str(d["isin"])), reverse=True)
        dvr_from = None
        if not cand and own01 == [] and isins and all(str(i)[7:9] == "13" for i in isins):
            prefix = str(isins[0])[:7]
            cur = con.execute(
                f'SELECT {", ".join(chr(34) + c + chr(34) for c in ci_cols)} FROM "company_industry" '
                "WHERE substr(isin, 1, 7) = ? AND substr(isin, 8, 2) = '01'", [prefix])
            pref = [dict(zip(ci_cols, r)) for r in cur.fetchall()]

            def _conc(d):
                lo, hi = windows.get(isins[0], (None, None))
                pe = px_end.get(d["isin"])
                return 1 if (pe is None or lo is None or pe >= lo) and (hi is None or pe is None or pe <= hi) else 0
            pref.sort(key=lambda d: (_conc(d), px_end.get(d["isin"]) or _to_date("1900-01-01"),
                                     int(d.get("label_pit") or 0), str(d["isin"])), reverse=True)
            cand = pref[:1]
            dvr_from = str(isins[0]) if cand else None
        if cand:
            row = dict(cand[0])
            orig_src = row.get("src_row") or f"company_industry:{row.get('isin')}"
            row["entity_id"] = ent
            row["run_id"] = run_id
            row["src_row"] = (f"company_industry_segment:{ent}|from:{orig_src}"
                              + (f"|dvr_same_issuer:{dvr_from}" if dvr_from else ""))
            labels_out.append(row)
        else:
            for isin in isins:
                unlab_out.append({
                    "entity_id": ent, "isin": isin, "reason": "f40_segment_unlabelled",
                    "src_row": f"unlabelled_segment:{ent}:{isin}", "run_id": run_id})
    return labels_out, unlab_out


def _insert_rows(con, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = [c for c in _main_cols(con, table) if any(c in r for r in rows)]
    if not cols:
        return
    ph = ", ".join("?" * len(cols))
    con.executemany(
        f'INSERT INTO "{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({ph})',
        [tuple(r.get(c) for c in cols) for r in rows])


def _apply_segment_label_step(con, run_id: str, log=print) -> dict:
    """T-307 (F40): after the segment-aware isin_entity merge, cover every priced entity in
    reg30_entity_map and in the sector tables (labelled by its own ISIN, else unlabelled).

    Returns {table: rows_added} when the step ran, {} when skipped (stub/minimal schemas).
    Codes and labels come from the segment's own ISINs only, so a relisting segment (new
    company, same issuer prefix) never inherits the predecessor's codes or label.
    """
    main = _main_tables(con)
    need = {"isin_entity", "px_daily", "reg30_entity_map", "company_industry", "unlabelled_entities"}
    if not need <= main:
        log("  segment-label step: skipped (a required table is absent)")
        return {}
    if not ({"isin", "entity_id"} <= set(_main_cols(con, "isin_entity"))
            and {"entity_id", "isin"} <= set(_main_cols(con, "px_daily"))
            and "entity_id" in _main_cols(con, "reg30_entity_map")
            and {"isin", "entity_id"} <= set(_main_cols(con, "company_industry"))
            and {"entity_id", "isin"} <= set(_main_cols(con, "unlabelled_entities"))
            and _segment_code_sources_exist(con)):
        log("  segment-label step: skipped (derivation columns absent -- stub schema)")
        return {}
    reg_rows = _segment_reg30_rows(con, run_id)
    _insert_rows(con, "reg30_entity_map", reg_rows)
    lab_rows, unlab_rows = _segment_sector_rows(con, run_id)
    _insert_rows(con, "company_industry", lab_rows)
    _insert_rows(con, "unlabelled_entities", unlab_rows)
    counts = {"reg30_entity_map": len(reg_rows), "company_industry": len(lab_rows),
              "unlabelled_entities": len(unlab_rows)}
    log(f"  segment-label step (T-307/F40): reg30 +{counts['reg30_entity_map']}, "
        f"labelled +{counts['company_industry']}, unlabelled +{counts['unlabelled_entities']}")
    return counts


INDEX_TRI_COLS = ["index_name", "date", "tri", "price", "source", "method", "fetched_at", "run_id", "src_row"]


def _copy_merged_index_tri(con, old_snapshot: Path, parquet: Path, run_id: str) -> None:
    """index_tri = official rows where held, else --index-history parquet rows (kind/proxy kept)."""
    pq = f"read_parquet('{parquet.as_posix().replace(chr(39), chr(39) * 2)}')"
    old_cols = {c for c, _ in duck_tables(old_snapshot).get("index_tri", [])}
    if old_cols:
        # A raw (unassembled) old snapshot carries no run_id/src_row: stamp the assembly run_id and a
        # derived src_row, as every carried table gets (truth_2026-12-12 build, 11 Dec).
        fill = {"run_id": f"'{run_id}'",
                "src_row": "'index_tri:' || o.index_name || ':' || CAST(o.date AS VARCHAR)"}
        sel_old = ", ".join(
            (f'CAST(o."{c}" AS VARCHAR) AS "{c}"' if c == "date" else
             f'CAST(o."{c}" AS DOUBLE) AS "{c}"' if c in ("tri", "price") else f'o."{c}" AS "{c}"')
            if c in old_cols else (f'{fill[c]} AS "{c}"' if c in fill else f"NULL AS \"{c}\"")
            for c in INDEX_TRI_COLS)
        rk = "o.run_id" if "run_id" in old_cols else "NULL"
        official = (f'SELECT {sel_old}, k.kind AS kind, NULL AS proxy, {rk} AS _rk FROM old_snap."index_tri" o '
                    f'LEFT JOIN (SELECT index_name, any_value(kind) AS kind FROM {pq} GROUP BY index_name) k '
                    f'ON k.index_name = o.index_name')
        exists = ('EXISTS (SELECT 1 FROM old_snap."index_tri" o WHERE o.index_name = p.index_name '
                  'AND o.date = CAST(p.date AS VARCHAR))')
    else:
        official = None
        exists = "FALSE"
    parquet_rows = (
        f"SELECT p.index_name, CAST(p.date AS VARCHAR) AS date, p.value AS tri, NULL::DOUBLE AS price, "
        f"p.source, 'index_history_parquet' AS method, NULL::VARCHAR AS fetched_at, "
        f"'{run_id}' AS run_id, 'index_history:' || p.index_name || ':' || CAST(p.date AS VARCHAR) AS src_row, "
        f"p.kind, p.proxy, NULL AS _rk FROM {pq} p WHERE NOT {exists}")
    if official:
        con.execute(f'CREATE TABLE "index_tri" AS SELECT {", ".join(INDEX_TRI_COLS + ["kind", "proxy"])} '
                    f'FROM ({official} UNION ALL {parquet_rows}) ORDER BY index_name, date')
    else:
        con.execute(f'CREATE TABLE "index_tri" AS SELECT {", ".join(INDEX_TRI_COLS + ["kind", "proxy"])} '
                    f'FROM ({parquet_rows}) ORDER BY index_name, date')


def _history_entity_maps(con):
    """Segment-aware ISIN -> entity maps for history rows, from the attached silos.

    A side: px_daily (isin, entity_id) windows as identity.segment_windows (reused ISINs
    keep both segment windows). C side: equity-filtered isin_entity (unpriced ISINs).
    A wins where it assigns; the pick itself is the shared identity.entity_for_isin.
    """
    a_rows = con.execute(
        'SELECT isin, entity_id, min(CAST(date AS DATE)), max(CAST(date AS DATE)) FROM silo_a."px_daily" '
        'WHERE isin IS NOT NULL GROUP BY isin, entity_id').fetchall()
    a_windows = segment_windows(a_rows)
    c_map = dict(con.execute(
        'SELECT isin, entity_id FROM silo_c."isin_entity" WHERE '
        + equity_isin_where('silo_c."isin_entity"')).fetchall())
    return a_windows, c_map


def _hist_entity_for(isin, known_date, a_windows, c_map):
    if not isin:
        return None
    picked = entity_for_isin(a_windows, isin, known_date)
    if picked is not None:
        return picked
    if isin in c_map:
        return c_map[isin]
    return f"isin:{isin}"


def _hist_known_at(row_getter, cols):
    """(known_at_utc_naive, known_at_src, rule, ist_date) from a history row's filing-time columns.

    Rule: published_at (results/dated) or broadcast_at (shp) is the filing time; if a row
    has none, published_date then submission_date at 00:00 IST, marked '<col>_fallback';
    if none of them either, known_at stays NULL, marked 'missing_no_filing_time'.
    """
    from datetime import datetime, timedelta
    primary = "published_at" if "published_at" in cols else "broadcast_at" if "broadcast_at" in cols else None
    chain = ([primary] if primary else []) + [c for c in ("published_date", "submission_date") if c in cols]
    for col in chain:
        raw = row_getter(col)
        if raw is None or (isinstance(raw, float) and raw != raw) or str(raw).strip() in ("", "NaT", "None"):
            continue
        text = str(raw).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "").replace(" ", "T"))
        except ValueError:
            continue
        if len(text) <= 10:  # date-only fallback: midnight IST
            ist_date = dt.date()
        else:
            ist_date = dt.date()
        rule = col if col == primary else f"{col}_fallback"
        return dt - timedelta(hours=5, minutes=30), text, rule, ist_date
    return None, None, "missing_no_filing_time", None


def _copy_history_table(con, db_path: Path, src_table: str, snap_name: str, run_id: str, hist_maps) -> None:
    """Copy one history-store table: entity_id (segment map), known_at_utc + rule, assembly run_id, src_row."""
    import pandas as pd
    a_windows, c_map = hist_maps
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        df = pd.read_sql_query(f'SELECT * FROM "{src_table}"', src)
    finally:
        src.close()
    if "run_id" in df.columns:
        df = df.rename(columns={"run_id": "src_run_id"})
    cols = list(df.columns)
    entity_ids, knowns, known_srcs, rules = [], [], [], []
    for i in range(len(df)):
        row = df.iloc[i]
        getter = lambda c, row=row: row[c] if c in row.index else None  # noqa: E731
        if "isin" in cols:
            isin = row["isin"]
            isin = None if isin is None or (isinstance(isin, float) and isin != isin) or str(isin).strip() == "" else str(isin)
        elif "isins_json" in cols:
            try:
                vals = json.loads(row["isins_json"]) if pd.notna(row["isins_json"]) else []
            except (TypeError, ValueError):
                vals = []
            isin = str(vals[0]) if isinstance(vals, list) and vals and vals[0] else None
        else:
            isin = None
        known_utc, known_src, rule, ist_date = _hist_known_at(getter, cols)
        entity_ids.append(_hist_entity_for(isin, ist_date, a_windows, c_map))
        knowns.append(known_utc)
        known_srcs.append(known_src)
        rules.append(rule)
    df["entity_id"] = entity_ids
    df["known_at_utc"] = pd.to_datetime(pd.Series(knowns, dtype=object))
    df["known_at_src"] = known_srcs
    df["known_at_rule"] = rules
    df["run_id"] = run_id
    if "src_row" in df.columns:
        df["src_row"] = [f"{src_table}:{r}" if pd.notna(r) and str(r) != "" else f"{src_table}:{i}"
                         for i, r in enumerate(df["src_row"])]
    else:
        df["src_row"] = [f"{src_table}:{i}" for i in range(len(df))]
    out_cols = list(df.columns)
    con.register("_hist_stage", df)
    try:
        con.execute(f'CREATE TABLE "{snap_name}" AS SELECT * FROM _hist_stage ORDER BY {sort_key(out_cols)}')
    finally:
        con.unregister("_hist_stage")


def _copy_sqlite_table(con, path: Path, table: str) -> None:
    import pandas as pd
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        df = pd.read_sql_query(f'SELECT * FROM "{table}"', src)
    finally:
        src.close()
    cols = list(df.columns)
    con.register("_d_stage", df)
    try:
        con.execute(f'CREATE TABLE "{table}" AS SELECT * FROM _d_stage ORDER BY {sort_key(cols)}')
    finally:
        con.unregister("_d_stage")


def _copy_carry_table(con, table: str, old_cols: list[str], run_id: str) -> None:
    extra = []
    if "run_id" not in old_cols:
        extra.append(f"'{run_id}' AS run_id")
    if "src_row" not in old_cols:
        key = sort_key(old_cols).split(",")[0].strip().strip('"')
        extra.append(f"'{table}:' || CAST(\"{key}\" AS VARCHAR) AS src_row")
    sel = "*" + (", " + ", ".join(extra) if extra else "")
    con.execute(f'CREATE TABLE "{table}" AS SELECT {sel} FROM old_snap."{table}" ORDER BY {sort_key(old_cols)}')


def _stamp_events(con, run_id: str) -> None:
    """Rebuilt ``events`` rows carry the assembly run_id and a src_row (A_check_1 fix)."""
    cols = {r[0] for r in con.execute('DESCRIBE "events"').fetchall()}
    if "run_id" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN run_id VARCHAR")
    if "src_row" not in cols:
        con.execute("ALTER TABLE events ADD COLUMN src_row VARCHAR")
    con.execute("UPDATE events SET run_id = COALESCE(run_id, ?), "
                "src_row = COALESCE(src_row, 'events:' || CAST(rowid AS VARCHAR))", [run_id])


def build(silo_paths: dict[str, Path], old_snapshot: Path, out: Path, plan: list[dict], *,
          skip_events_rebuild: bool = False, index_history: Path | None = None,
          history_stores: list[Path] | None = None, log=print) -> str:
    """Assemble the new snapshot into ``out`` (via out.building + rename). Returns the assembly run_id."""
    from reality_engine.scripts.snapshot_research_tables import MACROS
    problems = [p for p in check_guards(silo_paths, old_snapshot, out, dry_run=False) if p.startswith("refusing")]
    clashes = [f"{e['table']}: {c}" for e in plan for c in e["clashes"]]
    if problems or clashes:
        raise SystemExit("assembly refused:\n" + "\n".join(problems + clashes))
    silo_files = {s: resolve_silo_file(silo_paths[s], s) for s in ("A", "B", "C")}
    d_root = silo_paths["D"]
    d_files = {p.name: p for p in ([d_root] if d_root.is_file() else sorted(d_root.glob("*.db")))}
    inputs = [old_snapshot] + list(silo_files.values()) + list(d_files.values())
    if index_history is not None:
        inputs.append(index_history)
    inputs += list(history_stores or [])
    run = BuildRun.start(method="assemble_snapshot (W1 assembly, T-307)", script=__file__,
                         reason="one-time assembly of truth_2026-12-10 from silos A/B/C/D + carry-over from truth_2026-12-08",
                         input_files=[str(p) for p in inputs])
    out.parent.mkdir(parents=True, exist_ok=True)
    building = out.with_name(out.name + ".building")
    building.unlink(missing_ok=True)
    tmpdir = out.parent / "duckdb_tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    began = datetime.now(timezone.utc).replace(tzinfo=None)
    con = duckdb.connect(str(building))
    seconds: dict[str, float] = {}
    try:
        con.execute("SET preserve_insertion_order=false")
        con.execute("SET memory_limit='4GB'")
        con.execute(f"SET temp_directory='{tmpdir.as_posix()}'")
        for m in MACROS:
            con.execute(m)
        con.execute(f"ATTACH '{old_snapshot.as_posix()}' AS old_snap (READ_ONLY)")
        for silo, f in silo_files.items():
            con.execute(f"ATTACH '{f.as_posix()}' AS silo_{silo.lower()} (READ_ONLY)")
        run.write(con)
        hist_maps = (_history_entity_maps(con)
                     if any(e["source"] == "history" for e in plan) else None)
        for e in plan:
            if e["kind"] not in ("replace", "add", "carry"):
                continue
            t0 = time.time()
            table = e["table"]
            if e["kind"] == "carry":
                old_cols = [c for c, _ in duck_tables(old_snapshot)[table]]
                _copy_carry_table(con, table, old_cols, run.run_id)
            elif e["source"] == "D":
                _copy_sqlite_table(con, Path(e["silo_file"]), table)
                if table in ("cc_docs", "cc_items"):
                    _ensure_pit_columns(con, table)
            elif table == "isin_entity" and e["source"] == "assembly":
                _build_merged_isin_entity(con)
            elif table == "index_tri" and e["source"] == "assembly":
                _copy_merged_index_tri(con, old_snapshot, Path(e["silo_file"]), run.run_id)
            elif e["source"] == "history":
                _copy_history_table(con, Path(e["silo_file"]), e.get("src_table", table), table,
                                    run.run_id, hist_maps)
            else:
                cols = [c for c, _ in duck_tables(Path(e["silo_file"]))[table]]
                if table == "isin_entity":
                    _build_merged_isin_entity(con)
                else:
                    _copy_duck_table(con, f"silo_{e['source'].lower()}", table, cols)
            seconds[table] = round(time.time() - t0, 1)
            log(f"  {table}: {_fmt_n(con.execute(f'SELECT count(*) FROM \"{table}\"').fetchone()[0])} rows ({seconds[table]}s)")
        # T-307 (F40): segment entities (Silo A relisting/DVR splits) are absent from Silo C's
        # prefix-keyed reg30_entity_map / company_industry; cover every priced entity from its
        # own ISINs now that the merged isin_entity and copied tables are in place.
        seg_counts = _apply_segment_label_step(con, run.run_id, log)
        if seg_counts:
            for e in plan:
                if e["table"] in SEGMENT_LABEL_TABLES:
                    e["new_n"] = con.execute(f'SELECT count(*) FROM "{e["table"]}"').fetchone()[0]
                    e["_segment_step"] = True
                    e["warnings"] = list(e["warnings"]) + [
                        f"T-307 segment-label step added {seg_counts.get(e['table'], 0)} rows "
                        "(F40 segment entities covered from their own ISINs)"]
        # build_run: union of silo rows (standard 14 cols; A's extra src_row is dropped -- derivable as build_run:<run_id>)
        for silo, f in silo_files.items():
            if "build_run" in duck_tables(f):
                have = {c for c, _ in duck_tables(f)["build_run"]}
                sel = ", ".join((f'"{c}"' if c in have else f"NULL AS {c}") for c in BUILD_RUN_COLS)
                con.execute(f"INSERT INTO build_run SELECT {sel} FROM silo_{silo.lower()}.build_run")
        for f in d_files.values():
            if "build_run" in sqlite_tables(f):
                import pandas as pd
                src = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
                try:
                    df = pd.read_sql_query("SELECT * FROM build_run", src)
                finally:
                    src.close()
                for _, row in df.iterrows():
                    con.execute("INSERT INTO build_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                [row.get(c) if c in df.columns else None for c in BUILD_RUN_COLS])
        # events: rebuild from assembled tables; fall back to the old copy if a source is missing/fails
        have_tables = _main_tables(con)
        events_note = "copied from old snapshot"
        if not skip_events_rebuild and set(EVENTS_SOURCES) <= have_tables:
            try:
                add_events(con, log)
                _stamp_events(con, run.run_id)
                events_note = "rebuilt by add_events"
            except Exception as ex:  # noqa: BLE001 - assembly must still finish with the carried events table
                log(f"  events rebuild FAILED ({str(ex)[:200]}); copying old events")
        if "events" not in _main_tables(con):
            _copy_carry_table(con, "events", [c for c, _ in duck_tables(old_snapshot)["events"]], run.run_id)
        log(f"  events: {events_note}")
        add_freshness(con, log, run_id=run.run_id, source="assemble_snapshot:add_freshness")
        for stmt in POST_LOAD_INDEXES:  # indexes after load (SSD A.3); list is empty by snapshot contract
            con.execute(stmt)
        _write_meta(con, plan, seconds, run, began, old_snapshot, out, log)
        _write_provenance(con, plan, run.run_id, events_note, old_snapshot, log)
        con.execute("CHECKPOINT")
        run.finish(con, bytes_written=building.stat().st_size,
                   notes=f"assembly of {out.name} from silos A/B/C/D + {old_snapshot.name}; events {events_note}")
    finally:
        con.close()
    building.rename(out)
    return run.run_id


def _pit_stats(con, table: str):
    cols = [r[0] for r in con.execute(f'DESCRIBE "{table}"').fetchall()]
    if "known_at_utc" not in cols:
        return None, None, None, None
    if "known_at_src" in cols:
        with_src, bad, lo, hi = con.execute(
            f'SELECT count(known_at_src), count(*) FILTER (WHERE known_at_src IS NOT NULL '
            f'AND known_at_utc IS NULL), min(known_at_utc), max(known_at_utc) FROM "{table}"').fetchone()
    else:
        with_src, bad = None, 0
        lo, hi = con.execute(f'SELECT min(known_at_utc), max(known_at_utc) FROM "{table}"').fetchone()
    return with_src, bad, (str(lo) if lo else None), (str(hi) if hi else None)


def _write_meta(con, plan, seconds, run, began, old_snapshot: Path, out: Path, log=print) -> None:
    con.execute("CREATE OR REPLACE TABLE pit_report (table_name VARCHAR, n_rows BIGINT, src_rows_before BIGINT, "
                "src_rows_after BIGINT, count_ok BOOLEAN, copy_mode VARCHAR, n_with_time BIGINT, "
                "n_time_unparsed BIGINT, min_known_at_utc VARCHAR, max_known_at_utc VARCHAR, seconds DOUBLE)")
    for e in plan:
        if e["kind"] not in ("replace", "add", "carry"):
            continue
        t = e["table"]
        n = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        if e["source"] in ("A", "B", "C") and e["silo_file"]:
            planned = e["new_n"] if t == "isin_entity" or e.get("_segment_step") else duck_count(Path(e["silo_file"]), t)
        else:
            planned = e["new_n"]
        with_src, bad, lo, hi = _pit_stats(con, t)
        con.execute("INSERT INTO pit_report VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [t, n, e["old_n"], planned, (n == planned if planned is not None else None),
                     e["source"], with_src, bad, lo, hi, seconds.get(t)])
    m = re.search(r"truth_(\d{4}-\d{2}-\d{2})", out.name)
    snap_date = m.group(1) if m else began.date().isoformat()
    summary = {"snapshot_date": snap_date, "assembly_run_id": run.run_id, "old_snapshot": str(old_snapshot),
               "tables_replaced": sum(1 for e in plan if e["kind"] == "replace"),
               "tables_added": sum(1 for e in plan if e["kind"] == "add"),
               "tables_carried": sum(1 for e in plan if e["kind"] == "carry"),
               "clashes": [f"{e['table']}: {c}" for e in plan for c in e["clashes"]]}
    con.execute("CREATE OR REPLACE TABLE snapshot_meta (snapshot_date VARCHAR, built_from TIMESTAMP, "
                "built_to TIMESTAMP, report_json VARCHAR)")
    con.execute("INSERT INTO snapshot_meta VALUES (?,?,?,?)",
                [snap_date, began, datetime.now(timezone.utc).replace(tzinfo=None),
                 json.dumps(summary, default=str)])


def _write_provenance(con, plan, run_id: str, events_note: str, old_snapshot: Path, log=print) -> None:
    con.execute("CREATE OR REPLACE TABLE assembly_provenance (table_name VARCHAR, source VARCHAR, kind VARCHAR, "
                "silo_file VARCHAR, old_rows BIGINT, new_rows BIGINT, cols_added VARCHAR, cols_dropped VARCHAR, "
                "type_changes VARCHAR, clashes VARCHAR, warnings VARCHAR, reason VARCHAR, assembly_run_id VARCHAR)")
    have = _main_tables(con)
    old_tables = duck_tables(old_snapshot)
    for e in plan:
        if e["kind"] in ("unlisted", "standalone"):
            continue
        new_n = con.execute(f'SELECT count(*) FROM "{e["table"]}"').fetchone()[0] if e["table"] in have else e["new_n"]
        warns = list(e["warnings"])
        if e["table"] == "events":
            warns.append(events_note)
        # Actual final schema vs old (build may re-derive known_at_* for D cc tables -- plan diff would overstate drops)
        if e["table"] in have and e["table"] in old_tables:
            final_cols = [(r[0], r[1]) for r in con.execute(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name=? "
                "ORDER BY ordinal_position", [e["table"]]).fetchall()]
            added, dropped, changed = _cols_diff(old_tables[e["table"]], final_cols)
            if e["source"] == "D":
                changed = []
        else:
            added, dropped, changed = e["cols_added"], e["cols_dropped"], e["type_changes"]
        con.execute("INSERT INTO assembly_provenance VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [e["table"], e["source"], e["kind"], e["silo_file"], e["old_n"], new_n,
                     ", ".join(added) or None, ", ".join(dropped) or None,
                     "; ".join(changed) or None, "; ".join(e["clashes"]) or None,
                     "; ".join(warns) or None, e["reason"], run_id])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--silo-a", type=Path, required=True, help="Silo A DuckDB file or folder (prices)")
    ap.add_argument("--silo-b", type=Path, required=True, help="Silo B DuckDB file or folder (fundamentals)")
    ap.add_argument("--silo-c", type=Path, required=True, help="Silo C DuckDB file or folder (holdings)")
    ap.add_argument("--silo-d", type=Path, required=True, help="Silo D folder of clean .db files (or one .db)")
    ap.add_argument("--old-snapshot", type=Path, required=True, help="truth_2026-12-08.duckdb (read-only, never overwritten)")
    ap.add_argument("--out", type=Path, required=True, help="new snapshot file, e.g. D:/RealityEngine/rebuild_2026-12/truth_2026-12-10.duckdb")
    ap.add_argument("--dry-run", action="store_true", help="read-only: print the plan, write nothing")
    ap.add_argument("--reconcile", nargs="?", const=str(DEFAULT_RECONCILE), default=None,
                    help=f"write the old-vs-new reconcile markdown (default path {DEFAULT_RECONCILE})")
    ap.add_argument("--panel-out", type=Path, default=None,
                    help="also build the forward panel into this folder (forward_fundamentals_store.build); "
                         "without it the panel is the immediate next step on the assembled snapshot")
    ap.add_argument("--panel-start", default=None, help="panel start date (default: store PANEL_START)")
    ap.add_argument("--panel-end", default=None, help="panel end date (default: store PANEL_END)")
    ap.add_argument("--panel-workers", type=int, default=1)
    ap.add_argument("--index-history", type=Path, default=None,
                    help="2010+ index parquet: index_tri = official rows where held, else parquet rows "
                         "(kind/proxy/source kept); refused if overlap disagrees by >0.01%%")
    ap.add_argument("--history-stores", type=Path, nargs="+", default=None,
                    help="2010-2020 history .db files (or a folder of them; ar_* skipped, not ready): "
                         "copied as hist_<store> tables, no survivor filter")
    args = ap.parse_args(argv)
    silo_paths = {"A": args.silo_a, "B": args.silo_b, "C": args.silo_c, "D": args.silo_d}
    try:
        history_stores = resolve_history_stores(args.history_stores)
    except FileNotFoundError as ex:
        print(f"plan failed: {ex}")
        return 2
    extra_inputs = ([args.index_history] if args.index_history else []) + history_stores
    if args.index_history is not None and not args.index_history.is_file():
        print(f"plan failed: --index-history not found: {args.index_history}")
        return 2
    problems = check_guards(silo_paths, args.old_snapshot, args.out, dry_run=args.dry_run,
                            extra_inputs=extra_inputs)
    for p in problems:
        print(p)
    if any(p.startswith("refusing") for p in problems):
        return 2
    try:
        plan = build_plan(silo_paths, args.old_snapshot, index_history=args.index_history,
                          history_stores=history_stores)
    except (FileNotFoundError, duckdb.Error) as ex:
        print(f"plan failed: {ex}")
        return 2
    errors = print_plan(plan, args.old_snapshot, args.out)
    hist_counts = None
    if history_stores:
        hist_counts = history_store_counts(history_stores, resolve_silo_file(silo_paths["A"], "A"))
        print("history stores 2010-2020 (no survivor filter):")
        for name in sorted(hist_counts):
            h = hist_counts[name]
            print(f"  {name}: rows={h['rows']:,} distinct_isins={h['distinct_isins']:,} "
                  f"no_silo_a_price={h['no_silo_a_price']:,} last_price_before_2021={h['last_price_before_2021']:,} "
                  f"({h['db']}.{h['src_table']})")
    if args.dry_run:
        if args.reconcile:
            path = Path(args.reconcile)
            path.parent.mkdir(parents=True, exist_ok=True)
            actual = args.out.exists()
            if actual:  # reconcile the built file's counts, keeping planned reasons/schema notes
                built = duck_tables(args.out)
                for e in plan:
                    if e["table"] in built and e["kind"] in ("replace", "add", "carry", "assembly"):
                        e["new_n"] = duck_count(args.out, e["table"])
            path.write_text(reconcile_markdown(plan, args.old_snapshot, args.out, actual=actual,
                                              history_counts=hist_counts), encoding="utf-8")
            print(f"reconcile written: {path} ({'actual' if actual else 'planned'})")
        print("dry-run: nothing written" + ("" if args.panel_out else "; panel step: later (forward_fundamentals_store on the assembled snapshot, or --panel-out)"))
        return 2 if errors else 0
    if errors:
        print("refusing to build with plan clashes (see CLASH lines above); fix the silo or the ownership map first")
        return 2
    run_id = build(silo_paths, args.old_snapshot, args.out, plan, index_history=args.index_history,
                   history_stores=history_stores)
    print(f"assembled: {args.out} (run_id {run_id})")
    if args.reconcile:
        path = Path(args.reconcile)
        path.parent.mkdir(parents=True, exist_ok=True)
        for e in plan:
            if e["kind"] in ("replace", "add", "carry", "assembly"):
                cols = duck_tables(args.out)
                if e["table"] in cols:
                    e["new_n"] = duck_count(args.out, e["table"])
        path.write_text(reconcile_markdown(plan, args.old_snapshot, args.out, actual=True,
                                          history_counts=hist_counts), encoding="utf-8")
        print(f"reconcile written: {path} (actual)")
    if args.panel_out:
        from reality_engine.research import forward_fundamentals_store as ffs
        summary = ffs.build(args.out, args.panel_out, args.panel_start or ffs.PANEL_START,
                            args.panel_end or ffs.PANEL_END, None, None, args.panel_workers, None)
        print(f"panel built: {args.panel_out} ({summary.get('rows')} rows)")
    else:
        print("panel step NOT run (later step): python -m reality_engine.research.forward_fundamentals_store "
              f"--snapshot {args.out} --out <panel-dir> --workers <n>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
