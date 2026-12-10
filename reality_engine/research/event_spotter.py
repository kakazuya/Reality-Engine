"""T-315 (W7): fast event spotter + 2021-2025 event study.

Purpose (Shivam, 10 Dec): when a policy change, world event or black swan
arrives, name which stocks should gain or lose, size the effect where the
held quantities allow it, and test whether that ranking predicted 6m/12m/24m
excess returns on dated 2021-2025 events.

Two entry points:

- ``spot(event, as_of, data)``: ranked, sized list of companies exposed to one
  event through the economy graph, with the graph path and source documents
  for each company. Only edges/quantities/series with ``known_at <= as_of``
  are used (strict point in time). The single documented exception is the 12
  static ``sector_io`` priors (undated structural priors, confidence 0.4 in
  the graph), treated as always-known -- the same exception T-298 used.
  Undated ``supplier_customer``/membership edges are excluded pre-2026.

- ``main()``: mechanical event study. Policy events (dated policy themes
  touching >=5 companies PIT, same-theme clusters within 5 trading days
  (~7 calendar days) grouped) and commodity/FX shocks (|z| >= 2 of the
  1-month log change vs its trailing 36-month history, PIT) in 2021-2025.
  Named black swans are case studies only and never enter the pass test.
  Baselines: sector-only (sector-mean graph score, no company-level
  differentiation), shuffled-link placebo (company ends permuted within edge
  type, seed 42) and +12-month shifted-date placebo. Statistics cluster by
  event-month (monthly mean spreads + Newey-West t). 2026 events are never
  generated, fitted or selected on; forward-return measurement for late
  events uses the panel's own forward columns only.

Round 2 (same entry points): direction-0 policy edges define exposure only
and never carry a sign; events hitting >50% of the same companies within a
calendar month are deduped to one representative; the pass rule uses the
neutralised spread -- winners minus losers inside matched (sector x size
tercile x edge-count tercile) buckets, computed for all 4 methods -- so a
composition confound shared by every method cannot masquerade as graph
signal; black-swan anchors are validated against graph nodes (single-sign
cases report exposed vs unexposed); per-event spots run on 6 workers.
Signs are fixed by economics before scoring and never flipped after
seeing results; a significant negative neutralised spread is reported as
a finding, not flipped into a pass.

Scoring (sign from edge direction, size from held quantities, hop decay):
- policy 1-hop: ``direction * weight`` (rank score; no held quantity sizes a
  policy edge, so ``sized_effect`` is empty and unit is ``rank_score``).
  Sector-mediated policy exposure (company -> sector -> theme) at 0.5.
- commodity buyer (``input_output_commodity`` direction -1, non-producer
  sector): sized ``-raw_material_to_rev * change`` (expected margin
  fraction); producer sector (Metals & Mining / Oil Gas & Consumable Fuels /
  Power, as in T-298) or direction > 0: sized ``+change`` (expected revenue
  fraction, full pass-through). Without the quantity, rank fallback
  ``-/+ sign(change) * weight``.
- FX (``import_export_geo`` to ``commodity:usdinr``, direction +1 exporter /
  -1 importer): sized ``direction * share * change`` with ``share`` =
  export_share (exporters) or import_share (importers) PIT; rank fallback
  ``direction * sign(change) * weight``.
- 2-hop ``supplier_customer`` (dated, company-company only): companies with
  no direct path get 0.5 x mean direct score of PIT supplier neighbours
  (shock propagates same-sign). Directly exposed companies keep their direct
  score only (no double counting).
- 2-hop ``sector_io`` (static priors): downstream-sector members with no
  direct path get 0.5 x upstream sector mean direct score -- sign flipped
  for commodity/FX (cost passed downstream), same sign for policy.
``policy_instrument`` edges carry no company endpoint and are not scored.
Duplicate evidence edges for the same company/node/path are averaged within
their (channel, hop) group before groups are summed, so mention counts in
the source documents do not masquerade as exposure size.

All DuckDB inputs are opened read-only; outputs are written atomically via
``.tmp`` + ``os.replace`` (json/parquet only, no new store).

    python -m reality_engine.research.event_spotter

Feature mode (T-315, 10 Dec 2026): ``feature`` subcommand builds the
monthly W7 sector-event feature parquet for ``factor_loop --extra-feature``
from the study's deduped events (see ``sector_event_feature``).

    python -m reality_engine.research.event_spotter feature --out D:/.../w7_sector_event_feature.parquet
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from reality_engine.research.factor_weights import NW_LAGS, newey_west_tstat, spearman_ic

DEFAULT_GRAPH_DB = Path("D:/RealityEngine/ontology/economy_graph.duckdb")
DEFAULT_QTY_DB = Path("D:/RealityEngine/ontology/economy_quantities.duckdb")
DEFAULT_PANEL = Path("D:/RealityEngine/t260_v5/forward_panel.parquet")
DEFAULT_OUT_JSON = Path("D:/RealityEngine/ontology/event_study.json")
DEFAULT_OUT_PARQUET = Path("D:/RealityEngine/ontology/event_list.parquet")
DEFAULT_FEATURE_OUT = Path("D:/RealityEngine/ontology/w7_sector_event_feature.parquet")
FEATURE_START = pd.Timestamp("2019-01-01")  # earliest feature month (panel start)
FEATURE_COLUMNS = ("w7_sector_event_6m", "w7_sector_event_12m",
                   "w7_sector_event_n12m")

STUDY_START = pd.Timestamp("2021-01-01")
STUDY_END = pd.Timestamp("2026-01-01")  # exclusive; 2026 events never generated
HORIZONS = ("6m", "12m", "24m")
RET_COL = {"6m": "ret_ex_6m", "12m": "ret_ex_12m", "24m": "ret_ex_24m"}
ADV_MIN = 5e6

# Producer sectors (labels as in ontology_propagation.PRODUCER_SECTORS) -> slugs.
PRODUCER_SLUGS = {"metals_mining", "oil_gas_consumable_fuels", "power"}

QUANTITY_FIELDS = ("raw_material_to_rev", "export_share", "import_share",
                   "net_fx_share")


def slugify_sector(name) -> str:
    """Sector label -> economy_graph sector slug (mirrors ontology_propagation)."""
    s = str(name or "").strip().lower()
    s = s.replace("&", " ").replace("-", " ").replace("/", " ")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def _series_map() -> dict[str, str]:
    """Graph commodity slug -> macro series_code (PIT-available map, T-298)."""
    from reality_engine.research.ontology_propagation import COMMODITY_SERIES
    return dict(COMMODITY_SERIES)


def _ts(value) -> pd.Timestamp:
    t = pd.Timestamp(value)
    return t.normalize() if pd.notna(t) else t


def _num(value, default=np.nan) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _clip01(value, default=1.0) -> float:
    v = _num(value, default)
    if not math.isfinite(v):
        return default
    return float(min(max(v, 0.0), 1.0))


# --------------------------------------------------------------------------- #
# Loaders (DuckDB always read_only)
# --------------------------------------------------------------------------- #
def load_graph(db_path) -> tuple[pd.DataFrame, pd.DataFrame]:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        edges = con.execute(
            "SELECT src_node_id, dst_node_id, edge_type, direction, weight,"
            " known_at, src_table, src_doc, src_row, derivation_method"
            " FROM edges WHERE edge_type IN ('policy_exposure','policy_instrument',"
            "'input_output_commodity','import_export_geo','supplier_customer',"
            "'sector_membership','sector_io','logistics_exposure')"
        ).fetchdf()
        nodes = con.execute(
            "SELECT node_id, node_type, entity_id, isin, name, sector_ours"
            " FROM nodes"
        ).fetchdf()
    finally:
        con.close()
    edges["known_at"] = pd.to_datetime(edges["known_at"], errors="coerce")
    return edges, nodes


def load_quantities(db_path) -> pd.DataFrame:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        qty = con.execute(
            "SELECT entity_id, known_at, " + ", ".join(QUANTITY_FIELDS)
            + " FROM monthly_quantity_panel"
        ).fetchdf()
    finally:
        con.close()
    qty["known_at"] = pd.to_datetime(qty["known_at"], errors="coerce")
    qty["entity_id"] = qty["entity_id"].astype(str)
    return qty.dropna(subset=["known_at"]).sort_values(["entity_id", "known_at"])


def load_macro(db_path) -> pd.DataFrame:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        macro = con.execute(
            "SELECT series_code, obs_date, close, known_at"
            " FROM macro_commodity_series"
        ).fetchdf()
    finally:
        con.close()
    macro["obs_date"] = pd.to_datetime(macro["obs_date"], errors="coerce")
    macro["known_at"] = pd.to_datetime(macro["known_at"], errors="coerce")
    macro["close"] = pd.to_numeric(macro["close"], errors="coerce")
    macro = macro[macro["close"] > 0].dropna(subset=["close", "known_at", "obs_date"])
    return macro.sort_values(["series_code", "known_at"]).reset_index(drop=True)


def load_panel(panel_path) -> pd.DataFrame:
    cols = ["entity_id", "isin", "date", "sector", "adv_20d", "mcap",
            "ret_ex_6m", "ret_ex_12m", "ret_ex_24m", "ttm_rev", "op_margin"]
    df = pd.read_parquet(panel_path, columns=cols)
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["entity_id"] = df["entity_id"].astype(str)
    return df


# --------------------------------------------------------------------------- #
# Point-in-time stores
# --------------------------------------------------------------------------- #
@dataclass
class QuantityStore:
    """Latest monthly_quantity_panel row per entity with known_at <= t."""
    frame: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(
        columns=["entity_id", "known_at", *QUANTITY_FIELDS]))
    _by_entity: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._by_entity = {}
        f = self.frame
        if f is None or len(f) == 0:
            return
        f = f.copy()
        f["known_at"] = pd.to_datetime(f["known_at"], errors="coerce")
        f = f.dropna(subset=["known_at"]).sort_values("known_at", kind="mergesort")
        for ent, g in f.groupby(f["entity_id"].astype(str), sort=False):
            row = {c: pd.to_numeric(g[c], errors="coerce").to_numpy(dtype=float)
                   if c in g else np.full(len(g), np.nan) for c in QUANTITY_FIELDS}
            self._by_entity[str(ent)] = (
                g["known_at"].to_numpy(dtype="datetime64[ns]"), row)

    def asof(self, entity_id, t) -> dict:
        """Quantity dict for entity at t (NaN fields when unknown/not yet known)."""
        hit = self._by_entity.get(str(entity_id))
        out = {c: np.nan for c in QUANTITY_FIELDS}
        if hit is None:
            return out
        known, cols = hit
        idx = int(np.searchsorted(known, np.datetime64(pd.Timestamp(t), "ns"),
                                  side="right")) - 1
        if idx < 0:
            return out
        for c in QUANTITY_FIELDS:
            out[c] = float(cols[c][idx])
        return out


@dataclass
class SpotterData:
    """Prebuilt PIT indexes over graph edges/nodes (+ quantities + macro)."""
    edges: pd.DataFrame
    nodes: pd.DataFrame
    quantities: QuantityStore = field(default_factory=QuantityStore)
    macro: pd.DataFrame | None = None

    company_entity: dict = field(default_factory=dict, repr=False)
    company_isin: dict = field(default_factory=dict, repr=False)
    company_sector_slug: dict = field(default_factory=dict, repr=False)
    node_name: dict = field(default_factory=dict, repr=False)
    # key -> (known_ns sorted array, [edge records]); dated edges only.
    policy_by_theme: dict = field(default_factory=dict, repr=False)
    io_by_commodity: dict = field(default_factory=dict, repr=False)
    fx_edges: tuple = field(default=(), repr=False)
    logistics_by_theme: dict = field(default_factory=dict, repr=False)
    sector_members: dict = field(default_factory=dict, repr=False)
    supplier_adj: dict = field(default_factory=dict, repr=False)
    sector_io_down: dict = field(default_factory=dict, repr=False)
    company_edge_known: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        e = self.edges.copy()
        for col, default in (("direction", 0), ("weight", 1.0), ("src_doc", None),
                             ("src_row", None), ("derivation_method", None),
                             ("src_table", None)):
            if col not in e.columns:
                e[col] = default
        e["known_at"] = pd.to_datetime(e["known_at"], errors="coerce")
        self.edges = e

        n = self.nodes
        if n is not None and len(n):
            for r in n.itertuples(index=False):
                nid = str(getattr(r, "node_id", "") or "")
                if not nid:
                    continue
                self.node_name[nid] = str(getattr(r, "name", "") or "") or nid
                if nid.startswith("company:"):
                    ent = getattr(r, "entity_id", None)
                    isin = getattr(r, "isin", None)
                    suffix = nid.split(":", 1)[1]
                    self.company_entity[nid] = str(ent) if pd.notna(ent) and str(ent) else suffix
                    self.company_isin[nid] = str(isin).upper() if pd.notna(isin) and str(isin) else suffix.upper()
                    sec = getattr(r, "sector_ours", None)
                    self.company_sector_slug[nid] = slugify_sector(sec) if pd.notna(sec) and str(sec) else None

        def _record(r):
            dv = _num(r.direction, 0.0)
            return {
                "src": str(r.src_node_id), "dst": str(r.dst_node_id),
                "direction": int(dv) if math.isfinite(dv) else 0,
                "weight": _num(r.weight, 1.0),
                "src_doc": (None if pd.isna(r.src_doc) else str(r.src_doc)),
                "src_row": (None if pd.isna(r.src_row) else str(r.src_row)),
                "src_table": (None if pd.isna(r.src_table) else str(r.src_table)),
                "derivation": (None if pd.isna(r.derivation_method) else str(r.derivation_method)),
            }

        def _index(frame, key_col):
            out: dict[str, tuple] = {}
            if frame is None or len(frame) == 0:
                return out
            f = frame.sort_values("known_at", kind="mergesort")
            groups: dict[str, list] = {}
            for r in f.itertuples(index=False):
                groups.setdefault(str(getattr(r, key_col)), []).append(r)
            for key, rows in groups.items():
                known = np.array([pd.Timestamp(r.known_at).value for r in rows],
                                 dtype="datetime64[ns]")
                out[key] = (known, [_record(r) for r in rows])
            return out

        dated = e[e["known_at"].notna()]
        self.policy_by_theme = _index(
            dated[dated["edge_type"] == "policy_exposure"], "dst_node_id")
        self.io_by_commodity = _index(
            dated[dated["edge_type"] == "input_output_commodity"], "dst_node_id")
        fx = _index(dated[(dated["edge_type"] == "import_export_geo")
                           & (dated["dst_node_id"] == "commodity:usdinr")],
                    "dst_node_id")
        self.fx_edges = fx.get("commodity:usdinr", (np.array([], dtype="datetime64[ns]"), []))
        self.logistics_by_theme = _index(
            dated[dated["edge_type"] == "logistics_exposure"], "dst_node_id")

        # Sector membership: sector_node -> (known_ns, [company_node]) dated only.
        mem = dated[dated["edge_type"] == "sector_membership"].sort_values(
            "known_at", kind="mergesort")
        mgroups: dict[str, list] = {}
        for r in mem.itertuples(index=False):
            mgroups.setdefault(str(r.dst_node_id), []).append(r)
        for sec, rows in mgroups.items():
            known = np.array([pd.Timestamp(r.known_at).value for r in rows],
                             dtype="datetime64[ns]")
            self.sector_members[sec] = (known, [str(r.src_node_id) for r in rows])

        # Supplier adjacency (undirected, company-company, dated only).
        adj: dict[str, list] = {}
        sc = dated[(dated["edge_type"] == "supplier_customer")
                   & dated["src_node_id"].astype(str).str.startswith("company:")
                   & dated["dst_node_id"].astype(str).str.startswith("company:")]
        for r in sc.itertuples(index=False):
            adj.setdefault(str(r.src_node_id), []).append(
                (pd.Timestamp(r.known_at).value, str(r.dst_node_id)))
            adj.setdefault(str(r.dst_node_id), []).append(
                (pd.Timestamp(r.known_at).value, str(r.src_node_id)))
        for node, lst in adj.items():
            lst_sorted = sorted(lst)
            self.supplier_adj[node] = (
                np.array([k for k, _ in lst_sorted], dtype="datetime64[ns]"),
                [v for _, v in lst_sorted])

        # PIT incident-edge counts per company (dated edges where the company
        # is either endpoint), for the round-2 edge-count neutralisation.
        edge_lists: dict[str, list] = {}
        for r in dated.itertuples(index=False):
            kn = pd.Timestamp(r.known_at).value
            for endpoint in (str(r.src_node_id), str(r.dst_node_id)):
                if endpoint.startswith("company:"):
                    edge_lists.setdefault(endpoint, []).append(kn)
        for node, lst in edge_lists.items():
            self.company_edge_known[node] = np.array(sorted(lst),
                                                     dtype="datetime64[ns]")

        # Static sector_io priors: always-known exception (see module docstring).
        io = e[e["edge_type"] == "sector_io"]
        for r in io.itertuples(index=False):
            up = str(r.src_node_id).removeprefix("sector:")
            down = str(r.dst_node_id).removeprefix("sector:")
            self.sector_io_down.setdefault(up, []).append(down)

    # -- PIT slice helpers -------------------------------------------------- #
    @staticmethod
    def _pit_slice(indexed, t):
        """(known_ns, records) -> records with known_at <= t."""
        if not indexed or len(indexed[0]) == 0:
            return []
        known, records = indexed
        k = int(np.searchsorted(known, np.datetime64(pd.Timestamp(t), "ns"),
                                side="right"))
        return records[:k]

    def sector_member_nodes(self, sector_node: str, t) -> list[str]:
        indexed = self.sector_members.get(str(sector_node))
        if not indexed or len(indexed[0]) == 0:
            return []
        known, members = indexed
        k = int(np.searchsorted(known, np.datetime64(pd.Timestamp(t), "ns"),
                                side="right"))
        return members[:k]

    def edge_count(self, company_node: str, t) -> int:
        """Dated graph edges incident to the company with known_at <= t."""
        known = self.company_edge_known.get(str(company_node))
        if known is None or len(known) == 0:
            return 0
        return int(np.searchsorted(known, np.datetime64(pd.Timestamp(t), "ns"),
                                   side="right"))

    def entity_of(self, company_node: str) -> str:
        return self.company_entity.get(str(company_node),
                                       str(company_node).removeprefix("company:"))

    def isin_of(self, company_node: str) -> str:
        return self.company_isin.get(str(company_node),
                                     str(company_node).removeprefix("company:").upper())


def macro_1m_change(macro: pd.DataFrame, series_code: str, t) -> float:
    """PIT 1-month log change: latest close known by t vs close ~30d earlier."""
    if macro is None or len(macro) == 0:
        return np.nan
    g = macro[macro["series_code"] == series_code]
    if g.empty:
        return np.nan
    g = g[g["known_at"] <= pd.Timestamp(t)].sort_values("known_at")
    if len(g) < 2:
        return np.nan
    obs = pd.to_datetime(g["obs_date"]).to_numpy(dtype="datetime64[ns]")
    known = pd.to_datetime(g["known_at"]).to_numpy(dtype="datetime64[ns]")
    lc = np.log(pd.to_numeric(g["close"], errors="coerce").to_numpy(dtype=float))
    idx = len(g) - 1
    target = obs[idx] - np.timedelta64(30, "D")
    j = int(np.searchsorted(obs[: idx + 1], target, side="right")) - 1
    if j < 0 or not np.isfinite(lc[idx]) or not np.isfinite(lc[j]):
        return np.nan
    if (obs[idx] - obs[j]) > np.timedelta64(60, "D"):
        return np.nan
    return float(lc[idx] - lc[j])


# --------------------------------------------------------------------------- #
# The spotter
# --------------------------------------------------------------------------- #
def _channel_of(event: dict) -> str:
    node = str(event.get("node_id", ""))
    etype = str(event.get("event_type", ""))
    if etype in ("policy",) or node.startswith("policy_theme:"):
        return "policy"
    if etype == "fx" or node == "commodity:usdinr":
        return "fx"
    if etype == "black_swan" or node.startswith("supply_theme:"):
        return "manual"
    return "commodity"


def spot(event: dict, as_of, data: SpotterData, include_paths: bool = True) -> pd.DataFrame:
    """Rank exposed companies for one event at ``as_of`` (strict PIT).

    ``event`` keys: ``node_id`` (graph node), ``event_type``
    (policy/commodity/fx/black_swan), ``change`` (1-month log change for
    commodity/FX; computed PIT from macro when absent), ``sign`` (manual
    black-swan sign, default -1), ``label``. Returns a DataFrame sorted by
    score desc with columns: company (entity_id), isin, company_node, score,
    sign, sized_effect, unit, hops, sector, path, source_docs.
    """
    t = pd.Timestamp(as_of)
    node = str(event.get("node_id", ""))
    channel = _channel_of(event)
    change = _num(event.get("change")) if event.get("change") is not None else np.nan
    if channel in ("commodity", "fx") and not math.isfinite(change):
        slug = node.removeprefix("commodity:")
        code = _series_map().get(slug)
        if code is not None and data.macro is not None:
            change = macro_1m_change(data.macro, code, t)
    if channel in ("commodity", "fx") and not math.isfinite(change):
        raise ValueError(f"spot: no PIT 1-month change for {node} at {t} "
                         "(pass event['change'] explicitly)")

    # node -> accumulator
    acc: dict[str, dict] = {}

    def add(cnode, score, sized, unit, path, source, hops, group="direct"):
        # Contributions are averaged within a (channel, hop) group -- the graph
        # holds duplicate evidence edges (same company/node from several
        # documents), and summing them would score mention counts, not
        # exposure -- then summed across distinct paths/groups.
        a = acc.setdefault(cnode, {"groups": {}, "paths": [], "sources": [],
                                   "hops": int(hops)})
        g = a["groups"].setdefault(group, {"scores": [], "sizeds": [], "unit": unit})
        g["scores"].append(float(score))
        if sized is not None and math.isfinite(float(sized)):
            g["sizeds"].append(float(sized))
            g["unit"] = unit
        a["hops"] = min(a["hops"], int(hops))
        if include_paths:
            if path and len(a["paths"]) < 3:
                a["paths"].append(str(path))
            if source and len(a["sources"]) < 3 and str(source) not in a["sources"]:
                a["sources"].append(str(source))

    def src_of(rec):
        bits = [b for b in (rec.get("src_doc"), rec.get("src_row")) if b]
        return ";".join(bits) if bits else (rec.get("src_table") or "")

    if channel == "policy":
        for rec in data._pit_slice(data.policy_by_theme.get(node), t):
            direction = rec["direction"]
            w = _clip01(rec["weight"], 1.0)
            # Round-2 sign rule: direction-0 edges define exposure only and
            # never carry a sign (base == 0). Signed scores come only from
            # direction != 0 edges; 2-hop groups below propagate direct
            # scores, so a direction-0-only company transmits 0.
            base = direction * w
            path = (f"{rec['src']}-[policy_exposure dir={direction} w={w:g}]->{node}"
                    if include_paths else "")
            if rec["src"].startswith("company:"):
                add(rec["src"], base, None, "rank_score", path, src_of(rec), 1,
                    group="policy_direct")
            elif rec["src"].startswith("sector:"):
                for member in data.sector_member_nodes(rec["src"], t):
                    add(member, 0.5 * base, None, "rank_score",
                        (f"{member}-[sector_membership]->{rec['src']}"
                         f"-[policy_exposure dir={direction}]->{node}"
                         if include_paths else ""),
                        src_of(rec), 2, group="policy_sector")
    elif channel == "commodity":
        records = data._pit_slice(data.io_by_commodity.get(node), t)
        # Producer flag per company: producer sector or any direction>0 edge.
        producers = {r["src"] for r in records
                     if r["direction"] > 0
                     or data.company_sector_slug.get(r["src"]) in PRODUCER_SLUGS}
        for rec in records:
            cnode = rec["src"]
            if not cnode.startswith("company:"):
                continue
            w = _clip01(rec["weight"], 0.5)
            ent = data.entity_of(cnode)
            if cnode in producers:
                sized = float(change)
                score = sized
                unit = "expected_revenue_fraction"
            else:
                rm = data.quantities.asof(ent, t)["raw_material_to_rev"]
                if math.isfinite(rm):
                    sized = -float(rm) * float(change)
                    score = sized
                    unit = "expected_margin_fraction"
                else:
                    sized = None
                    score = -math.copysign(1.0, change) * w if change != 0 else 0.0
                    unit = "rank_score"
            path = ((f"{cnode}-[input_output_commodity dir={rec['direction']} "
                     f"w={w:g}]->{node} chg={change:+.4f}") if include_paths else "")
            add(cnode, score, sized, unit, path, src_of(rec), 1,
                group="commodity_direct")
    elif channel == "fx":
        for rec in data._pit_slice(data.fx_edges, t):
            cnode = rec["src"]
            if not cnode.startswith("company:"):
                continue
            direction = rec["direction"]
            if direction == 0:
                continue
            ent = data.entity_of(cnode)
            q = data.quantities.asof(ent, t)
            share = q["export_share"] if direction > 0 else q["import_share"]
            if math.isfinite(share):
                sized = direction * float(share) * float(change)
                score, unit = sized, "expected_revenue_fraction" if direction > 0 \
                    else "expected_margin_fraction"
            else:
                sized = None
                score = direction * (math.copysign(1.0, change) if change != 0 else 0.0) \
                    * _clip01(rec["weight"], 1.0)
                unit = "rank_score"
            path = ((f"{cnode}-[import_export_geo dir={direction}]->"
                     f"commodity:usdinr chg={change:+.4f}") if include_paths else "")
            add(cnode, score, sized, unit, path, src_of(rec), 1,
                group="fx_direct")
    else:  # manual black-swan anchor (e.g. supply_theme:logistics, sign=-1)
        sign = int(event.get("sign", -1) or -1)
        for rec in data._pit_slice(data.logistics_by_theme.get(node), t):
            cnode = rec["src"]
            if not cnode.startswith("company:"):
                continue
            w = _clip01(rec["weight"], 1.0)
            add(cnode, sign * w, None, "rank_score",
                (f"{cnode}-[logistics_exposure manual sign={sign}]->{node}"
                 if include_paths else ""),
                src_of(rec), 1, group="manual_direct")

    def _final(a, groups=None):
        """(score, sized, unit): mean within group, summed across groups."""
        score = 0.0
        sized = None
        unit = "rank_score"
        for name, g in a["groups"].items():
            if groups is not None and name not in groups:
                continue
            if g["scores"]:
                score += float(np.mean(g["scores"]))
            if g["sizeds"]:
                m = float(np.mean(g["sizeds"]))
                sized = m if sized is None else sized + m
                unit = g["unit"]
        return score, sized, unit

    direct_scores = {n: _final(a, groups={"policy_direct", "policy_sector",
                                          "commodity_direct", "fx_direct",
                                          "manual_direct"})[0]
                     for n, a in acc.items()}

    # 2-hop supplier_customer: 0.5 x mean direct score of PIT neighbours.
    nbr_scores: dict[str, list[float]] = {}
    for cnode, score in direct_scores.items():
        indexed = data.supplier_adj.get(cnode)
        if not indexed or len(indexed[0]) == 0:
            continue
        known, nbrs = indexed
        k = int(np.searchsorted(known, np.datetime64(t, "ns"), side="right"))
        for nb in nbrs[:k]:
            if nb != cnode:
                nbr_scores.setdefault(nb, []).append(score)
    for nb, scores in nbr_scores.items():
        if nb in direct_scores:
            continue
        add(nb, 0.5 * float(np.mean(scores)), None, "rank_score",
            (f"{nb}-[supplier_customer 2hop x0.5 mean_direct={np.mean(scores):+.4f}]"
             f"->direct_exposed" if include_paths else ""), "", 2,
            group="supplier_2hop")

    # 2-hop sector_io: downstream members, 0.5 x upstream sector mean direct.
    if direct_scores:
        sector_scores: dict[str, list[float]] = {}
        for cnode, score in direct_scores.items():
            slug = data.company_sector_slug.get(cnode)
            if slug:
                sector_scores.setdefault(slug, []).append(score)
        sector_mean = {s: float(np.mean(v)) for s, v in sector_scores.items() if v}
        flip = -1.0 if channel in ("commodity", "fx") else 1.0
        down_contrib: dict[str, list[float]] = {}
        for up, downs in data.sector_io_down.items():
            if up not in sector_mean:
                continue
            for down in downs:
                for member in data.sector_member_nodes(f"sector:{down}", t):
                    down_contrib.setdefault(member, []).append(
                        flip * 0.5 * sector_mean[up])
        for member, vals in down_contrib.items():
            if member in direct_scores:
                continue
            add(member, float(np.mean(vals)), None, "rank_score",
                (f"{member}-[sector_membership]->sector:[downstream]"
                 f"-[sector_io x0.5 flip={flip:g}]->exposed_sector"
                 if include_paths else ""), "", 3, group="sector_io_2hop")

    rows = []
    for cnode, a in acc.items():
        ent = data.entity_of(cnode)
        fscore, fsized, funit = _final(a)
        rows.append({
            "company": ent,
            "isin": data.isin_of(cnode),
            "company_node": cnode,
            "score": float(fscore),
            "sign": int(np.sign(fscore)),
            "sized_effect": (float(fsized) if fsized is not None else np.nan),
            "unit": funit,
            "hops": int(a["hops"]),
            "sector": data.company_sector_slug.get(cnode),
            "path": " | ".join(a["paths"]),
            "source_docs": "; ".join(a["sources"]),
        })
    cols = ["company", "isin", "company_node", "score", "sign", "sized_effect",
            "unit", "hops", "sector", "path", "source_docs"]
    out = pd.DataFrame(rows, columns=cols)
    if len(out):
        out = out.sort_values(["score", "company"], ascending=[False, True],
                              kind="mergesort").reset_index(drop=True)
    return out


def sector_only_scores(scores: dict, sector_of: dict) -> dict:
    """Sector-only baseline: each company's sector-mean graph score.

    Uses no company-level edges or quantities -- only the sector aggregate of
    scores already computed. Constant within sector by construction.
    """
    groups: dict = {}
    for ent, score in scores.items():
        groups.setdefault(sector_of.get(ent), []).append(float(score))
    means = {s: float(np.mean(v)) for s, v in groups.items() if v}
    return {ent: float(means.get(sector_of.get(ent), float(score)))
            for ent, score in scores.items()}


def shuffle_edges_by_type(edges: pd.DataFrame, seed: int = 42) -> pd.DataFrame:
    """Permute company labels within each edge type (placebo wiring).

    Edge counts, weights, directions and known_at are preserved exactly;
    only the company identity attached to each company endpoint changes.
    """
    out = edges.copy()
    rng = np.random.default_rng(seed)
    for _etype, idx in out.groupby("edge_type", sort=False).groups.items():
        idx = np.asarray(list(idx))
        ents = sorted({str(v).split(":", 1)[1]
                       for col in ("src_node_id", "dst_node_id") if col in out.columns
                       for v in out.loc[idx, col].dropna()
                       if isinstance(v, str) and v.startswith("company:")})
        if len(ents) < 2:
            continue
        perm = rng.permutation(len(ents))
        for _ in range(100):
            fixed = np.flatnonzero(perm == np.arange(len(ents)))
            if len(fixed) == 0:
                break
            perm[fixed] = perm[np.roll(fixed, 1)]
            if len(fixed) == 1:
                perm[fixed[0]] = (perm[fixed[0]] + 1) % len(ents)
        mapping = {e: ents[int(p)] for e, p in zip(ents, perm)}

        def _map(v):
            if isinstance(v, str) and v.startswith("company:"):
                return "company:" + mapping.get(v.split(":", 1)[1], v.split(":", 1)[1])
            return v

        for col in ("src_node_id", "dst_node_id"):
            if col in out.columns:
                out.loc[idx, col] = out.loc[idx, col].map(_map)
    return out


# --------------------------------------------------------------------------- #
# Mechanical event generation
# --------------------------------------------------------------------------- #
def generate_policy_events(data: SpotterData, min_companies: int = 5,
                           start=STUDY_START, end=STUDY_END) -> list[dict]:
    """Dated policy themes touching >=5 companies PIT; same-theme 5-trading-day
    clusters (<=7 calendar days) grouped into one event at the cluster start."""
    events: list[dict] = []
    for theme, _indexed in data.policy_by_theme.items():
        # Records are date-sorted; recover dates from the known array.
        known, recs = _indexed
        dates = pd.to_datetime(known)
        keep = [i for i, d in enumerate(dates) if start <= d < end]
        if not keep:
            continue
        clusters: list[list[int]] = [[keep[0]]]
        for i in keep[1:]:
            gap = (dates[i] - dates[clusters[-1][-1]]).days
            if gap <= 7:
                clusters[-1].append(i)
            else:
                clusters.append([i])
        for cluster in clusters:
            t = dates[cluster[0]]
            touched: set[str] = set()
            upto = int(np.searchsorted(known, np.datetime64(t, "ns"), side="right"))
            for rec in recs[:upto]:
                if rec["src"].startswith("company:"):
                    touched.add(rec["src"])
                elif rec["src"].startswith("sector:"):
                    touched.update(data.sector_member_nodes(rec["src"], t))
            if len(touched) >= min_companies:
                events.append({
                    "event_type": "policy", "node_id": theme,
                    "label": data.node_name.get(theme, theme),
                    "date": t, "change": np.nan, "n_touched": len(touched),
                })
    events.sort(key=lambda e: (e["date"], e["node_id"]))
    return events


def generate_commodity_events(macro: pd.DataFrame, series_map: dict | None = None,
                              start=STUDY_START, end=STUDY_END) -> list[dict]:
    """Commodity/FX shocks: 1-month log change with |z| >= 2 vs trailing 36m."""
    smap = series_map or _series_map()
    # Representative graph commodity per series_code.
    rep: dict[str, str] = {}
    for slug, code in smap.items():
        cur = rep.get(code)
        plain = code.removeprefix("daily_")
        if cur is None or slug == plain:
            rep[code] = slug
    events: list[dict] = []
    for code in sorted(set(smap.values())):
        g = macro[macro["series_code"] == code].sort_values("known_at")
        if len(g) < 13:
            continue
        known = pd.to_datetime(g["known_at"]).to_numpy(dtype="datetime64[ns]")
        obs = pd.to_datetime(g["obs_date"]).to_numpy(dtype="datetime64[ns]")
        close = pd.to_numeric(g["close"], errors="coerce").to_numpy(dtype=float)
        if len(obs) > 1:
            spacing = float(np.median(np.diff(obs).astype("timedelta64[D]").astype(float)))
        else:
            spacing = 30.0
        min_hist = 12 if spacing > 20 else 60
        lc = np.log(close)
        chg = np.full(len(g), np.nan)
        for i in range(len(g)):
            target = obs[i] - np.timedelta64(30, "D")
            j = int(np.searchsorted(obs[: i + 1], target, side="right")) - 1
            if j >= 0 and (obs[i] - obs[j]) <= np.timedelta64(60, "D") \
                    and np.isfinite(lc[i]) and np.isfinite(lc[j]):
                chg[i] = float(lc[i] - lc[j])
        last_emit = None
        for i in range(len(g)):
            t = pd.Timestamp(known[i])
            if not (start <= t < end) or not np.isfinite(chg[i]):
                continue
            hist_mask = (known < known[i]) & (known >= known[i] - np.timedelta64(1095, "D")) \
                & np.isfinite(chg)
            hist = chg[:i][hist_mask[:i]] if i else np.array([])
            hist = hist[np.isfinite(hist)]
            if len(hist) < min_hist or float(np.std(hist)) == 0.0:
                continue
            z = float((chg[i] - hist.mean()) / hist.std())
            if abs(z) < 2.0:
                continue
            if last_emit is not None and (t - last_emit).days < 30:
                continue
            last_emit = t
            slug = rep.get(code, code.removeprefix("daily_"))
            events.append({
                "event_type": "fx" if slug == "usdinr" else "commodity",
                "node_id": f"commodity:{slug}", "series_code": code,
                "label": f"{code} 1m shock z={z:+.2f}",
                "date": t, "change": float(chg[i]), "z": z,
            })
    events.sort(key=lambda e: (e["date"], e["node_id"]))
    return events


BLACK_SWANS = [
    {"label": "Russia-Ukraine invasion", "date": "2022-02-24",
     "event_type": "commodity", "node_id": "commodity:crude",
     "anchor": "crude (daily_crude_brent series) PIT 1m change; IO edges sit on commodity:crude, not crude_brent"},
    {"label": "Red Sea shipping disruption", "date": "2023-12-15",
     "event_type": "black_swan", "node_id": "supply_theme:logistics", "sign": -1,
     "anchor": "logistics_exposure companies, manual sign -1 (no shipping-cost series held)"},
    {"label": "US tariffs Apr 2025", "date": "2025-04-02",
     "event_type": "fx", "node_id": "commodity:usdinr",
     "anchor": "USDINR PIT 1m change (closest graph anchor)"},
    {"label": "US tariffs on India Aug 2025", "date": "2025-08-06",
     "event_type": "fx", "node_id": "commodity:usdinr",
     "anchor": "USDINR PIT 1m change (closest graph anchor)"},
]


def half_of(date) -> str:
    return "2021-2023" if pd.Timestamp(date) < pd.Timestamp("2024-01-01") else "2024-2025"


def assign_terciles(values) -> list[int]:
    """Rank-based tercile labels (0/1/2) for a sequence of numbers.

    NaN/non-finite values get the middle tercile (1) -- never a sign-like
    extreme. Ties are broken by input order (callers pass a sorted key
    order), so labels are deterministic.
    """
    vals = [float(v) if v is not None else np.nan for v in values]
    finite = [(v, i) for i, v in enumerate(vals) if math.isfinite(v)]
    labels = [1] * len(vals)
    if not finite:
        return labels
    finite.sort(key=lambda x: (x[0], x[1]))
    n = len(finite)
    for rank, (_v, i) in enumerate(finite):
        labels[i] = min(2, (3 * rank) // n)
    return labels


class NeutralisedAccumulator:
    """Streaming (sector x size-tercile x edge-count-tercile) matched spreads.

    Pairs are per-event quintile-labelled winners/losers. Within each
    event-month, buckets holding both a winner and a loser contribute
    (mean winner return - mean loser return), weighted by the harmonic
    count 2/(1/nW + 1/nL); the monthly neutralised spread is the weighted
    mean over those buckets. Between-bucket composition (the round-1 common
    confound) therefore cannot move the monthly number.
    """

    def __init__(self):
        self.buckets: dict = {}
        self.month_events: dict = {}
        self.event_nret: dict = {}

    def add_pair(self, month, half, horizon, event_id, sector, size_t,
                 edge_t, is_winner, ret, n_ret=None):
        key = (str(month), str(half), str(horizon), sector, int(size_t), int(edge_t))
        b = self.buckets.setdefault(key, [0.0, 0, 0.0, 0])
        if is_winner:
            b[0] += float(ret)
            b[1] += 1
        else:
            b[2] += float(ret)
            b[3] += 1
        self.month_events.setdefault((str(month), str(half), str(horizon)),
                                     set()).add(str(event_id))
        if n_ret is not None:
            self.event_nret[(str(event_id), str(horizon))] = int(n_ret)

    def monthly(self) -> dict:
        """(month, half, horizon) -> neutralised spread for that month."""
        grouped: dict = {}
        for (month, half, horizon, _sec, _sz, _ed), (sw, nw, sl, nl) \
                in self.buckets.items():
            if nw == 0 or nl == 0:
                continue
            spread_b = sw / nw - sl / nl
            weight = 2.0 / (1.0 / nw + 1.0 / nl)
            grouped.setdefault((month, half, horizon), []).append((spread_b, weight))
        out = {}
        for key, items in grouped.items():
            wsum = sum(w for _s, w in items)
            out[key] = float(sum(s * w for s, w in items) / wsum) if wsum > 0 else np.nan
        return out


def dedupe_events(events, exposed_by_id: dict, overlap_threshold: float = 0.5,
                  ) -> tuple[list[str], dict]:
    """Merge same-calendar-month events hitting >threshold of the same companies.

    Overlap coefficient |A∩B| / min(|A|,|B|) against the cluster
    representative (the earliest event in the cluster). Returns
    (representative event_ids in input order, {event_id: representative_id}).
    Events with no exposed set are always their own representative.
    """
    reps: list[str] = []
    assignment: dict[str, str] = {}
    clusters: list[tuple[str, str, set]] = []  # (month, rep_id, rep_set)
    for ev in events:
        eid = ev["event_id"]
        month = str(pd.Timestamp(ev["date"]).strftime("%Y-%m"))
        companies = set(exposed_by_id.get(eid) or set())
        placed = None
        if companies:
            for c_month, rep_id, rep_set in clusters:
                if c_month != month or not rep_set:
                    continue
                overlap = len(companies & rep_set) / min(len(companies), len(rep_set))
                if overlap > overlap_threshold:
                    placed = rep_id
                    break
        if placed is None:
            reps.append(eid)
            assignment[eid] = eid
            clusters.append((month, eid, companies))
        else:
            assignment[eid] = placed
    return reps, assignment


def validate_anchors(node_ids, anchors=BLACK_SWANS) -> list[str]:
    """Raise ValueError unless every black-swan anchor node exists in nodes."""
    have = {str(n) for n in node_ids}
    missing = [a["node_id"] for a in anchors if a["node_id"] not in have]
    if missing:
        raise ValueError(f"black-swan anchors missing from graph nodes: {missing} "
                         "(check every commodity/FX anchor name against nodes)")
    return [a["node_id"] for a in anchors]


# --------------------------------------------------------------------------- #
# Forward-return evaluation
# --------------------------------------------------------------------------- #
@dataclass
class PanelData:
    frame: pd.DataFrame
    dates: list = field(default_factory=list, repr=False)
    by_key: dict = field(default_factory=dict, repr=False)
    universe_mean: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        f = self.frame.copy()
        f["date"] = pd.to_datetime(f["date"]).dt.normalize()
        self.dates = sorted(f["date"].unique().tolist())
        self.by_key = {}
        for r in f.itertuples(index=False):
            # SimpleNamespace (not the itertuples row class) so PanelData
            # pickles cleanly for the spawn-based worker pool.
            from types import SimpleNamespace
            self.by_key[(str(r.entity_id), pd.Timestamp(r.date))] = \
                SimpleNamespace(**r._asdict())
        self.universe_mean = {}
        adv = f[f["adv_20d"] >= ADV_MIN]
        for d, g in adv.groupby("date"):
            self.universe_mean[pd.Timestamp(d)] = {
                h: float(pd.to_numeric(g[RET_COL[h]], errors="coerce").mean())
                for h in HORIZONS}

    def next_panel_date(self, t):
        """First panel (month-end) date strictly after t; None if none."""
        dates = self.dates
        if not dates:
            return None
        idx = bisect.bisect_right(dates, pd.Timestamp(t))
        return dates[idx] if idx < len(dates) else None

    def row(self, entity, date):
        return self.by_key.get((str(entity), pd.Timestamp(date)))

    def future_outcome(self, entity, date, months=12):
        """Panel row ``months`` panel-months after ``date`` (for sizing check)."""
        dates = self.dates
        try:
            idx = dates.index(pd.Timestamp(date))
        except ValueError:
            return None
        j = idx + months
        if j >= len(dates):
            return None
        return self.by_key.get((str(entity), dates[j]))


def _quintile_labels(pairs: list[tuple[str, float, float]]):
    """(winner entities, loser entities, k) by score; ties by entity_id."""
    if len(pairs) < 10:
        return set(), set(), 0
    k = max(1, int(0.2 * len(pairs)))
    winners = {p[0] for p in sorted(pairs, key=lambda x: (-x[1], x[0]))[:k]}
    losers = {p[0] for p in sorted(pairs, key=lambda x: (x[1], x[0]))[:k]}
    return winners, losers, k


def _quintile_spread(pairs: list[tuple[str, float, float]]):
    """pairs: (entity, score, ret). Returns (spread, winner_ret, loser_ret, n)."""
    if len(pairs) < 10:
        return None
    winners, losers, k = _quintile_labels(pairs)
    w = float(np.mean([p[2] for p in pairs if p[0] in winners]))
    l = float(np.mean([p[2] for p in pairs if p[0] in losers]))
    return {"spread": w - l, "winner_ret": w, "loser_ret": l, "n": len(pairs), "k": k}


def _evaluate_scores(scores: dict, sectors: dict, panel: PanelData, panel_date,
                     want_sector: bool = True):
    """Per-horizon graph + sector-only spreads for one event's scores."""
    sec_scores = sector_only_scores(scores, sectors) if want_sector else {}
    pairs_by_h = {h: [] for h in HORIZONS}
    sector_pairs_by_h = {h: [] for h in HORIZONS}
    for ent, score in scores.items():
        row = panel.row(ent, panel_date)
        if row is None or not (float(getattr(row, "adv_20d", np.nan)) >= ADV_MIN):
            continue
        for h in HORIZONS:
            ret = _num(getattr(row, RET_COL[h]))
            if not math.isfinite(ret):
                continue
            pairs_by_h[h].append((ent, float(score), ret))
            if want_sector:
                sector_pairs_by_h[h].append(
                    (ent, float(sec_scores.get(ent, score)), ret))
    out = {}
    uni_by_h = panel.universe_mean.get(pd.Timestamp(panel_date), {})
    for h in HORIZONS:
        pairs = pairs_by_h[h]
        out[h] = {"graph": _quintile_spread(pairs),
                  "sector": _quintile_spread(sector_pairs_by_h[h]) if want_sector else None,
                  "universe": uni_by_h.get(h, np.nan), "n_ret": len(pairs),
                  "pairs": pairs, "sector_pairs": sector_pairs_by_h[h],
                  "n_nonzero": int(sum(1 for p in pairs if p[1] != 0)),
                  "n_distinct": int(len({p[1] for p in pairs}))}
    return out


