"""Hermetic Step 5 harness tests: price breaks, pauses, splits, and ledger seals.

Zero historical returns or outcomes are computed here. All DuckDB and ledger
tests use synthetic in-memory/tmp fixtures only. One read-only parse test
verifies metadata on the real price_breaks.csv without querying any snapshot.
"""
from __future__ import annotations

import hashlib
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import numpy as np
import pandas as pd

from reality_engine.harness.adapter import Panel
from reality_engine.harness.data import (
    PriceBreaks,
    Snapshot,
    apply_price_breaks_frame,
    file_sha256,
    find_trading_pauses,
    has_trading_pause,
)
from reality_engine.harness.splits import (
    SplitSpec,
    _assign,
    validate_split_assignment,
)

REAL_PRICE_BREAKS_CSV = Path("D:/RealityEngine/experiments/price_breaks_20261225/price_breaks.csv")


def _write_breaks_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    cols = ["entity_id", "trade_date", "factor", "kind"]
    lines = [",".join(cols)]
    for row in rows:
        lines.append(",".join(str(row.get(c, "")) for c in cols))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_synthetic_snapshot(path: Path, px_rows: list[dict], index_dates: list[date],
                             *, include_optional: bool = True) -> Path:
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR, bse_code VARCHAR, bse_status VARCHAR, segment VARCHAR)")
        con.execute("CREATE TABLE index_tri(index_name VARCHAR, date DATE, tri DOUBLE, method VARCHAR)")
        con.execute("CREATE TABLE px_nse(date DATE, entity_id VARCHAR, isin VARCHAR, close DOUBLE)")
        con.execute("CREATE TABLE px_bse(date DATE, entity_id VARCHAR, isin VARCHAR, close DOUBLE)")
        con.execute("CREATE TABLE unexplained_jumps(entity_id VARCHAR, date DATE, clean_ratio DOUBLE)")
        if include_optional:
            con.execute("""CREATE TABLE px_daily(
                date DATE, entity_id VARCHAR, isin VARCHAR, exch VARCHAR, value_inr DOUBLE,
                close DOUBLE, adj_open DOUBLE, adj_high DOUBLE, adj_low DOUBLE, adj_close DOUBLE,
                adj_volume DOUBLE, deliverable_qty DOUBLE, delivery_pct DOUBLE,
                cum_div_factor DOUBLE, cum_price_factor DOUBLE, tr_close DOUBLE, segment VARCHAR
            )""")
        else:
            con.execute("""CREATE TABLE px_daily(
                date DATE, entity_id VARCHAR, isin VARCHAR, exch VARCHAR, value_inr DOUBLE,
                close DOUBLE, adj_open DOUBLE, adj_close DOUBLE,
                cum_div_factor DOUBLE, tr_close DOUBLE
            )""")

        seen_isins = set()
        for r in px_rows:
            isin = r["isin"]
            if isin not in seen_isins:
                seen_isins.add(isin)
                con.execute(
                    "INSERT INTO security_master VALUES (?, ?, '500001', 'Active', 'EQ')",
                    [isin, r["entity_id"]],
                )
            if include_optional:
                con.execute(
                    "INSERT INTO px_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        r["date"], r["entity_id"], isin, r.get("exch", "NSE"),
                        r.get("value_inr", 10_000_000.0), r["raw_close"],
                        r["adj_open"], r.get("adj_high", r["adj_open"] + 1.0),
                        r.get("adj_low", r["adj_open"] - 1.0), r["adj_close"],
                        r.get("adj_volume", 1000.0), r.get("deliverable_qty", 500.0),
                        r.get("delivery_pct", 50.0), r.get("cum_div_factor", 1.0),
                        r.get("cum_price_factor", 1.0), r["tr_close"], r.get("segment", "EQ"),
                    ],
                )
            else:
                con.execute(
                    "INSERT INTO px_daily VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [
                        r["date"], r["entity_id"], isin, r.get("exch", "NSE"),
                        r.get("value_inr", 10_000_000.0), r["raw_close"],
                        r["adj_open"], r["adj_close"],
                        r.get("cum_div_factor", 1.0), r["tr_close"],
                    ],
                )
            con.execute(
                "INSERT INTO px_nse VALUES (?, ?, ?, ?)",
                [r["date"], r["entity_id"], isin, r["raw_close"]],
            )
        for d in index_dates:
            con.execute("INSERT INTO index_tri VALUES ('NIFTY 50', ?, 100.0, 'synthetic')", [d])
    finally:
        con.close()
    return path


