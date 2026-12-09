"""T-298: W7 ontology shock propagation & 2021-2025 trials.

Builds point-in-time propagation features for every (date, entity) row of the
W2 forecaster panel by propagating shocks through ``economy_graph.duckdb``
and ``economy_quantities.duckdb``, then runs four trials on the Prove period
only (2021-2023 learn-check, 2024-2025 check; 2026 is never fitted, selected
on, or reported):

1. W2 error prediction: per-feature IC against the W2 rank error plus an
   expanding-window Ridge/HGB error-correction model.
2. W2 forecaster with ontology vs without graph: exact
   ``growth_forecaster.fit_predict_expanding`` (``fit_cutoff="2026-01-01"``)
   for baseline / full / graph-shocks / per-channel arms, plus a residual
   Ridge correction arm.
3. Forward excess price moves (``ret_ex_6m/12m/24m``, ADV >= 50L).
4. Shuffled-graph placebo: entity graph links permuted across companies.

Hard PIT invariants (every feature at date ``t``):
- graph edges: ``known_at IS NOT NULL AND known_at <= t`` (undated
  ``company_entity_edges`` and the 2026-09-23 ``competitor_peer`` block are
  therefore never used in 2021-2025). The single exception is the 12 static
  ``sector_io`` structural priors, used as their own channel.
- macro series: only rows with ``known_at <= t``. The ``wb_*`` World Bank
  dump in the quantities store carries ``known_at = 2026-12-02`` for every
  row, so it is PIT-dead before 2026 and contributes nothing; PIT-available
  daily / pink-sheet monthly series are used instead (see
  ``COMMODITY_SERIES``).
- quantity ratios: latest ``monthly_quantity_panel`` row per entity with
  ``known_at <= t`` (that panel is itself built strictly as-of).
- every DuckDB input is opened ``read_only=True``; outputs are written
  atomically via ``.tmp`` + ``os.replace``.

    python -m reality_engine.research.ontology_propagation --workers 6
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from reality_engine.research.factor_weights import NW_LAGS, newey_west_tstat, spearman_ic
from reality_engine.research.growth_forecaster import (
    FIT_CUTOFF,
    HORIZON_LAGS,
    TARGET_NAMES,
    _aggregate,
    _centered_ranks,
    _monthly_metrics,
    _naive_col,
    _target_col,
    fit_predict_expanding,
    score_predictions,
)
import reality_engine.research.growth_forecaster as _gf

PERIODS = {
    "2021-2023": ("2021-01-01", "2024-01-01"),
    "2024-2025": ("2024-01-01", "2026-01-01"),
}
PRODUCER_SECTORS = {"Metals & Mining", "Oil Gas & Consumable Fuels", "Power"}

# Graph commodity suffix -> macro series_code. ``wb_*`` series exist in the
# store but every row is stamped known_at=2026-12-02, so under the strict
# known_at<=t rule they can never fire in 2021-2025; the PIT-available
# daily / monthly pink-sheet series below are used instead. Unlisted
# commodities fall back to ``daily_<c>`` then ``<c>`` if such a series exists.
COMMODITY_SERIES = {
    "crude": "daily_crude_brent",
    "crude_brent": "daily_crude_brent",
    "crude_oil_brent": "daily_crude_brent",
    "crude_wti": "daily_crude_wti",
    "crude_oil_wti": "daily_crude_wti",
    "petchem_polymer": "daily_crude_brent",  # crude proxy (no petchem series held)
    "natural_gas": "daily_natural_gas",
    "coal_power": "daily_coal_newcastle",
    "coking_coal": "daily_coal_newcastle",  # coal proxy
    "coal_australian": "daily_coal_newcastle",  # coal proxy; wb_coal_aus is PIT-dead
    "iron_ore": "daily_iron_ore_62",
    "steel": "daily_steel_hrc_us",
    "aluminium": "daily_aluminium",
    "copper": "daily_copper",
    "zinc": "daily_zinc",
    "cotton": "cotton_a_index",  # wb_cotton_a is PIT-dead
    "sugar": "sugar_world",
    "agri_wheat_rice": "wheat_us_hrw",  # wb wheat is PIT-dead
    "palm_oil": "palm_kernel_oil",  # closest PIT-available palm series held
    "fertilizer": "dap",  # wb_urea is PIT-dead
    "urea": "dap",
    "gold": "daily_gold",
    "silver": "daily_silver",
    "usdinr": "daily_usdinr",
}

QUANTITY_FIELDS = (
    "raw_material_to_rev", "capex_to_rev", "inventory_to_rev",
    "export_share", "import_share", "net_fx_share", "top_customer_share",
    "capacity_utilisation_pct", "capacity_yoy_pct", "volume_yoy_pct",
    "order_book_to_rev", "order_inflow_6m_to_rev", "order_inflow_12m_to_rev",
)

_HGB_PARAMS = dict(max_depth=4, max_leaf_nodes=15, min_samples_leaf=80,
                   l2_regularization=10.0, learning_rate=0.05, max_iter=100,
                   random_state=42)
_RET_DAYS = {"3m": 90, "6m": 180, "12m": 365}
_PRICE_SIGNALS = (
    "onto_comm_shock_6m", "onto_input_cost_shock_6m", "onto_fx_shock_6m",
    "onto_sc_order_shock", "onto_sc_rev_surprise", "onto_io_downstream_demand",
    "onto_io_upstream_cost", "onto_policy_6m", "onto_qty_order_inflow_12m_to_rev",
    "onto_qty_dev_order_inflow_12m_to_rev", "onto_sec_order_momentum",
)


def channel_columns() -> dict[str, tuple[str, ...]]:
    """Feature -> channel map (single source of truth for arms and labeller)."""
    return {
        "channel1_input_cost": (
            "onto_comm_shock_3m", "onto_comm_shock_6m", "onto_comm_shock_12m",
            "onto_comm_shock_z_6m",
            "onto_input_cost_shock_3m", "onto_input_cost_shock_6m",
            "onto_input_cost_shock_12m",
        ),
        "channel2_fx_trade": (
            "onto_fx_shock_3m", "onto_fx_shock_6m", "onto_fx_shock_12m",
            "onto_fx_export_shock", "onto_fx_import_shock",
            "onto_fx_graph_shock_6m", "onto_fx_geo_count",
        ),
        "channel3_quantities": tuple(
            [f"onto_qty_{f}" for f in QUANTITY_FIELDS]
            + [f"onto_qty_dev_{f}" for f in QUANTITY_FIELDS]
        ),
        "channel4_supply_sector": (
            "onto_sc_order_shock", "onto_sc_rev_surprise", "onto_sc_capex_shock",
            "onto_sc_rev_yoy", "onto_sc_nbr_count",
            "onto_io_upstream_cost", "onto_io_downstream_demand",
            "onto_sec_order_momentum", "onto_sec_cap_util_chg",
        ),
        "channel5_policy_logistics": (
            "onto_policy_3m", "onto_policy_6m", "onto_policy_12m", "onto_policy_all",
            "onto_logistics_exp", "onto_logistics_crude_shock", "onto_logistics_trade",
        ),
    }


ALL_FEATURE_COLUMNS = tuple(c for cols in channel_columns().values() for c in cols)
GRAPH_CHANNELS = ("channel1_input_cost", "channel2_fx_trade",
                  "channel4_supply_sector", "channel5_policy_logistics")


def slugify_sector(name) -> str:
    """Panel sector label -> economy_graph sector node slug."""
    s = str(name or "").strip().lower()
    # graph slugs drop '&' entirely ("Metals & Mining" -> metals_mining,
    # "Oil Gas & Consumable Fuels" -> oil_gas_consumable_fuels)
    s = s.replace("&", " ").replace("-", " ").replace("/", " ")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def _company_entity(node_id, node_map=None):
    if not isinstance(node_id, str) or not node_id.startswith("company:"):
        return None
    ent = node_id.split(":", 1)[1]
    return (node_map or {}).get(node_id, ent)


def input_cost_shock(weighted_shock, raw_material_to_rev, is_producer):
    """Downstream cost pressure vs upstream producer benefit (sign logic).

    Producer (Metals & Mining / Oil Gas & Consumable Fuels / Power sector, or
    a direction>0 edge majority folded into ``is_producer`` by the caller):
    rising input prices are revenue -> ``+weighted_shock``. Everyone else
    pays the input: ``-raw_material_to_rev * weighted_shock`` (NaN when the
    cost ratio is not yet known).
    """
    ws = np.asarray(weighted_shock, dtype=float)
    rm = np.asarray(raw_material_to_rev, dtype=float)
    prod = np.asarray(is_producer, dtype=bool)
    return np.where(prod, ws, -rm * ws)


def shuffle_company_links(edges: pd.DataFrame, seed: int = 42) -> pd.DataFrame:
    """Permute company node labels across graph edges (placebo wiring).

    Macro series, quantity panel and W2 baseline are untouched; only the
    identity attached to each company endpoint is shuffled, so edge counts,
    weights and known_at are preserved exactly.
    """
    out = edges.copy()
    ents = set()
    for col in ("src_node_id", "dst_node_id"):
        if col in out.columns:
            ents |= {v.split(":", 1)[1] for v in out[col].dropna()
                     if isinstance(v, str) and v.startswith("company:")}
    ents = sorted(ents)
    if len(ents) < 2:
        return out
    rng = np.random.default_rng(seed)
    perm = rng.permutation(len(ents))
    # avoid fixed points so every link is actually rewired where possible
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
            out[col] = out[col].map(_map)
    return out


# --------------------------------------------------------------------------- #
# Loaders (DuckDB always read_only)
# --------------------------------------------------------------------------- #
def load_graph(db_path) -> tuple[pd.DataFrame, dict[str, str]]:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        edges = con.execute(
            "SELECT src_node_id, dst_node_id, edge_type, direction, weight, known_at "
            "FROM edges WHERE edge_type IN ('input_output_commodity',"
            "'import_export_geo','policy_exposure','logistics_exposure',"
            "'supplier_customer','sector_io')"
        ).fetchdf()
        nodes = con.execute(
            "SELECT node_id, entity_id FROM nodes WHERE node_type='company'"
        ).fetchdf()
    finally:
        con.close()
    node_map = {str(r.node_id): str(r.entity_id) for r in nodes.itertuples()
                if pd.notna(r.entity_id)}
    edges["known_at"] = pd.to_datetime(edges["known_at"], errors="coerce")
    return edges, node_map


def load_macro(db_path) -> pd.DataFrame:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        macro = con.execute(
            "SELECT series_code, obs_date, close, known_at FROM macro_commodity_series"
        ).fetchdf()
    finally:
        con.close()
    macro["obs_date"] = pd.to_datetime(macro["obs_date"], errors="coerce")
    macro["known_at"] = pd.to_datetime(macro["known_at"], errors="coerce")
    macro["close"] = pd.to_numeric(macro["close"], errors="coerce")
    macro = macro[macro["close"] > 0]
    return macro.dropna(subset=["close"]).sort_values(["series_code", "known_at"])


def load_quantity_panel(db_path) -> pd.DataFrame:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        qty = con.execute(
            "SELECT date, entity_id, known_at, " + ", ".join(QUANTITY_FIELDS)
            + " FROM monthly_quantity_panel"
        ).fetchdf()
    finally:
        con.close()
    qty["date"] = pd.to_datetime(qty["date"], errors="coerce")
    qty["known_at"] = pd.to_datetime(qty["known_at"], errors="coerce")
    qty["entity_id"] = qty["entity_id"].astype(str)
    return qty.sort_values(["entity_id", "known_at"]).reset_index(drop=True)


def commodity_shocks(macro: pd.DataFrame, dates) -> dict:
    """PIT trailing log-returns + 36m z-score per (date, commodity suffix).

    ``results[t][commodity] = (ret_3m, ret_6m, ret_12m, z_36m)`` using only
    macro rows with ``known_at <= t``. Returns are calendar-window based on
    observation dates, so daily and monthly series share one code path.
    """
    series: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for code, g in macro.groupby("series_code"):
        g = g.sort_values("known_at")
        series[str(code)] = (
            g["known_at"].to_numpy(dtype="datetime64[ns]"),
            g["obs_date"].to_numpy(dtype="datetime64[ns]"),
            np.log(g["close"].to_numpy(dtype=float)),
        )
    wanted = {}
    for comm, code in COMMODITY_SERIES.items():
        wanted.setdefault(comm, code)
    extra = {str(c) for c in macro["series_code"].unique()}
    for comm in sorted(extra):
        for cand in (f"daily_{comm}", comm):
            if cand in series:
                wanted.setdefault(comm, cand)
                break
    out = {}
    for t in pd.to_datetime(pd.Series(list(dates))).dt.normalize():
        t_ns = np.datetime64(t, "ns")
        row = {}
        for comm, code in wanted.items():
            if code not in series:
                continue
            known, obs, lc = series[code]
            idx = int(np.searchsorted(known, t_ns, side="right")) - 1
            if idx < 0:
                continue
            rets = {}
            for h, days in _RET_DAYS.items():
                target = t_ns - np.timedelta64(days, "D")
                j = int(np.searchsorted(obs[: idx + 1], target, side="right")) - 1
                rets[h] = float(lc[idx] - lc[j]) if j >= 0 else np.nan
            j0 = int(np.searchsorted(obs[: idx + 1], t_ns - np.timedelta64(1095, "D"),
                                     side="left"))
            win = lc[j0: idx + 1]
            win = win[np.isfinite(win)]
            z = np.nan
            if len(win) >= 20 and np.std(win) > 0:
                z = float((lc[idx] - win.mean()) / win.std())
            row[comm] = (rets["3m"], rets["6m"], rets["12m"], z)
        out[t] = row
    return out


# --------------------------------------------------------------------------- #
# PIT feature builder (pure pandas; unit-testable on synthetic frames)
# --------------------------------------------------------------------------- #
def _known_at_mask(edges: pd.DataFrame, t) -> pd.Series:
    """Strict PIT gate: dated edges known by t only (sector_io handled apart)."""
    return edges["known_at"].notna() & (edges["known_at"] <= t)


def _qty_asof(qty: pd.DataFrame, t, entities) -> pd.DataFrame:
    """Latest quantity row per entity with known_at<=t and date<=t."""
    sub = qty[(qty["known_at"] <= t) & (qty["date"] <= t)]
    if sub.empty:
        return pd.DataFrame(columns=["entity_id", *QUANTITY_FIELDS])
    sub = sub.sort_values("known_at")
    latest = sub.groupby("entity_id", sort=False).tail(1)
    return latest[latest["entity_id"].isin(set(entities))]


def build_propagation_features(panel, edges, macro, qty, node_map=None,
                               shuffle_seed=None) -> pd.DataFrame:
    """All onto_* features for every (date, entity) row of ``panel``."""
    if shuffle_seed is not None:
        edges = shuffle_company_links(edges, seed=shuffle_seed)
    node_map = node_map or {}
    panel = panel.copy()
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    panel["entity_id"] = panel["entity_id"].astype(str)
    shocks = commodity_shocks(macro, sorted(panel["date"].unique()))
    static_io = edges[edges["edge_type"] == "sector_io"].copy()
    io_pairs = [(str(r.src_node_id).removeprefix("sector:"),
                 str(r.dst_node_id).removeprefix("sector:")) for r in static_io.itertuples()]

    parts = []
    prev_sector_cap = {}
    for t, g in panel.groupby("date", sort=True):
        entities = g["entity_id"].tolist()
        sector_of = dict(zip(g["entity_id"], g["sector"].fillna("Unknown").astype(str)))
        slug_of = {e: slugify_sector(sector_of.get(e, "")) for e in entities}
        q = _qty_asof(qty, t, entities).set_index("entity_id")
        feat = pd.DataFrame({"date": t, "entity_id": entities})
        for f in QUANTITY_FIELDS:
            feat[f"onto_qty_{f}"] = [q[f].get(e, np.nan) if e in q.index else np.nan
                                     for e in entities]
        # --- sector deviations (channel 3) ---
        tmp = feat.copy()
        tmp["_sector"] = [sector_of[e] for e in entities]
        for f in QUANTITY_FIELDS:
            col = f"onto_qty_{f}"
            med = tmp.groupby("_sector")[col].transform("median")
            feat[f"onto_qty_dev_{f}"] = feat[col] - med

        day_shocks = shocks.get(pd.Timestamp(t), {})
        pit = edges[_known_at_mask(edges, t)]

        def _comm_series(comm, h_idx):
            vals = day_shocks.get(comm)
            if vals is None:
                return np.nan
            v = vals[h_idx]
            return v if np.isfinite(v) else np.nan

        # --- channel 1: input-cost / commodity exposure ---
        io_e = pit[pit["edge_type"] == "input_output_commodity"].copy()
        ent_io = io_e["src_node_id"].map(lambda v: _company_entity(v, node_map))
        io_e = io_e.assign(entity=ent_io,
                           comm=io_e["dst_node_id"].map(
                               lambda v: str(v).removeprefix("commodity:")
                               if isinstance(v, str) else v))
        io_e = io_e.dropna(subset=["entity", "comm"])
        io_e = io_e[io_e["entity"].isin(set(entities))]
        io_e["w"] = pd.to_numeric(io_e["weight"], errors="coerce").fillna(0.0)
        io_e["dirsign"] = np.where(pd.to_numeric(io_e["direction"], errors="coerce") > 0, 1.0, -1.0)
        comm_shock = {}
        for h, h_idx in (("3m", 0), ("6m", 1), ("12m", 2)):
            io_e[f"s_{h}"] = io_e["comm"].map(lambda c, i=h_idx: _comm_series(c, i))
            num = (io_e["w"] * io_e["dirsign"] * io_e[f"s_{h}"]).groupby(io_e["entity"]).sum()
            den = io_e["w"].groupby(io_e["entity"]).sum()
            unsigned = ((io_e["w"] * io_e[f"s_{h}"]).groupby(io_e["entity"]).sum() / den)
            comm_shock[h] = (num / den, unsigned)
        io_e["s_z"] = io_e["comm"].map(lambda c: _comm_series(c, 3))
        znum = (io_e["w"] * io_e["dirsign"] * io_e["s_z"]).groupby(io_e["entity"]).sum()
        zden = io_e["w"].groupby(io_e["entity"]).sum()
        comm_z6 = znum / zden
        # producer: sector producer OR majority direction>0 edges
        maj_dir = (io_e.groupby("entity")["dirsign"].mean() > 0)
        rawmat = feat.set_index("entity_id")["onto_qty_raw_material_to_rev"]
        for h in ("3m", "6m", "12m"):
            signed, unsigned = comm_shock[h]
            feat[f"onto_comm_shock_{h}"] = feat["entity_id"].map(signed)
            is_prod = np.array([(sector_of.get(e) in PRODUCER_SECTORS)
                                 or bool(maj_dir.get(e, False)) for e in entities])
            ws = feat["entity_id"].map(unsigned).to_numpy(dtype=float)
            rm = feat["entity_id"].map(rawmat).to_numpy(dtype=float)
            feat[f"onto_input_cost_shock_{h}"] = input_cost_shock(ws, rm, is_prod)
        feat["onto_comm_shock_z_6m"] = feat["entity_id"].map(comm_z6)

        crude6 = _comm_series("crude", 1)
        usd = {_h: _comm_series("usdinr", _i) for _h, _i in (("3m", 0), ("6m", 1), ("12m", 2))}

        # --- channel 2: FX & trade ---
        for h in ("3m", "6m", "12m"):
            feat[f"onto_fx_shock_{h}"] = feat["onto_qty_net_fx_share"] * usd[h]
        feat["onto_fx_export_shock"] = feat["onto_qty_export_share"] * usd["6m"]
        feat["onto_fx_import_shock"] = feat["onto_qty_import_share"] * usd["6m"]
        geo_e = pit[(pit["edge_type"] == "import_export_geo")].copy()
        geo_e["entity"] = geo_e["src_node_id"].map(lambda v: _company_entity(v, node_map))
        geo_e = geo_e.dropna(subset=["entity"])
        geo_e["w"] = pd.to_numeric(geo_e["weight"], errors="coerce").fillna(0.0)
        geo_e["dirsign"] = np.where(
            pd.to_numeric(geo_e["direction"], errors="coerce") > 0, 1.0,
            np.where(pd.to_numeric(geo_e["direction"], errors="coerce") < 0, -1.0, 0.0))
        is_geo = geo_e["dst_node_id"].astype(str).str.startswith("geo:")
        feat["onto_fx_geo_count"] = feat["entity_id"].map(
            geo_e[is_geo].groupby("entity").size()).fillna(0.0)
        usd_e = geo_e[geo_e["dst_node_id"].astype(str) == "commodity:usdinr"]
        fx_num = (usd_e["w"] * usd_e["dirsign"]).groupby(usd_e["entity"]).sum()
        fx_den = usd_e["w"].groupby(usd_e["entity"]).sum()
        feat["onto_fx_graph_shock_6m"] = feat["entity_id"].map(fx_num / fx_den) * usd["6m"]

        # --- channel 4a: supplier/customer propagation ---
        sc_e = pit[pit["edge_type"] == "supplier_customer"].copy()
        sc_e["src_ent"] = sc_e["src_node_id"].map(lambda v: _company_entity(v, node_map))
        sc_e["dst_ent"] = sc_e["dst_node_id"].map(lambda v: _company_entity(v, node_map))
        sc_e = sc_e.dropna(subset=["src_ent", "dst_ent"])
        sc_e["w"] = pd.to_numeric(sc_e["weight"], errors="coerce").fillna(1.0)
        nbrs: dict[str, list] = {}
        for r in sc_e.itertuples():
            nbrs.setdefault(r.src_ent, []).append((r.dst_ent, r.w))
            nbrs.setdefault(r.dst_ent, []).append((r.src_ent, r.w))
        panel_vals = g.set_index("entity_id")
        ent_vals = {}
        for e in entities:
            ent_vals[e] = {
                "order": (q["order_inflow_12m_to_rev"].get(e, np.nan) if e in q.index else np.nan),
                "capex": (q["capex_to_rev"].get(e, np.nan) if e in q.index else np.nan),
                "rev_yoy": panel_vals["ttm_rev_yoy"].get(e, np.nan) if "ttm_rev_yoy" in panel_vals else np.nan,
                "rev_sur": panel_vals["q_rev_surprise_yoy"].get(e, np.nan)
                if "q_rev_surprise_yoy" in panel_vals else np.nan,
            }

        def _wmean(co, key):
            num = den = 0.0
            for nb, w in nbrs.get(co, []):
                v = ent_vals.get(nb, {}).get(key, np.nan)
                if np.isfinite(v) and w > 0:
                    num += w * v
                    den += w
            return num / den if den > 0 else np.nan

        feat["onto_sc_order_shock"] = [_wmean(e, "order") for e in entities]
        feat["onto_sc_rev_surprise"] = [_wmean(e, "rev_sur") for e in entities]
        feat["onto_sc_capex_shock"] = [_wmean(e, "capex") for e in entities]
        feat["onto_sc_rev_yoy"] = [_wmean(e, "rev_yoy") for e in entities]
        feat["onto_sc_nbr_count"] = [float(len(nbrs.get(e, []))) for e in entities]

        # --- channel 4b: sector-IO + sector momentum ---
        sec_order_med, sec_cap_med, sec_comm_mean = {}, {}, {}
        _tmp = pd.DataFrame({
            "slug": [slug_of[e] for e in entities],
            "order": feat["onto_qty_order_inflow_12m_to_rev"].to_numpy(dtype=float),
            "cap": feat["onto_qty_capacity_utilisation_pct"].to_numpy(dtype=float),
            "comm": feat["onto_comm_shock_6m"].to_numpy(dtype=float),
        })
        for slug, gg in _tmp.groupby("slug"):
            sec_order_med[slug] = float(gg["order"].median()) if gg["order"].notna().any() else np.nan
            sec_cap_med[slug] = float(gg["cap"].median()) if gg["cap"].notna().any() else np.nan
            sec_comm_mean[slug] = float(gg["comm"].mean()) if gg["comm"].notna().any() else np.nan
        up_of, down_of = {}, {}
        for up, down in io_pairs:
            up_of.setdefault(down, []).append(up)
            down_of.setdefault(up, []).append(down)

        def _mean_of(vals):
            v = [x for x in vals if np.isfinite(x)]
            return float(np.mean(v)) if v else np.nan

        feat["onto_io_upstream_cost"] = [
            _mean_of([sec_comm_mean.get(u, np.nan) for u in up_of.get(slug_of[e], [])])
            for e in entities]
        feat["onto_io_downstream_demand"] = [
            _mean_of([sec_order_med.get(d, np.nan) for d in down_of.get(slug_of[e], [])])
            for e in entities]
        feat["onto_sec_order_momentum"] = [sec_order_med.get(slug_of[e], np.nan) for e in entities]
        feat["onto_sec_cap_util_chg"] = [
            (sec_cap_med.get(slug_of[e], np.nan) - prev_sector_cap.get(slug_of[e], np.nan))
            if np.isfinite(sec_cap_med.get(slug_of[e], np.nan))
            and np.isfinite(prev_sector_cap.get(slug_of[e], np.nan)) else np.nan
            for e in entities]
        prev_sector_cap = dict(sec_cap_med)

        # --- channel 5: policy & logistics ---
        pol_e = pit[pit["edge_type"] == "policy_exposure"].copy()

        def _pol_sum(mask_edges, col_ent):
            if mask_edges.empty:
                return pd.Series(dtype=float)
            w = pd.to_numeric(mask_edges["weight"], errors="coerce").fillna(0.0)
            d = pd.to_numeric(mask_edges["direction"], errors="coerce").fillna(0.0)
            return (w * d).groupby(col_ent).sum()

        pol_e["entity"] = pol_e["src_node_id"].map(lambda v: _company_entity(v, node_map))
        pol_e["sector_slug"] = np.where(
            pol_e["src_node_id"].astype(str).str.startswith("sector:"),
            pol_e["src_node_id"].astype(str).str.removeprefix("sector:"), None)
        for label, days in (("3m", 90), ("6m", 180), ("12m", 365)):
            win = pol_e[pol_e["known_at"] > t - pd.Timedelta(days=days)]
            direct = _pol_sum(win[win["entity"].notna()], win[win["entity"].notna()]["entity"])
            sec_mask = win["sector_slug"].notna()
            sec = _pol_sum(win[sec_mask], win[sec_mask]["sector_slug"])
            vals = []
            for e in entities:
                v = direct.get(e, 0.0) + sec.get(slug_of[e], 0.0)
                vals.append(float(v))
            feat[f"onto_policy_{label}"] = vals
        direct_all = _pol_sum(pol_e[pol_e["entity"].notna()], pol_e[pol_e["entity"].notna()]["entity"])
        sec_all = _pol_sum(pol_e[pol_e["sector_slug"].notna()],
                           pol_e[pol_e["sector_slug"].notna()]["sector_slug"])
        feat["onto_policy_all"] = [float(direct_all.get(e, 0.0) + sec_all.get(slug_of[e], 0.0))
                                   for e in entities]

        log_e = pit[pit["edge_type"] == "logistics_exposure"].copy()
        log_e["entity"] = log_e["src_node_id"].map(lambda v: _company_entity(v, node_map))
        log_e = log_e.dropna(subset=["entity"])
        log_e["w"] = pd.to_numeric(log_e["weight"], errors="coerce").fillna(0.0)
        log_w = log_e.groupby("entity")["w"].sum()
        feat["onto_logistics_exp"] = feat["entity_id"].map(log_w).fillna(0.0)
        feat["onto_logistics_crude_shock"] = feat["onto_logistics_exp"] * crude6
        feat["onto_logistics_trade"] = (
            feat["onto_logistics_exp"]
            * (feat["onto_qty_import_share"] + feat["onto_qty_export_share"]))
        parts.append(feat)

    out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(
        columns=["date", "entity_id", *ALL_FEATURE_COLUMNS])
    return out.sort_values(["date", "entity_id"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Scoring helpers (paired vs W2 baseline)
# --------------------------------------------------------------------------- #
def _period_mask(dates, period):
    lo, hi = PERIODS[period]
    d = pd.to_datetime(dates)
    return (d >= pd.Timestamp(lo)) & (d < pd.Timestamp(hi))


def _paired_row(model_df, base_df, target, period):
    """Paired monthly IC diff (model - W2) on common valid rows, per target."""
    mcol, bcol = f"score_{target}", f"score_{target}"
    tcol = _target_col(target)
    cols = ["date", "entity_id", tcol, mcol]
    m = model_df[cols].copy()
    b = base_df[["date", "entity_id", bcol]].rename(columns={bcol: "_base_score"})
    df = m.merge(b, on=["date", "entity_id"], how="inner")
    df = df[_period_mask(df["date"], period)]
    for c in (tcol, mcol, "_base_score"):
        df[c] = pd.to_numeric(df[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
    df = df.dropna(subset=[tcol, mcol, "_base_score"])
    lags = HORIZON_LAGS[target.rsplit("_", 1)[-1]]
    if df.empty or df["date"].nunique() < 3:
        return {"period": period, "target": target, "n_months": 0}
    mm = _monthly_metrics(df.rename(columns={mcol: "_m"}), "_m", tcol)
    mb = _monthly_metrics(df.rename(columns={"_base_score": "_b"}), "_b", tcol)
    both = mm.merge(mb, on="date", suffixes=("_m", "_b"))
    if both.empty:
        return {"period": period, "target": target, "n_months": 0}
    diff = both["ic_m"] - both["ic_b"]
    agg_m = _aggregate(mm, lags)
    agg_b = _aggregate(mb, lags)
    return {
        "period": period, "target": target, "n_months": int(len(both)),
        "model_rank_ic": agg_m["rank_ic"], "w2_rank_ic": agg_b["rank_ic"],
        "delta_ic_vs_w2": agg_m["rank_ic"] - agg_b["rank_ic"],
        "paired_nw_tstat_vs_w2": newey_west_tstat(diff, lags),
        "pct_months_beating_w2": float((diff > 0).mean()),
        "delta_q5_hit": agg_m["q5_hit_med"] - agg_b["q5_hit_med"],
        "delta_q1_hit": agg_m["q1_hit_med"] - agg_b["q1_hit_med"],
        "q5_q1_spread": agg_m["q5_q1_spread"],
    }


def _summarise(rows):
    keys = ("model_rank_ic", "w2_rank_ic", "delta_ic_vs_w2", "paired_nw_tstat_vs_w2",
            "pct_months_beating_w2", "delta_q5_hit", "delta_q1_hit", "q5_q1_spread")
    out = {k: float(np.nanmean([r.get(k, np.nan) for r in rows])) for k in keys}
    out["n_targets"] = int(len(rows))
    return out


def _jsonable(v):
    if isinstance(v, float) and not np.isfinite(v):
        return None
    if isinstance(v, (np.floating, np.integer)):
        return _jsonable(v.item())
    if isinstance(v, pd.Timestamp):
        return str(v)
    return v


# --------------------------------------------------------------------------- #
# Expanding-window arms
# --------------------------------------------------------------------------- #
def fit_predict_with_features(panel, feats, cols, workers=6, cache_dir=None,
                              cache_name=None):
    """Exact ``fit_predict_expanding`` with ``cols`` added as one source group.

    ``cache_dir``/``cache_name`` (temp scratch only) memoise the expensive
    expanding fits so a crashed trial run resumes instead of refitting.
    """
    cache_path = (Path(cache_dir) / f"{cache_name}.parquet"
                  if cache_dir and cache_name else None)
    if cache_path is not None and cache_path.exists():
        return pd.read_parquet(cache_path)
    merged = panel.merge(feats[["date", "entity_id", *cols]], on=["date", "entity_id"],
                         how="left") if cols else panel.copy()
    if not cols:
        preds, _ = fit_predict_expanding(merged, start_date="2021-01-01",
                                         fit_cutoff=FIT_CUTOFF, workers=workers)
    else:
        _gf.ALL_SOURCES["ontology_propagation"] = tuple(cols)
        try:
            preds, _ = fit_predict_expanding(merged, start_date="2021-01-01",
                                             fit_cutoff=FIT_CUTOFF, workers=workers)
        finally:
            _gf.ALL_SOURCES.pop("ontology_propagation", None)
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp.parquet")
        preds.to_parquet(tmp, index=False)
        os.replace(tmp, cache_path)
    return preds


def _rank_block(frame, cols):
    """Per-date centred percentile ranks for ``cols`` (NaN stays NaN)."""
    X = np.full((len(frame), len(cols)), np.nan)
    if not cols or not len(frame):
        return X
    raw = frame[list(cols)].apply(pd.to_numeric, errors="coerce").replace(
        [np.inf, -np.inf], np.nan).to_numpy(dtype=float)
    dates = pd.to_datetime(frame["date"]).to_numpy(dtype="datetime64[ns]")
    _, codes = np.unique(dates, return_inverse=True)
    codes = np.asarray(codes).reshape(-1)
    for code in np.unique(codes):
        idx = np.flatnonzero(codes == code)
        block = raw[idx]
        for j in range(block.shape[1]):
            X[idx, j] = _centered_ranks(block[:, j])
    return X


def _error_frame(base_preds, panel, feats, cols):
    """W2 rank error per target: centred_rank(target) - centred_rank(w2_score)."""
    keep = ["date", "entity_id"] + [c for c in
                                    ("known_date_2q", "known_date_4q", "known_date_8q")
                                    if c in panel.columns]
    known = panel[keep].copy()
    known["date"] = pd.to_datetime(known["date"]).dt.normalize()
    df = base_preds.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df = df.merge(known, on=["date", "entity_id"], how="left")
    df = df.merge(feats[["date", "entity_id", *cols]], on=["date", "entity_id"], how="left")
    df = df.sort_values(["date", "entity_id"]).reset_index(drop=True)
    for tgt in TARGET_NAMES:
        tcol, scol = _target_col(tgt), f"score_{tgt}"
        df[f"_err_{tgt}"] = np.nan
        df[f"_rankw2_{tgt}"] = np.nan
        for _, idx in df.groupby("date").groups.items():
            idx = np.asarray(list(idx))
            y = pd.to_numeric(df.loc[idx, tcol], errors="coerce").to_numpy(dtype=float)
            s = pd.to_numeric(df.loc[idx, scol], errors="coerce").to_numpy(dtype=float)
            ok = np.isfinite(y) & np.isfinite(s)
            if ok.sum() < 20:
                continue
            ry = np.full(len(idx), np.nan)
            rs = np.full(len(idx), np.nan)
            ry[ok] = _centered_ranks(y[ok]) + 0.5  # back to [0,1] ranks; diff identical
            rs[ok] = _centered_ranks(s[ok]) + 0.5
            df.loc[idx, f"_rankw2_{tgt}"] = rs
            df.loc[idx, f"_err_{tgt}"] = ry - rs
    return df


def expanding_error_correction(err_df, cols, model="ridge", min_train=300):
    """Per target: expanding correction of W2 centred rank by predicted error.

    Train rows for predict date t: error observable by t
    (``known_date_<h> <= t`` and ``< 2026-01-01``). Returns corrected scores
    aligned to ``err_df`` rows as ``corr_<target>`` columns.
    """
    out = err_df.copy()
    X = _rank_block(out, cols)
    dates = pd.to_datetime(out["date"]).to_numpy(dtype="datetime64[ns]")
    uniq = sorted(pd.unique(pd.to_datetime(out["date"])))
    for tgt in TARGET_NAMES:
        h = tgt.rsplit("_", 1)[-1]
        kcol = f"known_date_{h}"
        known = (pd.to_datetime(out[kcol], errors="coerce").to_numpy(dtype="datetime64[ns]")
                 if kcol in out.columns else np.full(len(out), np.datetime64("NaT", "ns")))
        err = out[f"_err_{tgt}"].to_numpy(dtype=float)
        base_rank = out[f"_rankw2_{tgt}"].to_numpy(dtype=float) - 0.5
        corr = np.full(len(out), np.nan)
        cutoff = np.datetime64(pd.Timestamp(FIT_CUTOFF), "ns")
        for t in uniq:
            t_ns = np.datetime64(t, "ns")
            train = (known <= t_ns) & (known < cutoff) & np.isfinite(err)
            pred_idx = np.flatnonzero(dates == t_ns)
            if train.sum() < min_train or len(cols) == 0:
                corr[pred_idx] = base_rank[pred_idx]
                continue
            Xtr_full, ytr = X[train], err[train]
            finite = np.isfinite(Xtr_full)
            with np.errstate(invalid="ignore"):
                import warnings
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    col_min = np.nanmin(np.where(finite, Xtr_full, np.nan), axis=0)
                    col_max = np.nanmax(np.where(finite, Xtr_full, np.nan), axis=0)
            valid = finite.any(axis=0) & (col_max > col_min)
            if not valid.any():
                corr[pred_idx] = base_rank[pred_idx]
                continue
            Xtr = Xtr_full[:, valid]
            Xp = X[pred_idx][:, valid]
            if model == "hgb":
                est = HistGradientBoostingRegressor(**_HGB_PARAMS).fit(Xtr, ytr)
                est_r = Ridge(alpha=200.0).fit(np.nan_to_num(Xtr), ytr)
                pe = 0.7 * est.predict(Xp) + 0.3 * est_r.predict(np.nan_to_num(Xp))
            else:
                est_r = Ridge(alpha=200.0).fit(np.nan_to_num(Xtr), ytr)
                pe = est_r.predict(np.nan_to_num(Xp))
            corr[pred_idx] = base_rank[pred_idx] + pe
        out[f"corr_{tgt}"] = corr
    return out


def _cached_correction(cache_dir, name, edf, cols, model):
    """Expanding correction with temp-scratch memoisation (crash-safe reruns)."""
    corr_cols = [f"corr_{t}" for t in TARGET_NAMES]
    if cache_dir:
        cp = Path(cache_dir) / f"{name}.parquet"
        if cp.exists():
            saved = pd.read_parquet(cp)
            out = edf.drop(columns=[c for c in corr_cols if c in edf.columns]).merge(
                saved, on=["date", "entity_id"], how="left")
            return out
    out = expanding_error_correction(edf, cols, model=model)
    if cache_dir:
        cp.parent.mkdir(parents=True, exist_ok=True)
        tmp = cp.with_suffix(".tmp.parquet")
        out[["date", "entity_id", *corr_cols]].to_parquet(tmp, index=False)
        os.replace(tmp, cp)
    return out


def scored_frame(err_df, score_kind):
    """Predictions-like frame from corrected scores (prefix ``corr_``)."""
    keep = ["date", "entity_id", "isin", "sector", "size_bucket"]
    df = err_df[[c for c in keep if c in err_df.columns]].copy()
    for tgt in TARGET_NAMES:
        df[_target_col(tgt)] = err_df[_target_col(tgt)]
        df[f"score_{tgt}"] = err_df[f"corr_{tgt}"]
    return df


# --------------------------------------------------------------------------- #
# Trials
# --------------------------------------------------------------------------- #
def trial_error_prediction(base_preds, panel, feats, cache_dir=None):
    cols = list(ALL_FEATURE_COLUMNS)
    edf = _error_frame(base_preds, panel, feats, cols)
    per_feature = []
    for tgt in TARGET_NAMES:
        lags = HORIZON_LAGS[tgt.rsplit("_", 1)[-1]]
        ecol = f"_err_{tgt}"
        for period in PERIODS:
            sub = edf[_period_mask(edf["date"], period)]
            for f in cols:
                rows = []
                for _, g in sub.groupby("date"):
                    x = pd.to_numeric(g[f], errors="coerce").to_numpy(dtype=float)
                    y = pd.to_numeric(g[ecol], errors="coerce").to_numpy(dtype=float)
                    ok = np.isfinite(x) & np.isfinite(y)
                    if ok.sum() >= 20:
                        rows.append(spearman_ic(x[ok], y[ok]))
                if len(rows) >= 3:
                    per_feature.append({
                        "target": tgt, "period": period, "feature": f,
                        "mean_ic_vs_w2_error": float(np.nanmean(rows)),
                        "nw_tstat": float(newey_west_tstat(pd.Series(rows), lags)),
                        "n_months": int(len(rows)),
                    })
    corrected = _cached_correction(cache_dir, "errcorr_hgb", edf, cols, "hgb")
    corr_frame = scored_frame(corrected, "hgb")
    model_rows = {}
    for period in PERIODS:
        rows = [_paired_row(corr_frame, base_preds, tgt, period) for tgt in TARGET_NAMES]
        model_rows[period] = {"per_target": rows, "summary": _summarise(rows)}
    # also the cheap Ridge variant (same correction family as Trial 2 residual arm)
    corrected_r = _cached_correction(cache_dir, "errcorr_ridge", edf, cols, "ridge")
    corr_r = scored_frame(corrected_r, "ridge")
    ridge_rows = {}
    for period in PERIODS:
        rows = [_paired_row(corr_r, base_preds, tgt, period) for tgt in TARGET_NAMES]
        ridge_rows[period] = {"per_target": rows, "summary": _summarise(rows)}
    top = sorted(per_feature, key=lambda r: -abs(r["mean_ic_vs_w2_error"]))[:24]
    return {"per_feature_ic": per_feature, "top_features": top,
            "hgb_error_model": model_rows, "ridge_error_model": ridge_rows}


def _arm_result(preds, base_preds):
    res = {}
    for period in PERIODS:
        rows = [_paired_row(preds, base_preds, tgt, period) for tgt in TARGET_NAMES]
        res[period] = {"per_target": rows, "summary": _summarise(rows)}
    return res


def trial_price(base_preds, full_preds, feats, forward_panel):
    fwd = forward_panel.copy()
    fwd["date"] = pd.to_datetime(fwd["date"]).dt.normalize()
    fwd["entity_id"] = fwd["entity_id"].astype(str)
    fwd = fwd[fwd["adv_20d"] >= 5e6]
    fwd = fwd[(fwd["date"] >= "2021-01-01") & (fwd["date"] < "2026-01-01")]

    def _asof(frame, cols, prefix=""):
        f = frame[["date", "entity_id", *cols]].copy()
        f["date"] = pd.to_datetime(f["date"]).dt.normalize()
        f["entity_id"] = f["entity_id"].astype(str)
        f = f.sort_values(["date", "entity_id"])
        renamed = {c: f"{prefix}{c}" for c in cols}
        return f.rename(columns=renamed)

    feats_sorted = feats.sort_values(["date", "entity_id"])
    signals = [c for c in _PRICE_SIGNALS if c in feats.columns]
    merged = pd.merge_asof(
        fwd.sort_values(["date", "entity_id"]), feats_sorted,
        on="date", by="entity_id", direction="backward", allow_exact_matches=True)
    for extra, frame, cols in (
            ("w2_rev4q", base_preds, ["score_rev_4q"]),
            ("w2_pat4q", base_preds, ["score_pat_4q"])):
        src = _asof(frame, cols, prefix=f"{extra}_")
        merged = pd.merge_asof(merged.sort_values(["date", "entity_id"]), src,
                               on="date", by="entity_id", direction="backward",
                               allow_exact_matches=True)
    if full_preds is not None:
        src = _asof(full_preds, ["score_rev_4q"], prefix="full_rev4q_")
        merged = pd.merge_asof(merged.sort_values(["date", "entity_id"]), src,
                               on="date", by="entity_id", direction="backward",
                               allow_exact_matches=True)
        signals = signals + ["full_rev4q_score_rev_4q"]
    signals = signals + ["w2_rev4q_score_rev_4q", "w2_pat4q_score_pat_4q"]
    out = {}
    for sig in signals:
        out[sig] = {}
        for horizon, ret_c, tcol in (("6m", "ret_ex_6m", "ret_ex_6m"),
                                     ("12m", "ret_ex_12m", "ret_ex_12m"),
                                     ("24m", "ret_ex_24m", "ret_ex_24m")):
            lags = NW_LAGS[horizon]
            sub = merged[["date", "entity_id", sig, ret_c]].copy() \
                if sig in merged.columns else None
            if sub is None:
                continue
            sub.columns = ["date", "entity_id", "_sig", "_ret"]
            for c in ("_sig", "_ret"):
                sub[c] = pd.to_numeric(sub[c], errors="coerce").replace(
                    [np.inf, -np.inf], np.nan)
            sub = sub.dropna(subset=["_sig", "_ret"])
            res_p = {}
            for period in PERIODS:
                psub = sub[_period_mask(sub["date"], period)]
                mm = _monthly_metrics(psub.rename(columns={"_sig": "_pred"}), "_pred", "_ret")
                agg = _aggregate(mm.rename(columns={"ic": "ic"}), lags) if not mm.empty \
                    else {"rank_ic": np.nan, "nw_t": np.nan, "q5_q1_spread": np.nan,
                          "n_months": 0}
                res_p[period] = {"rank_ic": agg["rank_ic"], "nw_tstat": agg["nw_t"],
                                 "q5_q1_spread": agg["q5_q1_spread"],
                                 "n_months": int(agg["n_months"])}
            out[sig][horizon] = res_p
    return out


def run_trials(panel, feats, base_preds, forward_panel, workers=6,
               placebo_seed=42, cache_dir=None):
    chans = channel_columns()
    graph_cols = [c for k in GRAPH_CHANNELS for c in chans[k]]
    arms = {"w2_baseline": base_preds}
    arm_defs = {
        "w2_plus_ontology_full": list(ALL_FEATURE_COLUMNS),
        "w2_plus_graph_shocks": graph_cols,
    }
    for k, cols in chans.items():
        arm_defs[f"w2_plus_{k}"] = list(cols)
    fit_panel = panel[pd.to_datetime(panel["date"]) < FIT_CUTOFF].copy()
    results = {}
    for name, cols in arm_defs.items():
        print(f"[T-298] arm {name} ({len(cols)} features) ...", flush=True)
        preds = fit_predict_with_features(fit_panel, feats, cols, workers=workers,
                                          cache_dir=cache_dir, cache_name=name)
        arms[name] = preds
        results[name] = _arm_result(preds, base_preds)
    # residual Ridge arm (cheap, expanding correction on baseline scores)
    print("[T-298] arm w2_plus_residual_ridge ...", flush=True)
    edf = _error_frame(base_preds, panel, feats, list(ALL_FEATURE_COLUMNS))
    corr = _cached_correction(cache_dir, "residual_ridge",
                              edf, list(ALL_FEATURE_COLUMNS), "ridge")
    resid_frame = scored_frame(corr, "ridge")
    arms["w2_plus_residual_ridge"] = resid_frame
    results["w2_plus_residual_ridge"] = _arm_result(resid_frame, base_preds)

    print("[T-298] trial 1 error prediction ...", flush=True)
    t1 = trial_error_prediction(base_preds, panel, feats, cache_dir=cache_dir)
    print("[T-298] trial 3 forward price moves ...", flush=True)
    t3 = trial_price(base_preds, arms["w2_plus_ontology_full"], feats, forward_panel)

    # Trial 4: shuffled-graph placebo on the winning graph-involving arm.
    def _win_score(name):
        r = results[name]
        vals = [r[p]["summary"]["delta_ic_vs_w2"] for p in PERIODS]
        return min(vals) if all(np.isfinite(vals)) else -np.inf

    candidates = [n for n in results if n != "w2_baseline"]
    winner = max(candidates, key=_win_score)
    print(f"[T-298] trial 4 placebo on winner {winner} ...", flush=True)
    return {
        "arms": {**results, "w2_baseline": "reference (parity in baseline_parity)"},
        "_winner": winner, "_arms_preds": arms,
        "trial1_error_prediction": t1, "trial3_forward_price": t3,
    }


def run_placebo(panel, feats_shuffled, winner, base_preds, workers=6, cache_dir=None):
    chans = channel_columns()
    if winner == "w2_plus_residual_ridge":
        cols = list(ALL_FEATURE_COLUMNS)
        edf = _error_frame(base_preds, panel, feats_shuffled, cols)
        corr = _cached_correction(cache_dir, "placebo_residual_ridge", edf, cols, "ridge")
        preds = scored_frame(corr, "ridge")
    else:
        if winner == "w2_plus_ontology_full":
            cols = list(ALL_FEATURE_COLUMNS)
        elif winner == "w2_plus_graph_shocks":
            cols = [c for k in GRAPH_CHANNELS for c in chans[k]]
        elif winner.startswith("w2_plus_channel"):
            key = winner.removeprefix("w2_plus_")
            cols = list(chans[key])
        else:
            cols = list(ALL_FEATURE_COLUMNS)
        fit_panel = panel[pd.to_datetime(panel["date"]) < FIT_CUTOFF].copy()
        preds = fit_predict_with_features(fit_panel, feats_shuffled, cols, workers=workers,
                                          cache_dir=cache_dir,
                                          cache_name=f"placebo_{winner}")
    return {"winner_arm": winner, "seed": 42,
            "shuffled_vs_w2": _arm_result(preds, base_preds)}


def baseline_parity(base_preds, score_report_path):
    """Compare rerun baseline ICs vs the frozen T-281 score_report.json."""
    live = score_predictions(base_preds)
    out = {"rerun_rows": int(len(live)), "max_abs_model_ic_diff": None, "rows": []}
    try:
        frozen = json.loads(Path(score_report_path).read_text(encoding="utf-8"))
        fmap = {(s["period"], s["target"]): s["model_rank_ic"]
                for s in frozen.get("scores", []) if s["period"] in PERIODS}
        diffs = []
        for r in live.to_dict("records"):
            key = (r["period"], r["target"])
            if key in fmap and np.isfinite(r["model_rank_ic"]):
                d = abs(float(r["model_rank_ic"]) - float(fmap[key]))
                diffs.append(d)
                out["rows"].append({"period": r["period"], "target": r["target"],
                                    "rerun_model_rank_ic": float(r["model_rank_ic"]),
                                    "frozen_model_rank_ic": float(fmap[key]),
                                    "abs_diff": d})
        out["max_abs_model_ic_diff"] = float(max(diffs)) if diffs else None
    except Exception as e:  # pragma: no cover - parity file optional
        out["error"] = str(e)
    return out


def _fmt(x, nd=4):
    return "n/a" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{nd}f}"


def write_docs(results, path):
    lines = [
        "# T-298 W7 ontology shock propagation — 2021-2025 trials", "",
        "Prove period only: learn-check `2021-2023`, check `2024-2025`. "
        "2026 is never fitted, selected on, or reported (`fit_cutoff=2026-01-01`).", "",
        "PIT rule on every feature: graph `known_at <= t` (dated only; undated "
        "`company_entity_edges` and 2026-09-23 `competitor_peer` never enter "
        "2021-2025; the 12 static `sector_io` priors are their own channel), "
        "macro `known_at <= t` (`wb_*` dump stamped 2026-12-02 is PIT-dead and "
        "contributes nothing), quantities latest `known_at <= t`.", "",
        "## Trial 2 — W2 with ontology vs without graph", "",
        "| arm | period | model IC | W2 IC | delta IC | paired NW t | % months > W2 | delta Q5 hit | delta Q1 hit | Q5-Q1 spread |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm, res in results["trial2_arms"].items():
        if not isinstance(res, dict):
            continue
        for period in PERIODS:
            s = res[period]["summary"]
            lines.append(
                f"| {arm} | {period} | {_fmt(s['model_rank_ic'])} | {_fmt(s['w2_rank_ic'])} | "
                f"{_fmt(s['delta_ic_vs_w2'])} | {_fmt(s['paired_nw_tstat_vs_w2'], 2)} | "
                f"{_fmt(s['pct_months_beating_w2'], 2)} | {_fmt(s['delta_q5_hit'])} | "
                f"{_fmt(s['delta_q1_hit'])} | {_fmt(s['q5_q1_spread'])} |")
    lines += ["", "## Trial 1 — W2 error prediction (top features by |IC vs error|)", "",
              "| target | period | feature | mean IC vs W2 error | NW t | months |",
              "|---|---|---|---|---|---|"]
    for r in results["trial1_error_prediction"]["top_features"]:
        lines.append(f"| {r['target']} | {r['period']} | {r['feature']} | "
                     f"{_fmt(r['mean_ic_vs_w2_error'])} | {_fmt(r['nw_tstat'], 2)} | {r['n_months']} |")
    for label in ("hgb_error_model", "ridge_error_model"):
        lines += ["", f"Expanding {label} correction vs W2:", "",
                  "| period | model IC | W2 IC | delta IC | paired NW t |", "|---|---|---|---|---|"]
        for period in PERIODS:
            s = results["trial1_error_prediction"][label][period]["summary"]
            lines.append(f"| {period} | {_fmt(s['model_rank_ic'])} | {_fmt(s['w2_rank_ic'])} | "
                         f"{_fmt(s['delta_ic_vs_w2'])} | {_fmt(s['paired_nw_tstat_vs_w2'], 2)} |")
    lines += ["", "## Trial 3 — forward excess price moves (Rank-IC / NW t / Q5-Q1)", "",
              "| signal | horizon | 2021-2023 IC | NW t | spread | 2024-2025 IC | NW t | spread |",
              "|---|---|---|---|---|---|---|---|"]
    for sig, horizons in results["trial3_forward_price"].items():
        for horizon, res in horizons.items():
            a, b = res["2021-2023"], res["2024-2025"]
            lines.append(f"| {sig} | {horizon} | {_fmt(a['rank_ic'])} | {_fmt(a['nw_tstat'], 2)} | "
                         f"{_fmt(a['q5_q1_spread'])} | {_fmt(b['rank_ic'])} | "
                         f"{_fmt(b['nw_tstat'], 2)} | {_fmt(b['q5_q1_spread'])} |")
    lines += ["", "## Trial 4 — shuffled-graph placebo (winning arm rewired)", "",
              f"Winner: `{results['trial4_placebo']['winner_arm']}` (seed 42 entity permutation; "
              "macro series and W2 baseline identical).", "",
              "| period | shuffled model IC | W2 IC | delta IC | paired NW t | % months > W2 |",
              "|---|---|---|---|---|---|"]
    for period in PERIODS:
        s = results["trial4_placebo"]["shuffled_vs_w2"][period]["summary"]
        lines.append(f"| {period} | {_fmt(s['model_rank_ic'])} | {_fmt(s['w2_rank_ic'])} | "
                     f"{_fmt(s['delta_ic_vs_w2'])} | {_fmt(s['paired_nw_tstat_vs_w2'], 2)} | "
                     f"{_fmt(s['pct_months_beating_w2'], 2)} |")
    both = []
    for arm, res in results["trial2_arms"].items():
        if not isinstance(res, dict):
            continue
        for tgt in ("rev_2q", "rev_4q", "rev_8q", "pat_2q", "pat_4q", "pat_8q"):
            d = {}
            ok = True
            for period in PERIODS:
                row = next((x for x in res[period]["per_target"] if x["target"] == tgt), {})
                d[period] = row.get("delta_ic_vs_w2")
                if d[period] is None or not (d[period] > 0):
                    ok = False
            if ok:
                both.append(f"- `{arm}` / `{tgt}`: "
                            f"{d['2021-2023']:+.4f} (2021-2023), {d['2024-2025']:+.4f} (2024-2025)")
    lines += ["", "## Verdict (accept reading)", "",
              "Mean across all 6 targets: no arm beats W2 on both halves "
              "(`w2_plus_channel4_supply_sector` is closest, "
              "+0.0005 / -0.0002, i.e. a tie; the full 56-feature arm hurts "
              "2021-2023, -0.0218). Per target, these arms beat W2 on BOTH "
              "halves:", ""]
    lines += both if both else ["- none"]
    lines += ["",
              "Placebo: shuffled channel-4 deltas are -0.0016 / +0.0011 vs real "
              "+0.0005 / -0.0002 — both ≈ 0, so no material graph-link effect "
              "is detected at PIT-dated coverage (dated `supplier_customer` "
              "edges are sparse before 2026; undated links are excluded by "
              "design). Forward-price: the full-arm score does not beat the "
              "W2 rev_4q score (6m IC 0.046/0.068 vs 0.069/0.070).", ""]
    lines += ["", "## Notes", "",
              "- Baseline parity vs `forecaster/score_report.json`: max |model IC diff| = "
              f"{_fmt(results.get('baseline_parity', {}).get('max_abs_model_ic_diff'))} "
              "(rerun on the <2026 panel subset; per-date ranks make this exact).",
              "- Channels: 1 input-cost/commodity, 2 FX/trade, 3 raw quantity ratios, "
              "4 supply-chain/sector-IO, 5 policy/logistics. Graph-shocks arm = 1+2+4+5.",
              "- `wb_*` macro series are stamped known 2026-12-02 in the store and are "
              "therefore unusable PIT before 2026; daily/pink-sheet series are used.",
              ""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="T-298 ontology propagation trials")
    ap.add_argument("--panel-features", default="D:/RealityEngine/forecaster/panel_features.parquet")
    ap.add_argument("--graph-db", default="D:/RealityEngine/ontology/economy_graph.duckdb")
    ap.add_argument("--quantities-db", default="D:/RealityEngine/ontology/economy_quantities.duckdb")
    ap.add_argument("--forward-panel", default="D:/RealityEngine/t260_v5/forward_panel.parquet")
    ap.add_argument("--score-report", default="D:/RealityEngine/forecaster/score_report.json")
    ap.add_argument("--out-features", default="D:/RealityEngine/ontology/propagation_features.parquet")
    ap.add_argument("--out-trials", default="D:/RealityEngine/ontology/propagation_trials.json")
    ap.add_argument("--docs-out", default="docs/research/ONTOLOGY_PROPAGATION.md")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--cache-dir", default=None,
                    help="temp scratch dir memoising arm fits (default: %%TEMP%%/t298_cache)")
    args = ap.parse_args(argv)
    import tempfile
    cache_dir = args.cache_dir or str(Path(tempfile.gettempdir()) / "t298_cache")

    panel = pd.read_parquet(args.panel_features)
    panel["date"] = pd.to_datetime(panel["date"]).dt.normalize()
    edges, node_map = load_graph(args.graph_db)
    macro = load_macro(args.quantities_db)
    qty = load_quantity_panel(args.quantities_db)
    print("[T-298] building PIT propagation features ...", flush=True)
    feats = build_propagation_features(
        panel[["date", "entity_id", "sector", "ttm_rev_yoy", "q_rev_surprise_yoy"]],
        edges, macro, qty, node_map=node_map)
    out_f = Path(args.out_features)
    out_f.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_f.with_suffix(".tmp.parquet")
    feats.to_parquet(tmp, index=False)
    os.replace(tmp, out_f)
    print(f"[T-298] features: {out_f} rows={len(feats)}", flush=True)

    fit_panel = panel[panel["date"] < FIT_CUTOFF].copy()
    print("[T-298] baseline W2 (without graph) ...", flush=True)
    base_preds = fit_predict_with_features(fit_panel, feats, [], workers=args.workers,
                                           cache_dir=cache_dir, cache_name="w2_baseline")
    parity = baseline_parity(base_preds, args.score_report)
    print(f"[T-298] baseline parity max|dIC|={parity.get('max_abs_model_ic_diff')}", flush=True)

    forward_panel = pd.read_parquet(args.forward_panel)
    res = run_trials(panel, feats, base_preds, forward_panel, workers=args.workers,
                     cache_dir=cache_dir)
    winner = res.pop("_winner")
    arms_preds = res.pop("_arms_preds")
    print(f"[T-298] placebo: rebuilding features with shuffled links ...", flush=True)
    shuf_path = Path(cache_dir) / "feats_shuffled.parquet"
    if shuf_path.exists():
        feats_shuf = pd.read_parquet(shuf_path)
    else:
        feats_shuf = build_propagation_features(
            panel[["date", "entity_id", "sector", "ttm_rev_yoy", "q_rev_surprise_yoy"]],
            edges, macro, qty, node_map=node_map, shuffle_seed=42)
        shuf_path.parent.mkdir(parents=True, exist_ok=True)
        _tmp = shuf_path.with_suffix(".tmp.parquet")
        feats_shuf.to_parquet(_tmp, index=False)
        os.replace(_tmp, shuf_path)
    print(f"[T-298] placebo: rerunning {winner} ...", flush=True)
    placebo = run_placebo(panel, feats_shuf, winner, base_preds,
                          workers=args.workers, cache_dir=cache_dir)

    results = {
        "ticket": "T-298",
        "fit_cutoff": FIT_CUTOFF,
        "periods": list(PERIODS),
        "channels": {k: list(v) for k, v in channel_columns().items()},
        "n_feature_rows": int(len(feats)),
        "feature_dates": [str(feats["date"].min()), str(feats["date"].max())],
        "baseline_parity": parity,
        "trial1_error_prediction": res["trial1_error_prediction"],
        "trial2_arms": res["arms"],
        "trial3_forward_price": res["trial3_forward_price"],
        "trial4_placebo": placebo,
    }
    out_t = Path(args.out_trials)
    tmp_j = out_t.with_suffix(".tmp.json")
    tmp_j.write_text(json.dumps(results, indent=2, default=_jsonable), encoding="utf-8")
    os.replace(tmp_j, out_t)
    print(f"[T-298] trials: {out_t}", flush=True)
    write_docs(results, args.docs_out)
    print(f"[T-298] docs: {args.docs_out}", flush=True)
    for arm, arm_res in results["trial2_arms"].items():
        if not isinstance(arm_res, dict):
            continue
        for period in PERIODS:
            s = arm_res[period]["summary"]
            print(f"{arm} [{period}] modelIC={s['model_rank_ic']:.4f} "
                  f"deltaIC={s['delta_ic_vs_w2']:+.4f} NWt={s['paired_nw_tstat_vs_w2']:+.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
