"""AR 2010-2020 Colab worklist + download/extract helper tests (T-307).

Zero network, tmp_path only, REALITY_DATA_ROOT must be empty. The synthetic
``ar_db`` mimics the T-303 store tables ``ar_index`` / ``ar_texts``.
"""
import sqlite3
from importlib import import_module
from pathlib import Path

import pytest

loader = import_module("reality_engine.ingestion.ar_colab_loader")
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

pytest.importorskip("pyarrow")
pymupdf = pytest.importorskip("pymupdf")

# scripcode, year, file_key, pdf_url, isin, symbol, company, pubdate, dt_tm, n500, fno
INDEX_ROWS = [
    ("500010", "2012", "5000100312", "https://x/A.pdf", "INE010A01010", "AAA", "Co A", "2012-06-30", "2012-06-30T10:15:00", 1, 0),
    ("500011", "2011", "5000110311", "https://x/B.pdf", "INE011A01010", "BBB", "Co B", "2011-07-07", "2011-07-07T00:00:00", 0, 1),
    ("500012", "2015", "5000120315", "https://x/C.pdf", "INE012A01010", "CCC", "Co C", "2015-08-01", "2015-08-01T00:00:00", 0, 0),
    ("500013", "2010", "5000130310", "https://x/D.pdf", None, None, None, "2012-03-26", "2012-03-26T00:00:00", None, None),
    ("500014", "2019", "5000140319", "https://x/E.pdf", "INE014A01010", "EEE", "Co E", "2019-09-09", "2019-09-09T00:00:00", 1, 1),
    ("500015", "2013", "5000150313", "https://x/F.pdf", "INE015A01010", "FFF", "Co F", "2013-05-05", "2013-05-05T00:00:00", 1, 0),
    ("500016", "2014", "5000160314", "https://x/G.pdf", "INE016A01010", "GGG", "Co G", "2014-05-05", "2014-05-05T00:00:00", 0, 0),
    ("500017", "2018", "5000170318", "https://x/H.pdf", "INE017A01010", "HHH", "Co H", None, None, 1, 1),
]
# 500014 already ok (excluded); 500015 no_text and 500016 fetch_error stay in.
TEXT_ROWS = [
    ("500014", "5000140319", "ok"),
    ("500015", "5000150313", "no_text"),
    ("500016", "5000160314", "fetch_error: HTTP 404 for https://x/G.pdf"),
]


@pytest.fixture()
def ar_db(tmp_path):
    path = tmp_path / "ar_2010_2020.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE ar_index (scripcode TEXT, year TEXT, file_key TEXT, pdf_url TEXT, "
        "isin TEXT, symbol TEXT, company_name TEXT, published_date TEXT, dt_tm TEXT, "
        "is_nifty500 INTEGER, is_fno_eligible INTEGER)")
    con.execute("CREATE TABLE ar_texts (scripcode TEXT, file_key TEXT, status TEXT)")
    con.executemany("INSERT INTO ar_index VALUES (?,?,?,?,?,?,?,?,?,?,?)", INDEX_ROWS)
    con.executemany("INSERT INTO ar_texts VALUES (?,?,?)", TEXT_ROWS)
    con.commit()
    con.close()
    return path


def test_worklist_excludes_ok_and_orders_by_priority(ar_db):
    rows = loader.build_worklist(ar_db)
    doc_ids = [r["doc_id"] for r in rows]
    assert "500014|2019|5000140319" not in doc_ids
    # priority 0 dated first (2011 before 2012), then no_text 2013, undated last;
    # then priority 1 (2014 fetch_error before 2015), then priority 2.
    assert doc_ids == [
        "500011|2011|5000110311",
        "500010|2012|5000100312",
        "500015|2013|5000150313",
        "500017|2018|5000170318",
        "500016|2014|5000160314",
        "500012|2015|5000120315",
        "500013|2010|5000130310",
    ]
    by_id = {r["doc_id"]: r for r in rows}
    assert by_id["500015|2013|5000150313"]["seed_status"] == "no_text"
    assert by_id["500016|2014|5000160314"]["seed_status"] == "fetch_error"
    assert by_id["500011|2011|5000110311"]["strategy_universe"] == 1
    assert by_id["500012|2015|5000120315"]["priority"] == 1
    assert by_id["500013|2010|5000130310"]["priority"] == 2
    assert by_id["500013|2010|5000130310"]["downloadable"] == 1


