"""Red-first tests for reality_engine/scripts/results_calendar.py and its task template."""
from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reality_engine.research import first_release as fr
from reality_engine.scripts import results_calendar as rc
from reality_engine.scripts.board_meeting_isin import valid_isin

TASK_PS1 = ROOT / "reality_engine" / "scripts" / "install_results_calendar_task.ps1"


def _with_check_digit(body11: str) -> str:
    digits = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in body11)
    for d in range(10):
        cand = f"{body11}{d}"
        if valid_isin(cand):
            return cand
    raise AssertionError(f"Could not build valid ISIN for {body11}")


def _init_equity_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE board_meetings (
            symbol TEXT, isin TEXT, idx TEXT, meeting_date TEXT,
            purpose TEXT, description TEXT, intimated_at TEXT,
            industry TEXT, attachment TEXT, fetched_at TEXT,
            PRIMARY KEY (symbol, meeting_date, purpose, intimated_at)
        );
        CREATE TABLE master_companies (
            isin TEXT PRIMARY KEY, nse_symbol TEXT, bse_code TEXT, company_name TEXT
        );
        CREATE TABLE security_master (
            isin TEXT PRIMARY KEY, issuer TEXT, name TEXT,
            nse_symbol TEXT, bse_code TEXT, bse_symbol TEXT,
            nse_listing_date TEXT, first_trade TEXT, last_trade TEXT,
            last_seen_nse TEXT, last_seen_bse TEXT
        );
        CREATE TABLE symbol_isin_history (
            exchange TEXT, symbol TEXT, isin TEXT,
            first_date TEXT, last_date TEXT, n_days INTEGER
        );
        CREATE TABLE isin_rekey_log (
            db TEXT, table_name TEXT, symbol TEXT,
            old_isin TEXT, new_isin TEXT, n_rows INTEGER, ts TEXT
        );
        """
    )
    return con


def _init_xbrl_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE filings (
            file TEXT PRIMARY KEY, isin TEXT, symbol TEXT,
            period_end TEXT, board_meeting TEXT, broadcast_ts TEXT
        );
        CREATE TABLE filings_isin (
            file TEXT PRIMARY KEY, isin_filed TEXT, isin TEXT,
            method TEXT, same_issuer INTEGER, as_of TEXT, resolved_at TEXT
        );
        """
    )
    return con


