"""W7 traceable point-in-time economy graph (T-296, OBJECTIVE section 8).

Builds ONE new DuckDB file mapping companies to sectors, segments, commodity
inputs, customers, peers, geographies, logistics themes and policy themes.
Every node and edge carries ``run_id`` plus source provenance (``src_table``
and ``src_doc``/``src_row``; edges also carry ``src_page`` where the source
states one). Every edge is point-in-time: ``known_at`` is the source row's own
known date, never a later build date. Static-fallback labels whose date is
unknowable keep ``known_at`` NULL and say so in ``derivation_method``
(``*_static_undated``) instead of posing as historical PIT facts.

Identity is the ISIN (AGENTS Rule 1): symbols resolve through
``symbol_isin_history`` windows at the row's own date, never by current ticker.
Sector labels follow Decision 8 (``silo_holdings``): segment revenue first,
then BSE industry keyword, NSE static, XBRL taxonomy, BSE macro -- resolved
by ISIN, BSE kept as separate columns. Trust layer (Rule 13): quarantined
ISINs, ``PHASE5_*``/``TEST_*`` fixtures and the ``__NO_POLICY_TEMPLATE__``
sentinel never enter the graph.

    python -m reality_engine.research.economy_graph \
        --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb \
        --equity-db reality_engine/data/equity_intelligence.db \
        --w4-dir D:/RealityEngine/w4_sources \
        --panel D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet \
        --out D:/RealityEngine/ontology/economy_graph.duckdb [--limit-entities N]

The build writes ``<out>.tmp`` first and renames atomically on success
(SSD protocol A: new file, sorted single load, no index upkeep during load).
Live stores are only ever opened read-only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.identity import entity_for_isin, isin_entity_windows_sql, segment_windows
from reality_engine.pilot3.order_wins import parse as parse_order_win
from reality_engine.research.build_run import BuildRun
from reality_engine.research.silo_holdings import (
    _segment_label_frame,
    bse_kw_known_at,
    canonical_sector,
    load_bse_industry_master,
    segment_sector_of,
    taxonomy_known_at,
)

DEFAULT_EXTRA_INDUSTRY_CSV = Path("D:/RealityEngine/t260_v7/company_industry_extra.csv")
DEFAULT_BSE_MASTER_CSV = Path("D:/RealityEngine/raw/raw_market/bse_industry/bse_industry_master_2026-12-09.csv")

FIXTURE_PREFIXES = ("PHASE5_", "TEST_")
SENTINEL_POLICIES = {"__NO_POLICY_TEMPLATE__"}
ECONOMIC_EDGE_TYPES = (
    "input_output_commodity", "supplier_customer", "import_export_geo",
    "policy_exposure", "logistics_exposure", "competitor_peer",
)
ADV_MIN = 5e6

NODE_DDL = """CREATE TABLE nodes (
    node_id TEXT PRIMARY KEY, node_type TEXT, entity_id TEXT, isin TEXT,
    symbol TEXT, name TEXT, sector_ours TEXT, bse_sector TEXT, bse_industry TEXT,
    label_source TEXT, label_pit INTEGER, known_at TIMESTAMP, run_id TEXT,
    src_table TEXT, src_row TEXT)"""
EDGE_DDL = """CREATE TABLE edges (
    edge_id TEXT PRIMARY KEY, src_node_id TEXT, dst_node_id TEXT, edge_type TEXT,
    direction INTEGER, weight DOUBLE, confidence DOUBLE, known_at TIMESTAMP,
    effective_to TIMESTAMP, derivation_method TEXT, run_id TEXT, src_table TEXT,
    src_doc TEXT, src_page INTEGER, src_row TEXT, evidence_text TEXT)"""

# Curated commodity keyword lexicon: canonical slug -> (label, patterns).
COMMODITY_LEXICON = {
    "crude": ("Crude oil", r"crude|brent|wti|naphtha|bitumen"),
    "petchem_polymer": ("Petrochemicals and polymers", r"petrochem|polymer|polyethylene|polypropylene|pvc resin|plastic granule"),
    "natural_gas": ("Natural gas / LNG", r"natural gas|\blng\b|liquefied natural"),
    "iron_ore": ("Iron ore", r"iron ore"),
    "coking_coal": ("Coking coal", r"coking coal|metallurgical coal"),
    "steel": ("Steel", r"\bsteel\b"),
    "aluminium": ("Aluminium", r"alumin(i|iu)m|alumina|bauxite"),
    "copper": ("Copper", r"\bcopper\b"),
    "zinc": ("Zinc", r"\bzinc\b"),
    "coal_power": ("Coal and power", r"\bcoal\b|thermal power|electricity|furnace oil"),
    "cotton": ("Cotton and textiles", r"\bcotton\b|yarn|fabric"),
    "sugar": ("Sugar", r"\bsugar\b|sugarcane"),
    "agri_wheat_rice": ("Agri grains", r"\bwheat\b|\brice\b|paddy|maize|corn\b"),
    "palm_oil": ("Palm and edible oils", r"palm oil|edible oil|soybean oil|sunflower oil"),
    "fertilizer": ("Fertilizer (urea/DAP)", r"fertili[sz]er|\burea\b|\bdap\b|phosphate"),
    "gold": ("Gold", r"\bgold\b"),
    "silver": ("Silver", r"\bsilver\b"),
    "usdinr": ("USD/INR", r"usd/?inr|dollar|rupee depreciation|forex\b"),
}
COMMODITY_RX = {slug: re.compile(pat, re.I) for slug, (_lab, pat) in COMMODITY_LEXICON.items()}

# Sector I/O priors: canonical sector -> commodity slugs it consumes.
SECTOR_IO_PRIORS = {
    "Chemicals": ["crude", "petchem_polymer", "natural_gas"],
    "Oil Gas & Consumable Fuels": ["crude", "natural_gas"],
    "Metals & Mining": ["iron_ore", "coking_coal", "coal_power"],
    "Automobile and Auto Components": ["steel", "crude", "petchem_polymer"],
    "Construction": ["steel", "cement_like", "coal_power"],
    "Construction Materials": ["coal_power", "iron_ore"],
    "Power": ["coal_power", "natural_gas"],
    "Utilities": ["coal_power", "natural_gas"],
    "Fast Moving Consumer Goods": ["agri_wheat_rice", "palm_oil", "cotton"],
    "Textiles": ["cotton"],
    "Pharmaceuticals": ["petchem_polymer"],
    "Healthcare": ["petchem_polymer"],
    "Capital Goods": ["steel", "copper", "aluminium"],
    "Consumer Durables": ["copper", "aluminium", "steel"],
    "Financial Services": ["usdinr"],
    "Information Technology": ["usdinr"],
    "Services": ["usdinr"],
    "Telecommunication": ["usdinr"],
}
SECTOR_IO_PRIORS["Construction"].remove("cement_like")

# Upstream sector -> downstream sector (structural sector_io edges).
SECTOR_IO_EDGES = [
    ("Oil Gas & Consumable Fuels", "Chemicals"), ("Oil Gas & Consumable Fuels", "Power"),
    ("Oil Gas & Consumable Fuels", "Utilities"), ("Oil Gas & Consumable Fuels", "Automobile and Auto Components"),
    ("Metals & Mining", "Automobile and Auto Components"), ("Metals & Mining", "Capital Goods"),
    ("Metals & Mining", "Construction"), ("Metals & Mining", "Construction Materials"),
    ("Power", "Construction Materials"), ("Power", "Utilities"), ("Power", "Metals & Mining"),
    ("Fast Moving Consumer Goods", "Textiles"),
]
CUSTOMER_SECTORS = {
    "railway": "Railways", "rail": "Railways", "defence": "Defence", "indian army": "Defence",
    "navy": "Defence", "air force": "Defence", "power grid": "Power", "ntpc": "Power",
    "state electricity": "Power", "morth": "Infrastructure", "nhai": "Infrastructure",
    "bsnl": "Telecom", "jio": "Telecom", "airtel": "Telecom", "oil india": "OilGas",
    "ongc": "OilGas", "indian oil": "OilGas", "bpcl": "OilGas", "hpcl": "OilGas",
    "maruti": "Auto", "hyundai": "Auto", "tata motors": "Auto",
}
GEO_KEYWORDS_RAW = [
    ("United States", r"\b(US|USA|United States|America)\b"), ("Europe / EU", r"\b(EU|Europe|European)\b"),
    ("China", r"\bChina\b"), ("India", r"\bIndia\b"), ("UAE / Gulf", r"\b(UAE|Dubai|Gulf|Middle East)\b"),
    ("Japan", r"\bJapan\b"), ("UK", r"\b(UK|Britain)\b"),
]
GEO_KEYWORDS = [(label, re.compile(pat, re.I)) for label, pat in GEO_KEYWORDS_RAW]
LOGISTICS_TOKENS = ("logistics", "freight", "supply chain", "import", "shipping", "port", "railway freight")
ACRONYM_FALSE_POSITIVES = {
    "ITC": r"\bITC\s*[\(\-]?\s*(?:HS|US)\b|\bInput\s+Tax\s+Credit\b|\bITC\s+Code\b",
}


def _is_fixture(key) -> bool:
    return str(key or "").upper().startswith(FIXTURE_PREFIXES)


def _ts(value):
    ts = pd.to_datetime(value, errors="coerce", utc=True)
    if pd.isna(ts):
        return pd.NaT
    return pd.Timestamp(ts).tz_convert(None) if getattr(ts, "tzinfo", None) else pd.Timestamp(ts)


def _hash_id(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:60] or "unknown"


def _commodities_in(text: str) -> list[str]:
    t = str(text or "")
    return [slug for slug, rx in COMMODITY_RX.items() if rx.search(t) and slug != "usdinr"]


def _sqlite_ro(path: Path):
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _has_table_snap(con, table: str) -> bool:
    try:
        con.execute(f"SELECT 1 FROM {table} LIMIT 0")
        return True
    except duckdb.Error:
        return False


def _has_table_sqlite(con, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None


def _frame(con_path_sqlite, sql: str, params=()) -> pd.DataFrame:
    try:
        return pd.read_sql_query(sql, con_path_sqlite, params=params)
    except Exception:  # noqa: BLE001 - optional source tables degrade to empty frames
        return pd.DataFrame()


def quarantine_isins(equity_db: Path) -> set[str]:
    if not equity_db or not Path(equity_db).is_file():
        return set()
    con = _sqlite_ro(Path(equity_db))
    try:
        if not _has_table_sqlite(con, "substrate_quarantine"):
            return set()
        rows = con.execute("SELECT DISTINCT row_key FROM substrate_quarantine").fetchall()
        return {str(r[0]).strip().upper() for r in rows if r[0]
                and re.fullmatch(r"IN[E9F][A-Z0-9]{9}", str(r[0]).strip().upper())}
    finally:
        con.close()


class SymbolResolver:
    """Symbol/ISIN -> entity at a date, via symbol_isin_history windows (Rule 1)."""

    def __init__(self, windows: pd.DataFrame, isin_entity: pd.DataFrame):
        self.by_symbol: dict[str, list[dict]] = {}
        if windows is not None and not windows.empty:
            w = windows.dropna(subset=["symbol", "isin"]).copy()
            w["first_date"] = pd.to_datetime(w["first_date"], errors="coerce", utc=True).dt.tz_localize(None)
            w["last_date"] = pd.to_datetime(w["last_date"], errors="coerce", utc=True).dt.tz_localize(None)
            for r in w.itertuples(index=False):
                self.by_symbol.setdefault(str(r.symbol).upper(), []).append(
                    {"isin": str(r.isin), "first": r.first_date, "last": r.last_date})
        self.isin_to_entity: dict[str, str] = {}
        if isin_entity is not None and not isin_entity.empty:
            # Dateless graph identity (T-307 r3): latest segment per ISIN via the
            # shared pick -- deterministic, never row iteration order.
            _vf = isin_entity["valid_from"] if "valid_from" in isin_entity else [None] * len(isin_entity)
            _vt = isin_entity["valid_to"] if "valid_to" in isin_entity else [None] * len(isin_entity)
            wins = segment_windows(zip(isin_entity["isin"], isin_entity["entity_id"], _vf, _vt))
            self.isin_to_entity = {str(isin): entity_for_isin(wins, isin, None, dateless="latest")
                                   for isin in wins}
        self.symbol_to_isins = {s: {c["isin"] for c in cs} for s, cs in self.by_symbol.items()}

    def resolve_symbol(self, symbol, at=None) -> str | None:
        """ISIN for a symbol at a date; None when ambiguous/outside all windows."""
        sym = str(symbol or "").upper().strip()
        cands = self.by_symbol.get(sym)
        if not cands:
            return None
        day = _ts(at) if at is not None else pd.NaT
        if pd.notna(day):
            inside = [c for c in cands if pd.notna(c["first"]) and pd.notna(c["last"])
                      and c["first"] <= day <= c["last"]]
            if inside:
                return inside[0]["isin"]
            if len({c["isin"][:7] for c in cands}) > 1:
                return None  # reused symbol outside its windows: never guess (silo D6)
        if len(self.symbol_to_isins.get(sym, set())) == 1:
            return next(iter(self.symbol_to_isins[sym]))
        return cands[0]["isin"] if len(cands) == 1 else None

    def entity_of_isin(self, isin) -> str | None:
        isin = str(isin or "").strip().upper()
        return self.isin_to_entity.get(isin) or (isin[:7] if len(isin) == 12 else None)


def acronym_blocked(symbol: str, text: str, source_name: str = "") -> bool:
    """True when `symbol` in `text` is a known non-company acronym (e.g. ITC HS, Input Tax Credit)."""
    sym = str(symbol or "").upper()
    t = str(text or "")
    rx = ACRONYM_FALSE_POSITIVES.get(sym)
    if rx and re.search(rx, t, re.I):
        return True
    if sym == "ITC" and str(source_name or "").lower() in ("dgft", "pib"):
        if not re.search(r"\bITC\s+(?:Limited|Ltd|Hotels|Infotech)\b", t, re.I):
            return True
    return False


def sector_labels(src, isins: set[str], equity_db: Path | None = None,
                  extra_industry_csv: Path | None = None,
                  bse_master_csv: Path | None = None) -> pd.DataFrame:
    """Decision-8 label per ISIN (silo_holdings contract, by ISIN never symbol).

    Precedence: segment_revenue (pit=1) > bse_industry_keyword (pit=1) >
    nse_label (pit=0 static) > xbrl_taxonomy (pit=1) > bse_macro (pit=0).
    Returns isin, sector_ours, bse_sector, bse_industry, label_source,
    label_pit, known_at, top_segment, top_segment_share.
    """
    cols = ["isin", "sector_ours", "bse_sector", "bse_industry", "label_source",
            "label_pit", "known_at", "top_segment", "top_segment_share"]
    out = pd.DataFrame({"isin": sorted(isins)})
    if out.empty:
        return out.reindex(columns=cols)
    # 1) our own label from segment revenue (top segment per FY, latest mapped FY).
    if _has_table_snap(src, "ar_facts"):
        seg = src.execute(
            "SELECT isin, fiscal_year, item, value, known_at_utc FROM ar_facts "
            "WHERE lower(item) LIKE '%segment revenue%' AND value IS NOT NULL").df()
        if not seg.empty:
            seg = seg[seg["isin"].astype(str).isin(isins)]
            lab = _segment_label_frame(seg)
            if not lab.empty:
                out = out.merge(lab.rename(columns={"sector_ours_seg": "sector_seg"}),
                                on="isin", how="left")
    for c in ("sector_seg", "top_segment", "top_segment_share", "segment_known_at"):
        if c not in out.columns:
            out[c] = pd.NA
    # 2) NSE static sector/industry + BSE macro (separate coarse columns).
    ci_frames = []
    if _has_table_snap(src, "company_industry"):
        ci_frames.append(src.execute("SELECT isin, sector, industry, macro, fetched_at FROM company_industry").df())
    if extra_industry_csv and Path(extra_industry_csv).is_file():
        ex_df = pd.read_csv(extra_industry_csv, dtype=str)
        for col in ("isin", "sector", "industry", "macro", "fetched_at"):
            if col not in ex_df.columns:
                ex_df[col] = pd.NA
        ci_frames.append(ex_df[["isin", "sector", "industry", "macro", "fetched_at"]])
    if ci_frames:
        ci = pd.concat(ci_frames, ignore_index=True)
        if not ci.empty:
            ci = ci[ci["isin"].astype(str).isin(isins)].sort_values(
                "fetched_at", kind="mergesort").drop_duplicates("isin", keep="last")
            out = out.merge(ci.rename(columns={"sector": "sector_nse_raw"}), on="isin", how="left")
    for c in ("sector_nse_raw", "industry", "macro", "fetched_at"):
        if c not in out.columns:
            out[c] = pd.NA
    out["sector_nse"] = out["sector_nse_raw"].map(canonical_sector)
    out["bse_sector"] = out["macro"]
    # 3) BSE industry keyword (mode industry per ISIN from board_meetings/corp actions).
    bse_ind = pd.DataFrame(columns=["isin", "bse_industry"])
    for tbl in ("board_meetings", "corporate_actions"):
        if _has_table_snap(src, tbl):
            q = (f"SELECT isin, industry AS bse_industry FROM {tbl} "
                 "WHERE industry IS NOT NULL AND trim(industry) <> '-'")
            try:
                bse_ind = pd.concat([bse_ind, src.execute(q).df()], ignore_index=True)
            except duckdb.Error:
                pass
    if not bse_ind.empty:
        mode = (bse_ind[bse_ind["isin"].astype(str).isin(isins)]
                .groupby(["isin", "bse_industry"]).size().reset_index(name="c")
                .sort_values(["isin", "c"], ascending=[True, False])
                .drop_duplicates("isin", keep="first")[["isin", "bse_industry"]])
        out = out.merge(mode, on="isin", how="left")
    if "bse_industry" not in out.columns:
        out["bse_industry"] = pd.NA
    out["sector_bse_kw"] = [segment_sector_of(v) if pd.notna(v) else None
                            for v in out["bse_industry"]]
    # 4) XBRL taxonomy (financial taxonomies only, dated by first such filing).
    out["sector_taxonomy"] = None
    if _has_table_snap(src, "results_key"):
        tax_rows = src.execute(
            "SELECT trading_isin, taxonomy, known_at_utc FROM results_key "
            "WHERE trading_isin IS NOT NULL AND taxonomy IS NOT NULL").df()
        if not tax_rows.empty:
            tax_rows["ent"] = tax_rows["trading_isin"].astype(str).str[:7]
            tax_rows["isin"] = tax_rows["trading_isin"].astype(str)
            known = taxonomy_known_at(tax_rows.rename(columns={"trading_isin": "x"})[
                ["ent", "taxonomy", "known_at_utc"]])
            tax_mode = (tax_rows.groupby(["isin", "taxonomy"]).size().reset_index(name="c")
                        .sort_values(["isin", "c"], ascending=[True, False])
                        .drop_duplicates("isin", keep="first"))
            tax_mode["sector_taxonomy"] = np.where(
                tax_mode["taxonomy"].astype(str).str.upper().isin(
                    ["BANKING", "NBFC", "INSURANCE", "HOUSING FINANCE"]),
                "Financial Services", None)
            out = out.merge(tax_mode[["isin", "sector_taxonomy"]], on="isin", how="left")
            ent_isin = dict(zip(out["isin"].astype(str),
                                out["isin"].astype(str).str[:7]))
            known["isin"] = known["ent"].map(
                {v: k for k, v in ent_isin.items()})
            out = out.merge(known.rename(columns={"taxonomy_known_at": "taxonomy_known_at"})[
                ["isin", "taxonomy_known_at"]], on="isin", how="left")
    for c in ("taxonomy_known_at",):
        if c not in out.columns:
            out[c] = pd.NaT
    # BSE-keyword evidence date: earliest board meeting carrying the chosen keyword.
    out["bse_kw_known_at"] = pd.NaT
    if _has_table_snap(src, "board_meetings"):
        bm = src.execute(
            "SELECT isin, industry, known_at_utc FROM board_meetings "
            "WHERE known_at_utc IS NOT NULL AND industry IS NOT NULL AND trim(industry) <> '-'").df()
        if not bm.empty:
            by_isin = {str(i): s for i, s in zip(out["isin"].astype(str), out["sector_bse_kw"]) if s}
            bk = bse_kw_known_at(bm, by_isin)
            if not bk.empty:
                out = out.merge(bk, on="isin", how="left", suffixes=("", "_bk"))
                if "bse_kw_known_at_bk" in out.columns:
                    out["bse_kw_known_at"] = out["bse_kw_known_at_bk"]
                    out = out.drop(columns=["bse_kw_known_at_bk"])
    # 5) Optional BSE industry master (static pit=0) & master_companies fallback (static pit=0).
    out["sector_bse_master"] = None
    out["bse_master_known_at"] = pd.NaT
    if bse_master_csv and Path(bse_master_csv).is_file():
        def _norm_scrip(v):
            s = str(v).strip()
            return s[:-2] if s.endswith(".0") else (s.lstrip("0") or s)
        scrip_to_isin: dict[str, str] = {}
        for q in ("SELECT CAST(sc_code AS VARCHAR) sc, isin FROM bse_code_isin WHERE isin IS NOT NULL",
                  "SELECT CAST(bse_code AS VARCHAR) sc, isin FROM security_master WHERE bse_code IS NOT NULL AND isin IS NOT NULL"):
            try:
                for sc_v, is_v in src.execute(q).fetchall():
                    if sc_v is not None and is_v:
                        scrip_to_isin[_norm_scrip(sc_v)] = str(is_v).upper()
                        scrip_to_isin[str(sc_v).strip()] = str(is_v).upper()
            except duckdb.Error:
                pass
        bmst = load_bse_industry_master(bse_master_csv, scrip_to_isin)
        if not bmst.empty:
            bmst["isin"] = bmst["isin"].astype(str).str.upper()
            out = out.drop(columns=["sector_bse_master", "bse_master_known_at"]).merge(bmst, on="isin", how="left")
    out["sector_mc"] = None
    if equity_db and Path(equity_db).is_file():
        eqc = _sqlite_ro(Path(equity_db))
        try:
            if _has_table_sqlite(eqc, "master_companies"):
                mc = _frame(eqc, "SELECT upper(isin) AS isin, sector, industry FROM master_companies WHERE isin IS NOT NULL")
                if not mc.empty:
                    mc = mc[mc["isin"].isin(isins)].drop_duplicates("isin", keep="first")
                    mc["sector_mc"] = mc["sector"].map(canonical_sector).fillna(mc["industry"].map(segment_sector_of))
                    out = out.drop(columns=["sector_mc"]).merge(mc[["isin", "sector_mc"]], on="isin", how="left")
        finally:
            eqc.close()
    nse_known = pd.to_datetime(out["fetched_at"], errors="coerce") if "fetched_at" in out else pd.Series(pd.NaT, index=out.index)
    picks = []
    for i, r in out.iterrows():
        if pd.notna(r.get("sector_seg")):
            picks.append((r["sector_seg"], "segment_revenue", 1, r.get("segment_known_at")))
        elif pd.notna(r.get("sector_bse_kw")):
            picks.append((r["sector_bse_kw"], "bse_industry_keyword", 1, r.get("bse_kw_known_at")))
        elif pd.notna(r.get("sector_nse")):
            picks.append((r["sector_nse"], "nse_label", 0, nse_known.loc[i] if i in nse_known.index else pd.NaT))
        elif pd.notna(r.get("sector_taxonomy")):
            picks.append((r["sector_taxonomy"], "xbrl_taxonomy", 1, r.get("taxonomy_known_at")))
        elif pd.notna(r.get("bse_sector")) and canonical_sector(r.get("bse_sector")) is not None:
            picks.append((canonical_sector(r.get("bse_sector")), "bse_macro", 0,
                          nse_known.loc[i] if i in nse_known.index else pd.NaT))
        elif pd.notna(r.get("sector_bse_master")):
            picks.append((r["sector_bse_master"], "bse_master", 0, r.get("bse_master_known_at")))
        elif pd.notna(r.get("sector_mc")):
            picks.append((r["sector_mc"], "master_companies_static", 0, pd.NaT))
        else:
            picks.append((None, "none", 0, pd.NaT))
    out["sector_ours"] = [p[0] for p in picks]
    out["label_source"] = [p[1] for p in picks]
    out["label_pit"] = [p[2] for p in picks]
    out["known_at"] = pd.to_datetime([p[3] for p in picks], errors="coerce")
    out["label_pit"] = np.where((out["label_pit"] == 1) & out["known_at"].isna(), 0, out["label_pit"])
    return out[cols].copy()


class GraphBuilder:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple, dict] = {}
        self.node_isins: set[str] = set()

    def add_node(self, node_id, node_type, entity_id=None, isin=None, symbol=None,
                 name=None, sector_ours=None, bse_sector=None, bse_industry=None,
                 label_source=None, label_pit=0, known_at=None, src_table=None,
                 src_row=None):
        if node_id in self.nodes:
            return self.nodes[node_id]
        rec = {"node_id": node_id, "node_type": node_type, "entity_id": entity_id,
               "isin": isin, "symbol": symbol, "name": name, "sector_ours": sector_ours,
               "bse_sector": bse_sector, "bse_industry": bse_industry,
               "label_source": label_source, "label_pit": int(label_pit or 0),
               "known_at": _ts(known_at) if known_at is not None else pd.NaT,
               "run_id": self.run_id, "src_table": src_table, "src_row": src_row}
        self.nodes[node_id] = rec
        return rec

    def company_node(self, isin) -> str:
        return f"company:{str(isin).upper()}"

    def add_edge(self, src, dst, edge_type, direction=0, weight=None, confidence=None,
                 known_at=None, derivation_method="deterministic", src_table=None,
                 src_doc=None, src_page=None, src_row=None, evidence_text=None,
                 effective_to=None):
        if src == dst or src not in self.nodes or dst not in self.nodes:
            return None
        if edge_type in ("supplier_customer", "competitor_peer", "peer_analog"):
            se = self.nodes[src].get("entity_id")
            de = self.nodes[dst].get("entity_id")
            if se and de and se == de:
                return None
        known = _ts(known_at) if known_at is not None else pd.NaT
        src_row_s = str(src_row) if src_row not in (None, "") else None
        src_doc_s = str(src_doc) if src_doc not in (None, "") else None
        if src_row_s is None and src_doc_s is None:
            return None  # audit invariant: every edge names its source row or doc
        key = (src, dst, edge_type, str(known.date()) if pd.notna(known) else "",
               src_row_s or src_doc_s or "")
        if key in self.edges:
            return self.edges[key]
        rec = {"edge_id": f"{edge_type}:{_hash_id(src, dst, edge_type, key[3], key[4])}",
               "src_node_id": src, "dst_node_id": dst, "edge_type": edge_type,
               "direction": int(direction), "weight": (float(weight) if weight is not None and pd.notna(weight) else None),
               "confidence": (float(confidence) if confidence is not None and pd.notna(confidence) else None),
               "known_at": known,
               "effective_to": _ts(effective_to) if effective_to is not None else pd.NaT,
               "derivation_method": derivation_method, "run_id": self.run_id,
               "src_table": src_table, "src_doc": src_doc_s,
               "src_page": (int(src_page) if src_page is not None and pd.notna(src_page) else None),
               "src_row": src_row_s,
               "evidence_text": (str(evidence_text)[:500] if evidence_text else None)}
        self.edges[key] = rec
        return rec

    def ensure_sector(self, label, known_at=None, src_table="company_industry", src_row=None):
        nid = f"sector:{_slug(label)}"
        self.add_node(nid, "sector", name=str(label), known_at=known_at,
                      src_table=src_table, src_row=src_row or f"sector:{label}")
        return nid

    def ensure_commodity(self, slug, src_table="mkt_commodity_daily", src_row=None):
        label = COMMODITY_LEXICON.get(slug, (slug, ""))[0]
        nid = f"commodity:{slug}"
        self.add_node(nid, "commodity", name=label, src_table=src_table,
                      src_row=src_row or f"commodity:{slug}")
        return nid

    def ensure_geo(self, label, src_table="geographic_exposure", src_row=None):
        nid = f"geo:{_slug(label)}"
        self.add_node(nid, "geography", name=str(label), src_table=src_table,
                      src_row=src_row or f"geo:{label}")
        return nid

    def ensure_policy(self, name, known_at=None, src_table="policy_events", src_row=None):
        nid = f"policy_theme:{_slug(name)}"
        self.add_node(nid, "policy_theme", name=str(name)[:200], known_at=known_at,
                      src_table=src_table, src_row=src_row or f"policy_theme:{name}")
        return nid

    def ensure_supply_theme(self, label, src_table="company_entity_edges", src_row=None):
        nid = f"supply_theme:{_slug(label)}"
        self.add_node(nid, "supply_theme", name=str(label), src_table=src_table,
                      src_row=src_row or f"supply_theme:{label}")
        return nid


def _json_list(raw) -> list:
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return []
    if isinstance(raw, list):
        return raw
    try:
        v = json.loads(str(raw))
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _direction_from_text(text: str) -> int:
    t = str(text or "").lower()
    if any(w in t for w in ("negative", "headwind", "ban", "restriction", "penalty")):
        return -1
    if any(w in t for w in ("positive", "tailwind", "incentive", "subsidy", "boost")):
        return 1
    return 0


def build_graph(snapshot: Path, equity_db: Path | None, w4_dir: Path | None,
                limit_entities: int | None = None, run_id: str = "run") -> tuple[GraphBuilder, dict]:
    """Collect nodes/edges in memory from the read-only sources; returns (builder, stats)."""
    src = duckdb.connect(str(snapshot), read_only=True)
    stats: dict = {}
    try:
        ie = src.execute(isin_entity_windows_sql(src)).df() \
            if _has_table_snap(src, "isin_entity") else pd.DataFrame(columns=["isin", "entity_id"])
        ent = src.execute("SELECT entity_id, latest_isin, latest_symbol FROM entity").df() \
            if _has_table_snap(src, "entity") else pd.DataFrame()
        sm = src.execute("SELECT isin, name, issuer, nse_symbol FROM security_master").df() \
            if _has_table_snap(src, "security_master") else pd.DataFrame(columns=["isin", "name", "issuer", "nse_symbol"])
        windows = src.execute(
            "SELECT symbol, isin, first_date, last_date FROM symbol_isin_history").df() \
            if _has_table_snap(src, "symbol_isin_history") else pd.DataFrame(
                columns=["symbol", "isin", "first_date", "last_date"])
    finally:
        pass
    quar = quarantine_isins(equity_db) if equity_db else set()
    ie = ie.dropna(subset=["isin", "entity_id"]).copy()
    ie["isin"] = ie["isin"].astype(str).str.upper()
    ie["entity_id"] = ie["entity_id"].astype(str)
    ie = ie[~ie["isin"].isin(quar) & ~ie["isin"].str.startswith("INE_AUTO")]
    ie = ie[ie["isin"].str[7:9].eq("01")]
    if limit_entities:
        keep_ents = set(sorted(ie["entity_id"].unique())[:limit_entities])
        ie = ie[ie["entity_id"].isin(keep_ents)]
    isins = set(ie["isin"])
    resolver = SymbolResolver(windows, ie)
    # One graph node per ISIN (dateless identity): keep the latest segment's row (r3).
    ie = ie[ie["entity_id"].astype(str) == ie["isin"].astype(str).map(resolver.isin_to_entity)].copy()
    labels = sector_labels(
        src, isins, equity_db=equity_db,
        extra_industry_csv=(DEFAULT_EXTRA_INDUSTRY_CSV if DEFAULT_EXTRA_INDUSTRY_CSV.is_file() else None),
        bse_master_csv=(DEFAULT_BSE_MASTER_CSV if DEFAULT_BSE_MASTER_CSV.is_file() else None),
    )
    lab_by_isin = {str(r.isin): r for r in labels.itertuples(index=False)} if not labels.empty else {}
    ent_sym = {}
    if not ent.empty and "entity_id" in ent.columns:
        ent_sym = {str(r.entity_id): str(r.latest_symbol) for r in ent.itertuples(index=False)
                   if pd.notna(r.latest_symbol)}
    sm_name = {}
    if not sm.empty:
        for r in sm.itertuples(index=False):
            if pd.notna(r.isin):
                sm_name[str(r.isin).upper()] = (str(r.name) if pd.notna(r.name) else None,
                                                str(r.nse_symbol) if pd.notna(r.nse_symbol) else None)

    gb = GraphBuilder(run_id=run_id)
    for r in ie.itertuples(index=False):
        isin, eid = str(r.isin), str(r.entity_id)
        name, sym_sm = sm_name.get(isin, (None, None))
        lab = lab_by_isin.get(isin)
        gb.add_node(gb.company_node(isin), "company", entity_id=eid, isin=isin,
                    symbol=ent_sym.get(eid) or sym_sm,
                    name=name or (str(lab.top_segment) if lab is not None and pd.notna(lab.top_segment) else None),
                    sector_ours=(lab.sector_ours if lab is not None and pd.notna(lab.sector_ours) else None),
                    bse_sector=(lab.bse_sector if lab is not None and pd.notna(lab.bse_sector) else None),
                    bse_industry=(lab.bse_industry if lab is not None and pd.notna(lab.bse_industry) else None),
                    label_source=(lab.label_source if lab is not None else None),
                    label_pit=(int(lab.label_pit) if lab is not None and pd.notna(lab.label_pit) else 0),
                    known_at=(lab.known_at if lab is not None else None),
                    src_table="isin_entity", src_row=f"isin_entity:{isin}")
        gb.node_isins.add(isin)
    stats["company_nodes"] = len(gb.node_isins)
    # sector membership + segment share edges (family 1).
    n_sector = n_segment = 0
    for isin in sorted(gb.node_isins):
        lab = lab_by_isin.get(isin)
        cnode = gb.company_node(isin)
        if lab is not None and pd.notna(lab.sector_ours):
            snode = gb.ensure_sector(str(lab.sector_ours), known_at=lab.known_at,
                                     src_table="company_industry", src_row=f"company_industry:{isin}")
            pit = int(lab.label_pit) if pd.notna(lab.label_pit) else 0
            known = lab.known_at if pd.notna(lab.known_at) else None
            method = ("decision8_pit" if pit == 1 else
                      "decision8_static_undated" if known is None else "decision8_static")
            if gb.add_edge(cnode, snode, "sector_membership", direction=0, weight=1.0,
                           confidence=1.0 if pit else 0.8, known_at=known,
                           derivation_method=method,
                           src_table="company_industry" if str(lab.label_source) != "segment_revenue" else "ar_facts",
                           src_row=f"company_label:{lab.label_source}:{isin}",
                           evidence_text=f"label_source={lab.label_source}"):
                n_sector += 1
        if lab is not None and pd.notna(lab.top_segment):
            seg_node = f"segment:{_slug(str(lab.top_segment))}"
            gb.add_node(seg_node, "segment", name=str(lab.top_segment)[:200],
                        known_at=lab.known_at, src_table="ar_facts",
                        src_row=f"ar_facts_segment:{isin}:{lab.top_segment}")
            seg_method = ("segment_revenue_top" if pd.notna(lab.known_at)
                          else "segment_revenue_top_static_undated")
            if gb.add_edge(cnode, seg_node, "segment_share", direction=0,
                           weight=(float(lab.top_segment_share) if pd.notna(lab.top_segment_share) else None),
                           confidence=0.9, known_at=lab.known_at,
                           derivation_method=seg_method,
                           src_table="ar_facts",
                           src_row=f"ar_facts_segment:{isin}:{lab.top_segment}"):
                n_segment += 1
    stats["sector_membership_edges"] = n_sector
    stats["segment_share_edges"] = n_segment
    _add_commodity_series_nodes(gb, equity_db, stats)
    _add_input_output_edges(gb, src, lab_by_isin, stats)
    _add_sector_io_edges(gb, picker_isin=next(iter(sorted(gb.node_isins)), None), stats=stats)
    _add_customer_edges(gb, src, resolver, stats)
    _add_peer_edges(gb, equity_db, resolver, lab_by_isin, stats)
    _add_geo_edges(gb, src, equity_db, resolver, stats)
    _add_logistics_edges(gb, src, equity_db, resolver, lab_by_isin, stats)
    _add_policy_edges(gb, src, equity_db, w4_dir, resolver, lab_by_isin, stats)
    src.close()
    return gb, stats


def _add_commodity_series_nodes(gb: GraphBuilder, equity_db, stats: dict):
    """Commodity nodes mapped to the held daily/monthly series names."""
    if not equity_db or not Path(equity_db).is_file():
        return
    con = _sqlite_ro(Path(equity_db))
    try:
        daily = _frame(con, "SELECT DISTINCT commodity FROM mkt_commodity_daily")
        monthly = _frame(con, "SELECT DISTINCT series FROM mkt_commodity_monthly")
    finally:
        con.close()
    n = 0
    for src_col, frame, col in (("mkt_commodity_daily", daily, "commodity"),
                                ("mkt_commodity_monthly", monthly, "series")):
        if frame.empty or col not in frame.columns:
            continue
        for v in frame[col].dropna().astype(str).unique():
            slug = _slug(v)
            nid = f"commodity:{slug}"
            if nid not in gb.nodes:
                gb.add_node(nid, "commodity", name=v[:200], src_table=src_col,
                            src_row=f"{src_col}:{v}")
                n += 1
    stats["commodity_series_nodes"] = n


def _material_intensity(src) -> dict[str, float]:
    """Latest PIT CostOfMaterials/Revenue per ISIN from results_key (strict PIT rows only)."""
    if not _has_table_snap(src, "results_key"):
        return {}
    rk = src.execute(
        "SELECT trading_isin AS isin, known_at_utc, CostOfMaterialsConsumed AS com, "
        "RevenueFromOperations AS rev FROM results_key "
        "WHERE trading_isin IS NOT NULL AND known_at_utc IS NOT NULL").df()
    if rk.empty:
        return {}
    rk["known_at_utc"] = pd.to_datetime(rk["known_at_utc"], errors="coerce")
    rk = rk.dropna(subset=["known_at_utc"]).sort_values("known_at_utc", kind="mergesort")
    out: dict[str, float] = {}
    for r in rk.itertuples(index=False):
        com = pd.to_numeric(r.com, errors="coerce") if hasattr(r, "com") else np.nan
        rev = pd.to_numeric(r.rev, errors="coerce") if hasattr(r, "rev") else np.nan
        if pd.notna(com) and pd.notna(rev) and rev > 0:
            out[str(r.isin).upper()] = float(min(max(com / rev, 0.0), 1.0))
    return out


def _add_input_output_edges(gb: GraphBuilder, src, lab_by_isin, stats: dict):
    """Family 2: company -> commodity inputs from AR/CC text, weighted by material
    intensity where held; sector I/O priors (confidence 0.4) fill the rest."""
    intensity = _material_intensity(src)
    hit_isins: set[str] = set()
    cats = ("cost_of_materials", "energy", "inventories", "supply_chain")
    if _has_table_snap(src, "ar_facts"):
        ar = src.execute(
            "SELECT isin, category, item, quote, known_at_utc, fact_id, page FROM ar_facts "
            "WHERE lower(category) IN ('cost_of_materials','energy','inventories','supply_chain') "
            "AND known_at_utc IS NOT NULL").df()
        if not ar.empty:
            ar = ar[ar["isin"].astype(str).str.upper().isin(gb.node_isins)]
            for r in ar.itertuples(index=False):
                isin = str(r.isin).upper()
                text = f"{r.item or ''} {r.quote or ''}"
                for slug in _commodities_in(text):
                    if gb.add_edge(gb.company_node(isin), gb.ensure_commodity(slug, src_table="ar_facts"),
                                   "input_output_commodity", direction=-1,
                                   weight=intensity.get(isin, 0.5), confidence=0.7,
                                   known_at=r.known_at_utc, derivation_method="ar_facts_keyword",
                                   src_table="ar_facts", src_page=(int(r.page) if hasattr(r, "page") and pd.notna(r.page) else None),
                                   src_row=f"ar_facts:{r.fact_id}",
                                   evidence_text=text[:300]):
                        hit_isins.add(isin)
    if _has_table_snap(src, "cc_items"):
        cc = src.execute(
            "SELECT isin, statement, quote, known_at_utc, doc_id, idx FROM cc_items "
            "WHERE list_name='margin_and_cost_commentary' AND known_at_utc IS NOT NULL").df()
        if not cc.empty:
            cc = cc[cc["isin"].astype(str).str.upper().isin(gb.node_isins)]
            for r in cc.itertuples(index=False):
                isin = str(r.isin).upper()
                text = f"{r.statement or ''} {r.quote or ''}"
                for slug in _commodities_in(text):
                    if gb.add_edge(gb.company_node(isin), gb.ensure_commodity(slug, src_table="cc_items"),
                                   "input_output_commodity", direction=-1,
                                   weight=intensity.get(isin, 0.5), confidence=0.6,
                                   known_at=r.known_at_utc, derivation_method="cc_items_keyword",
                                   src_table="cc_items", src_doc=str(r.doc_id),
                                   src_row=f"cc_items:{r.doc_id}:{r.idx}",
                                   evidence_text=text[:300]):
                        hit_isins.add(isin)
    n_prior = 0
    for isin in sorted(gb.node_isins - hit_isins):
        lab = lab_by_isin.get(isin)
        sector = str(lab.sector_ours) if lab is not None and pd.notna(lab.sector_ours) else None
        known = lab.known_at if lab is not None and pd.notna(lab.known_at) else None
        for slug in SECTOR_IO_PRIORS.get(sector or "", []):
            if gb.add_edge(gb.company_node(isin), gb.ensure_commodity(slug, src_table="sector_io_prior"),
                           "input_output_commodity", direction=-1,
                           weight=intensity.get(isin, 0.3), confidence=0.4,
                           known_at=known, derivation_method="sector_io_prior",
                           src_table="company_industry",
                           src_row=f"sector_io_prior:{sector}:{isin}"):
                n_prior += 1
    stats["input_output_itemized_isins"] = len(hit_isins)
    stats["input_output_prior_edges"] = n_prior


def _add_sector_io_edges(gb: GraphBuilder, picker_isin, stats: dict):
    n = 0
    for up, down in SECTOR_IO_EDGES:
        s = gb.ensure_sector(up, src_table="sector_io_prior", src_row=f"sector_io:{up}")
        d = gb.ensure_sector(down, src_table="sector_io_prior", src_row=f"sector_io:{down}")
        if gb.add_edge(s, d, "sector_io", direction=0, weight=1.0, confidence=0.4,
                       known_at=None, derivation_method="sector_io_prior_static_undated",
                       src_table="sector_io_prior", src_row=f"sector_io:{up}->{down}",
                       evidence_text=f"{up} -> {down}"):
            n += 1
    stats["sector_io_edges"] = n


def _customer_sector_node(gb: GraphBuilder, text: str):
    t = str(text or "").lower()
    for kw, label in CUSTOMER_SECTORS.items():
        if kw in t:
            nid = gb.ensure_sector(f"Customer {label}", src_table="tg_orders",
                                   src_row=f"customer_sector:{label}")
            return nid
    return None


def _add_customer_edges(gb: GraphBuilder, src, resolver: SymbolResolver, stats: dict):
    """Family 3: order wins (tg_orders + bse_ann headlines via order_wins parser,
    court/tax orders excluded by the parser), AR concentration/related-party
    counterparties, and entity-edge supply signals."""
    n = 0
    name_to_isin: dict[str, str] = {}
    name_by_token: dict[str, list[tuple[str, str]]] = {}
    for nid, rec in gb.nodes.items():
        if rec["node_type"] == "company" and rec.get("name"):
            key = re.sub(r"\s+", " ", str(rec["name"])).strip().upper()
            if len(key) >= 6:
                if key not in name_to_isin:
                    name_to_isin[key] = rec["isin"]
                    if len(key) >= 8:
                        toks = [w for w in re.split(r"[^A-Z0-9]+", key) if len(w) >= 4 and w not in ("LIMITED", "INDIA", "PRIVATE", "CORP", "ENTERPRISES", "INDUSTRIES")]
                        if toks:
                            name_by_token.setdefault(toks[0], []).append((key, rec["isin"]))

    def resolve_customer(text):
        t = re.sub(r"\s+", " ", str(text or "")).strip().upper()
        if t in name_to_isin:
            return gb.company_node(name_to_isin[t])
        for tok in re.split(r"[^A-Z0-9]+", t):
            if len(tok) < 4:
                continue
            for nm, isin in name_by_token.get(tok, ()):
                if nm in t:
                    return gb.company_node(isin)
        return _customer_sector_node(gb, text)
    if _has_table_snap(src, "tg_orders"):
        tg = src.execute(
            "SELECT order_id, isin, customer, description, value_cr, known_at_utc FROM tg_orders "
            "WHERE isin IS NOT NULL AND known_at_utc IS NOT NULL").df()
        if not tg.empty:
            for r in tg.itertuples(index=False):
                isin = str(r.isin).upper()
                if isin not in gb.node_isins or pd.isna(r.known_at_utc):
                    continue
                dst = resolve_customer(r.customer or r.description or "")
                if dst and gb.add_edge(gb.company_node(isin), dst, "supplier_customer",
                                       direction=1, weight=(float(r.value_cr) if pd.notna(r.value_cr) else 1.0),
                                       confidence=0.8, known_at=r.known_at_utc,
                                       derivation_method="tg_orders_customer",
                                       src_table="tg_orders", src_row=f"tg_orders:{r.order_id}",
                                       evidence_text=f"{r.customer or ''} {r.description or ''}"[:300]):
                    n += 1
    if _has_table_snap(src, "bse_ann"):
        ann = src.execute(
            "SELECT NEWSID, SCRIP_CD, HEADLINE, known_at_utc FROM bse_ann "
            "WHERE known_at_utc IS NOT NULL AND ("
            "lower(HEADLINE) LIKE '%order%' OR lower(HEADLINE) LIKE '%contract awarded%' "
            "OR lower(HEADLINE) LIKE '%letter of award%')").df()
        if not ann.empty:
            scrip_isin = {}
            if _has_table_snap(src, "bse_code_isin"):
                bc = src.execute("SELECT CAST(sc_code AS VARCHAR) sc, isin FROM bse_code_isin").df()
                scrip_isin = {str(a).strip().lstrip("0"): str(b).upper() for a, b in
                              zip(bc.get("sc", []), bc.get("isin", [])) if pd.notna(b)}
            for r in ann.itertuples(index=False):
                isin = scrip_isin.get(str(r.SCRIP_CD).strip().lstrip("0"))
                if not isin or isin not in gb.node_isins:
                    continue
                text = str(r.HEADLINE or "")
                if re.search(r"\bin\s+order\s+to\b", text, re.I):
                    continue
                recs = parse_order_win(text, text)
                awarded = ""
                for rec in recs:
                    if rec.get("awarder"):
                        awarded = str(rec["awarder"])
                        break
                if not recs and not re.search(
                    r"\b(?:receipt|award(?:ed)?|bagged|secured|received|won|win)\b.{0,40}\b(?:order|contract|loa)\b",
                    text, re.I,
                ):
                    continue
                dst = resolve_customer(awarded or text)
                if dst and gb.add_edge(gb.company_node(isin), dst, "supplier_customer",
                                       direction=1, weight=1.0, confidence=0.6,
                                       known_at=r.known_at_utc, derivation_method="bse_ann_order_win_headline",
                                       src_table="bse_ann", src_doc=str(r.NEWSID),
                                       src_row=f"bse_ann:{r.NEWSID}", evidence_text=text[:300]):
                    n += 1
    if _has_table_snap(src, "ar_facts"):
        ar = src.execute(
            "SELECT isin, category, item, quote, known_at_utc, fact_id, page FROM ar_facts "
            "WHERE lower(category) LIKE '%customer_concentration%' "
            "OR lower(category) LIKE '%related_party%' LIMIT 200000").df()
        if not ar.empty:
            ar = ar[ar["isin"].astype(str).str.upper().isin(gb.node_isins)]
            ar["known_at_utc"] = pd.to_datetime(ar["known_at_utc"], errors="coerce")
            ar = ar.dropna(subset=["known_at_utc"])
            for r in ar.itertuples(index=False):
                isin = str(r.isin).upper()
                text = f"{r.item or ''} {r.quote or ''}"
                dst = resolve_customer(text)
                if dst and gb.add_edge(gb.company_node(isin), dst, "supplier_customer",
                                       direction=0, weight=1.0, confidence=0.5,
                                       known_at=r.known_at_utc, derivation_method="ar_facts_counterparty",
                                       src_table="ar_facts",
                                       src_page=(int(r.page) if pd.notna(r.page) else None),
                                       src_row=f"ar_facts:{r.fact_id}", evidence_text=text[:300]):
                    n += 1
    stats["supplier_customer_edges"] = n


def _add_peer_edges(gb: GraphBuilder, equity_db, resolver: SymbolResolver, lab_by_isin, stats: dict):
    """Family 4: business/peer graph analogues plus shared basic industry."""
    if not equity_db or not Path(equity_db).is_file():
        return
    con = _sqlite_ro(Path(equity_db))
    n = 0
    try:
        for table, method in (("company_business_graph", "company_business_graph"),
                              ("company_peer_graph", "company_peer_graph")):
            if not _has_table_sqlite(con, table):
                continue
            rows = _frame(con,
                          f"SELECT anchor_symbol, peer_symbol, rank, similarity, computed_at FROM {table} WHERE rank <= 10")
            if rows.empty:
                continue
            for r in rows.itertuples(index=False):
                a = resolver.resolve_symbol(r.anchor_symbol, r.computed_at)
                p = resolver.resolve_symbol(r.peer_symbol, r.computed_at)
                if not a or not p or a not in gb.node_isins or p not in gb.node_isins:
                    continue
                if gb.add_edge(gb.company_node(a), gb.company_node(p), "competitor_peer",
                               direction=0, weight=(float(r.similarity) if pd.notna(r.similarity) else None),
                               confidence=0.6, known_at=r.computed_at, derivation_method=method,
                               src_table=table,
                               src_row=f"{table}:{r.anchor_symbol}->{r.peer_symbol}",
                               evidence_text=f"rank={r.rank} similarity={r.similarity}"):
                    n += 1
    finally:
        con.close()
    stats["competitor_peer_edges"] = n


def _add_geo_edges(gb: GraphBuilder, src, equity_db, resolver: SymbolResolver, stats: dict):
    """Family 5: exports/imports and revenue geography -> geo nodes + USDINR."""
    n = 0
    usd_node = gb.ensure_commodity("usdinr", src_table="ar_facts")
    if _has_table_snap(src, "ar_facts"):
        ar = src.execute(
            "SELECT isin, category, item, quote, known_at_utc, fact_id, page FROM ar_facts "
            "WHERE lower(category) IN ('foreign_exchange','exports','revenue_geography') "
            "AND known_at_utc IS NOT NULL").df()
        if not ar.empty:
            ar = ar[ar["isin"].astype(str).str.upper().isin(gb.node_isins)]
            for r in ar.itertuples(index=False):
                isin = str(r.isin).upper()
                text = f"{r.item or ''} {r.quote or ''}"
                t = text.lower()
                direction = 0
                if any(w in t for w in ("export earning", "export revenue", "earnings in foreign", "foreign exchange earnings", "exports")):
                    direction = 1
                if any(w in t for w in ("outgo", "import", "payment in foreign", "forex outgo")):
                    direction = -1 if direction == 0 else direction
                for label, rx in GEO_KEYWORDS:
                    if rx.search(text):
                        if gb.add_edge(gb.company_node(isin), gb.ensure_geo(label, src_table="ar_facts"),
                                       "import_export_geo", direction=direction, weight=1.0,
                                       confidence=0.6, known_at=r.known_at_utc,
                                       derivation_method="ar_facts_geo_keyword", src_table="ar_facts",
                                       src_page=(int(r.page) if pd.notna(r.page) else None),
                                       src_row=f"ar_facts:{r.fact_id}", evidence_text=text[:300]):
                            n += 1
                            break
                if direction != 0 and gb.add_edge(gb.company_node(isin), usd_node,
                                                  "import_export_geo", direction=direction,
                                                  weight=1.0, confidence=0.5, known_at=r.known_at_utc,
                                                  derivation_method="ar_facts_fx_direction",
                                                  src_table="ar_facts",
                                                  src_page=(int(r.page) if pd.notna(r.page) else None),
                                                  src_row=f"ar_facts:{r.fact_id}", evidence_text=text[:300]):
                    n += 1
    if _has_table_snap(src, "cc_items"):
        cc = src.execute(
            "SELECT isin, statement, quote, known_at_utc, doc_id, idx FROM cc_items "
            "WHERE list_name='demand_commentary' AND known_at_utc IS NOT NULL").df()
        if not cc.empty:
            cc = cc[cc["isin"].astype(str).str.upper().isin(gb.node_isins)]
            for r in cc.itertuples(index=False):
                isin = str(r.isin).upper()
                text = f"{r.statement or ''} {r.quote or ''}"
                for label, rx in GEO_KEYWORDS:
                    if rx.search(text):
                        if gb.add_edge(gb.company_node(isin), gb.ensure_geo(label, src_table="cc_items"),
                                       "import_export_geo", direction=0, weight=1.0, confidence=0.5,
                                       known_at=r.known_at_utc, derivation_method="cc_demand_keyword",
                                       src_table="cc_items", src_doc=str(r.doc_id),
                                       src_row=f"cc_items:{r.doc_id}:{r.idx}", evidence_text=text[:300]):
                            n += 1
                        break
    if equity_db and Path(equity_db).is_file():
        con = _sqlite_ro(Path(equity_db))
        try:
            geo = _frame(con, "SELECT company_id, country_id, revenue_share_pct, created_at FROM geographic_exposure")
            countries = _frame(con, "SELECT country_id, country_name FROM countries")
        finally:
            con.close()
        cmap = {}
        if not countries.empty and "country_id" in countries.columns:
            cmap = {str(r.country_id): str(r.country_name) for r in countries.itertuples(index=False)}
        if not geo.empty:
            for r in geo.itertuples(index=False):
                isin = resolver.resolve_symbol(getattr(r, "company_id", None))
                if not isin or isin not in gb.node_isins:
                    # company_id may itself be an ISIN in some builds
                    cid = str(getattr(r, "company_id", "") or "").upper()
                    if cid in gb.node_isins:
                        isin = cid
                    else:
                        continue
                label = cmap.get(str(r.country_id), str(r.country_id))
                w = float(r.revenue_share_pct) / 100.0 if pd.notna(r.revenue_share_pct) else None
                if gb.add_edge(gb.company_node(isin), gb.ensure_geo(label),
                               "import_export_geo", direction=0, weight=w, confidence=0.7,
                               known_at=r.created_at, derivation_method="geographic_exposure",
                               src_table="geographic_exposure",
                               src_row=f"geographic_exposure:{r.company_id}:{r.country_id}"):
                    n += 1
    stats["import_export_geo_edges"] = n


def _add_logistics_edges(gb: GraphBuilder, src, equity_db, resolver: SymbolResolver, lab_by_isin, stats: dict):
    """Family 6: logistics/supply-chain exposure themes."""
    n = 0
    stats.setdefault("peer_analog_edges", 0)
    if equity_db and Path(equity_db).is_file():
        con = _sqlite_ro(Path(equity_db))
        try:
            rows = _frame(con, "SELECT src_symbol, dst_kind, dst_key, edge_family, weight FROM company_entity_edges")
        finally:
            con.close()
        if not rows.empty and "src_symbol" in rows.columns:
            for r in rows.itertuples(index=False):
                if _is_fixture(r.src_symbol):
                    continue
                isin = resolver.resolve_symbol(r.src_symbol)
                if not isin or isin not in gb.node_isins:
                    continue
                key = str(r.dst_key or "")
                fam = str(getattr(r, "edge_family", "") or "")
                if fam == "supply" or any(tok in key.lower() for tok in LOGISTICS_TOKENS):
                    theme = gb.ensure_supply_theme(key or "supply chain")
                    if gb.add_edge(gb.company_node(isin), theme, "logistics_exposure",
                                   direction=0, weight=(float(r.weight) if pd.notna(r.weight) else None),
                                   confidence=0.6, known_at=None,
                                   derivation_method="company_entity_edges_supply_static_undated",
                                   src_table="company_entity_edges",
                                   src_row=f"company_entity_edges:{r.src_symbol}:{key}",
                                   evidence_text=key[:300]):
                        n += 1
                elif str(getattr(r, "dst_kind", "")) == "company":
                    # T-315: company_entity_edges company-company rows are
                    # transcript text-similarity analogs (business_analog /
                    # financial_analog), NOT supply links. Label peer_analog,
                    # never supplier_customer.
                    peer = resolver.resolve_symbol(key)
                    fam_slug = _slug(fam)
                    if fam_slug == "unknown":
                        fam_slug = "analog"
                    if peer and peer in gb.node_isins and gb.add_edge(
                            gb.company_node(isin), gb.company_node(peer), "peer_analog",
                            direction=0, weight=(float(r.weight) if pd.notna(r.weight) else None),
                            confidence=0.5, known_at=None,
                            derivation_method=f"company_entity_edges_{fam_slug}_static_undated",
                            src_table="company_entity_edges",
                            src_row=f"company_entity_edges:{r.src_symbol}:{key}"):
                        stats["peer_analog_edges"] = stats.get("peer_analog_edges", 0) + 1
    if _has_table_snap(src, "ar_facts"):
        ar = src.execute(
            "SELECT isin, category, item, quote, known_at_utc, fact_id, page FROM ar_facts "
            "WHERE lower(category) IN ('supply_chain','capacity') AND known_at_utc IS NOT NULL").df()
        if not ar.empty:
            ar = ar[ar["isin"].astype(str).str.upper().isin(gb.node_isins)]
            for r in ar.itertuples(index=False):
                text = f"{r.item or ''} {r.quote or ''}"
                if any(tok in text.lower() for tok in LOGISTICS_TOKENS) or "fleet" in text.lower():
                    theme = gb.ensure_supply_theme("logistics", src_table="ar_facts")
                    if gb.add_edge(gb.company_node(str(r.isin).upper()), theme, "logistics_exposure",
                                   direction=0, weight=1.0, confidence=0.6, known_at=r.known_at_utc,
                                   derivation_method="ar_facts_supply_chain_keyword",
                                   src_table="ar_facts",
                                   src_page=(int(r.page) if pd.notna(r.page) else None),
                                   src_row=f"ar_facts:{r.fact_id}", evidence_text=text[:300]):
                        n += 1
    for isin in sorted(gb.node_isins):
        lab = lab_by_isin.get(isin)
        sector = str(lab.sector_ours) if lab is not None and pd.notna(lab.sector_ours) else ""
        if any(w in sector.lower() for w in ("transport", "logistic", "shipping", "port", "rail")):
            theme = gb.ensure_supply_theme("logistics", src_table="company_industry")
            known = lab.known_at if lab is not None and pd.notna(lab.known_at) else None
            if gb.add_edge(gb.company_node(isin), theme, "logistics_exposure", direction=0,
                           weight=0.5, confidence=0.4, known_at=known,
                           derivation_method="logistics_sector_prior",
                           src_table="company_industry", src_row=f"logistics_sector:{isin}"):
                n += 1
    stats["logistics_exposure_edges"] = n


def _add_policy_edges(gb: GraphBuilder, src, equity_db, w4_dir, resolver: SymbolResolver, lab_by_isin, stats: dict):
    """Family 7: policy exposure from policy_events, W4 dated items and
    regulatory risks, with strict acronym disambiguation."""
    n = 0
    sector_by_slug = {}
    for nid, rec in gb.nodes.items():
        if rec["node_type"] == "sector":
            sector_by_slug[_slug(rec["name"] or "")] = nid
    def sector_node_for(text):
        label = segment_sector_of(text)
        if label:
            return gb.ensure_sector(label, src_table="policy_events", src_row=f"policy_sector:{label}")
        key = _slug(text or "")
        if key in sector_by_slug:
            return sector_by_slug[key]
        # keyword containment fallback (e.g. policy sectors "automobile")
        for slug, nid in sector_by_slug.items():
            if slug and (slug in key or key in slug):
                return nid
        return None
    def link_policy_company(isin, pnode, direction, known, method, src_table, src_row, evidence):
        nonlocal n
        if not isin or isin not in gb.node_isins:
            return
        if gb.add_edge(gb.company_node(isin), pnode, "policy_exposure", direction=direction,
                       weight=1.0, confidence=0.7, known_at=known, derivation_method=method,
                       src_table=src_table, src_row=src_row, evidence_text=evidence):
            n += 1
    def link_policy_sector(snode, pnode, direction, known, method, src_table, src_row):
        nonlocal n
        if snode and gb.add_edge(snode, pnode, "policy_exposure", direction=direction,
                                  weight=1.0, confidence=0.7, known_at=known,
                                  derivation_method=method, src_table=src_table, src_row=src_row):
            n += 1
    if _has_table_snap(src, "policy_events"):
        pe = src.execute(
            "SELECT id, published_at, title, policy_name, instrument, direction_for_industry, "
            "sectors, companies, known_at_utc FROM policy_events").df()
        if not pe.empty:
            pe["known_at"] = pd.to_datetime(pe["known_at_utc"], errors="coerce").fillna(
                pd.to_datetime(pe["published_at"], errors="coerce"))
            for r in pe.itertuples(index=False):
                pname = str(r.policy_name or r.title or "policy")
                if pname in SENTINEL_POLICIES or _is_fixture(pname):
                    continue
                direction = _direction_from_text(str(r.direction_for_industry or ""))
                known = r.known_at if pd.notna(r.known_at) else None
                pnode = gb.ensure_policy(pname, known_at=known, src_table="policy_events",
                                         src_row=f"policy_events:{r.id}")
                iname = str(getattr(r, "instrument", "") or "")
                if iname and iname.lower() not in ("none", "nan"):
                    inode = f"instrument:{_slug(iname)}"
                    gb.add_node(inode, "instrument", name=iname[:200], known_at=known,
                                src_table="policy_events", src_row=f"policy_events:{r.id}:instrument")
                    gb.add_edge(pnode, inode, "policy_instrument", direction=0, weight=1.0,
                                confidence=0.8, known_at=known, derivation_method="policy_events_instrument",
                                src_table="policy_events", src_row=f"policy_events:{r.id}:instrument")
                for s in _json_list(r.sectors):
                    snode = sector_node_for(str(s))
                    link_policy_sector(snode, pnode, direction, known,
                                       "policy_events_sector", "policy_events", f"policy_events:{r.id}")
                for c in _json_list(r.companies):
                    text = f"{r.title or ''} {pname}"
                    if acronym_blocked(str(c), text):
                        continue
                    isin = resolver.resolve_symbol(str(c), known)
                    link_policy_company(isin, pnode, direction, known,
                                        "policy_events_company", "policy_events",
                                        f"policy_events:{r.id}", text[:300])
    if equity_db and Path(equity_db).is_file() and _has_table_sqlite(
            _sqlite_ro(Path(equity_db)), "regulatory_political_risks"):
        con = _sqlite_ro(Path(equity_db))
        try:
            rr = _frame(con, "SELECT risk_id, isin, symbol, policy_name, net_impact_score, created_at "
                             "FROM regulatory_political_risks")
        finally:
            con.close()
        if not rr.empty:
            for r in rr.itertuples(index=False):
                pname = str(r.policy_name or "")
                if pname in SENTINEL_POLICIES or _is_fixture(pname):
                    continue
                isin = str(r.isin).upper() if pd.notna(r.isin) and str(r.isin).upper() in gb.node_isins else \
                    resolver.resolve_symbol(r.symbol, r.created_at)
                if not isin or isin not in gb.node_isins:
                    continue
                direction = 0
                if pd.notna(r.net_impact_score):
                    direction = 1 if float(r.net_impact_score) > 0 else (-1 if float(r.net_impact_score) < 0 else 0)
                pnode = gb.ensure_policy(pname, known_at=r.created_at,
                                         src_table="regulatory_political_risks",
                                         src_row=f"regulatory_political_risks:{r.risk_id}")
                link_policy_company(isin, pnode, direction, r.created_at,
                                    "regulatory_political_risks", "regulatory_political_risks",
                                    f"regulatory_political_risks:{r.risk_id}", pname[:300])
    if w4_dir:
        w4 = Path(w4_dir)
        for dbname in ("policy_dated.db", "rbi_dated.db", "sebi_dated.db", "pib_nsdl_dated.db"):
            dbp = w4 / dbname
            if not dbp.is_file():
                continue
            con = _sqlite_ro(dbp)
            try:
                if not _has_table_sqlite(con, "dated_items"):
                    continue
                items = _frame(con,
                               "SELECT item_id, source_name, published_at, published_date, title, "
                               "substr(coalesce(body,''), 1, 1500) AS body_head, "
                               "symbols_json, isins_json, sectors_json FROM dated_items "
                               "WHERE timestamp_origin='source'")
            finally:
                con.close()
            if items.empty:
                continue
            pa_ts = pd.to_datetime(items["published_at"], errors="coerce", utc=True).dt.tz_convert(None)
            pd_ts = pd.to_datetime(items["published_date"], errors="coerce", utc=True).dt.tz_convert(None)
            items["known_v"] = pa_ts.fillna(pd_ts)
            for r in items.itertuples(index=False):
                known_v = r.known_v if pd.notna(r.known_v) else None
                pname = str(r.title or f"{dbname} policy item")
                if _is_fixture(pname):
                    continue
                src_nm = str(getattr(r, "source_name", "") or "")
                check_text = f"{pname} {getattr(r, 'body_head', '') or ''}"
                pnode = gb.ensure_policy(pname, known_at=known_v, src_table=dbname,
                                         src_row=f"{dbname}:{r.item_id}")
                direction = _direction_from_text(pname)
                row_syms = [str(s).strip().upper() for s in _json_list(r.symbols_json) if str(s).strip()]
                blocked_syms = {s for s in row_syms if acronym_blocked(s, check_text, src_nm)}
                blocked_isins: set[str] = set()
                for s in blocked_syms:
                    blocked_isins.update(resolver.symbol_to_isins.get(s, set()))
                for s in _json_list(r.sectors_json):
                    snode = sector_node_for(str(s))
                    link_policy_sector(snode, pnode, direction, known_v,
                                       "w4_dated_sector", dbname, f"{dbname}:{r.item_id}")
                for isin_raw in _json_list(r.isins_json):
                    isin = str(isin_raw).upper()
                    if isin not in gb.node_isins or isin in blocked_isins:
                        continue
                    node_sym = str((gb.nodes.get(gb.company_node(isin)) or {}).get("symbol") or "").upper()
                    if node_sym and acronym_blocked(node_sym, check_text, src_nm):
                        continue
                    link_policy_company(isin, pnode, direction, known_v,
                                        "w4_dated_isin", dbname, f"{dbname}:{r.item_id}", pname[:300])
                for sym_s in row_syms:
                    if sym_s in blocked_syms or acronym_blocked(sym_s, check_text, src_nm):
                        continue
                    isin = resolver.resolve_symbol(sym_s, known_v)
                    link_policy_company(isin, pnode, direction, known_v,
                                        "w4_dated_symbol", dbname, f"{dbname}:{r.item_id}", pname[:300])
    stats["policy_exposure_edges"] = n


def write_graph(gb: GraphBuilder, run: BuildRun, out_path: Path) -> dict:
    """Write <out>.tmp (sorted single load) then atomically rename to out_path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    nodes = pd.DataFrame(list(gb.nodes.values())).sort_values("node_id", kind="mergesort")
    edges = pd.DataFrame(list(gb.edges.values())).sort_values("edge_id", kind="mergesort")
    node_cols = ["node_id", "node_type", "entity_id", "isin", "symbol", "name",
                 "sector_ours", "bse_sector", "bse_industry", "label_source",
                 "label_pit", "known_at", "run_id", "src_table", "src_row"]
    edge_cols = ["edge_id", "src_node_id", "dst_node_id", "edge_type", "direction",
                 "weight", "confidence", "known_at", "effective_to", "derivation_method",
                 "run_id", "src_table", "src_doc", "src_page", "src_row", "evidence_text"]
    for c in node_cols:
        if c not in nodes.columns:
            nodes[c] = pd.NA
    for c in edge_cols:
        if c not in edges.columns:
            edges[c] = pd.NA
    nodes["known_at"] = pd.to_datetime(nodes["known_at"], errors="coerce", utc=True).dt.tz_localize(None)
    edges["known_at"] = pd.to_datetime(edges["known_at"], errors="coerce", utc=True).dt.tz_localize(None)
    edges["effective_to"] = pd.to_datetime(edges["effective_to"], errors="coerce", utc=True).dt.tz_localize(None)
    con = duckdb.connect(str(tmp))
    try:
        con.execute("PRAGMA threads=4")
        run.write(con)
        con.execute(NODE_DDL)
        con.execute(EDGE_DDL)
        con.register("_nodes", nodes[node_cols])
        con.register("_edges", edges[edge_cols])
        con.execute("INSERT INTO nodes SELECT * FROM _nodes")
        con.execute("INSERT INTO edges SELECT * FROM _edges")
        con.unregister("_nodes")
        con.unregister("_edges")
        counts = {"nodes_by_type": {}, "edges_by_type": {}}
        for t, c in con.execute("SELECT node_type, count(*) FROM nodes GROUP BY 1 ORDER BY 1").fetchall():
            counts["nodes_by_type"][str(t)] = int(c)
        for t, c in con.execute("SELECT edge_type, count(*) FROM edges GROUP BY 1 ORDER BY 1").fetchall():
            counts["edges_by_type"][str(t)] = int(c)
        counts["nodes"] = int(con.execute("SELECT count(*) FROM nodes").fetchone()[0])
        counts["edges"] = int(con.execute("SELECT count(*) FROM edges").fetchone()[0])
    finally:
        con.close()
    bytes_written = tmp.stat().st_size
    con = duckdb.connect(str(tmp))
    try:
        run.finish(con, bytes_written=bytes_written)
    finally:
        con.close()
    tmp.replace(out_path)
    counts["bytes"] = out_path.stat().st_size
    counts["run_id"] = run.run_id
    return counts