def test_worklist_parquet_roundtrip(ar_db, tmp_path):
    rows = loader.build_worklist(ar_db)
    out = tmp_path / "sub" / "worklist.parquet"
    loader.write_worklist_parquet(rows, out)
    back = loader.load_worklist_parquet(out)
    assert [r["doc_id"] for r in back] == [r["doc_id"] for r in rows]
    assert back[0]["priority"] == 0
    summary = loader.export_worklist(ar_db, tmp_path / "w2.parquet")
    assert summary["rows"] == 7
    assert summary["by_priority"] == {0: 4, 1: 2, 2: 1}
    assert summary["seed_no_text"] == 1


def test_block_tracker_stop_rule():
    tracker = loader.BlockTracker(window=200, max_fail_rate=0.20, min_requests=50)
    for _ in range(49):
        tracker.record(403)
    assert not tracker.should_abort  # not armed yet
    tracker.record(403)
    assert tracker.should_abort  # 50/50 blocked
    with pytest.raises(loader.BlockedAbort):
        tracker.check()

    calm = loader.BlockTracker(window=200, max_fail_rate=0.20, min_requests=50)
    for _ in range(100):
        calm.record(404)  # dead links are not a block
    for _ in range(100):
        calm.record(200)
    assert not calm.should_abort

    mixed = loader.BlockTracker(window=200, max_fail_rate=0.20, min_requests=50)
    for _ in range(30):
        mixed.record(429)
    for _ in range(30):
        mixed.record(200)
    assert mixed.should_abort  # 30/60 = 50%


def test_rate_limiter_spaces_requests():
    now = [100.0]
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = loader.RateLimiter(0.55, sleeper=fake_sleep, clock=lambda: now[0])
    limiter.wait()
    limiter.wait()
    now[0] += 0.2  # partial interval elapsed outside the limiter
    limiter.wait()
    assert sleeps == pytest.approx([0.55, 0.35])


class _FakeResp:
    def __init__(self, status: int, content: bytes = b"", headers: dict | None = None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}


class _FakeSession:
    def __init__(self, responses: list[_FakeResp]):
        self._responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers or {}))
        return self._responses.pop(0)


def _no_sleep(_seconds: float) -> None:
    pass


def test_fetch_pdf_retries_then_succeeds():
    pdf = b"%PDF-1.4 fake"
    session = _FakeSession([_FakeResp(500), _FakeResp(200, pdf)])
    sleeps: list[float] = []
    out = loader.fetch_pdf("https://x/a.pdf", session=session, sleeper=sleeps.append,
                           limiter=loader.RateLimiter(sleeper=_no_sleep))
    assert out == pdf
    assert sleeps == [2.0]
    assert session.calls[0][1]["User-Agent"] == loader.USER_AGENT
    assert "agarw" not in session.calls[0][1]["User-Agent"]


def test_fetch_pdf_404_not_retried_and_retry_after_honoured():
    session = _FakeSession([_FakeResp(404)])
    with pytest.raises(LookupError):
        loader.fetch_pdf("https://x/missing.pdf", session=session, sleeper=_no_sleep)
    assert len(session.calls) == 1

    session = _FakeSession([_FakeResp(429, headers={"Retry-After": "7"}),
                            _FakeResp(200, b"%PDF-ok")])
    sleeps: list[float] = []
    assert loader.fetch_pdf("https://x/b.pdf", session=session, sleeper=sleeps.append,
                            limiter=loader.RateLimiter(sleeper=_no_sleep)) == b"%PDF-ok"
    assert sleeps == [7.0]


def test_fetch_pdf_aborts_on_block():
    session = _FakeSession([_FakeResp(403)] * 10)
    tracker = loader.BlockTracker(min_requests=2)
    with pytest.raises(loader.BlockedAbort):
        loader.fetch_pdf("https://x/c.pdf", session=session, tracker=tracker,
                         retries=5, sleeper=_no_sleep)


def test_extract_pages_and_usable_threshold():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Management Discussion and Analysis\nRevenue grew by twelve percent this year.")
    doc.new_page()  # blank scanned page: no text layer
    data = doc.tobytes()
    doc.close()
    pages = loader.extract_pdf_pages(data)
    assert len(pages) == 2
    assert loader.page_is_usable(pages[0])
    assert not loader.page_is_usable(pages[1])
    assert loader.decompress_page(loader.compress_page(pages[0])) == pages[0]
    with pytest.raises(ValueError):
        loader.extract_pdf_pages(b"not a pdf at all")


def test_ssd_lint_clean():
    path = Path(loader.__file__)
    assert lint_source(path.read_text(encoding="utf-8"),
                       "reality_engine/ingestion/ar_colab_loader.py") == []
