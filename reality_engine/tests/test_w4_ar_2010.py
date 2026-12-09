"""W4 BSE annual-report 2010-2020 fetcher tests (T-303): zero network, tmp_path only.

A synthetic ``master_db`` mimics ``bse_annual_reports`` + ``master_companies``;
PDFs are generated in memory with pymupdf and served through the injected
``http_get``. Nothing is written outside ``tmp_path``.
"""
import sqlite3
from importlib import import_module
from pathlib import Path

import pytest

ar = import_module("reality_engine.ingestion.ar_2010_fetcher")
from reality_engine.research.build_run import check_source_columns  # noqa: E402
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

pymupdf = pytest.importorskip("pymupdf")

PROSE = (
    "Revenue from operations grew by twelve percent over the previous financial year driven by volume.\n"
    "Operating margins improved because of lower input costs and better product mix this year.\n"
    "The Board of Directors recommends a final dividend of five rupees per equity share of face value.\n"
    "Net profit after tax for the year stood at Rs 450 crore against Rs 380 crore a year earlier.\n"
)


def make_pdf(tag: str = "A") -> bytes:
    """Two-page in-memory PDF: a TOC-like page then an MD&A page."""
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), f"Contents {tag}\nManagement Discussion and Analysis ..... 12\nDirectors Report ..... 3")
    p2 = doc.new_page()
    p2.insert_text((72, 72), "Management Discussion and Analysis\n" + PROSE + "Financial highlights: PAT 450")
    data = doc.tobytes()
    doc.close()
    return data


ROWS = [
    # scripcode, year, file_name, file_key, dt_tm, n500, fno
    ("500001", "2012", "5000010312.pdf", "5000010312", "2012-06-30T10:15:00", 1, 0),
    ("500002", "2015", "5000020315.pdf", "5000020315", "2015-08-01T00:00:00", 0, 1),
    ("500003", "2011", "5000030311.pdf", "5000030311", "2011-07-07T00:00:00", 0, 0),
    ("500004", "2019", "5000040319.pdf", "5000040319", "2019-09-09T00:00:00", 1, 1),
    ("500005", "2013", "5000050313.pdf", "5000050313", "", 1, 1),
    ("500006", "2010", "5000060310.pdf", "5000060310", "2012-03-26T00:00:00", None, None),
    ("500007", "2014", None, "5000070314", "2014-05-05T00:00:00", 1, 1),
    ("500008", "2009", "5000080309.pdf", "5000080309", "2009-05-05T00:00:00", 1, 1),
]


@pytest.fixture()
def master_db(tmp_path):
    path = tmp_path / "master.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE bse_annual_reports (scripcode TEXT, year TEXT, file_name TEXT, "
                "file_key TEXT, dt_tm TEXT, fetched_at TEXT, PRIMARY KEY (scripcode, file_key))")
    con.execute("CREATE TABLE master_companies (isin TEXT, nse_symbol TEXT, bse_code TEXT, "
                "company_name TEXT, industry TEXT, sector TEXT, is_fno_eligible INTEGER, is_nifty500 INTEGER)")
    for code, year, fname, fkey, dt, _n, _f in ROWS:
        con.execute("INSERT INTO bse_annual_reports VALUES (?,?,?,?,?,?)",
                    (code, year, fname, fkey, dt, "2026-10-10T14:48:37"))
    for code, _y, _fn, _fk, _dt, n500, fno in ROWS:
        if n500 is None:
            continue  # 500006 stays unmapped
        con.execute("INSERT OR IGNORE INTO master_companies VALUES (?,?,?,?,?,?,?,?)",
                    (f"INE{code}01010", f"SYM{code[-1]}", code, f"Company {code}", "Industrial", "Industrials", fno, n500))
    con.commit()
    con.close()
    return path


class Fake:
    def __init__(self, fail=()):
        self.calls: list[str] = []
        self.fail = set(fail)
        self.pdf = make_pdf()

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url in self.fail:
            raise RuntimeError("HTTP 503")
        return self.pdf


def run_main(master_db, out, *extra, http_get=None):
    argv = ["--master-db", str(master_db), "--out", str(out), "--delay", "0", *extra]
    return ar.main(argv, http_get=http_get or Fake(), sleeper=lambda s: None)


def rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_extract_and_zlib_round_trip():
    out = ar.extract_pdf_text(make_pdf())
    assert out.page_count == 2
    assert "Net profit after tax" in out.text
    # The TOC mention is skipped: the excerpt starts at the real prose section.
    assert out.mda_excerpt.startswith("Management Discussion and Analysis")
    assert "Revenue from operations" in out.mda_excerpt
    blob = ar.compress_text(out.text)
    assert isinstance(blob, bytes) and ar.decompress_text(blob) == out.text


def test_compression_is_much_smaller_for_repetitive_text():
    text = (PROSE * 400)
    assert len(ar.compress_text(text)) * 20 < len(text.encode("utf-8"))


def test_extract_cap_and_garbage():
    capped = ar.extract_pdf_text(make_pdf(), max_chars=50)
    assert len(capped.text) <= 50
    with pytest.raises(ValueError):
        ar.extract_pdf_text(b"not a pdf at all")