def _aggregate(records: list[dict], method: str, horizon: str, half: str):
    """Event-month clustered stats for one (method, horizon, half)."""
    sub = [r for r in records if r["method"] == method and r["horizon"] == horizon
           and r["half"] == half and math.isfinite(r.get("spread", np.nan))]
    if not sub:
        return {"method": method, "horizon": horizon, "half": half, "n_events": 0,
                "n_months": 0, "median_exposed": None, "mean_spread": None,
                "tstat": None, "hit_rate": None, "winner_minus_universe": None}
    months: dict[str, list[float]] = {}
    for r in sub:
        months.setdefault(r["event_month"], []).append(r["spread"])
    monthly = pd.Series([float(np.mean(v)) for _k, v in sorted(months.items())])
    lags = min(NW_LAGS.get(horizon, 5), max(0, len(monthly) - 1))
    tstat = float(newey_west_tstat(monthly, lags)) if len(monthly) >= 3 else np.nan
    wmu = [r["winner_minus_universe"] for r in sub
           if math.isfinite(r.get("winner_minus_universe", np.nan))]
    return {
        "method": method, "horizon": horizon, "half": half,
        "n_events": int(len(sub)), "n_months": int(len(monthly)),
        "median_exposed": float(np.median([r["n_ret"] for r in sub])),
        "mean_spread": float(monthly.mean()),
        "tstat": (float(tstat) if math.isfinite(tstat) else None),
        "hit_rate": float(np.mean([1.0 if r["spread"] > 0 else 0.0 for r in sub])),
        "winner_minus_universe": (float(np.mean(wmu)) if wmu else None),
    }


