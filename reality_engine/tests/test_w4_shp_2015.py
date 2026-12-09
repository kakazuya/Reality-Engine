"""W4 SHP 2015-2020 fetcher tests (T-302): zero network, tmp_path only.

Fixtures mirror the live-verified NSE ``corporate-share-holdings-master``
row shape (SATIN, broadcast 04-APR-2016) plus numeric/date edge cases.
"""
import json
import sqlite3
import subprocess
import sys
from datetime import date
from importlib import import_module
from pathlib import Path

import pytest

shp = import_module("reality_engine.ingestion.shp_2015_fetcher")
from reality_engine.research.build_run import check_source_columns  # noqa: E402

SATIN = {
    "broadcastDate": "04-APR-2016 17:15:01",
    "date": "21-MAR-2016",
    "submissionDate": "30-MAR-2016",
    "isin": "INE836B01017",
    "symbol": "SATIN",
    "name": "Satin Creditcare Network Limited",
    "recordId": "107198",
    "pr_and_prgrp": "36.19",
    "public_val": "63.81",
    "employeeTrusts": "0",
    "underlyingDrs": "0",
    "revisedData": "N",
    "revisedDate": None,
    "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/satin.xml",
    "desc": "NEW_1",
}

DEC2015 = {
    "broadcastDate": "14-JAN-2016 10:00:00",
    "date": "31-DEC-2015",
    "submissionDate": "08-JAN-2016",
    "isin": "INE002A01018",
    "symbol": "RELIANCE",
    "name": "Reliance Industries Limited",
    "recordId": "9001",
    "pr_and_prgrp": "50.10",
    "public_val": "49.90",
    "employeeTrusts": "-",
    "underlyingDrs": None,
    "revisedData": "Y",
    "revisedDate": "20-JAN-2016",
    "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/reliance.xml",
    "desc": "REVISED",
}

FETCHED = "2026-12-09T00:00:00Z"


def _norm(raw, **kw):
    return shp.normalize_record(raw, run_id="run-test", fetched_at=FETCHED, **kw)


def test_parse_pct_edges():
    assert shp.parse_pct("36.19") == 36.19
    assert shp.parse_pct(" 63.81 ") == 63.81
    assert shp.parse_pct("0") == 0.0
    assert shp.parse_pct(12.5) == 12.5
    assert shp.parse_pct("1,234.5") == 1234.5
    assert shp.parse_pct("36.19%") == 36.19
    for junk in ("-", "--", "", None, "N", "N/A", "NA", "None", True):
        assert shp.parse_pct(junk) is None, junk


def test_parse_nse_dates():
    assert shp.parse_nse_date("31-DEC-2015") == date(2015, 12, 31)
    assert shp.parse_nse_date("04-APR-2016 17:15:01") == date(2016, 4, 4)
    assert shp.parse_nse_date("2016-03-21") == date(2016, 3, 21)
    assert shp.parse_nse_date("21-mar-2016") == date(2016, 3, 21)
    assert shp.parse_nse_date("junk") is None
    assert shp.parse_nse_date(None) is None
    assert shp.parse_nse_datetime("04-APR-2016 17:15:01") == "2016-04-04T17:15:01"
    assert shp.parse_nse_datetime("30-MAR-2016") == "2016-03-30T00:00:00Z"
    assert shp.parse_nse_datetime("") is None