def universe_entities(panel_path) -> tuple[set[str], set[str]]:
    """(entity_ids, isins) with ADV>=50L on any 2021-2025 panel row."""
    if not panel_path or not Path(panel_path).is_file():
        return set(), set()
    p = pd.read_parquet(panel_path, columns=["entity_id", "isin", "date", "adv_20d"])
    p["date"] = pd.to_datetime(p["date"], errors="coerce")
    m = (p["date"] >= "2021-01-01") & (p["date"] <= "2025-12-31") & \
        pd.to_numeric(p["adv_20d"], errors="coerce").ge(ADV_MIN)
    sub = p[m]
    return (set(sub["entity_id"].astype(str)), set(sub["isin"].astype(str).str.upper()))


def summarize_graph(duckdb_path, panel_path=None) -> dict:
    """Coverage + audit summary for a built economy graph store."""
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        nodes_by_type = {str(t): int(c) for t, c in
                         con.execute("SELECT node_type, count(*) FROM nodes GROUP BY 1 ORDER BY 1").fetchall()}
        edges_by_type = {str(t): int(c) for t, c in
                         con.execute("SELECT edge_type, count(*) FROM edges GROUP BY 1 ORDER BY 1").fetchall()}
        total_nodes = int(con.execute("SELECT count(*) FROM nodes").fetchone()[0])
        total_edges = int(con.execute("SELECT count(*) FROM edges").fetchone()[0])
        audit_missing = int(con.execute(
            "SELECT count(*) FROM edges WHERE run_id IS NULL OR run_id='' "
            "OR src_table IS NULL OR src_table='' "
            "OR ((src_doc IS NULL OR src_doc='') AND (src_row IS NULL OR src_row=''))").fetchone()[0])
        audit_nodes_missing = int(con.execute(
            "SELECT count(*) FROM nodes WHERE run_id IS NULL OR run_id='' "
            "OR src_table IS NULL OR src_table='' OR src_row IS NULL OR src_row=''").fetchone()[0])
        fixture_nodes = int(con.execute(
            "SELECT count(*) FROM nodes WHERE upper(node_id) LIKE 'PHASE5%' "
            "OR upper(node_id) LIKE 'TEST%' OR upper(coalesce(name,'')) LIKE 'PHASE5%' "
            "OR upper(coalesce(symbol,'')) LIKE 'PHASE5%' OR upper(coalesce(symbol,'')) LIKE 'TEST%' "
            "OR name='__NO_POLICY_TEMPLATE__' OR isin LIKE 'INE_AUTO%'").fetchone()[0])
        fixture_edges = int(con.execute(
            "SELECT count(*) FROM edges WHERE upper(src_node_id) LIKE 'PHASE5%' "
            "OR upper(dst_node_id) LIKE 'PHASE5%' OR upper(src_node_id) LIKE 'TEST%' "
            "OR upper(dst_node_id) LIKE 'TEST%' OR evidence_text='__NO_POLICY_TEMPLATE__'").fetchone()[0])
        pit_null_unflagged = int(con.execute(
            "SELECT count(*) FROM edges WHERE known_at IS NULL "
            "AND coalesce(derivation_method,'') NOT LIKE '%undated%' "
            "AND coalesce(derivation_method,'') NOT LIKE '%static%'").fetchone()[0])
        # universe coverage by entity
        cov_sector = cov_econ = universe_n = 0
        universe_isins: set[str] = set()
        if panel_path and Path(panel_path).is_file():
            uents, universe_isins = universe_entities(panel_path)
            universe_n = len(uents)
            if uents:
                rows = con.execute(
                    "SELECT DISTINCT e.src_node_id, e.edge_type FROM edges e "
                    "JOIN nodes n ON n.node_id = e.src_node_id "
                    "WHERE e.edge_type IN ('sector_membership','input_output_commodity',"
                    "'supplier_customer','import_export_geo','policy_exposure',"
                    "'logistics_exposure','competitor_peer')").fetchall()
                ent_of_node = {str(nid): str(eid) for nid, eid in
                               con.execute("SELECT node_id, entity_id FROM nodes WHERE node_type='company'").fetchall()}
                ents_sector: set[str] = set()
                ents_econ: set[str] = set()
                for src_nid, etype in rows:
                    ent = ent_of_node.get(str(src_nid))
                    if not ent:
                        continue
                    if etype == "sector_membership":
                        ents_sector.add(ent)
                    if etype in ECONOMIC_EDGE_TYPES:
                        ents_econ.add(ent)
                cov_sector = len(ents_sector & uents)
                cov_econ = len(ents_econ & uents)
        run_rows = con.execute("SELECT run_id, method, started_at, finished_at FROM build_run").fetchall() \
            if True else []
    finally:
        con.close()
    summary = {
        "nodes_by_type": nodes_by_type, "edges_by_type": edges_by_type,
        "total_nodes": total_nodes, "total_edges": total_edges,
        "universe_entities": universe_n,
        "universe_isins": len(universe_isins),
        "sector_membership_covered_entities": cov_sector,
        "sector_membership_coverage_pct": (round(100.0 * cov_sector / universe_n, 2) if universe_n else None),
        "economic_link_covered_entities": cov_econ,
        "economic_link_coverage_pct": (round(100.0 * cov_econ / universe_n, 2) if universe_n else None),
        "audit_missing_run_or_source_edges": audit_missing,
        "audit_missing_run_or_source_nodes": audit_nodes_missing,
        "quarantine_fixture_nodes": fixture_nodes,
        "quarantine_fixture_edges": fixture_edges,
        "pit_null_unflagged_edges": pit_null_unflagged,
        "build_run": [{"run_id": r[0], "method": r[1], "started_at": str(r[2]), "finished_at": str(r[3])}
                      for r in run_rows],
    }
    return summary