def _aggregate_neutralised(acc: NeutralisedAccumulator, horizon: str, half: str):
    """Event-month clustered stats for one neutralised (horizon, half)."""
    monthly_map = acc.monthly()
    series = {m: s for (m, hf, hz), s in monthly_map.items()
              if hf == half and hz == horizon and math.isfinite(s)}
    event_ids = {eid for (m, hf, hz), ids in acc.month_events.items()
                 if hf == half and hz == horizon for eid in ids}
    nrets = [acc.event_nret[(eid, horizon)] for eid in event_ids
             if (eid, horizon) in acc.event_nret]
    if not series:
        return {"horizon": horizon, "half": half, "n_events": int(len(event_ids)),
                "n_months": 0, "median_exposed": None, "mean_spread": None,
                "tstat": None, "hit_rate": None}
    monthly = pd.Series([series[m] for m in sorted(series)])
    lags = min(NW_LAGS.get(horizon, 5), max(0, len(monthly) - 1))
    tstat = float(newey_west_tstat(monthly, lags)) if len(monthly) >= 3 else np.nan
    return {
        "horizon": horizon, "half": half,
        "n_events": int(len(event_ids)), "n_months": int(len(monthly)),
        "median_exposed": float(np.median(nrets)) if nrets else None,
        "mean_spread": float(monthly.mean()),
        "tstat": (float(tstat) if math.isfinite(tstat) else None),
        "hit_rate": float((monthly > 0).mean()),
    }


