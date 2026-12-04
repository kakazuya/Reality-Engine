"""T-211: the truth snapshot build refuses to run on a machine without its raw inputs."""
from reality_engine.scripts.build_truth_snapshot import RAW_REQUIRED, missing_raw_inputs


def test_all_missing_on_empty_tree(tmp_path):
    expected = sum(len(p) for p in RAW_REQUIRED.values())
    assert len(missing_raw_inputs(tmp_path)) == expected


def test_complete_tree_passes(tmp_path):
    for folder in ("masters", "nse_corpact_sme", "bse_corpact"):
        (tmp_path / folder).mkdir()
    for name in ("masters/bse_scrips_2026-12-01.json", "masters/nse_EQUITY_L.csv", "masters/nse_SME_EQUITY_L.csv",
                 "nse_corpact_sme/a.json", "bse_corpact/b.json"):
        (tmp_path / name).write_text("[]")
    assert missing_raw_inputs(tmp_path) == []


def test_one_folder_empty(tmp_path):
    for folder in ("masters", "nse_corpact_sme", "bse_corpact"):
        (tmp_path / folder).mkdir()
    for name in ("masters/bse_scrips_x.json", "masters/nse_EQUITY_L.csv", "masters/nse_SME_EQUITY_L.csv",
                 "nse_corpact_sme/a.json"):
        (tmp_path / name).write_text("[]")
    assert missing_raw_inputs(tmp_path) == ["bse_corpact/*.json"]