def build_economy_graph(snapshot, equity_db, w4_dir, panel_path, out,
                        limit_entities=None) -> dict:
    inputs = [p for p in (snapshot, equity_db) if p]
    run = BuildRun.start(
        method="economy_graph build (W7 T-296)", script=__file__,
        reason="W7 traceable PIT economy graph covering ADV>=50L universe",
        input_files=inputs, model="none (deterministic script)", gateway="none", harness="python")
    gb, stats = build_graph(Path(snapshot), Path(equity_db) if equity_db else None,
                            Path(w4_dir) if w4_dir else None,
                            limit_entities=limit_entities, run_id=run.run_id)
    counts = write_graph(gb, run, Path(out))
    summary = summarize_graph(out, panel_path)
    summary_path = Path(out).with_name(Path(out).stem + "_summary.json")
    summary_path.write_text(json.dumps({"build_stats": stats, "counts": counts,
                                        "summary": summary}, indent=2, default=str),
                            encoding="utf-8")
    return {"stats": stats, "counts": counts, "summary": summary, "summary_path": str(summary_path)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the W7 PIT economy graph (T-296).")
    ap.add_argument("--snapshot", default="D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb")
    ap.add_argument("--equity-db", default="reality_engine/data/equity_intelligence.db")
    ap.add_argument("--w4-dir", default="D:/RealityEngine/w4_sources")
    ap.add_argument("--panel", default="D:/RealityEngine/rebuild_2026-12/panel_2026-12-11/forward_panel.parquet")
    ap.add_argument("--out", default="D:/RealityEngine/ontology/economy_graph.duckdb")
    ap.add_argument("--limit-entities", type=int, default=None)
    ap.add_argument("--summarize-only", action="store_true",
                    help="print summarize_graph for --out without rebuilding")
    args = ap.parse_args(argv)
    if args.summarize_only:
        s = summarize_graph(args.out, args.panel)
        print(json.dumps(s, indent=2, default=str))
        return 0
    t0 = time.time()
    result = build_economy_graph(args.snapshot, args.equity_db, args.w4_dir,
                                 args.panel, args.out, args.limit_entities)
    s = result["summary"]
    print(f"built {args.out} in {time.time() - t0:.1f}s")
    print(f"nodes={s['total_nodes']} edges={s['total_edges']} bytes={Path(args.out).stat().st_size}")
    print(f"universe entities={s['universe_entities']} isins={s['universe_isins']}")
    print(f"sector coverage entities={s['sector_membership_covered_entities']} "
          f"({s['sector_membership_coverage_pct']}%)")
    print(f"economic-link coverage entities={s['economic_link_covered_entities']} "
          f"({s['economic_link_coverage_pct']}%)")
    print(f"audit missing edges={s['audit_missing_run_or_source_edges']} "
          f"nodes={s['audit_missing_run_or_source_nodes']} "
          f"fixtures nodes={s['quarantine_fixture_nodes']} edges={s['quarantine_fixture_edges']} "
          f"pit-null-unflagged={s['pit_null_unflagged_edges']}")
    print(f"summary={result['summary_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())








