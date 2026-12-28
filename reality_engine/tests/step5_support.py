"""Shared made-up plans, ledger and rows for the Step 5 tests."""
from __future__ import annotations

from datetime import date, timedelta
import json

import duckdb
import pytest

from reality_engine.harness import ledger, multiple, step5
from reality_engine.harness.data import file_sha256
from reality_engine.harness.inference import derive

CARDS = ("H03", "H04", "H05", "H07")


def weekdays(start, end):
    return [start + timedelta(i) for i in range((end - start).days + 1)
            if (start + timedelta(i)).weekday() < 5]


def write_inputs(folder, *, development=None, full=None, data_end="2026-12-24"):
    """``inputs.json`` naming two files (dummies unless given) and a price-break CSV."""
    csv_path = folder / "pb.csv"
    if not csv_path.exists():
        csv_path.write_text("entity_id,trade_date,factor,kind\n")
    for name, path in (("development", development), ("full", full)):
        if path is None:
            (folder / f"{name}.bin").write_bytes(name.encode())
    development = development or folder / "development.bin"
    full = full or folder / "full.bin"
    inputs = folder / "inputs.json"
    inputs.write_text(json.dumps({
        "development": {"path": str(development), "sha256": file_sha256(development)},
        "full": {"path": str(full), "sha256": file_sha256(full)},
        "price_breaks": {"path": str(csv_path), "sha256": file_sha256(csv_path)},
        "data_end": data_end}))
    return inputs


class Cards:
    def __init__(self, folder, monkeypatch):
        self.folder, self.shas, self.monkeypatch = folder, {}, monkeypatch
        self.hashes = folder / "PLAN_HASHES.json"
        self.ledger = folder / "ledger.duckdb"
        for card in ("SHARED", *CARDS):
            self.review(card, f"plan {card}")
        self.inputs = write_inputs(folder)
        self.october = folder / "october.json"
        old = folder / "old.duckdb"
        with duckdb.connect(str(old)) as con:
            con.execute("CREATE TABLE variants(row_id VARCHAR, p DOUBLE)")
            con.execute("INSERT INTO variants VALUES ('r1',0.004),('r2',0.5),('r3',0.9),('x',0.001)")
        self.earlier(["r1", "r2", "r3"])

    def review(self, card, text, reviewer="other-model"):
        plan = self.folder / f"{card}.md"
        plan.write_text(text, encoding="utf-8")
        self.shas[card] = ledger.plan_file_sha256(plan)
        entries = json.loads(self.hashes.read_text())["plans"] if self.hashes.exists() else []
        entries = [e for e in entries if e["card"] != card]
        entries.append({"card": card, "file": plan.name, "sha256": self.shas[card],
                        "reviewer": reviewer, "date": "2026-12-26"})
        self.hashes.write_text(json.dumps({"plans": entries}), encoding="utf-8")

    def earlier(self, ids):
        old = self.folder / "old.duckdb"
        self.october.write_text(json.dumps({"ledger": str(old), "ledger_sha256": file_sha256(old),
                                            "row_ids": ids}))
        self.monkeypatch.setattr(multiple, "OCTOBER_SHA256", ledger.plan_file_sha256(self.october))

    @property
    def sealed(self):
        return dict(ledger_path=self.ledger, plan_hashes_path=self.hashes, inputs_path=self.inputs,
                    october_path=self.october)

    def freeze(self):
        if not ledger._read(self.ledger, "SELECT 1 FROM step5_freeze"):
            ledger.freeze(**self.sealed)

    def write(self, rows, card="H05", split="fit", **kw):
        self.freeze()
        if split == "final_test_2026":
            return ledger.append_variants(rows, card_id=card, split=split, **self.sealed, **kw)
        # One development split alone, to set a state up; the runner writes all three together.
        frozen = ledger.verify_freeze(**self.sealed)
        ledger._write(card, {split: ledger._checked(card, split, rows)}, None, frozen["freeze_id"], self.ledger)
        return frozen["freeze_id"]

    def complete(self, tune=lambda i: i / 1000):
        for card in CARDS:
            for split in ledger.DEV_SPLITS:
                self.write(grid(card, split, tune if split == "tune" else lambda i: 0.01), card, split)

    def correct(self):
        return multiple.run_correction(**self.sealed)

    def reserve(self, card="H05"):
        return ledger.reserve_final_test(card, **self.sealed)


@pytest.fixture
def cards(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "code_state", lambda *a: "commit-1")
    monkeypatch.setattr(multiple, "EARLIER_ROWS", 3)
    monkeypatch.setattr(multiple, "DRAWS", 19)
    return Cards(tmp_path, monkeypatch)


def row(card, variant_id, split="fit", value=0.01, n=40):
    settings = step5.variant_settings(card, variant_id)
    months = ledger._split_months(card, settings, split, date(2026, 12, 24))
    monthly = {m: [value + (0.005 if i % 2 else -0.005), 20] for i, m in enumerate(months)}
    return {"variant_id": variant_id, "params": settings, "n_events": n,
            "exit_status": {"scheduled": n}, "monthly": monthly, **derive(split, monthly, n),
            "mean_net_excess": value, "median_net_excess": value, "mean_net_excess_second": value,
            "mean_net_excess_lower_circuit": value, "mean_monthly_excess_second": value,
            "locked_exit_days": 0, "per_year": {}, "regimes": {}, "non_overlapping": None,
            **({"placebo_p": 0.01, "placebo_mean": 0.0, "placebo_observed": value, "placebo_unmatched": 0,
                "placebo_short": 0.0, "gates": {"placebo": "pass"}, "book": None}
               if split == "dev_2021_2025" else {})}


def grid(card, split="fit", value=lambda i: 0.01):
    return [row(card, vid, split, value(i)) for i, (vid, _) in enumerate(step5.variants(card))]