# --------------------------------------------------------------------------- #
# Parallel per-event spot (6 workers; SpotterData/PanelData pickled once per
# worker via the pool initializer, worker globals thereafter)
# --------------------------------------------------------------------------- #
_WORKER: dict = {}


def _init_worker(data, panel):
    _WORKER["data"] = data
    _WORKER["panel"] = panel


def _spot_task(task):
    event_id, event, eval_date_iso = task
    data, panel = _WORKER["data"], _WORKER["panel"]
    eval_date = pd.Timestamp(eval_date_iso)
    pdate = panel.next_panel_date(eval_date)
    if pdate is None:
        return {"event_id": event_id, "reason": "no_panel_date_after_event"}
    try:
        sdf = spot(event, eval_date, data, include_paths=False)
    except ValueError:
        return {"event_id": event_id, "reason": "no_pit_change"}
    scores = {str(r.company): float(r.score) for r in sdf.itertuples(index=False)}
    node_of = dict(zip(sdf["company"], sdf["company_node"])) if len(sdf) else {}
    sectors = {}
    for ent in scores:
        prow = panel.row(ent, pdate)
        sec = getattr(prow, "sector", None) if prow is not None else None
        if pd.notna(sec) and str(sec):
            sectors[ent] = slugify_sector(sec)
        else:
            sectors[ent] = data.company_sector_slug.get(node_of.get(ent, ""))
    sized_rows = [(str(r.company), float(r.sized_effect), str(r.unit),
                   str(r.company_node))
                  for r in sdf.itertuples(index=False)
                  if math.isfinite(float(r.sized_effect))]
    return {"event_id": event_id, "panel_date": str(pd.Timestamp(pdate).date()),
            "scores": scores, "sectors": sectors, "sized_rows": sized_rows,
            "node_of": node_of, "reason": ""}


