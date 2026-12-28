"""Policy Edge Step 1 prototype (side-folder only, zero production DB writes).

Modules
-------
segment_clean   Four deterministic filters over presentation segment/product/geography/plant facts.
profile_builder Bounded point-in-time company profiles written to a guarded side SQLite DB.
blind_eval      Freeze the 10 blind policies (P01-P10) and score frozen predictions.

All production databases are opened read-only through
``reality_engine.db.readonly.connect_ro``.  Every output path must pass
:func:`guard_output_path` so nothing can be written under production data
directories or to production database filenames.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# Production data directories (both the canonical downloads root and this repo's data dir).
PROD_DATA_DIRS = (
    Path(r"C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data"),
    REPO_ROOT / "reality_engine" / "data",
)

# The deck trial store is a read-only input for this prototype.
DECK_STORE_DIR = Path(r"D:/RealityEngine/experiments/deck_trial_20261222/store")

DEFAULT_SIDE_DIR = Path(r"D:/RealityEngine/experiments/policy_edge_20261223")
DEFAULT_DECKS_DB = DECK_STORE_DIR / "decks.db"
DEFAULT_EI_DB = PROD_DATA_DIRS[0] / "equity_intelligence.db"
DEFAULT_AR_FACTS_DB = PROD_DATA_DIRS[0] / "ar_facts.db"
DEFAULT_ANN_DB = PROD_DATA_DIRS[0] / "bse_announcements.db"

# Production database base filenames (also refuses their -wal/-shm/-journal siblings).
PROD_DB_FILENAMES = frozenset(
    {
        "equity_intelligence.db",
        "ar_facts.db",
        "deck_figures.db",
        "concall_facts.db",
        "results_xbrl.db",
        "results_notes.db",
        "bse_announcements.db",
        "decks.db",
        "chunks_v2.db",
        "chunks_v3.db",
        "truth.duckdb",
    }
)

# Sealed exam paths that must never be touched or used as output paths.
SEALED_DIR_MARKERS = ("deck_dev60_20261223",)

READONLY_OUTPUT_DIRS = tuple(PROD_DATA_DIRS) + (DECK_STORE_DIR,)


def _resolved(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser().resolve()


def guard_output_path(path: str | os.PathLike[str]) -> Path:
    """Resolve *path* and refuse production or sealed locations.

    Raises ``ValueError`` if the resolved path:
      * sits under any production ``reality_engine/data`` directory,
      * sits under the read-only deck-trial store directory,
      * has a production database filename (including ``-wal``/``-shm``/``-journal``),
      * or contains any sealed exam directory marker (e.g. ``deck_dev60_20261223``).
    """

    p = _resolved(path)
    lower_parts = [part.lower() for part in p.parts]

    # Refuse any path whose components include reality_engine/data (covers relative repo paths).
    for i in range(len(lower_parts) - 1):
        if lower_parts[i] == "reality_engine" and lower_parts[i + 1] == "data":
            raise ValueError(f"refusing output path under reality_engine/data: {p}")

    for protected in READONLY_OUTPUT_DIRS:
        protected = protected.expanduser().resolve()
        if p == protected or p.is_relative_to(protected):
            raise ValueError(f"refusing output path under read-only directory {protected}: {p}")

    name = p.name.lower()
    base_name = name
    for suffix in ("-wal", "-shm", "-journal"):
        if base_name.endswith(suffix):
            base_name = base_name[: -len(suffix)]
            break
    if base_name in PROD_DB_FILENAMES or name in PROD_DB_FILENAMES:
        raise ValueError(f"refusing production database filename: {p}")

    for marker in SEALED_DIR_MARKERS:
        if any(marker in part for part in lower_parts):
            raise ValueError(f"refusing sealed exam path: {p}")

    return p


def ensure_side_dir(path: str | os.PathLike[str] = DEFAULT_SIDE_DIR) -> Path:
    """Validate and create a side output directory (never a production directory)."""

    p = guard_output_path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


__all__ = [
    "REPO_ROOT",
    "PROD_DATA_DIRS",
    "DECK_STORE_DIR",
    "DEFAULT_SIDE_DIR",
    "DEFAULT_DECKS_DB",
    "DEFAULT_EI_DB",
    "DEFAULT_AR_FACTS_DB",
    "DEFAULT_ANN_DB",
    "PROD_DB_FILENAMES",
    "SEALED_DIR_MARKERS",
    "guard_output_path",
    "ensure_side_dir",
]
