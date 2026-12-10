"""Colab notebook helper tests (T-312).

Loads each notebook JSON, extracts the marked helper blocks, and execs
only those blocks (no network, no ``google.colab`` imports at test time):

- the drive-folder resolver present in all three notebooks: MyDrive when
  present, the shared-folder shortcut path when only it exists, the
  REALITY_COLAB_DIR / REALITY_COLAB_DRIVE_ROOT env overrides when set,
  and FileNotFoundError listing the tried paths when none exist;
- stage 0 of ``forecaster_gpu.ipynb``: all-NaN W7 placeholder columns are
  dropped before the merge, real W7 values survive the merge, and a
  placeholder holding data raises instead of being overwritten.

REALITY_DATA_ROOT must be empty (run from a worktree).
"""
import json
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
NOTEBOOKS = [
    REPO / "colab" / "forecaster_gpu.ipynb",
    REPO / "colab" / "ar_2010_2020_text.ipynb",
    REPO / "colab" / "ar_2010_2020_ocr.ipynb",
]
FORECASTER = REPO / "colab" / "forecaster_gpu.ipynb"

RESOLVER_START = "# --- COLAB DRIVE RESOLVER (T-312): start ---"
RESOLVER_END = "# --- COLAB DRIVE RESOLVER (T-312): end ---"
STAGE0_START = "# --- STAGE0 W7 PLACEHOLDER DROP (T-312): start ---"
STAGE0_END = "# --- STAGE0 W7 PLACEHOLDER DROP (T-312): end ---"

W7_COLS = ["raw_material_to_rev", "inventory_to_rev", "capacity_utilisation_pct",
           "capacity_yoy_pct", "volume_yoy_pct", "order_book_to_rev"]


def notebook_sources(path):
    nb = json.loads(path.read_text(encoding="utf-8"))
    return ["".join(cell.get("source", [])) for cell in nb["cells"]]


def extract_block(sources, start, end):
    for src in sources:
        if start in src and end in src:
            block = src[src.index(start):src.index(end) + len(end)]
            assert "google.colab" not in block
            return block
    raise AssertionError(f"marked block {start!r}..{end!r} not found in notebook")


def load_resolver(path):
    sources = notebook_sources(path)
    namespace = {}
    exec(extract_block(sources, RESOLVER_START, RESOLVER_END), namespace)
    return namespace["resolve_colab_dir"]


def load_stage0_helper():
    sources = notebook_sources(FORECASTER)
    namespace = {"pd": pd}
    exec(extract_block(sources, STAGE0_START, STAGE0_END), namespace)
    return namespace["drop_w7_placeholders"]


def tiny_frames(placeholders):
    """placeholders: subset of W7_COLS present in the panel as all-NaN."""
    panel = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-01", "2026-01-01"]),
        "entity_id": ["AAA", "BBB"],
        "rev": [100.0, 200.0],
    })
    for col in placeholders:
        panel[col] = float("nan")
    w7 = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-01", "2026-01-01"]),
        "entity_id": ["AAA", "BBB"],
        **{col: [1.0, 2.0] for col in W7_COLS},
    })
    return panel, w7


# --- resolver: static shape across all three notebooks -----------------------

def test_all_notebooks_are_valid_json_with_resolver():
    for path in NOTEBOOKS:
        sources = notebook_sources(path)  # raises if the JSON is invalid
        joined = "\n".join(sources)
        assert "def resolve_colab_dir(" in joined, path
        assert "/content/drive/.shortcut-targets-by-id/" in joined, path
        assert "resolve_colab_dir()" in joined, path  # actually called
        # No hard-coded MyDrive colab path outside the resolver candidates.
        for src in sources:
            for line in src.splitlines():
                if "/content/drive/MyDrive/InfoDiffusion_archive/colab" in line:
                    assert "MYDRIVE_COLAB = " in line, (path, line)


# --- resolver: behaviour -----------------------------------------------------