def test_normalize_satin_live_shape():
    made = _norm(SATIN)
    assert made is not None
    shp_row, dated_row = made
    d = dict(zip(shp.SHP_COLUMNS, shp_row))
    assert d["record_id"] == "107198"
    assert d["symbol"] == "SATIN"
    assert d["isin"] == "INE836B01017"
    assert d["company_name"] == "Satin Creditcare Network Limited"
    assert d["quarter_end"] == "2016-03-21"  # parsed from source `date`
    assert d["broadcast_at"] == "2016-04-04T17:15:01"
    assert d["published_date"] == "2016-04-04"  # from broadcastDate, not fetched_at
    assert d["submission_date"] == "2016-03-30"
    assert d["promoter_pct"] == 36.19 and d["public_pct"] == 63.81
    assert d["employee_trust_pct"] == 0.0 and d["dr_pct"] == 0.0
    assert d["revised"] == "N" and d["revised_date"] is None
    assert d["xbrl_url"].endswith("satin.xml") and d["raw_desc"] == "NEW_1"
    assert d["timestamp_origin"] == "source" and d["fetched_at"] == FETCHED
    assert d["run_id"] == "run-test" and d["src_row"] == "107198"
    assert d["src_doc"] == shp.ENDPOINT

    dd = dict(zip(shp.DATED_ITEMS_COLUMNS, dated_row))
    assert dd["source_name"] == "nse_shp" and dd["doc_kind"] == "shareholding_pattern"
    assert dd["published_at"] == "2016-04-04T17:15:01"
    assert dd["published_date"] == "2016-04-04" and dd["timestamp_origin"] == "source"
    assert dd["url"] == dd["pdf_url"] == d["xbrl_url"]
    assert "SATIN" in dd["title"] and len(dd["content_hash"]) == 64
    assert json.loads(dd["symbols_json"]) == ["SATIN"]
    assert json.loads(dd["isins_json"]) == ["INE836B01017"]
    assert json.loads(dd["sectors_json"]) == []
    assert json.loads(dd["extra_json"])["record_id"] == "107198"
    assert dd["run_id"] == "run-test" and dd["src_doc"] == shp.ENDPOINT


def test_normalize_dec2015_quarter_and_junk_pcts():
    shp_row, dated_row = _norm(DEC2015)
    d = dict(zip(shp.SHP_COLUMNS, shp_row))
    assert d["quarter_end"] == "2015-12-31"
    assert d["employee_trust_pct"] is None and d["dr_pct"] is None
    assert d["revised"] == "Y" and d["revised_date"] == "2016-01-20"
    assert dated_row[3] == "2016-01-14"


def test_published_at_fallback_chain():
    raw = dict(SATIN, broadcastDate=None)
    shp_row, dated_row = _norm(raw)
    d = dict(zip(shp.SHP_COLUMNS, shp_row))
    assert d["broadcast_at"] == "2016-03-30T00:00:00Z"  # submissionDate fallback
    assert d["published_date"] == "2016-03-30"
    assert dated_row[2] == "2016-03-30T00:00:00Z"

    raw2 = dict(SATIN, broadcastDate="", submissionDate=None)
    shp_row2, dated_row2 = _norm(raw2)
    assert shp_row2[5] == "2016-03-21T00:00:00Z"  # source `date` fallback
    assert dated_row2[3] == "2016-03-21"


def test_normalize_skips_unkeyable_rows():
    assert _norm(dict(SATIN, symbol="")) is None
    assert _norm(dict(SATIN, symbol=None)) is None
    assert _norm(dict(SATIN, date="junk")) is None
    assert _norm(dict(SATIN, date=None, broadcastDate=None, submissionDate=None)) is None
    assert _norm("not-a-dict") is None
    shp_rows, dated_rows, stats = shp.build_rows(
        [SATIN, dict(SATIN, symbol=""), SATIN], run_id="r", fetched_at=FETCHED)
    assert stats == {"input": 3, "skipped": 1, "shp_rows": 1, "dated_rows": 1}
    assert len(shp_rows) == len(dated_rows) == 1  # duplicate deduped


def test_quarterly_windows_clipped():
    wins = shp.quarterly_windows(date(2015, 10, 1), date(2020, 12, 31))
    assert len(wins) == 21
    assert wins[0] == (date(2015, 10, 1), date(2015, 12, 31))
    assert wins[1] == (date(2016, 1, 1), date(2016, 3, 31))
    assert wins[-1] == (date(2020, 10, 1), date(2020, 12, 31))
    assert shp.quarterly_windows(date(2016, 2, 15), date(2016, 5, 10)) == [
        (date(2016, 2, 15), date(2016, 3, 31)), (date(2016, 4, 1), date(2016, 5, 10))]
    assert shp.quarterly_windows(date(2020, 1, 2), date(2020, 1, 1)) == []
    url = shp.endpoint_url(date(2016, 1, 1), date(2016, 3, 31))
    assert url.endswith("from_date=01-01-2016&to_date=31-03-2016") and "index=equities" in url