def _spot_all(data, panel, tasks, workers=6):
    """Run spot tasks (event_id, event, eval_date) -> {event_id: result}."""
    if workers and workers > 1 and len(tasks) >= 50:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=int(workers), initializer=_init_worker,
                      initargs=(data, panel)) as pool:
            results = pool.map(_spot_task, tasks, chunksize=16)
    else:
        _init_worker(data, panel)
        results = [_spot_task(t) for t in tasks]
    return {r["event_id"]: r for r in results}


def _jsonable(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (np.floating, np.integer)):
        return _jsonable(v.item())
    if isinstance(v, pd.Timestamp):
        return str(v.date())
    return v


# --------------------------------------------------------------------------- #
# Event study
# --------------------------------------------------------------------------- #
def run_event_study(graph_db=DEFAULT_GRAPH_DB, qty_db=DEFAULT_QTY_DB,
                    panel_path=DEFAULT_PANEL, out_json=DEFAULT_OUT_JSON,
                    out_parquet=DEFAULT_OUT_PARQUET, max_events=None,
                    workers=6) -> dict:
    t0 = time.time()
    edges, nodes = load_graph(graph_db)
    qty = QuantityStore(load_quantities(qty_db))
    macro = load_macro(qty_db)
    panel = PanelData(load_panel(panel_path))
    data = SpotterData(edges, nodes, qty, macro)

    policy_events = generate_policy_events(data)
    commodity_events = generate_commodity_events(macro)
    events = policy_events + commodity_events
    events.sort(key=lambda e: (e["date"], e["node_id"], e["event_type"]))
    for i, ev in enumerate(events):
        ev["event_id"] = f"{ev['event_type'][:3]}-{ev['date'].date()}-{i:05d}"
        ev["half"] = half_of(ev["date"])
    if max_events:
        events = events[:max_events]

    shuffled_data = SpotterData(shuffle_edges_by_type(edges, seed=42), nodes, qty, macro)

    records: list[dict] = []
    sizing_rows: list[dict] = []
    event_rows: list[dict] = []

    accumulators = {m: NeutralisedAccumulator()
                    for m in ("graph", "sector", "shuffled", "shifted")}

    def _evaluate_method(method, count_data, ev_list, spot_results, date_of):
        per_event = {}
        for ev in ev_list:
            eval_date = date_of(ev)
            res = spot_results.get(ev["event_id"]) or {}
            if res.get("reason") or "scores" not in res:
                per_event[ev["event_id"]] = {"reason": res.get("reason", "missing_spot")}
                continue
            pdate = pd.Timestamp(res["panel_date"])
            scores, sectors = res["scores"], res["sectors"]
            node_of = res.get("node_of") or {}
            ev_res = _evaluate_scores(scores, sectors, panel, pdate,
                                       want_sector=(method == "graph"))
            if method == "graph":
                for company, sized, unit, _cnode in res.get("sized_rows", []):
                    base = panel.row(company, pdate)
                    fut = panel.future_outcome(company, pdate, months=12)
                    if base is None or fut is None:
                        continue
                    rev0 = _num(getattr(base, "ttm_rev"))
                    rev1 = _num(getattr(fut, "ttm_rev"))
                    mgn0 = _num(getattr(base, "op_margin"))
                    mgn1 = _num(getattr(fut, "op_margin"))
                    rev_chg = float(math.log(rev1 / rev0)) if rev0 > 0 and rev1 > 0 else np.nan
                    mgn_chg = float(mgn1 - mgn0) if math.isfinite(mgn0) and math.isfinite(mgn1) else np.nan
                    actual = rev_chg if unit == "expected_revenue_fraction" else mgn_chg
                    if math.isfinite(actual):
                        sizing_rows.append({
                            "event_id": ev["event_id"], "half": ev["half"],
                            "event_type": ev["event_type"], "company": company,
                            "unit": unit, "sized": float(sized),
                            "actual": float(actual)})
            ents = sorted(scores)
            mcaps, ecounts = [], []
            for ent in ents:
                prow = panel.row(ent, pdate)
                mcaps.append(_num(getattr(prow, "mcap", np.nan)) if prow is not None else np.nan)
                ecounts.append(count_data.edge_count(node_of.get(ent, ""), eval_date))
            size_t = {e: t for e, t in zip(ents, assign_terciles(mcaps))}
            edge_t = {e: t for e, t in zip(ents, assign_terciles(ecounts))}
            per_event[ev["event_id"]] = {"panel_date": pdate, "eval": ev_res,
                                         "n_exposed": int(len(scores)),
                                         "eval_date": eval_date}
            month = str(pd.Timestamp(eval_date).strftime("%Y-%m"))
            half = half_of(eval_date)
            for h in HORIZONS:
                # Degeneracy guard (outcome-blind): quintile spread needs
                # >=10 names with returns, >=5 nonzero scores, >=2 distinct.
                if not (ev_res[h]["n_nonzero"] >= 5 and ev_res[h]["n_distinct"] >= 2):
                    continue
                for meth, reskey in (("graph", "graph"), ("sector", "sector")):
                    if method != "graph" and meth == "sector":
                        continue  # sector baseline is defined on graph scores only
                    res_h = ev_res[h][reskey]
                    if res_h is None:
                        continue
                    uni = ev_res[h]["universe"]
                    records.append({
                        "event_id": ev["event_id"], "method": method if meth == "graph" else "sector",
                        "horizon": h, "half": half,
                        "event_month": month,
                        "spread": float(res_h["spread"]),
                        "winner_minus_universe": float(res_h["winner_ret"] - uni)
                        if uni is not None and math.isfinite(float(uni)) else np.nan,
                        "n_ret": int(res_h["n"]), "n_exposed": int(len(scores)),
                    })
                # Neutralised pairs: this method's own quintile labels
                # (sector labels for the sector-only baseline).
                acc = accumulators[method]
                pairs = ev_res[h]["pairs"]
                winners, losers, _k = _quintile_labels(pairs)
                ret_of = {p[0]: p[2] for p in pairs}
                for ent in winners:
                    acc.add_pair(month, half, h, ev["event_id"], sectors.get(ent),
                                 size_t.get(ent, 1), edge_t.get(ent, 1), True,
                                 ret_of[ent], n_ret=len(pairs))
                for ent in losers:
                    acc.add_pair(month, half, h, ev["event_id"], sectors.get(ent),
                                 size_t.get(ent, 1), edge_t.get(ent, 1), False,
                                 ret_of[ent], n_ret=len(pairs))
                if method == "graph":
                    spairs = ev_res[h]["sector_pairs"]
                    swinners, slosers, _sk = _quintile_labels(spairs)
                    sret_of = {p[0]: p[2] for p in spairs}
                    for ent in swinners:
                        accumulators["sector"].add_pair(
                            month, half, h, ev["event_id"], sectors.get(ent),
                            size_t.get(ent, 1), edge_t.get(ent, 1), True,
                            sret_of[ent], n_ret=len(spairs))
                    for ent in slosers:
                        accumulators["sector"].add_pair(
                            month, half, h, ev["event_id"], sectors.get(ent),
                            size_t.get(ent, 1), edge_t.get(ent, 1), False,
                            sret_of[ent], n_ret=len(spairs))
        return per_event

    def _tasks(ev_list, date_of):
        return [(ev["event_id"], ev, str(pd.Timestamp(date_of(ev))))
                for ev in ev_list]

    # Parallel spot for every generated event (graph wiring), then dedupe:
    # same-calendar-month events hitting >50% of the same companies merge.
    graph_spots = _spot_all(data, panel, _tasks(events, lambda ev: ev["date"]), workers)
    exposed_by_id = {eid: set(r.get("scores") or {}) for eid, r in graph_spots.items()}
    rep_ids, dedupe_assign = dedupe_events(events, exposed_by_id)
    rep_set = set(rep_ids)
    rep_events = [e for e in events if e["event_id"] in rep_set]
    graph_per = _evaluate_method("graph", data, rep_events, graph_spots,
                                 lambda ev: ev["date"])
    # Placebos are evaluated on the graph-included event set (deduped
    # representatives passing the outcome-blind degeneracy guard for at
    # least one horizon on graph scores); same guards apply independently.
    included_ids = {
        eid for eid, got in graph_per.items()
        if isinstance(got, dict) and "eval" in got
        and any(got["eval"][h]["n_nonzero"] >= 5 and got["eval"][h]["n_distinct"] >= 2
                and got["eval"][h]["graph"] is not None for h in HORIZONS)}
    placebo_events = [e for e in rep_events if e["event_id"] in included_ids]
    shuffled_spots = _spot_all(shuffled_data, panel,
                                _tasks(placebo_events, lambda ev: ev["date"]), workers)
    shuffled_per = _evaluate_method("shuffled", shuffled_data, placebo_events,
                                     shuffled_spots, lambda ev: ev["date"])
    shifted_events = []
    for ev in placebo_events:
        sev = dict(ev)
        sev["date"] = pd.Timestamp(ev["date"]) + pd.DateOffset(months=12)
        shifted_events.append(sev)
    shifted_spots = _spot_all(data, panel,
                               _tasks(shifted_events, lambda ev: ev["date"]), workers)
    shifted_per = _evaluate_method("shifted", data, shifted_events, shifted_spots,
                                    lambda ev: ev["date"])

    # Sign audit (round 2): deterministic first included representatives --
    # earliest 5 policy, earliest 3 commodity/FX -- top/bottom 3 by score
    # with full paths, for hand-checking sign economics in the report.
    audit_events = []
    for want_types, take in ((("policy",), 5), (("commodity", "fx"), 3)):
        pool = [e for e in rep_events if e["event_id"] in included_ids
                and e["event_type"] in want_types]
        audit_events.extend(pool[:take])
    sign_audit = []
    for ev in audit_events:
        try:
            sdf = spot(ev, ev["date"], data, include_paths=True)
        except ValueError:
            continue
        def _audit_rows(frame):
            out = []
            for r in frame.itertuples(index=False):
                out.append({"company": r.company, "isin": r.isin,
                            "score": float(r.score), "sign": int(r.sign),
                            "sized_effect": _jsonable(float(r.sized_effect)),
                            "unit": r.unit, "path": r.path,
                            "source_docs": r.source_docs})
            return out
        bottom = sdf.sort_values(["score", "company"], ascending=[True, True],
                                   kind="mergesort").reset_index(drop=True)
        sign_audit.append({
            "event_id": ev["event_id"], "event_type": ev["event_type"],
            "label": ev.get("label", ""), "node_id": ev["node_id"],
            "date": str(pd.Timestamp(ev["date"]).date()),
            "change": _jsonable(float(ev["change"])) if ev.get("change") is not None else None,
            "top_winners": _audit_rows(sdf.head(3)),
            "top_losers": _audit_rows(bottom.head(3)),
        })


    # Event list (one row per generated event, graph spreads wide).
    spread_lookup = {}
    for rec in records:
        spread_lookup.setdefault(rec["event_id"], {})[(rec["method"], rec["horizon"])] = rec["spread"]
    for ev in events:
        got = graph_per.get(ev["event_id"], {})
        evres = got.get("eval", {}) if isinstance(got, dict) else {}
        spot_res = graph_spots.get(ev["event_id"], {})
        rep_id = dedupe_assign.get(ev["event_id"], ev["event_id"])
        reason = got.get("reason", "") if isinstance(got, dict) else "missing"
        if rep_id != ev["event_id"]:
            reason = f"deduped_into:{rep_id}"
        row = {
            "event_id": ev["event_id"], "event_type": ev["event_type"],
            "label": ev.get("label", ""), "node_id": ev["node_id"],
            "date": pd.Timestamp(ev["date"]), "half": ev["half"],
            "change": float(ev["change"]) if ev.get("change") is not None else np.nan,
            "n_touched": int(ev.get("n_touched", 0)),
            "n_exposed": int(len((spot_res or {}).get("scores") or {})),
            "is_representative": bool(rep_id == ev["event_id"]),
            "representative_id": rep_id,
            "reason": reason,
        }
        for h in HORIZONS:
            row[f"n_ret_{h}"] = int(evres.get(h, {}).get("n_ret", 0)) if evres else 0
            for meth in ("graph", "sector", "shuffled", "shifted"):
                row[f"{meth}_spread_{h}"] = spread_lookup.get(ev["event_id"], {}).get((meth, h), np.nan)
        event_rows.append(row)

    # Black-swan case studies (never in the pass test). Every anchor must
    # exist in the graph nodes table (round-1 Russia-Ukraine bug: the
    # crude_brent node does not exist; edges sit on commodity:crude).
    validated_anchors = validate_anchors(data.node_name.keys())
    black_swans = []
    for bs in BLACK_SWANS:
        ev = {"event_type": bs["event_type"], "node_id": bs["node_id"],
              "label": bs["label"], "sign": bs.get("sign", -1)}
        t = pd.Timestamp(bs["date"])
        try:
            sdf = spot(ev, t, data, include_paths=True)
        except ValueError:
            sdf = pd.DataFrame()
        pdate = panel.next_panel_date(t)
        def _with_rets(frame):
            out = []
            for r in frame.head(10).itertuples(index=False):
                row = panel.row(r.company, pdate) if pdate is not None else None
                out.append({
                    "company": r.company, "isin": r.isin, "score": float(r.score),
                    "sized_effect": _jsonable(float(r.sized_effect)),
                    "unit": r.unit, "path": r.path,
                    "ret_ex_6m": _jsonable(_num(getattr(row, "ret_ex_6m"))) if row is not None else None,
                    "ret_ex_12m": _jsonable(_num(getattr(row, "ret_ex_12m"))) if row is not None else None,
                })
            return out
        # Single-sign anchors (e.g. Red Sea manual -1) have no winners/losers
        # separation: report exposed vs unexposed mean forward returns.
        ev_vs_unexp = None
        if len(sdf):
            scores_arr = sdf["score"].to_numpy(dtype=float)
            single_sign = bool(np.all(scores_arr >= 0) or np.all(scores_arr <= 0))
            if single_sign and pdate is not None:
                exposed_ents = {str(c) for c in sdf["company"]}
                month_frame = panel.frame[(panel.frame["date"] == pdate)
                                          & (panel.frame["adv_20d"] >= ADV_MIN)]
                def _mean_ret(frame, col):
                    v = pd.to_numeric(frame[col], errors="coerce")
                    return _jsonable(float(v.mean())) if v.notna().any() else None
                def _diff(frame_a, frame_b, col):
                    va = pd.to_numeric(frame_a[col], errors="coerce")
                    vb = pd.to_numeric(frame_b[col], errors="coerce")
                    if not va.notna().any() or not vb.notna().any():
                        return None
                    return _jsonable(float(va.mean() - vb.mean()))
                exp_frame = month_frame[month_frame["entity_id"].isin(exposed_ents)]
                unexp_frame = month_frame[~month_frame["entity_id"].isin(exposed_ents)]
                ev_vs_unexp = {
                    "n_exposed_ret6": int(exp_frame["ret_ex_6m"].notna().sum()),
                    "mean_ret6_exposed": _mean_ret(exp_frame, "ret_ex_6m"),
                    "mean_ret6_unexposed": _mean_ret(unexp_frame, "ret_ex_6m"),
                    "diff6": _diff(exp_frame, unexp_frame, "ret_ex_6m"),
                    "n_exposed_ret12": int(exp_frame["ret_ex_12m"].notna().sum()),
                    "mean_ret12_exposed": _mean_ret(exp_frame, "ret_ex_12m"),
                    "mean_ret12_unexposed": _mean_ret(unexp_frame, "ret_ex_12m"),
                    "diff12": _diff(exp_frame, unexp_frame, "ret_ex_12m"),
                }
        black_swans.append({
            "label": bs["label"], "date": str(t.date()), "node_id": bs["node_id"],
            "anchor": bs["anchor"], "n_exposed": int(len(sdf)),
            "exposed_vs_unexposed": ev_vs_unexp,
            "top_winners": _with_rets(sdf),
            "top_losers": _with_rets(sdf.sort_values(["score", "company"],
                                                     ascending=[True, True],
                                                     kind="mergesort").reset_index(drop=True))
            if len(sdf) else [],
        })

    methods = ["graph", "sector", "shuffled", "shifted"]
    results = []
    for half in ("2021-2023", "2024-2025"):
        for h in HORIZONS:
            for meth in methods:
                results.append(_aggregate(records, meth, h, half))
    results_neutralised = []
    for half in ("2021-2023", "2024-2025"):
        for h in HORIZONS:
            for meth in methods:
                row = _aggregate_neutralised(accumulators[meth], h, half)
                row = {"method": meth, **row}
                results_neutralised.append(row)

    def _cell(rows, method, horizon, half):
        return next((r for r in rows if r["method"] == method
                     and r["horizon"] == horizon and r["half"] == half), {})

    def _passes(rows):
        cells = {}
        for half in ("2021-2023", "2024-2025"):
            for h in HORIZONS:
                g = _cell(rows, "graph", h, half)
                ok = bool(g.get("mean_spread") is not None
                          and (g.get("tstat") or -9) > 2
                          and all((g["mean_spread"] or -9) > (_cell(rows, m, h, half).get("mean_spread") or -9)
                                  for m in ("sector", "shuffled", "shifted")))
                cells[f"{half}|{h}"] = ok
        return cells

    pass_cells_raw = _passes(results)
    pass_cells = _passes(results_neutralised)  # round-2 pass rule: neutralised

    sizing = {}
    sdf_sizing = pd.DataFrame(sizing_rows)
    for half in ("2021-2023", "2024-2025", "all"):
        sub = sdf_sizing if half == "all" else sdf_sizing[sdf_sizing["half"] == half] \
            if len(sdf_sizing) else sdf_sizing
        entry = {"n": int(len(sub)) if sub is not None else 0, "spearman": None}
        if sub is not None and len(sub) >= 20:
            entry["spearman"] = _jsonable(float(spearman_ic(
                sub["sized"].to_numpy(dtype=float),
                sub["actual"].to_numpy(dtype=float), min_n=20)))
        sizing[half] = entry
        if sub is not None and len(sub):
            for unit, gg in sub.groupby("unit"):
                if len(gg) >= 20:
                    sizing[f"{half}|{unit}"] = {
                        "n": int(len(gg)),
                        "spearman": _jsonable(float(spearman_ic(
                            gg["sized"].to_numpy(dtype=float),
                            gg["actual"].to_numpy(dtype=float), min_n=20)))}

    def _counts(evs):
        return {"policy": int(sum(1 for e in evs if e["event_type"] == "policy")),
                "commodity_fx": int(sum(1 for e in evs if e["event_type"] != "policy"))}

    summary = {
        "ticket": "T-315",
        "round": 2,
        "generated_events": _counts(events),
        "generated_by_half": {half: _counts([e for e in events if e["half"] == half])
                              for half in ("2021-2023", "2024-2025")},
        "deduped_representatives": int(len(rep_events)),
        "deduped_representatives_by_half": {
            half: _counts([e for e in rep_events if e["half"] == half])
            for half in ("2021-2023", "2024-2025")},
        "included_graph_events": int(sum(1 for r in event_rows
                                         if math.isfinite(r.get("graph_spread_6m", np.nan)))),
        "workers": int(workers),
        "validated_anchors": validated_anchors,
        "sign_audit": sign_audit,
        "results": results,
        "results_neutralised": results_neutralised,
        "sizing_rank_correlation": sizing,
        "black_swans": black_swans,
        "pass_cells_raw": pass_cells_raw,
        "pass_cells": pass_cells,
        "pass_overall": bool(pass_cells and all(pass_cells.values())),
        "runtime_seconds": round(time.time() - t0, 1),
        "inputs": {"graph_db": str(graph_db), "quantities_db": str(qty_db),
                   "panel": str(panel_path)},
        "notes": ("Round 2: strict PIT (dated edges/quantities/series with "
                  "known_at <= event date; 12 static sector_io priors excepted). "
                  "Direction-0 policy edges define exposure only, never a sign. "
                  "Events deduped within calendar month at >50% company overlap "
                  "(overlap coefficient vs cluster representative). Pass rule "
                  "uses the neutralised (sector x size-tercile x edge-count-"
                  "tercile matched-bucket) spread for all 4 methods; raw "
                  "spreads kept under results/pass_cells_raw for continuity "
                  "with round 1. Placebos run on the deduped graph-included "
                  "representatives with the same outcome-blind guards. 2026 "
                  "events never generated/fitted/selected; shifted placebo "
                  "measurement months may fall in 2026 (no fitting on 2026). "
                  "Signs fixed by economics before scoring; never flipped "
                  "after seeing results."),
    }

    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    tmp_json = out_json.with_suffix(".tmp.json")
    tmp_json.write_text(json.dumps(summary, default=_jsonable, indent=1), encoding="utf-8")
    os.replace(tmp_json, out_json)

    ev_df = pd.DataFrame(event_rows)
    ev_df = ev_df.sort_values(["date", "event_id"]).reset_index(drop=True)
    out_parquet = Path(out_parquet)
    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    tmp_pq = out_parquet.with_suffix(".tmp.parquet")
    ev_df.to_parquet(tmp_pq, index=False)
    os.replace(tmp_pq, out_parquet)
    return summary


