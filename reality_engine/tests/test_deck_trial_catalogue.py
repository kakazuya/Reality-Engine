"""Tests for the trial-read catalogue and cross-list group comparison."""

import csv
import json

from reality_engine.scripts import deck_catalogue as C
from reality_engine.scripts import deck_trial_catalogue as T


def _deck(isin="INE1", symbol="AAA", scrip="500001", exchange="BSE",
          date="2025-01-10T10:00:00", title="Investor Presentation", sha="s1"):
    return {"key": exchange + ":" + sha, "exchange": exchange, "source_id": sha,
            "symbol": symbol, "scrip": scrip if exchange == "BSE" else None,
            "isin": isin, "isin_source": None,
            "company": "Announcement under Regulation 30 (LODR)-Investor Presentation",
            "known_at": date, "title": title, "url": None, "sha256": sha,
            "drive": "x.pdf", "size": 1000, "filings": []}


def _company(isin, sym, code, name, sector):
    return {"isin": isin, "nse_symbol": sym, "bse_code": code,
            "company_name": name, "sector": sector, "industry": ""}


def test_stabilize_group_ids_keeps_existing_ids_and_numbers_trial_only_groups():
    rows = [
        {"sha256": "e1", "group": "G000004", "_side": "existing"},
        {"sha256": "t1", "group": "G000004", "_side": "trial"},
        {"sha256": "e2", "group": "G000001", "_side": "existing"},
        {"sha256": "t2", "group": "G000900", "_side": "trial"},
        {"sha256": "t3", "group": "G000900", "_side": "trial"},
    ]
    existing_groups = {"e1": "G000004", "e2": "G000001"}
    T.stabilize_group_ids(rows, existing_groups)
    bysha = {r["sha256"]: r for r in rows}
    assert bysha["e1"]["group"] == bysha["t1"]["group"] == "G000004"
    assert bysha["e2"]["group"] == "G000001"
    assert bysha["t2"]["group"] == bysha["t3"]["group"] == "G000005"


def test_cross_groups_links_duplicates_and_revisions_across_sides_only():
    def row(sha, side, group, duplicate="no", replaces="", name="Alpha Ltd"):
        return {"sha256": sha, "_side": side, "group": group, "duplicate": duplicate,
                "replaces": replaces, "company_name": name, "known_at": "2025-01-10"}

    rows = [
        row("e1", "existing", "G1", "yes"),
        row("t1", "trial", "G1", "yes"),
        row("e2", "existing", "G2"),
        row("t2", "trial", "G3", replaces="e2"),
        row("t3", "trial", "G4", "yes", name="Beta Ltd"),
        row("t4", "trial", "G4", "yes", name="Beta Ltd"),
        row("e3", "existing", "G5", "yes", name="Gamma Ltd"),
        row("e4", "existing", "G5", "yes", name="Gamma Ltd"),
    ]
    comps = T.cross_groups(rows)
    sets = [{rows[i]["sha256"] for i in m} for m in comps]
    assert {"e1", "t1"} in sets and {"e2", "t2"} in sets
    assert len(comps) == 2
    assert not any({"t3", "t4"} <= s or {"e3", "e4"} <= s for s in sets)


def test_cli_writes_trial_catalogue_stable_groups_and_cross_groups(tmp_path):
    msi = {"built": "", "done_text": [], "decks": [
        _deck(sha="e1", date="2025-01-10T10:00:00", title="Investor Presentation of the Company")]}
    hp = {"built": "", "done_text": [], "decks": []}
    trial = [_deck(sha="t1", date="2025-01-11T10:00:00", title="Revised Investor Presentation of the Company"),
             _deck(sha="t2", isin="INE2", symbol="BBB", scrip="500002", date="2025-02-01T10:00:00",
                   title="Investor Presentation")]
    (tmp_path / "msi.json").write_text(json.dumps(msi), encoding="utf-8")
    (tmp_path / "hp.json").write_text(json.dumps(hp), encoding="utf-8")
    (tmp_path / "trial.json").write_text(json.dumps(trial), encoding="utf-8")
    companies = [_company("INE1", "AAA", "500001", "Alpha Ltd", "Tech"),
                 _company("INE2", "BBB", "500002", "Beta Ltd", "Auto")]
    with open(tmp_path / "companies.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"])
        w.writeheader()
        w.writerows(companies)
    with open(tmp_path / "existing.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["sha256", "group"])
        w.writeheader()
        w.writerow({"sha256": "e1", "group": "G000007"})
    out = tmp_path / "trial_catalogue.csv"
    cross = tmp_path / "cross_groups.csv"
    assert T.main([str(tmp_path / "trial.json"), str(tmp_path / "msi.json"), str(tmp_path / "hp.json"),
                   str(tmp_path / "companies.csv"), str(out), str(cross),
                   "--existing-csv", str(tmp_path / "existing.csv")]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8", newline="")))
    assert len(rows) == 2 and list(rows[0].keys()) == C.FIELDS
    bysha = {r["sha256"]: r for r in rows}
    assert bysha["t1"]["replaces"] == "e1"
    assert bysha["t1"]["group"] == "G000007" and bysha["t1"]["duplicate"] == "yes"
    assert bysha["t2"]["group"] == "G000008" and bysha["t2"]["duplicate"] == "no"
    cross_rows = list(csv.DictReader(cross.open(encoding="utf-8", newline="")))
    assert len(cross_rows) == 2
    assert all(r["cross_group"] == "XG001" and r["relations"] == "duplicate+revision" for r in cross_rows)
    assert {r["side"] for r in cross_rows} == {"existing", "trial"}
    assert "XG001" in (tmp_path / "cross_groups.md").read_text(encoding="utf-8")