class SnapshotAndShaTests(unittest.TestCase):
    def test_explicit_non_october_snapshot_and_missing_files_raise(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap_path = root / "truth_2026-12-25.duckdb"
            _make_synthetic_snapshot(snap_path, [], [date(2024, 1, 2)])
            breaks_path = _write_breaks_csv(
                root / "price_breaks.csv",
                [{"entity_id": "INE001A", "trade_date": "2024-06-01", "factor": "0.5", "kind": "restructure"}],
            )
            expected_sha = hashlib.sha256(breaks_path.read_bytes()).hexdigest()
            self.assertEqual(file_sha256(breaks_path), expected_sha)

            with Snapshot(path=snap_path, price_breaks_path=breaks_path) as snap:
                self.assertEqual(snap.path, snap_path.resolve())
                self.assertEqual(snap.price_breaks_sha256, expected_sha)
                self.assertEqual(snap.price_breaks.row_count, 1)

            with self.assertRaises((FileNotFoundError, ValueError)):
                Snapshot(path=root / "does_not_exist.duckdb")

            with self.assertRaises((FileNotFoundError, ValueError)):
                Snapshot(path=snap_path, price_breaks_path=root / "missing_breaks.csv")


class PriceBreakTests(unittest.TestCase):
    def test_single_demerger_adjusts_strictly_before_and_keeps_raw_and_volume(self):
        with TemporaryDirectory() as tmp:
            pb_path = _write_breaks_csv(
                Path(tmp) / "pb.csv",
                [{"entity_id": "INE100A", "trade_date": "2024-07-11", "factor": "0.5", "kind": "restructure"}],
            )
            pb = PriceBreaks.from_csv(pb_path)
            frame = pd.DataFrame([
                dict(entity_id="INE100A", date=date(2024, 7, 10),
                     adj_open=198.0, adj_high=202.0, adj_low=196.0, adj_close=200.0,
                     tr_open=198.0, tr_close=200.0, raw_close=200.0, adj_volume=1000.0, deliverable_qty=400.0),
                dict(entity_id="INE100A", date=date(2024, 7, 11),
                     adj_open=100.0, adj_high=102.0, adj_low=99.0, adj_close=100.0,
                     tr_open=100.0, tr_close=100.0, raw_close=100.0, adj_volume=1200.0, deliverable_qty=500.0),
            ])
            out = apply_price_breaks_frame(frame, pb)
            # Strictly before 2024-07-11 multiplied by 0.5
            for col, orig in [("adj_open", 198.0), ("adj_high", 202.0), ("adj_low", 196.0),
                              ("adj_close", 200.0), ("tr_open", 198.0), ("tr_close", 200.0)]:
                self.assertAlmostEqual(out.loc[0, col], orig * 0.5)
            # On/after 2024-07-11 unchanged
            self.assertAlmostEqual(out.loc[1, "adj_close"], 100.0)
            self.assertAlmostEqual(out.loc[1, "tr_close"], 100.0)
            # raw_close, adj_volume, deliverable_qty untouched
            self.assertAlmostEqual(out.loc[0, "raw_close"], 200.0)
            self.assertAlmostEqual(out.loc[0, "adj_volume"], 1000.0)
            self.assertAlmostEqual(out.loc[0, "deliverable_qty"], 400.0)
            # Return across demerger date is continuous (~0%)
            ret = out.loc[1, "tr_close"] / out.loc[0, "tr_close"] - 1.0
            self.assertAlmostEqual(ret, 0.0)

    def test_raymond_two_demergers_compound_correctly(self):
        with TemporaryDirectory() as tmp:
            pb_path = _write_breaks_csv(
                Path(tmp) / "pb.csv",
                [
                    {"entity_id": "INE301A", "trade_date": "2024-07-11", "factor": "0.60391", "kind": "restructure"},
                    {"entity_id": "INE301A", "trade_date": "2025-05-14", "factor": "0.335613", "kind": "restructure"},
                ],
            )
            pb = PriceBreaks.from_csv(pb_path)
            self.assertAlmostEqual(pb.multiplier("INE301A", date(2024, 7, 10)), 0.60391 * 0.335613)
            self.assertAlmostEqual(pb.multiplier("INE301A", date(2024, 7, 11)), 0.335613)
            self.assertAlmostEqual(pb.multiplier("INE301A", date(2025, 5, 13)), 0.335613)
            self.assertAlmostEqual(pb.multiplier("INE301A", date(2025, 5, 14)), 1.0)
            self.assertAlmostEqual(pb.multiplier("INE999Z", date(2020, 1, 1)), 1.0)

    def test_break_rows_empty_and_numeric_factor_and_panel_exclusion(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pb_path = _write_breaks_csv(
                root / "pb.csv",
                [
                    {"entity_id": "INE748C", "trade_date": "2021-10-22", "factor": "", "kind": "break"},
                    {"entity_id": "INE899L", "trade_date": "2024-05-27", "factor": "3.5", "kind": "break"},
                ],
            )
            pb = PriceBreaks.from_csv(pb_path)
            # Break factor is NEVER applied
            self.assertAlmostEqual(pb.multiplier("INE748C", date(2021, 10, 21)), 1.0)
            self.assertAlmostEqual(pb.multiplier("INE899L", date(2024, 5, 24)), 1.0)

            self.assertTrue(pb.has_break("INE748C", date(2021, 10, 21), date(2021, 10, 22)))
            self.assertFalse(pb.has_break("INE748C", date(2021, 10, 1), date(2021, 10, 21)))
            self.assertFalse(pb.has_break("INE748C", date(2021, 10, 22), date(2021, 11, 1)))
            self.assertTrue(pb.has_break("INE748C", date(2021, 10, 22), date(2021, 11, 1), include_start=True))

            # Verify invalid non-break factor raises
            bad_path = _write_breaks_csv(
                root / "bad.csv",
                [{"entity_id": "INE001A", "trade_date": "2024-01-01", "factor": "0", "kind": "rights"}],
            )
            with self.assertRaises(ValueError):
                PriceBreaks.from_csv(bad_path)

            # End-to-end Panel check with synthetic DuckDB
            dates = [
                date(2021, 10, 20), date(2021, 10, 21), date(2021, 10, 22), date(2021, 10, 25),
                date(2024, 5, 24), date(2024, 5, 27), date(2024, 5, 28),
            ]
            px_rows = [
                dict(date=d, entity_id="INE748C", isin="INE748C01038", raw_close=10.0, adj_open=10.0, adj_close=10.0, tr_close=10.0)
                for d in dates[:4]
            ] + [
                dict(date=d, entity_id="INE899L", isin="INE899L01030", raw_close=20.0, adj_open=20.0, adj_close=20.0, tr_close=20.0)
                for d in dates[4:]
            ]
            snap_path = _make_synthetic_snapshot(root / "snap.duckdb", px_rows, dates)
            with Snapshot(path=snap_path, price_breaks_path=pb_path) as snap:
                panel = Panel(snap.connection, price_breaks=snap.price_breaks)
                self.assertEqual(panel.audit["price_breaks_sha256"], snap.price_breaks_sha256)
                self.assertEqual(panel.audit["price_breaks_rows"], 2)
                self.assertEqual(panel.audit["max_pause_days"], 30)
                self.assertEqual(panel.audit["end_date"], "2025-12-31")
                self.assertEqual(panel.lookback_exclusion("INE748C", date(2021, 10, 20), date(2021, 10, 25)), "price_break")
                self.assertIsNone(panel.lookback_exclusion("INE748C", date(2021, 10, 20), date(2021, 10, 21)))
                self.assertIsNone(panel.lookback_exclusion("INE748C", date(2021, 10, 22), date(2021, 10, 25)))
                self.assertEqual(panel.lookback_exclusion("INE899L", date(2024, 5, 24), date(2024, 5, 28)), "price_break")
                # Numeric break factor must NOT have scaled 2024-05-24 price
                i = int(np.searchsorted(panel.days, np.datetime64("2024-05-24")))
                self.assertAlmostEqual(panel.close[i, panel.col["INE899L"]], 20.0)

    def test_trading_pause_strictly_gt_30_days(self):
        # 30-day gap is NOT a pause; 31-day gap IS a pause
        dates_30 = [date(2024, 1, 1), date(2024, 1, 31)]
        dates_31 = [date(2024, 1, 1), date(2024, 2, 1)]
        self.assertEqual(find_trading_pauses(dates_30, max_gap_days=30), [])
        pauses_31 = find_trading_pauses(dates_31, max_gap_days=30)
        self.assertEqual(pauses_31, [(date(2024, 1, 1), date(2024, 2, 1))])
        self.assertTrue(has_trading_pause(pauses_31, date(2024, 1, 1), date(2024, 2, 1)))
        self.assertTrue(has_trading_pause(pauses_31, date(2023, 12, 20), date(2024, 2, 10)))
        self.assertFalse(has_trading_pause(pauses_31, date(2024, 1, 10), date(2024, 1, 20)))
        self.assertFalse(has_trading_pause(pauses_31, date(2023, 12, 20), date(2024, 1, 1)))
        self.assertFalse(has_trading_pause(pauses_31, date(2024, 2, 1), date(2024, 2, 15)))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx_dates = [date(2024, 1, 1), date(2024, 1, 31), date(2024, 2, 1), date(2024, 2, 2)]
            px_rows = [
                dict(date=date(2024, 1, 1), entity_id="PAUSE30", isin="INE030A01010", raw_close=10.0, adj_open=10.0, adj_close=10.0, tr_close=10.0),
                dict(date=date(2024, 1, 31), entity_id="PAUSE30", isin="INE030A01010", raw_close=10.0, adj_open=10.0, adj_close=10.0, tr_close=10.0),
                dict(date=date(2024, 1, 1), entity_id="PAUSE31", isin="INE031A01010", raw_close=10.0, adj_open=10.0, adj_close=10.0, tr_close=10.0),
                dict(date=date(2024, 2, 1), entity_id="PAUSE31", isin="INE031A01010", raw_close=10.0, adj_open=10.0, adj_close=10.0, tr_close=10.0),
            ]
            snap_path = _make_synthetic_snapshot(root / "snap.duckdb", px_rows, idx_dates, include_optional=False)
            with Snapshot(path=snap_path) as snap:
                panel = Panel(snap.connection, max_pause_days=30)
                self.assertIsNone(panel.lookback_exclusion("PAUSE30", date(2024, 1, 1), date(2024, 1, 31)))
                self.assertEqual(panel.lookback_exclusion("PAUSE31", date(2024, 1, 1), date(2024, 2, 1)), "trading_pause_gt30d")

    def test_panel_weekly_avg5_is_strictly_lagged(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx_dates = [
                date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3),
                date(2024, 1, 4), date(2024, 1, 5), date(2024, 1, 8),
            ]
            px_rows = [
                dict(date=d, entity_id="LIQ", isin="INE050A01010",
                     value_inr=float((i + 1) * 100), raw_close=50.0, adj_open=50.0, adj_close=50.0, tr_close=50.0)
                for i, d in enumerate(idx_dates)
            ]
            snap_path = _make_synthetic_snapshot(root / "snap.duckdb", px_rows, idx_dates)
            with Snapshot(path=snap_path) as snap:
                panel = Panel(snap.connection)
                col = panel.col["LIQ"]
                # First 5 sessions (indices 0..4) have NaN lagged 5-day mean
                self.assertTrue(np.isnan(panel.weekly_avg5[4, col]))
                # Index 5 uses sessions 0..4 only: mean(100, 200, 300, 400, 500) = 300.0
                self.assertAlmostEqual(panel.weekly_avg5[5, col], 300.0)

    def test_real_price_breaks_csv_metadata_parse_only(self):
        self.assertTrue(REAL_PRICE_BREAKS_CSV.is_file(), f"Missing {REAL_PRICE_BREAKS_CSV}")
        pb = PriceBreaks.from_csv(REAL_PRICE_BREAKS_CSV)
        self.assertEqual(pb.row_count, 474)
        self.assertEqual(pb.break_row_count, 7)
        self.assertEqual(pb.factor_row_count, 467)
        self.assertEqual(len(pb.factors["INE301A"]), 2)
        self.assertAlmostEqual(pb.multiplier("INE301A", date(2024, 7, 10)), 0.60391 * 0.335613, places=9)
        self.assertAlmostEqual(pb.multiplier("INE301A", date(2024, 7, 11)), 0.335613, places=9)
        self.assertAlmostEqual(pb.multiplier("INE301A", date(2025, 5, 14)), 1.0, places=9)
        self.assertTrue(pb.has_break("INE748C", date(2021, 10, 21), date(2021, 10, 22)))


class SplitValidationTests(unittest.TestCase):
    def _specs(self):
        return [
            SplitSpec("fit", date(2019, 1, 1), date(2022, 12, 31)),
            SplitSpec("tune", date(2023, 1, 1), date(2024, 12, 31)),
            SplitSpec("final_test_2026", date(2025, 1, 1), date(2025, 12, 31)),
        ]

    def _events(self):
        return [
            dict(row_id="r1", forecast_date=date(2021, 5, 1), entry_date=date(2021, 5, 3), exit_date=date(2021, 6, 3)),
            dict(row_id="r2", forecast_date=date(2022, 12, 15), entry_date=date(2022, 12, 16), exit_date=date(2023, 1, 15)),  # boundary cross
            dict(row_id="r3", forecast_date=date(2023, 2, 1), entry_date=date(2023, 2, 2), exit_date=date(2023, 3, 2)),
            dict(row_id="r4", forecast_date=date(2025, 2, 1), entry_date=date(2025, 2, 3), exit_date=date(2025, 3, 3)),
        ]

    def test_valid_non_overlapping_splits_and_boundary_exclusion(self):
        assigned = _assign(self._events(), self._specs())
        audit = assigned["audit"]
        self.assertTrue(audit["checks_passed"])
        self.assertEqual(audit["rows_per_period"], {"fit": 1, "tune": 1, "final_test_2026": 1})
        self.assertEqual(audit["excluded_boundary_crossing"], 1)
        self.assertEqual(audit["shared_outcome_days"], 0)
        self.assertEqual(audit["shared_forecast_rows"], 0)
        self.assertLess(audit["latest_fit_outcome"], audit["first_tune_forecast"])
        self.assertLess(audit["latest_train_outcome"], audit["first_test_forecast"])

    def test_shared_outcome_day_raises(self):
        assigned = _assign(self._events(), self._specs())
        assigned["splits"]["fit"].append(
            dict(row_id="bad_day", forecast_date=date(2022, 12, 1), entry_date=date(2022, 12, 2), exit_date=date(2023, 2, 10))
        )
        with self.assertRaises(ValueError):
            validate_split_assignment(assigned)

    def test_shared_row_id_raises(self):
        assigned = _assign(self._events(), self._specs())
        assigned["splits"]["tune"].append(
            dict(row_id="r1", forecast_date=date(2023, 4, 1), entry_date=date(2023, 4, 3), exit_date=date(2023, 5, 3))
        )
        with self.assertRaises(ValueError):
            validate_split_assignment(assigned)

    def test_boundary_crossing_inside_assigned_split_raises(self):
        assigned = _assign(self._events(), self._specs())
        assigned["splits"]["tune"].append(
            dict(row_id="cross", forecast_date=date(2024, 12, 20), entry_date=date(2024, 12, 23), exit_date=date(2025, 1, 10))
        )
        with self.assertRaises(ValueError):
            validate_split_assignment(assigned)

    def test_latest_train_outcome_ge_first_test_forecast_raises(self):
        assigned = _assign(self._events(), self._specs())
        assigned["splits"]["tune"].append(
            dict(row_id="late_train", forecast_date=date(2024, 11, 1), entry_date=date(2024, 11, 4), exit_date=date(2024, 12, 31))
        )
        assigned["splits"]["final_test_2026"][0]["forecast_date"] = date(2024, 12, 31)
        with self.assertRaises(ValueError):
            validate_split_assignment(assigned)


if __name__ == "__main__":
    unittest.main()