# --------------------------------------------------------------------------- #
# Monthly sector event feature for W3 (T-315, pre-declared 10 Dec 2026)
# --------------------------------------------------------------------------- #
def asof_sector_assignments(panel_frame: pd.DataFrame, event_date) -> dict:
    """Entity -> panel sector slug at the latest panel date <= event date.

    Fix round 1 (T-315, 10 Dec 2026): one taxonomy only -- the panel's
    ``sector`` column, as of the event. Companies with no panel row at
    that as-of date, or with a missing sector there, are absent from the
    result (excluded from the event's sector means); there is no graph
    fallback and no label from a panel date after the event is ever used.
    ``panel_frame`` needs columns ``date``, ``entity_id``, ``sector``.
    """
    if panel_frame is None or len(panel_frame) == 0:
        return {}
    dates = pd.to_datetime(panel_frame["date"]).dt.normalize()
    uniq = np.array(sorted(dates.unique()), dtype="datetime64[ns]")
    if len(uniq) == 0:
        return {}
    j = int(np.searchsorted(uniq, np.datetime64(pd.Timestamp(event_date)),
                            side="right")) - 1
    if j < 0:
        return {}
    adate = pd.Timestamp(uniq[j])
    at = panel_frame[dates == adate]
    out: dict[str, str] = {}
    for r in at.itertuples(index=False):
        sec = getattr(r, "sector", None)
        if pd.notna(sec) and str(sec):
            out[str(r.entity_id)] = slugify_sector(sec)
    return out