def test_fetch_all_injected_http_and_retry():
    calls = []

    def fake_get(url):
        calls.append(url)
        return [SATIN]

    records, errors = shp.fetch_all(
        date(2016, 1, 1), date(2016, 3, 31), http_get=fake_get, delay=0,
        sleeper=lambda s: None)
    assert records == [SATIN] and errors == []
    assert calls == [shp.endpoint_url(date(2016, 1, 1), date(2016, 3, 31))]

    attempts = {"n": 0}

    def flaky(url):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("boom")
        return [SATIN]

    records2, errors2 = shp.fetch_all(
        date(2016, 1, 1), date(2016, 3, 31), http_get=flaky, delay=0,
        retries=3, sleeper=lambda s: None)
    assert records2 == [SATIN] and errors2 == [] and attempts["n"] == 3


def test_fetch_all_subchunks_on_failure_and_truncation():
    # Wide window always fails; halves succeed -> automatic sub-chunking.
    def picky(url):
        if "from_date=01-01-2016&to_date=31-03-2016" in url:
            raise RuntimeError("wide window down")
        return [SATIN]

    records, errors = shp.fetch_all(
        date(2016, 1, 1), date(2016, 3, 31), http_get=picky, delay=0,
        retries=1, sleeper=lambda s: None)
    assert len(records) == 2 and errors == []

    # >= TRUNCATION_THRESHOLD rows on a wide window -> re-fetch as halves.
    bulk = [dict(SATIN, recordId=str(i)) for i in range(shp.TRUNCATION_THRESHOLD)]

    def bully(url):
        if "from_date=01-01-2016&to_date=31-03-2016" in url:
            return bulk
        return [SATIN]

    records3, errors3 = shp.fetch_all(
        date(2016, 1, 1), date(2016, 3, 31), http_get=bully, delay=0,
        retries=1, sleeper=lambda s: None)
    assert len(records3) == 2 and errors3 == []  # bulk discarded, halves used


class _FakeResp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


def test_session_401_refreshes_cookies_and_retries():
    seen = []

    class FakeSession:
        def __init__(self):
            self.n = 0

        def get(self, url, timeout=30):
            seen.append(url)
            self.n += 1
            if url == shp.HOMEPAGE:
                return _FakeResp(200)
            if self.n <= 2:  # first API hit (after bootstrap) is forbidden
                return _FakeResp(403)
            return _FakeResp(200, [SATIN])

    records, errors = shp.fetch_all(
        date(2016, 1, 1), date(2016, 3, 31), session=FakeSession(), delay=0,
        retries=2, sleeper=lambda s: None)
    assert records == [SATIN] and errors == []
    # Injected session: no initial bootstrap; the single homepage hit is
    # the cookie refresh after the first API request came back 403.
    assert seen[0].startswith(shp.ENDPOINT) and seen[1] == shp.HOMEPAGE