def _init_bse_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ann (
            NEWSID TEXT PRIMARY KEY, SCRIP_CD TEXT, NEWSSUB TEXT,
            HEADLINE TEXT, SUBCATNAME TEXT, DT_TM TEXT
        );
        CREATE INDEX idx_ann_dt_tm ON ann(DT_TM);
        """
    )
    return con


def _write_cohort(path: Path, rows: list[tuple[str, str, float]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["isin", "s", "v"])
        w.writerows(rows)


class TestResultsCalendar(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.eq_db = self.dir / "eq.db"
        self.xbrl_db = self.dir / "xbrl.db"
        self.bse_db = self.dir / "bse.db"
        self.cohort = self.dir / "cohort.csv"
        self.out = self.dir / "out"
        # Never read the live release table from a test.
        patcher = mock.patch.object(fr, "TABLE_PATH", self.dir / "no_first_release.csv.gz")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_direct_announced_and_pit_intimated_at(self) -> None:
        isin = _with_check_digit("INE001A0101")
        con = _init_equity_db(self.eq_db)
        con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (isin, "TCS", "532540", "TCS Ltd"))
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "TCS", isin, "equities", "2027-01-12", "Financial Results",
                "To consider unaudited financial results for the quarter ended December 31, 2026",
                "2026-12-23T18:15:42", "IT", "att.pdf", "2026-12-24T20:00:00",
            ),
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin, "TCS", 5e9)])

        rows, summary = rc.build_calendar(
            cohort_path=self.cohort,
            period_end="2026-12-31",
            db_path=self.eq_db,
            xbrl_db_path=None,
            bse_db_path=None,
            as_of="2026-12-25",
        )
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["status"], "announced")
        self.assertEqual(r["calendar_date"], "2027-01-12")
        self.assertEqual(r["date_source"], "board_meetings")
        self.assertEqual(r["match_method"], "direct_isin")
        self.assertEqual(r["matched_isin"], isin)
        self.assertEqual(r["intimated_at"], "2026-12-23T18:15:42")
        self.assertEqual(r["weekday"], "Tuesday")
        self.assertEqual(summary["counts_by_status"]["announced"], 1)

    def test_02_isin_chain_rekey_and_sih(self) -> None:
        old_isin = _with_check_digit("INE100B0101")
        new_isin = _with_check_digit("INE100C0102")
        con = _init_equity_db(self.eq_db)
        con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (new_isin, "NEWCO", "500100", "NewCo Ltd"))
        con.execute(
            "INSERT INTO isin_rekey_log VALUES (?,?,?,?,?,?,?)",
            ("eq", "px", "NEWCO", old_isin, new_isin, 100, "2026-06-01"),
        )
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "OLDCO", old_isin, "equities", "2026-01-20", "Financial Results",
                "Financial results for the period ended December 31, 2025",
                "2026-01-10T12:00:00", "Chem", "", "2026-01-10",
            ),
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(new_isin, "NEWCO", 2e8)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        r = rows[0]
        self.assertEqual(r["status"], "expected, not announced")
        self.assertEqual(r["match_method"], "isin_chain")
        self.assertEqual(r["matched_isin"], old_isin)
        self.assertEqual(r["prior_year_date"], "2026-01-20")
        self.assertEqual(r["calendar_date"], "2027-01-19")
        self.assertEqual(r["date_source"], "prior_board_meetings")

    def test_03_issuer_prefix_presplit_and_ncd(self) -> None:
        brit_old = "INE216A01014"
        brit_cur = "INE216A01030"
        ireda_ncd = "INE202E07104"
        ireda_cur = _with_check_digit("INE202E0101")
        self.assertTrue(valid_isin(brit_old) and valid_isin(brit_cur) and valid_isin(ireda_ncd))

        con = _init_equity_db(self.eq_db)
        con.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [
                (brit_cur, "BRITANNIA", "500825", "Britannia Industries"),
                (ireda_cur, "IREDA", "544026", "IREDA Ltd"),
            ],
        )
        con.executemany(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "BRITANNIA", brit_old, "equities", "2026-02-10", "Financial Results",
                    "Quarterly results ended December 31, 2025",
                    "2026-02-01T15:00:00", "FMCG", "", "2026-02-01",
                ),
                (
                    "IREDA", ireda_ncd, "equities", "2026-01-09", "Financial Results",
                    "Unaudited financial results for quarter ended December 31, 2025",
                    "2026-01-02T15:00:00", "NBFC", "", "2026-01-02",
                ),
            ],
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(brit_cur, "BRITANNIA", 1e9), (ireda_cur, "IREDA", 1e9)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        by_isin = {r["isin"]: r for r in rows}
        self.assertEqual(by_isin[brit_cur]["match_method"], "issuer_prefix")
        self.assertEqual(by_isin[brit_cur]["matched_isin"], brit_old)
        self.assertEqual(by_isin[brit_cur]["calendar_date"], "2027-02-09")
        self.assertEqual(by_isin[ireda_cur]["match_method"], "issuer_prefix")
        self.assertEqual(by_isin[ireda_cur]["matched_isin"], ireda_ncd)
        self.assertEqual(by_isin[ireda_cur]["calendar_date"], "2027-01-08")

    def test_04_null_isin_resolved_via_sih_window_refuses_reused_ticker(self) -> None:
        owner_isin = _with_check_digit("INE200A0101")
        other_isin = _with_check_digit("INE300B0101")
        con = _init_equity_db(self.eq_db)
        con.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [
                (owner_isin, "SMEX", "", "Owner SME"),
                (other_isin, "SMEX", "", "Later Reused Ticker"),
            ],
        )
        con.executemany(
            "INSERT INTO symbol_isin_history VALUES (?,?,?,?,?,?)",
            [
                ("NSE", "SMEX", owner_isin, "2024-01-01", "2026-06-30", 500),
                ("NSE", "SMEX", other_isin, "2026-08-01", "2026-12-24", 100),
            ],
        )
        # During owner window -> resolves to owner_isin
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "SMEX", None, "sme", "2026-01-20", "Financial Results",
                "Financial results for quarter ended December 31, 2025",
                "2026-01-12T10:00:00", "SME", "", "2026-01-12",
            ),
        )
        # Gap between owner and other -> must NOT assign to other_isin
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "SMEX", None, "sme", "2027-01-18", "Financial Results",
                "Financial results for quarter ended December 31, 2026",
                "2026-07-15T10:00:00", "SME", "", "2026-07-15",
            ),
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(owner_isin, "SMEX", 2e8), (other_isin, "SMEX", 2e8)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        by_isin = {r["isin"]: r for r in rows}
        self.assertEqual(by_isin[owner_isin]["status"], "expected, not announced")
        self.assertEqual(by_isin[owner_isin]["match_method"], "sih_null_isin_resolved")
        self.assertEqual(by_isin[owner_isin]["calendar_date"], "2027-01-19")
        self.assertEqual(by_isin[other_isin]["status"], "unscheduled_no_prior")
        self.assertEqual(by_isin[other_isin]["calendar_date"], "")

    def test_05_rejects_delayed_sep30_traps(self) -> None:
        isin_ujin = _with_check_digit("INE400A0101")
        isin_prism = _with_check_digit("INE500A0101")
        isin_corona = _with_check_digit("INE600A0101")
        con = _init_equity_db(self.eq_db)
        con.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [
                (isin_ujin, "UJINPHARMA", "", "Ujin Pharma"),
                (isin_prism, "PRISMOYO", "", "Prism Oyo"),
                (isin_corona, "CORONA", "", "Corona Remedies"),
            ],
        )
        con.executemany(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                # Before period_end AND Sep 30
                (
                    "UJINPHARMA", isin_ujin, "equities", "2026-12-30", "Financial Results",
                    "To consider and approve the financial results for the period ended September 30, 2026",
                    "2026-12-24T17:46:49", "Pharma", "", "2026-12-24",
                ),
                # Inside Jan 2027 window, but explicitly Sep 30!
                (
                    "PRISMOYO", isin_prism, "equities", "2027-01-07", "Financial Results",
                    "Unaudited Standalone and Consolidated Financial Results for the quarter and half year ended September 30, 2026",
                    "2026-12-22T15:37:07", "Hosp", "", "2026-12-22",
                ),
                # Prior-year trap (2026-01-02 Sep 2025) followed by real Dec 2025 meeting (2026-02-02)
                (
                    "CORONA", isin_corona, "equities", "2026-01-02", "Financial Results",
                    "Unaudited Financial results for the Quarterly ended September 2025",
                    "2025-12-26T13:48:07", "Pharma", "", "2025-12-26",
                ),
                (
                    "CORONA", isin_corona, "equities", "2026-02-02", "Financial Results",
                    "To consider and approve the financial results for the period ended December 31, 2025",
                    "2026-01-27T15:53:07", "Pharma", "", "2026-01-27",
                ),
            ],
        )
        con.commit()
        con.close()
        _write_cohort(
            self.cohort,
            [(isin_ujin, "UJINPHARMA", 2e8), (isin_prism, "PRISMOYO", 2e8), (isin_corona, "CORONA", 2e8)],
        )

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        by_isin = {r["isin"]: r for r in rows}
        self.assertEqual(by_isin[isin_ujin]["status"], "unscheduled_no_prior")
        self.assertEqual(by_isin[isin_prism]["status"], "unscheduled_no_prior")
        self.assertEqual(by_isin[isin_corona]["status"], "expected, not announced")
        self.assertEqual(by_isin[isin_corona]["prior_year_date"], "2026-02-02")
        self.assertEqual(by_isin[isin_corona]["calendar_date"], "2027-02-01")

    def test_06_rejects_non_result_meetings(self) -> None:
        isin = _with_check_digit("INE700A0101")
        con = _init_equity_db(self.eq_db)
        con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (isin, "NRCO", "", "NonResult Co"))
        for i, (purpose, desc) in enumerate(
            [
                ("Dividend", "Interim dividend declaration"),
                ("Fund Raising", "Approve QIP fund raising"),
                ("Buyback", "Consider share buyback proposal"),
                ("Other business matters", "Routine administrative matters"),
            ]
        ):
            con.execute(
                "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("NRCO", isin, "equities", f"2027-01-1{i}", purpose, desc, f"2026-12-2{i}T10:00:00", "Misc", "", "2026-12-24"),
            )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin, "NRCO", 2e8)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        self.assertEqual(rows[0]["status"], "unscheduled_no_prior")

    def test_07_rescheduled_picks_latest_intimated_at_and_records_earlier_dates(self) -> None:
        isin = _with_check_digit("INE800A0101")
        con = _init_equity_db(self.eq_db)
        con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (isin, "IOB", "", "Indian Overseas Bank"))
        con.executemany(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "IOB", isin, "equities", "2027-01-08", "Financial Results",
                    "To consider financial results for the period ended December 31, 2026",
                    "2026-12-20T22:00:36", "Bank", "", "2026-12-24",
                ),
                (
                    "IOB", isin, "equities", "2027-01-14", "Financial Results",
                    "To consider financial results for the period ended December 31, 2026",
                    "2026-12-22T22:06:14", "Bank", "", "2026-12-24",
                ),
                (
                    "IOB", isin, "equities", "2027-01-14", "Board Meeting Intimation",
                    "IOB has informed Exchange about Board Meeting to be held on 14-Jan-2027 for unaudited financial results",
                    "2026-12-22T22:11:52", "Bank", "", "2026-12-24",
                ),
            ],
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin, "IOB", 5e8)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        r = rows[0]
        self.assertEqual(r["status"], "announced")
        self.assertEqual(r["calendar_date"], "2027-01-14")
        self.assertEqual(r["intimated_at"], "2026-12-22T22:11:52")
        self.assertEqual(r["is_rescheduled"], "True")
        self.assertEqual(r["earlier_dates"], "2027-01-08")
        self.assertEqual(r["purpose"], "Financial Results")

    def test_08_expected_fallback_order_leap_year_and_saturday(self) -> None:
        isin_x = _with_check_digit("INE810A0101")
        isin_b = _with_check_digit("INE820A0101")
        isin_sat = _with_check_digit("INE830A0101")
        con = _init_equity_db(self.eq_db)
        con.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [
                (isin_x, "XCO", "500810", "XBRL Co"),
                (isin_b, "BCO", "500820", "BSE Co"),
                (isin_sat, "SATCO", "500830", "Saturday Co"),
            ],
        )
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "SATCO", isin_sat, "equities", "2026-01-17", "Financial Results",
                "Financial results for quarter ended December 31, 2025",
                "2026-01-10T10:00:00", "Bank", "", "2026-01-10",
            ),
        )
        con.commit()
        con.close()

        xcon = _init_xbrl_db(self.xbrl_db)
        xcon.execute("INSERT INTO filings VALUES (?,?,?,?,?,?)", ("f1.xml", isin_x, "XCO", "2025-12-31", "2026-02-05", "2026-02-05T19:00:00"))
        xcon.execute("INSERT INTO filings_isin VALUES (?,?,?,?,?,?,?)", ("f1.xml", isin_x, isin_x, "direct", 1, "2026-02-05", "2026-02-06"))
        xcon.commit()
        xcon.close()

        bcon = _init_bse_db(self.bse_db)
        # Trap Sep-30 notice must be rejected; valid Dec-31 notice kept
        bcon.execute(
            "INSERT INTO ann VALUES (?,?,?,?,?,?)",
            ("n0", "500820", "Financial Results for the quarter ended September 30, 2025", "", "Financial Results", "2026-01-03T12:00:00"),
        )
        bcon.execute(
            "INSERT INTO ann VALUES (?,?,?,?,?,?)",
            ("n1", "500820", "Unaudited Financial Results for the quarter ended December 31, 2025", "", "Financial Results", "2026-02-11T16:30:00"),
        )
        bcon.commit()
        bcon.close()

        _write_cohort(self.cohort, [(isin_x, "XCO", 2e8), (isin_b, "BCO", 2e8), (isin_sat, "SATCO", 2e8)])
        rows, _ = rc.build_calendar(
            cohort_path=self.cohort,
            period_end="2026-12-31",
            db_path=self.eq_db,
            xbrl_db_path=self.xbrl_db,
            bse_db_path=self.bse_db,
            as_of="2026-12-25",
        )
        by_isin = {r["isin"]: r for r in rows}
        self.assertEqual(by_isin[isin_x]["date_source"], "prior_results_xbrl")
        self.assertEqual(by_isin[isin_x]["calendar_date"], "2027-02-04")
        self.assertEqual(by_isin[isin_b]["date_source"], "prior_bse_announcements")
        self.assertEqual(by_isin[isin_b]["calendar_date"], "2027-02-10")
        self.assertEqual(by_isin[isin_sat]["calendar_date"], "2027-01-16")
        self.assertEqual(by_isin[isin_sat]["weekday"], "Saturday")
        # Same weekday, nearest to the same calendar day one year on.
        self.assertEqual(rc.shift_one_year("2024-02-29"), "2025-02-27")
        self.assertEqual(rc.shift_one_year("2026-01-17"), "2027-01-16")

    def test_09_unscheduled_no_prior_ipo_and_no_invented_dates(self) -> None:
        isin_ipo = _with_check_digit("INE900A0101")
        isin_old = _with_check_digit("INE910A0101")
        con = _init_equity_db(self.eq_db)
        con.executemany(
            "INSERT INTO master_companies VALUES (?,?,?,?)",
            [(isin_ipo, "NEWIPO", "", "New IPO"), (isin_old, "HALFYR", "", "SME HalfYr")],
        )
        con.executemany(
            "INSERT INTO security_master (isin, name, first_trade) VALUES (?,?,?)",
            [(isin_ipo, "New IPO", "2026-05-12"), (isin_old, "SME HalfYr", "2022-04-01")],
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin_ipo, "NEWIPO", 2e8), (isin_old, "HALFYR", 2e8)])

        rows, _ = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db, as_of="2026-12-25"
        )
        by_isin = {r["isin"]: r for r in rows}
        self.assertEqual(by_isin[isin_ipo]["status"], "unscheduled_no_prior")
        self.assertEqual(by_isin[isin_ipo]["calendar_date"], "")
        self.assertIn("listed after prior Q3 window", by_isin[isin_ipo]["note"])
        self.assertEqual(by_isin[isin_old]["status"], "unscheduled_no_prior")
        self.assertEqual(by_isin[isin_old]["calendar_date"], "")
        self.assertIn("no prior Oct-Dec result in stores", by_isin[isin_old]["note"])

    def test_10_refresh_idempotency_diff_and_stale_warning(self) -> None:
        isin = _with_check_digit("INE950A0101")
        con = _init_equity_db(self.eq_db)
        con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (isin, "REFCO", "", "Refresh Co"))
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "REFCO", isin, "equities", "2026-01-20", "Financial Results",
                "Financial results ended December 31, 2025",
                "2026-01-10T10:00:00", "IT", "", "2026-01-10",
            ),
        )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin, "REFCO", 2e8)])

        # Run 1: stale (bm max intimated_at is 2026-01-10 vs as_of 2026-12-25)
        log1 = rc.refresh_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db,
            out_dir=self.out, as_of="2026-12-25",
        )
        self.assertTrue(log1["stale_warning"])
        self.assertTrue((self.out / "calendar.csv").exists())
        self.assertTrue((self.out / "calendar_summary.json").exists())
        self.assertTrue((self.out / "calendar_summary.md").exists())
        self.assertEqual(list(self.out.glob("*.tmp")), [])

        # Run 2: add announced notice for 2027-01-18 with fresh intimated_at
        con = sqlite3.connect(self.eq_db)
        con.execute(
            "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "REFCO", isin, "equities", "2027-01-18", "Financial Results",
                "Financial results ended December 31, 2026",
                "2026-12-24T19:00:00", "IT", "", "2026-12-24",
            ),
        )
        con.commit()
        con.close()
        log2 = rc.refresh_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db,
            out_dir=self.out, as_of="2026-12-25",
        )
        self.assertFalse(log2["stale_warning"])
        self.assertEqual(log2["newly_announced"], [isin])
        self.assertEqual(log2["date_changed"], [isin])
        self.assertEqual(log2["dropped_notices"], [])

        # Run 3: identical refresh is idempotent
        log3 = rc.refresh_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db,
            out_dir=self.out, as_of="2026-12-25",
        )
        self.assertEqual(log3["newly_announced"], [])
        self.assertEqual(log3["date_changed"], [])
        lines = (self.out / "refresh_log.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[-1])["counts_by_status"]["announced"], 1)

    def test_11_install_task_ps1_check_only(self) -> None:
        self.assertTrue(TASK_PS1.exists(), f"Missing {TASK_PS1}")
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(TASK_PS1), "-CheckOnly"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("definition ok", proc.stdout.lower())

    def test_12_task_invokes_direct_script_under_isolated_python(self) -> None:
        script_path = ROOT / "reality_engine" / "scripts" / "results_calendar.py"
        self.assertTrue(script_path.exists(), f"Missing {script_path}")

        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-I", "-B", str(script_path), "--help"],
            cwd=str(self.dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")

        ps1_text = TASK_PS1.read_text(encoding="utf-8")
        self.assertNotIn("-m reality_engine.scripts.results_calendar", ps1_text)
        expected_args = """$arguments = '-X utf8 -I -B "' + $ScriptPath + '" refresh --out "' + $OutDir + '"'"""
        self.assertIn(expected_args, ps1_text)

    def test_13_wrong_period_requires_quarter_end_phrase(self) -> None:
        # Bare target month in intimation/meeting date must NOT suppress prior-quarter exclusion.
        self.assertTrue(
            rc._is_wrong_period(
                "Financial Results",
                "Intimation dated December 29, 2026: board meeting on 07-Jan-2027 to approve financial results for quarter ended September 30, 2026",
                12,
            )
        )
        # Explicit target period-end phrases must remain accepted (False = not wrong period).
        for desc in (
            "Financial results for the quarter ended December 31, 2026",
            "Financial results for the quarter ended 31.12.2026",
            "Financial results for the quarter ended on 31st December, 2026",
            "Financial results for the quarter ended on December 31, 2026",
            "Financial results for the period ended Dec 2026",
            "Financial results for the period ending Dec 2026",
            "Financial results for the quarter ended 31 December 2026",
        ):
            with self.subTest(desc=desc):
                self.assertFalse(rc._is_wrong_period("Financial Results", desc, 12))
        # Ensure all 4 quarter-end months accept "ended on ..." and "period ending ..."
        # and reject prior-quarter text that only mentions the bare target month name.
        cases = (
            (3, "dated March 28, 2026: financial results for quarter ended December 31, 2025", "period ending mar 2026"),
            (6, "dated June 28, 2026: financial results for quarter ended March 31, 2026", "ended on June 30, 2026"),
            (9, "dated September 28, 2026: financial results for quarter ended June 30, 2026", "ended on 30th September, 2026"),
            (12, "dated December 28, 2026: financial results for quarter ended September 30, 2026", "ended on 31st December, 2026"),
        )
        for month, bad_desc, good_desc in cases:
            with self.subTest(month=month):
                self.assertTrue(rc._is_wrong_period("Financial Results", bad_desc, month))
                self.assertFalse(rc._is_wrong_period("Financial Results", good_desc, month))

    def _announced(self, companies: list[tuple[str, str]], meeting: str = "2027-01-12") -> None:
        con = _init_equity_db(self.eq_db)
        for isin, sym in companies:
            con.execute("INSERT INTO master_companies VALUES (?,?,?,?)", (isin, sym, "", sym))
            con.execute(
                "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    sym, isin, "equities", meeting, "Financial Results",
                    "Unaudited financial results for the quarter ended December 31, 2026",
                    "2026-12-23T18:00:00", "IT", "", "2026-12-24T20:00:00",
                ),
            )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(isin, sym, 5e8) for isin, sym in companies])

    def _table(self, rows: list[dict]) -> Path:
        """A small release table, written and read by the real module."""
        path = self.dir / "first_release.csv.gz"
        base = {"period_end": dt.date(2026, 12, 31), "symbol": "", "price_eligible": False}
        fr.write_csv_gz([{**base, "entity_id": "E" + r["isin"], **r} for r in rows], path)
        return path

    def _release(self, isin: str, state: str) -> dict:
        at = dt.datetime(2027, 1, 12, 16, 5, tzinfo=fr.IST)
        return {
            "isin": isin, "state": state, "not_before": at.replace(hour=0, minute=0), "public_by": at,
            "known_at": at, "public_by_source": "nse_broadcast", "reaction_start": dt.date(2027, 1, 11),
        }

    def _build(self, table: Path | None, as_of: str = "2027-01-12T18:00:00"):
        rows, summary = rc.build_calendar(
            cohort_path=self.cohort, period_end="2026-12-31", db_path=self.eq_db,
            as_of=as_of, release_table_path=table,
        )
        return {r["isin"]: r for r in rows}, summary

    def test_14_real_table_releases_usable_only_and_respects_as_of(self) -> None:
        isin = _with_check_digit("INE960A0101")
        self._announced([(isin, "RELCO")])
        table = self._table([self._release(isin, "usable")])

        rows, summary = self._build(table)
        self.assertEqual(summary["release_check_status"], "active_first_release")
        rel = rows[isin]
        self.assertEqual(rel["status"], "released")
        self.assertEqual(rel["date_source"], "first_release")
        self.assertEqual(rel["calendar_date"], "2027-01-12")
        self.assertEqual(rel["first_public_at"], "2027-01-12T16:05:00+05:30")
        self.assertEqual(rel["reaction_start"], "2027-01-11")
        self.assertEqual(rel["release_source"], "nse_broadcast")
        self.assertEqual(rel["release_state"], "usable")
        self.assertEqual(rel["seal_by"], "")

        early, _ = self._build(table, as_of="2027-01-12T10:00:00")
        self.assertEqual(early[isin]["status"], "announced")
        self.assertEqual(early[isin]["first_public_at"], "")
        self.assertEqual(early[isin]["release_state"], "")

    def test_15_unproven_states_are_shown_not_released(self) -> None:
        wide = _with_check_digit("INE970A0101")
        text = _with_check_digit("INE971A0101")
        none = _with_check_digit("INE972A0101")
        self._announced([(wide, "WIDECO"), (text, "TEXTCO"), (none, "NONECO")])
        table = self._table([
            self._release(wide, "wide"), self._release(text, "text_only"),
            {"isin": none, "state": "none"},
        ])
        rows, summary = self._build(table)
        for isin, state in ((wide, "wide"), (text, "text_only"), (none, "none")):
            self.assertEqual(rows[isin]["status"], "announced")
            self.assertEqual(rows[isin]["release_state"], state)
        # Figures certainly public: nothing can be sealed now.
        self.assertEqual(rows[wide]["first_public_at"], "2027-01-12T16:05:00+05:30")
        self.assertEqual(rows[wide]["seal_by"], "")
        self.assertEqual(rows[text]["seal_by"], "")
        self.assertEqual(rows[none]["seal_by"], "2027-01-11T15:30:00+05:30")
        self.assertEqual(summary["release_states"], {"none": 1, "text_only": 1, "wide": 1})

    def test_16_no_table_is_pending_and_never_active(self) -> None:
        isin = _with_check_digit("INE980A0101")
        self._announced([(isin, "NOFR")])
        rows, summary = self._build(None)
        self.assertEqual(summary["release_check_status"], "pending_first_release_table")
        self.assertIn("build_first_release.py", summary["release_check_note"])
        self.assertEqual(rows[isin]["status"], "announced")
        self.assertEqual(rows[isin]["release_state"], "")
        empty, summary = self._build(self._table([]))
        self.assertEqual(summary["release_check_status"], "pending_first_release_table")

    def test_17_expected_has_window_over_years_and_marked_sunday(self) -> None:
        many = _with_check_digit("INE981A0101")
        sunday = _with_check_digit("INE982A0101")
        con = _init_equity_db(self.eq_db)
        for isin, sym, day in (
            (many, "MANY", "2026-01-15"),
            (many, "MANY", "2025-01-30"),
            (many, "MANY", "2024-01-09"),
            (sunday, "SUN", "2026-01-18"),
        ):
            con.execute(
                "INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sym, isin, "equities", day, "Financial Results",
                 f"Financial results for quarter ended December 31, {int(day[:4]) - 1}",
                 f"{day[:4]}-01-01T10:00:00", "IT", "", f"{day[:4]}-01-02"),
            )
        con.commit()
        con.close()
        _write_cohort(self.cohort, [(many, "MANY", 2e8), (sunday, "SUN", 2e8)])
        rows, _ = self._build(None, as_of="2026-12-26")
        r = rows[many]
        self.assertEqual(r["date_kind"], "expected")
        self.assertEqual(r["calendar_date"], "2027-01-14")
        self.assertEqual(r["window_earliest"], "2027-01-12")  # Tuesday of 2024
        self.assertEqual(r["window_latest"], "2027-01-28")    # Thursday of 2025
        self.assertEqual(r["seal_by"], "2027-01-11T15:30:00+05:30")
        s = rows[sunday]  # 18 Jan 2026 was a Sunday: 17 Jan 2027 moves to Saturday
        self.assertEqual(s["calendar_date"], "2027-01-16")
        self.assertEqual(s["weekday"], "Saturday")
        self.assertEqual(s["moved_from"], "2027-01-17")
        self.assertEqual(s["seal_by"], "2027-01-15T15:30:00+05:30")

    def test_18_seal_by_skips_weekend_and_holiday(self) -> None:
        isin = _with_check_digit("INE983A0101")
        self._announced([(isin, "HOL")], meeting="2027-01-27")  # 26 Jan is Republic Day
        rows, _ = self._build(None, as_of="2026-12-26")
        self.assertEqual(rows[isin]["date_kind"], "announced")
        self.assertEqual(rows[isin]["window_earliest"], "2027-01-27")
        self.assertEqual(rows[isin]["seal_by"], "2027-01-25T15:30:00+05:30")

    def test_19_september_forms_never_pass_as_december(self) -> None:
        for desc in (
            "Financial results for the quarter ended 30th Sep, 2026",
            "Financial results for the quarter ended 30-Sep-2026",
            "Financial results for the quarter ended 30 Sept 2026",
            "Unaudited financial results 30-Sep-2026",
            "Unaudited financial results, 30th Sep, 2026",
            "Unaudited financial results of 30 Sept 2026",
            "Financial results for Q2 FY27",
            "Financial results Q2 FY2026-27",
            "Financial results for quarter ended September 30, 2026; trading window closed till December 31, 2026",
        ):
            with self.subTest(desc=desc):
                self.assertTrue(rc._is_wrong_period("Financial Results", desc, 12))
        for desc in (
            "Financial results for Q3 FY27",
            "Financial results for the quarter ended 31-Dec-2026",
            "Financial results for the quarter and nine months ended 31st Dec, 2026",
            "Financial results for the quarter ended December 31, 2026 and review of 30-Sep-2026 figures",
        ):
            with self.subTest(desc=desc):
                self.assertFalse(rc._is_wrong_period("Financial Results", desc, 12))


    def test_empty_current_isin_cannot_hide_prior_isin_release(self):
        current = _with_check_digit("INE903A0102")
        old = _with_check_digit("INE903A0101")
        self._announced([(current, "SPLIT")])
        con = sqlite3.connect(self.eq_db)
        con.execute("INSERT INTO isin_rekey_log VALUES (?,?,?,?,?,?,?)",
                    ("eq", "px", "SPLIT", old, current, 1, "2027-01-12"))
        con.commit()
        con.close()
        table = self._table([{"isin": current, "state": "none"}, self._release(old, "usable")])
        rows, _ = self._build(table)
        self.assertEqual(rows[current]["seal_by"], "")
        self.assertEqual(rows[current]["status"], "released")

    def test_refresh_never_uses_a_later_revision_or_undated_notice(self):
        isin = _with_check_digit("INE909A0101")
        _write_cohort(self.cohort, [(isin, "TEST", 1e8)])
        con = _init_equity_db(self.eq_db)
        for day, stamp in [("2026-01-06", "2025-12-23T12:00:00"),
                           ("2027-01-12", "2027-01-05T10:00:00"),
                           ("2027-01-14", "2027-01-05T10:01:00"),
                           ("2027-01-18", "2027-01-05")]:
            con.execute("INSERT INTO board_meetings VALUES (?,?,?,?,?,?,?,?,?,?)",
                        ("TEST", isin, "equities", day, "Financial Results", "", stamp, "", "", ""))
        con.commit()
        con.close()
        for minute, day, kind in [("09:59", "05", "expected"), ("10:00", "12", "announced"),
                                  ("10:01", "14", "announced")]:
            log = rc.refresh_calendar(cohort_path=self.cohort, db_path=self.eq_db,
                                      out_dir=self.out, as_of=f"2027-01-05T{minute}:00+05:30")
            with (self.out / "calendar.csv").open(encoding="utf8") as stream:
                row, = csv.DictReader(stream)
            self.assertEqual((row["calendar_date"], row["date_kind"]), ("2027-01-" + day, kind))
            if minute == "10:00":
                self.assertEqual(log["newly_announced"], [isin])
            if minute == "10:01":
                self.assertEqual(log["date_changed"], [isin])

    def test_default_group_rejects_below_floor_or_invalid_turnover(self):
        isin = _with_check_digit("INE902A0101")
        with mock.patch.object(rc, "DEFAULT_COHORT", self.cohort):
            for value in (99999999, float("nan"), float("inf"), "unknown"):
                _write_cohort(self.cohort, [(isin, "TEST", value)])
                with self.assertRaisesRegex(ValueError, "turnover"):
                    rc._load_cohort(self.cohort)


if __name__ == "__main__":
    unittest.main()