def _sector_mean_scores(scores: dict, sectors: dict) -> dict:
    """Sector -> mean collapsed score over exposed companies in that sector.

    This is the sector aggregate behind ``sector_only_scores`` (each exposed
    company maps to its sector mean). Companies with no sector (``None``)
    cannot attach to a panel sector and are dropped here.
    """
    groups: dict = {}
    for ent, score in scores.items():
        sec = sectors.get(ent)
        if sec:
            groups.setdefault(sec, []).append(float(score))
    return {sec: float(np.mean(vals)) for sec, vals in groups.items() if vals}


def monthly_sector_event_feature(panel_frame: pd.DataFrame,
                                 event_sector_scores) -> pd.DataFrame:
    """Roll per-event sector means into monthly PIT feature rows.

    ``panel_frame``: columns ``date``, ``entity_id``, ``isin``, ``sector``
    (panel sector label). ``event_sector_scores``: iterable of
    ``(event_date, {sector_slug: mean_score})`` with event dates as known
    (``known_at`` of the event build). For each panel month-end ``D`` and
    each company in the panel that month, with ``S`` the company's panel
    sector slug at the latest panel date <= ``D`` (fix round 1; panel
    taxonomy only, no graph fallback):

    - ``w7_sector_event_6m``: sum of ``S`` sector means over events with
      date in ``(D - 6 months, D]`` where ``S`` was scored;
    - ``w7_sector_event_12m``: same over 12 months;
    - ``w7_sector_event_n12m``: count of such 12-month events.

    A sector never scored in the window gives NaN for that window's values
    (never imputed to 0); a scored sector whose means sum to 0 gives 0.0.
    ``known_at`` is ``D`` itself: every event used is dated ``<= D``.
    """
    per_sector: dict[str, list[tuple[pd.Timestamp, float]]] = {}
    for ev_date, means in event_sector_scores:
        t = pd.Timestamp(ev_date)
        for sec, mean in (means or {}).items():
            if sec and mean is not None and math.isfinite(float(mean)):
                per_sector.setdefault(str(sec), []).append((t, float(mean)))
    idx: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for sec, rows in per_sector.items():
        rows.sort(key=lambda r: r[0])
        dates = np.array([t for t, _v in rows], dtype="datetime64[ns]")
        csum = np.concatenate([[0.0], np.cumsum([v for _t, v in rows])])
        idx[sec] = (dates, csum)

    def _window(sec, d, months):
        hit = idx.get(sec)
        if hit is None:
            return np.nan, 0
        dates, csum = hit
        lo = np.datetime64(pd.Timestamp(d) - pd.DateOffset(months=months), "ns")
        hi = np.datetime64(pd.Timestamp(d), "ns")
        left = int(np.searchsorted(dates, lo, side="right"))
        right = int(np.searchsorted(dates, hi, side="right"))
        if right <= left:
            return np.nan, 0
        return float(csum[right] - csum[left]), int(right - left)

    panel = panel_frame.copy()
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel["entity_id"] = panel["entity_id"].astype(str)
    panel["isin"] = panel["isin"].astype(str)
    # Rule 3 (fix round 1): sector at the latest panel date <= D, panel
    # taxonomy only. For rows emitted from panel rows this is the row's own
    # month; a missing sector there is unscored-side NaN, never a later
    # label and never a graph fallback.
    _pdates = np.array(sorted(panel["date"].unique()), dtype="datetime64[ns]")
    _sector_at: dict = {}
    for _r in panel[["date", "entity_id", "sector"]].itertuples(index=False):
        _sector_at[(str(_r.entity_id), pd.Timestamp(_r.date))] = (
            slugify_sector(_r.sector)
            if pd.notna(_r.sector) and str(_r.sector) else None)

    def _slug_asof(ent, d):
        j = int(np.searchsorted(_pdates, np.datetime64(pd.Timestamp(d)),
                                side="right")) - 1
        if j < 0:
            return None
        return _sector_at.get((str(ent), pd.Timestamp(_pdates[j])))

    panel["sector_slug_feat"] = [
        _slug_asof(e, d) for e, d in zip(panel["entity_id"], panel["date"])]
    out_rows = []
    for d, grp in panel.groupby("date", sort=True):
        vals: dict = {}
        for sec in grp["sector_slug_feat"].unique():
            s6, _n6 = _window(sec, d, 6) if sec else (np.nan, 0)
            s12, n12 = _window(sec, d, 12) if sec else (np.nan, 0)
            vals[sec] = (s6, s12, float(n12) if math.isfinite(s12) else np.nan)
        for r in grp.itertuples(index=False):
            s6, s12, n12 = vals[r.sector_slug_feat]
            out_rows.append({
                "date": pd.Timestamp(d), "known_at": pd.Timestamp(d),
                "entity_id": str(r.entity_id), "isin": str(r.isin),
                "w7_sector_event_6m": s6, "w7_sector_event_12m": s12,
                "w7_sector_event_n12m": n12,
            })
    cols = ["date", "known_at", "entity_id", "isin", *FEATURE_COLUMNS]
    out = pd.DataFrame(out_rows, columns=cols)
    if len(out):
        out = out.sort_values(["date", "entity_id"], kind="mergesort") \
            .reset_index(drop=True)
    return out