def test_extract_falls_back_to_pypdf(monkeypatch):
    pytest.importorskip("pypdf")

    def boom(*a, **k):
        raise RuntimeError("pymupdf unavailable")

    monkeypatch.setattr(ar, "_pages_pymupdf", boom)
    out = ar.extract_pdf_text(make_pdf())
    assert out.engine == "pypdf"
    assert "Net profit after tax" in out.text


def test_parse_dt_tm_rules():
    assert ar.parse_dt_tm("2012-03-26T00:00:00") == ("2012-03-26T00:00:00", "2012-03-26")
    assert ar.parse_dt_tm("2012-06-30T10:15:00") == ("2012-06-30T10:15:00", "2012-06-30")
    assert ar.parse_dt_tm("2012-06-30") == ("2012-06-30T00:00:00", "2012-06-30")
    for bad in (None, "", "   ", "garbage", "1899-01-01T00:00:00", "2999-01-01T00:00:00"):
        assert ar.parse_dt_tm(bad) is None


def test_full_build_protocol_a(master_db, tmp_path):
    out = tmp_path / "w4" / "ar.db"
    fake = Fake()
    assert run_main(master_db, out, "--checkpoint-every", "1", http_get=fake) == 0
    assert out.is_file() and not Path(str(out) + ".tmp").exists()
    assert not (tmp_path / "w4" / "ar.parts").exists()  # parts merged and removed
    assert not list(tmp_path.rglob("*.pdf"))  # PDFs are never stored

    # 2009 is outside 2010..2020: 7 index rows, including undated and file-less ones.
    assert rows(out, "SELECT COUNT(*) FROM ar_index")[0][0] == 7
    # Extraction: nifty500_fno, 2010..2018, dated, with a file: 500001 (2012), 500002 (2015) only.
    assert sorted(u.rsplit("/", 1)[-1] for u in fake.calls) == ["5000010312.pdf", "5000020315.pdf"]
    texts = rows(out, "SELECT scripcode, status, published_date, published_at, timestamp_origin, "
                      "isin, symbol, page_count, pdf_bytes, text_zlib, mda_excerpt, src_doc, src_row "
                      "FROM ar_texts ORDER BY scripcode")
    assert [t[0] for t in texts] == ["500001", "500002"]
    first = texts[0]
    assert first[1] == "ok" and first[4] == "source" and first[7] == 2 and first[8] > 0
    assert first[2] == "2012-06-30" and first[3] == "2012-06-30T10:15:00"  # dt_tm, not fetched_at
    assert first[5] == "INE50000101010" and first[6] == "SYM1"
    assert "Net profit after tax" in ar.decompress_text(first[9])
    assert len(first[10]) <= ar.MDA_EXCERPT_CHARS
    assert first[11] == "https://www.bseindia.com/bseplus/AnnualReport/500001/5000010312.pdf"
    assert first[12] == "500001|2012|5000010312"

    idx = {r[0]: r for r in rows(out, "SELECT scripcode, published_date, timestamp_origin, pdf_url, isin, "
                                     "dt_tm, src_doc, src_row FROM ar_index")}
    assert idx["500005"][1] is None and idx["500005"][2] is None  # undated: nothing invented
    assert idx["500007"][3] is None  # no file_name -> no URL
    assert idx["500006"][4] is None  # unmapped company keeps its report, no ISIN
    assert idx["500006"][1] == "2012-03-26"
    assert idx["500001"][6] == idx["500001"][3] and idx["500001"][7] == "500001|2012|5000010312"

    # dated_items: dated + downloadable rows only (500005 undated, 500007 no file).
    dated = rows(out, "SELECT source_name, doc_kind, timestamp_origin, published_date, url, pdf_url, body, "
                      "symbols_json, isins_json, run_id, src_doc, src_row FROM dated_items ORDER BY src_row")
    assert [d[11].split("|")[0] for d in dated] == ["500001", "500002", "500003", "500004", "500006"]
    assert all(d[0] == "bse_ar" and d[1] == "annual_report" and d[2] == "source" for d in dated)
    assert all(len(d[6]) <= 4000 and d[4] == d[5] == d[10] for d in dated)
    assert "Management Discussion" in dated[0][6]  # extracted -> excerpt body
    assert "text not extracted" in dated[2][6]  # not extracted -> compact summary
    assert dated[0][3] == "2012-06-30"

    for table in ("ar_index", "ar_texts", "dated_items"):
        cols = [r[1] for r in rows(out, f"PRAGMA table_info({table})")]
        assert check_source_columns(cols) == []
        assert rows(out, f"SELECT COUNT(*) FROM {table} WHERE run_id IS NULL OR run_id=''")[0][0] == 0
    run_ids = {r[0] for r in rows(out, "SELECT run_id FROM ar_index")}
    assert {r[0] for r in rows(out, "SELECT run_id FROM build_run")} == run_ids
    assert rows(out, "SELECT row_count FROM w4_build_meta")[0][0] == 7
    assert rows(out, "PRAGMA journal_mode")[0][0] == "delete"


