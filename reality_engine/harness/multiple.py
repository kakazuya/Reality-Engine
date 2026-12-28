"""Multiple testing over one manifest, run once, after all cards are complete.

Manifest: the 56 variants of the four cards plus the 234 earlier October rows
listed by id in ``tasks/backtests/OCTOBER_ROWS.json`` (family 290).
Benjamini-Hochberg covers the whole manifest; the reality check covers the 56,
because the earlier rows stored no monthly series.
"""
import json
import math
from pathlib import Path

from .data import ROOT, file_sha256
from . import ledger
from .inference import DRAWS, reality_check
from .stats import bh_fdr
from .step5 import CARD_IDS, variants

OCTOBER_ROWS = ROOT / "tasks/backtests/OCTOBER_ROWS.json"
EARLIER_ROWS = 234
# Digest of the registered list (CRLF read as LF), as the shared protocol names it.
OCTOBER_SHA256 = "e58ffface9542921340ebacfda0d9cffbb445f33291e1c23e45444c53475af6e"
Q_MAX = 0.10
# The 56 development tests of 26 December (first family), by id, in their closed ledger.
STEP5_ROWS = ROOT / "tasks/backtests/STEP5_ROWS_20261226.json"
STEP5_COUNT = 56
STEP5_SHA256 = "16ddcd3fd63b95d6d3016a7748dfe45627a7679aa0852e56f2dcac024f095afc"


def step5_list(path=STEP5_ROWS):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    ids = spec["variant_ids"]
    registered = [vid for card in CARD_IDS for vid, _ in variants(card)]
    if len(ids) != STEP5_COUNT or (STEP5_COUNT == len(registered) and sorted(ids) != sorted(registered)):
        raise ValueError(f"The first family's list must hold its {STEP5_COUNT} variant ids")
    if ledger.plan_file_sha256(path) != STEP5_SHA256:
        raise ValueError(f"The first family's list differs from the registered one: {path}")
    return spec


def step5_pvalues(path=STEP5_ROWS):
    """``{variant_id: p}`` as stored by the first family's one correction."""
    import duckdb
    spec = step5_list(path)
    source = Path(spec["ledger"])
    if file_sha256(source) != spec["ledger_sha256"]:
        raise ValueError(f"First-family ledger differs from the listed one: {source}")
    with duckdb.connect(str(source), read_only=True) as conn:
        found = conn.execute("SELECT results FROM step5_correction").fetchall()
    if len(found) != 1:
        raise ValueError("The first family's ledger holds no single stored correction")
    stored = json.loads(found[0][0])["variants"]
    out = {v: float(stored[v]["p"]) for v in spec["variant_ids"]}
    if any(not (math.isfinite(p) and 0 <= p <= 1) for p in out.values()):
        raise ValueError("An earlier p-value is outside [0, 1]")
    return out


def october_list(path=OCTOBER_ROWS):
    """The list itself: exactly the registered number of distinct ids, and the registered file."""
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    ids = spec["row_ids"]
    if len(ids) != EARLIER_ROWS or len(set(ids)) != EARLIER_ROWS:
        raise ValueError(f"The earlier-row list must hold {EARLIER_ROWS} distinct ids, got {len(set(ids))}")
    if ledger.plan_file_sha256(path) != OCTOBER_SHA256:
        raise ValueError(f"The earlier-row list differs from the registered one: {path}")
    return spec


def october_pvalues(path=OCTOBER_ROWS):
    """``{row_id: p}`` of the listed earlier rows; anything missing or invalid refuses."""
    import duckdb
    spec = october_list(path)
    source = Path(spec["ledger"])
    if file_sha256(source) != spec["ledger_sha256"]:
        raise ValueError(f"Earlier ledger differs from the listed one: {source}")
    with duckdb.connect(str(source), read_only=True) as conn:
        found = dict(conn.execute("SELECT row_id, p FROM variants WHERE p IS NOT NULL").fetchall())
    missing = [i for i in spec["row_ids"] if i not in found]
    if missing:
        raise ValueError(f"{len(missing)} listed rows are absent from {source}")
    out = {i: float(found[i]) for i in spec["row_ids"]}
    if any(not (math.isfinite(p) and 0 <= p <= 1) for p in out.values()):
        raise ValueError("An earlier p-value is outside [0, 1]")
    return out


def run_correction(*, ledger_path=ledger.LEDGER, plan_hashes_path=ledger.PLAN_HASHES,
                   inputs_path=ledger.INPUTS, october_path=OCTOBER_ROWS, draws=None, no_write=False):
    """Benjamini-Hochberg and the reality check, computed and stored once.

    A stored run uses the registered draws; any other number needs ``no_write``.
    """
    if draws not in (None, DRAWS) and not no_write:
        raise ValueError(f"A stored correction uses {DRAWS} draws; other values need no_write")
    frozen = ledger.verify_freeze(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path,
                                  inputs_path=inputs_path, october_path=october_path)
    cards = ledger.family_cards(plan_hashes_path)
    missing = ledger.incomplete_cards(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path)
    if missing:
        raise ValueError(f"Manifest incomplete: no development grid for {missing}")
    rows = {}
    for card in cards:
        rows.update(ledger.split_rows(card, ledger.DEV, ledger_path=ledger_path))
    ids = [vid for card in cards for vid, _ in variants(card)]
    absent = [vid for vid in ids if vid not in rows]
    if absent:
        raise ValueError(f"{len(absent)} manifest variants have no development row")
    earlier = october_pvalues(october_path)
    if ledger.family_of(plan_hashes_path) == 2:
        earlier = {**earlier, **step5_pvalues(STEP5_ROWS)}
    pvalues = [rows[v]["p"] if rows[v]["state"] == "ok" else 1.0 for v in ids]
    q = bh_fdr(pvalues + list(earlier.values()))
    series = {v: rows[v]["monthly"] for v in ids if rows[v]["state"] == "ok"}
    used = {v: rows[v]["p"] for v in series if "p_registered" in rows[v]}
    check = reality_check(series, draws=draws or DRAWS, used_p=used)
    result = {"freeze_id": frozen["freeze_id"], "family_size": len(q), "reality_check_covers": len(ids),
              "variants": {v: {"p": pvalues[i], "bh_q": q[i],
                               "reality_check_p": check.get(v, 1.0),
                               "passes": rows[v]["state"] == "ok" and q[i] <= Q_MAX
                                         and check.get(v, 1.0) <= 0.05}
                           for i, v in enumerate(ids)}}
    if not no_write:
        ledger.store_correction(result, ledger_path=ledger_path)
    return result