def sector_event_feature(graph_db=DEFAULT_GRAPH_DB, qty_db=DEFAULT_QTY_DB,
                         panel_path=DEFAULT_PANEL,
                         out_path=DEFAULT_FEATURE_OUT, workers=6,
                         feature_start=FEATURE_START,
                         feature_end=STUDY_END) -> tuple[pd.DataFrame, dict]:
    """Build the monthly W7 sector-event feature for ``factor_loop``.

    Pre-declared rules (fixed 10 Dec 2026, before any W3 trial sees them;
    no return is read into the feature):

    1. Events are the round-2 study's deduped 2021-2025 representatives
       (policy + commodity/FX, same dates), plus the 4 named black swans,
       plus 2019-2020 events from the same mechanical generators when the
       inputs allow (flagged by date only: months before 2021).
    2. Per event, company scores are ``spot()`` with the study's entity
       collapse (``_spot_task``: last node row per company in spot order,
       i.e. the lowest node score), then sector means over companies with
       a panel row at the latest panel date <= the event date, grouped by
       their panel sector on that date (fix round 1, 10 Dec 2026: panel
       taxonomy only -- no graph fallback, no next-panel-date label; the
       study's own sector arm keeps its original assignment). Only sector
       means enter the feature.
    3. Monthly sums/counts per ``monthly_sector_event_feature``; a sector
       unscored in the window is NaN, never 0.
    4. ``known_at`` = the panel month-end ``D``; no event after ``D`` is
       used. Writes parquet atomically when ``out_path`` is given.

    Returns ``(feature_frame, stats)``.
    """
    t0 = time.time()
    edges, nodes = load_graph(graph_db)
    qty = QuantityStore(load_quantities(qty_db))
    macro = load_macro(qty_db)
    panel = PanelData(load_panel(panel_path))
    data = SpotterData(edges, nodes, qty, macro)

    def _generate(start, end):
        evs = generate_policy_events(data, start=start, end=end) \
            + generate_commodity_events(macro, start=start, end=end)
        evs.sort(key=lambda e: (e["date"], e["node_id"], e["event_type"]))
        for i, ev in enumerate(evs):
            ev["event_id"] = f"{ev['event_type'][:3]}-{ev['date'].date()}-{i:05d}"
        return evs

    main_events = _generate(STUDY_START, STUDY_END)
    ext_events = _generate(pd.Timestamp(feature_start), STUDY_START) \
        if pd.Timestamp(feature_start) < STUDY_START else []

    def _tasks(ev_list):
        return [(ev["event_id"], ev, str(pd.Timestamp(ev["date"])))
                for ev in ev_list]

    spots = _spot_all(data, panel, _tasks(ext_events + main_events), workers)

    def _reps(ev_list):
        exposed = {eid: set((spots.get(eid) or {}).get("scores") or {})
                   for eid in (e["event_id"] for e in ev_list)}
        rep_ids, _assign = dedupe_events(ev_list, exposed)
        return [e for e in ev_list if e["event_id"] in set(rep_ids)]

    rep_events = _reps(ext_events) + _reps(main_events)

    validate_anchors(data.node_name.keys())
    bs_events = []
    for i, bs in enumerate(BLACK_SWANS):
        ev = {"event_type": bs["event_type"], "node_id": bs["node_id"],
              "label": bs["label"], "date": pd.Timestamp(bs["date"]),
              "event_id": f"bs-{pd.Timestamp(bs['date']).date()}-{i:02d}"}
        if "sign" in bs:
            ev["sign"] = bs["sign"]
        bs_events.append(ev)
    bs_spots = _spot_all(data, panel, _tasks(bs_events), workers)

    # Fix round 1: sector means use panel sectors as of the event date
    # only (latest panel date <= event; no graph fallback, no next-date
    # label). The study's own sector assignment in _spot_task is untouched;
    # only its collapsed scores are reused here.
    panel_frame = load_panel(panel_path)
    panel_frame = panel_frame[
        (panel_frame["date"] >= pd.Timestamp(feature_start))
        & (panel_frame["date"] < pd.Timestamp(feature_end))]

    def _means_asof(res, ev_date):
        secs = asof_sector_assignments(panel_frame, ev_date)
        return _sector_mean_scores(res["scores"], secs)

    event_sector_scores = []
    for ev in sorted(rep_events, key=lambda e: e["date"]):
        res = spots.get(ev["event_id"]) or {}
        if res.get("reason") or "scores" not in res:
            continue
        means = _means_asof(res, ev["date"])
        if means:
            event_sector_scores.append((pd.Timestamp(ev["date"]), means))
    n_bs_scored = 0
    for ev in bs_events:
        res = bs_spots.get(ev["event_id"]) or {}
        if res.get("reason") or "scores" not in res:
            continue
        means = _means_asof(res, ev["date"])
        if means:
            event_sector_scores.append((pd.Timestamp(ev["date"]), means))
            n_bs_scored += 1
    event_sector_scores.sort(key=lambda r: r[0])
    frame = monthly_sector_event_feature(panel_frame, event_sector_scores)

    per_month = frame.groupby("date").size() if len(frame) else pd.Series([], dtype=int)
    stats = {
        "generated_main": len(main_events),
        "generated_ext": len(ext_events),
        "reps_main": sum(1 for e in rep_events if e["date"] >= STUDY_START),
        "reps_ext": sum(1 for e in rep_events if e["date"] < STUDY_START),
        "black_swans_scored": n_bs_scored,
        "events_with_sector_scores": len(event_sector_scores),
        "rows": int(len(frame)),
        "months": int(frame["date"].nunique()) if len(frame) else 0,
        "companies_per_month_min": int(per_month.min()) if len(per_month) else 0,
        "companies_per_month_median": float(per_month.median()) if len(per_month) else None,
        "companies_per_month_max": int(per_month.max()) if len(per_month) else 0,
        "share_non_nan": {c: (float(frame[c].notna().mean()) if len(frame) else None)
                          for c in FEATURE_COLUMNS},
        "runtime_seconds": round(time.time() - t0, 1),
    }
    if out_path is not None:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.parquet")
        frame.to_parquet(tmp, index=False)
        os.replace(tmp, out)
        stats["out_path"] = str(out)
    return frame, stats


def _feature_main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="T-315 monthly W7 sector event feature for factor_loop")
    ap.add_argument("--graph-db", default=str(DEFAULT_GRAPH_DB))
    ap.add_argument("--qty-db", default=str(DEFAULT_QTY_DB))
    ap.add_argument("--panel", default=str(DEFAULT_PANEL))
    ap.add_argument("--out", default=str(DEFAULT_FEATURE_OUT))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)
    _frame, stats = sector_event_feature(
        args.graph_db, args.qty_db, args.panel, args.out,
        workers=args.workers)
    print(f"generated main={stats['generated_main']} ext(2019-2020)="
          f"{stats['generated_ext']} reps_main={stats['reps_main']} "
          f"reps_ext={stats['reps_ext']} black_swans_scored="
          f"{stats['black_swans_scored']} events_scored="
          f"{stats['events_with_sector_scores']}")
    print(f"rows={stats['rows']} months={stats['months']} "
          f"companies/month min={stats['companies_per_month_min']} "
          f"median={stats['companies_per_month_median']} "
          f"max={stats['companies_per_month_max']} "
          f"non-NaN={stats['share_non_nan']} "
          f"(runtime {stats['runtime_seconds']}s)")
    print(f"wrote {args.out}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "feature":
        return _feature_main(argv[1:])
    ap = argparse.ArgumentParser(description="T-315 event spotter study")
    ap.add_argument("--graph-db", default=str(DEFAULT_GRAPH_DB))
    ap.add_argument("--qty-db", default=str(DEFAULT_QTY_DB))
    ap.add_argument("--panel", default=str(DEFAULT_PANEL))
    ap.add_argument("--out-json", default=str(DEFAULT_OUT_JSON))
    ap.add_argument("--out-parquet", default=str(DEFAULT_OUT_PARQUET))
    ap.add_argument("--max-events", type=int, default=None)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)
    summary = run_event_study(args.graph_db, args.qty_db, args.panel,
                              args.out_json, args.out_parquet,
                              max_events=args.max_events, workers=args.workers)
    print(f"events generated: {summary['generated_events']} "
          f"deduped reps: {summary['deduped_representatives']} "
          f"(runtime {summary['runtime_seconds']}s, workers={summary['workers']})")
    for r in summary["results_neutralised"]:
        if r["method"] == "graph":
            print(f"neutralised graph {r['half']} {r['horizon']}: n={r['n_events']} "
                  f"months={r['n_months']} spread={r['mean_spread']} "
                  f"t={r['tstat']} hit={r['hit_rate']}")
    print(f"pass_overall(neutralised)={summary['pass_overall']} cells={summary['pass_cells']}")
    print(f"wrote {args.out_json} and {args.out_parquet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