def test_index_only_downloads_nothing(master_db, tmp_path):
    out = tmp_path / "ar.db"
    fake = Fake()
    assert run_main(master_db, out, "--index-only", http_get=fake) == 0
    assert fake.calls == []
    assert rows(out, "SELECT COUNT(*) FROM ar_index")[0][0] == 7
    assert rows(out, "SELECT COUNT(*) FROM ar_texts")[0][0] == 0
    assert rows(out, "SELECT COUNT(*) FROM dated_items")[0][0] == 5


def test_scope_and_year_options(master_db, tmp_path):
    out = tmp_path / "ar.db"
    fake = Fake()
    run_main(master_db, out, "--scope", "nifty500", "--extract-end", "2020", http_get=fake)
    # nifty500 only (500001, 500004 2019, 500005 undated skipped, 500007 no file skipped).
    assert sorted(u.rsplit("/", 1)[-1] for u in fake.calls) == ["5000010312.pdf", "5000040319.pdf"]
    out2 = tmp_path / "ar2.db"
    fake2 = Fake()
    run_main(master_db, out2, "--scope", "all", "--limit", "1", "--start-year", "2011", "--end-year", "2014",
             http_get=fake2)
    assert len(fake2.calls) == 1
    assert rows(out2, "SELECT COUNT(*) FROM ar_index")[0][0] == 4  # 2011, 2012, 2013, 2014 only


def test_resume_skips_ok_and_retries_errors(master_db, tmp_path):
    out = tmp_path / "ar.db"
    bad_url = "https://www.bseindia.com/bseplus/AnnualReport/500002/5000020315.pdf"
    first = Fake(fail={bad_url})
    run_main(master_db, out, http_get=first)
    assert len(first.calls) == 2
    status = dict(rows(out, "SELECT scripcode, status FROM ar_texts"))
    assert status["500001"] == "ok" and status["500002"].startswith("fetch_error")

    second = Fake()
    run_main(master_db, out, "--resume", http_get=second)
    assert [u.rsplit("/", 1)[-1] for u in second.calls] == ["5000020315.pdf"]  # only the failed one
    assert dict(rows(out, "SELECT scripcode, status FROM ar_texts")) == {"500001": "ok", "500002": "ok"}
    assert rows(out, "SELECT COUNT(*) FROM ar_texts")[0][0] == 2  # replaced, not duplicated

    third = Fake()
    run_main(master_db, out, "--resume", http_get=third)
    assert third.calls == []  # everything ok: nothing to do


def test_interrupt_keeps_part_and_resume_finishes(master_db, tmp_path):
    out = tmp_path / "ar.db"
    state = {"n": 0}
    good = make_pdf()

    def flaky(url):
        state["n"] += 1
        if state["n"] == 2:
            raise KeyboardInterrupt
        return good

    with pytest.raises(KeyboardInterrupt):
        run_main(master_db, out, http_get=flaky)
    parts = sorted((tmp_path / "ar.parts").glob("part_*.db"))
    assert len(parts) == 1 and not out.exists()
    assert rows(parts[0], "SELECT COUNT(*) FROM ar_texts")[0][0] == 1

    resumed = Fake()
    run_main(master_db, out, "--resume", http_get=resumed)
    assert len(resumed.calls) == 1  # only the report the interrupted run never finished
    assert rows(out, "SELECT COUNT(*) FROM ar_texts WHERE status='ok'")[0][0] == 2
    assert not (tmp_path / "ar.parts").exists()


def test_scanned_pdf_is_no_text_and_skipped_on_resume(master_db, tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    blank = doc.tobytes()
    doc.close()
    out = tmp_path / "ar.db"
    run_main(master_db, out, http_get=lambda url: blank)
    assert {r[0] for r in rows(out, "SELECT status FROM ar_texts")} == {"no_text"}
    again = Fake()
    run_main(master_db, out, "--resume", http_get=again)
    assert again.calls == []


def test_merged_texts_last_source_wins():
    def row(code, key, tag):
        base = {c: None for c in ar.AR_TEXT_COLUMNS}
        base.update(scripcode=code, file_key=key, status=tag)
        return tuple(base[c] for c in ar.AR_TEXT_COLUMNS)

    old = [row("1", "a", "old"), row("2", "b", "old")]
    new = [row("1", "a", "new"), row("3", "c", "new")]
    merged = list(ar._merged_texts([iter(old), iter(new)]))
    got = {(r[0], r[2]): r[ar.AR_TEXT_COLUMNS.index("status")] for r in merged}
    assert got == {("1", "a"): "new", ("2", "b"): "old", ("3", "c"): "new"}


def test_master_db_untouched(master_db, tmp_path):
    before = master_db.read_bytes()
    run_main(master_db, tmp_path / "ar.db", "--index-only")
    assert master_db.read_bytes() == before


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        ar.main(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    for flag in ("--index-only", "--scope", "--resume", "--checkpoint-every", "--extract-end", "--limit"):
        assert flag in text


def test_ssd_write_lint_clean():
    path = Path(ar.__file__)
    assert lint_source(path.read_text(encoding="utf-8"), "reality_engine/ingestion/ar_2010_fetcher.py") == []