@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_resolver_picks_mydrive_when_present(path, tmp_path):
    resolve = load_resolver(path)
    mydrive, shortcut = tmp_path / "mydrive_colab", tmp_path / "shortcut_colab"
    mydrive.mkdir(); shortcut.mkdir()
    assert resolve(environ={}, candidates=[mydrive, shortcut]) == mydrive


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_resolver_picks_shortcut_when_only_it_exists(path, tmp_path):
    resolve = load_resolver(path)
    mydrive, shortcut = tmp_path / "mydrive_colab", tmp_path / "shortcut_colab"
    shortcut.mkdir()
    assert resolve(environ={}, candidates=[mydrive, shortcut]) == shortcut


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_resolver_honours_colab_dir_env_override(path, tmp_path):
    resolve = load_resolver(path)
    direct = tmp_path / "elsewhere" / "colab"
    mydrive = tmp_path / "mydrive_colab"; mydrive.mkdir()
    got = resolve(environ={"REALITY_COLAB_DIR": str(direct)},
                  candidates=[mydrive])
    assert got == direct


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_resolver_honours_drive_root_env_override(path, tmp_path):
    resolve = load_resolver(path)
    root = tmp_path / "drive_root"
    got = resolve(environ={"REALITY_COLAB_DRIVE_ROOT": str(root)},
                  candidates=[tmp_path / "missing"])
    assert got == root / "InfoDiffusion_archive/colab"


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_resolver_raises_listing_tried_paths_when_none_exist(path, tmp_path):
    resolve = load_resolver(path)
    a, b = tmp_path / "a_colab", tmp_path / "b_colab"
    with pytest.raises(FileNotFoundError) as excinfo:
        resolve(environ={}, candidates=[a, b])
    assert str(a) in str(excinfo.value)
    assert str(b) in str(excinfo.value)


# --- stage 0 placeholder drop --------------------------------------------------

def test_stage0_drops_all_nan_placeholders_and_keeps_real_w7_values():
    drop = load_stage0_helper()
    panel, w7 = tiny_frames(placeholders=W7_COLS)
    w7_cols = [c for c in w7.columns if c not in ("date", "entity_id")]
    panel, dropped = drop(panel, w7_cols)
    assert dropped == W7_COLS
    assert all(c not in panel.columns for c in W7_COLS)
    merged = panel.merge(w7, on=["date", "entity_id"], how="left")
    assert not [c for c in merged.columns if c.endswith(("_x", "_y"))]
    assert all(list(merged.columns).count(c) == 1 for c in W7_COLS)
    assert merged.loc[merged["entity_id"] == "AAA", "order_book_to_rev"].iloc[0] == 1.0


def test_stage0_without_placeholders_keeps_panel_and_merges():
    drop = load_stage0_helper()
    panel, w7 = tiny_frames(placeholders=[])
    panel_before = panel.copy()
    w7_cols = [c for c in w7.columns if c not in ("date", "entity_id")]
    panel, dropped = drop(panel, w7_cols)
    assert dropped == []
    pd.testing.assert_frame_equal(panel, panel_before)
    merged = panel.merge(w7, on=["date", "entity_id"], how="left")
    assert merged.loc[merged["entity_id"] == "BBB", "volume_yoy_pct"].iloc[0] == 2.0


def test_stage0_raises_when_placeholder_holds_data():
    drop = load_stage0_helper()
    panel, w7 = tiny_frames(placeholders=["order_book_to_rev"])
    panel.loc[0, "order_book_to_rev"] = 9.0  # real data: never overwrite
    w7_cols = [c for c in w7.columns if c not in ("date", "entity_id")]
    with pytest.raises(ValueError, match="order_book_to_rev"):
        drop(panel, w7_cols)
    # Panel left untouched on the error path.
    assert panel.loc[0, "order_book_to_rev"] == 9.0


def test_stage0_cell_wires_the_drop_before_the_merge():
    joined = "\n".join(notebook_sources(FORECASTER))
    drop_at = joined.index("drop_w7_placeholders(panel, w7_cols)")
    merge_at = joined.index('panel.merge(w7, on=["date", "entity_id"], how="left")')
    assert drop_at < merge_at
    assert "_x" in joined and "_y" in joined  # suffix-clash assert present
    assert "911be8e344714c48e009d8a0954c53b2f4cdeaf1" in joined  # pin unchanged