def _ro(path):
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def test_protocol_a_write_audit_and_dedupe(tmp_path):
    out = tmp_path / "shp_2015_2020.db"
    result = shp.write_shp_store(
        out, [DEC2015, SATIN, SATIN], fetched_at=FETCHED,
        sectors_by_isin={"INE836B01017": ["Financial Services", "NBFC"]},
        merge=False)
    assert result["shp_rows"] == 2 and result["dated_rows"] == 2
    assert result["skipped"] == 0 and out.exists()
    assert not Path(str(out) + ".tmp").exists()

    con = _ro(out)
    try:
        shp_cols = [r[1] for r in con.execute("PRAGMA table_info(shp_history)")]
        dated_cols = [r[1] for r in con.execute("PRAGMA table_info(dated_items)")]
        assert check_source_columns(shp_cols) == []
        assert check_source_columns(dated_cols) == []

        rows = con.execute(
            "SELECT symbol, quarter_end, published_date, promoter_pct, run_id "
            "FROM shp_history ORDER BY symbol").fetchall()
        assert rows == [
            ("RELIANCE", "2015-12-31", "2016-01-14", 50.1, result["run_id"]),
            ("SATIN", "2016-03-21", "2016-04-04", 36.19, result["run_id"]),
        ]
        dated = con.execute(
            "SELECT source_name, doc_kind, timestamp_origin, sectors_json, run_id "
            "FROM dated_items WHERE symbols_json LIKE '%SATIN%'").fetchall()
        assert dated[0][:3] == ("nse_shp", "shareholding_pattern", "source")
        assert json.loads(dated[0][3]) == ["Financial Services", "NBFC"]
        assert dated[0][4] == result["run_id"]

        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"shp_history", "dated_items", "build_run", "w4_build_meta"} <= tables
        indexes = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"ux_shp_record", "idx_shp_symbol_quarter", "idx_shp_isin",
                "idx_shp_pubdate", "ux_dated_items_hash_url",
                "idx_dated_items_pubdate", "idx_dated_items_origin"} <= indexes
        run_rows = con.execute(
            "SELECT run_id, method, finished_at FROM build_run").fetchall()
        meta = con.execute(
            "SELECT run_id, row_count FROM w4_build_meta").fetchall()
        jm = con.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        con.close()
    assert len(run_rows) == 1 and run_rows[0][0] == result["run_id"]
    assert "corporate-share-holdings-master" in run_rows[0][1]
    assert run_rows[0][2]  # finished_at set
    assert meta == [(result["run_id"], 2)]
    assert jm == "delete"


def test_merge_dedupes_and_no_merge_overwrites(tmp_path):
    out = tmp_path / "shp.db"
    shp.write_shp_store(out, [SATIN], fetched_at=FETCHED, merge=False)
    again = shp.write_shp_store(out, [SATIN], fetched_at=FETCHED, merge=True)
    assert again["shp_rows"] == 1 and again["existing_shp"] == 1
    grown = shp.write_shp_store(out, [DEC2015], fetched_at=FETCHED, merge=True)
    assert grown["shp_rows"] == 2
    fresh = shp.write_shp_store(out, [DEC2015], fetched_at=FETCHED, merge=False)
    assert fresh["shp_rows"] == 1

    con = _ro(out)
    try:
        syms = [r[0] for r in con.execute("SELECT symbol FROM shp_history ORDER BY symbol")]
        assert syms == ["RELIANCE"]
    finally:
        con.close()


def test_load_sector_maps_missing_db_fails_gracefully(tmp_path):
    assert shp.load_sector_maps(tmp_path / "absent.db") == ({}, {})


def test_cli_help_and_end_to_end_injected(tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        shp.main(["--help"])
    assert excinfo.value.code == 0

    out = tmp_path / "cli.db"

    def fake_get(url):
        return [SATIN, DEC2015]

    rc = shp.main(
        ["--start", "2015-10-01", "--end", "2016-03-31",
         "--out", str(out), "--delay", "0", "--no-merge"],
        http_get=fake_get, sleeper=lambda s: None)
    assert rc == 0 and out.exists()
    con = _ro(out)
    try:
        n = con.execute("SELECT COUNT(*) FROM shp_history").fetchone()[0]
        m = con.execute("SELECT COUNT(*) FROM dated_items").fetchone()[0]
    finally:
        con.close()
    assert (n, m) == (2, 2)


def test_ssd_write_lint_passes():
    target = Path(shp.__file__)
    proc = subprocess.run(
        [sys.executable, "-m", "reality_engine.scripts.ssd_write_lint", str(target)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("0 finding(s)"), proc.stdout
