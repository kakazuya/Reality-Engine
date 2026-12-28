"""Tests for the missing-presentation fetch engine (offline; fake HTTP/Drive)."""

import csv
import hashlib
import json
import threading
import time

import pytest

from reality_engine.scripts import deck_catalogue as dc
from reality_engine.scripts import deck_fetch_missing as F


def _missing_row(key="BSE:k1", exchange="BSE", symbol="AAA", url="bse:11111111-2222-3333-4444-555555555555.pdf",
                 known_at="2026-06-23T10:00:00", title="Investor Presentation", order=1,
                 isin_filed="INE1", company_isin="INE1", company_name="Alpha Ltd", sector="Tech"):
    return {"key": key, "exchange": exchange, "symbol": symbol, "url": url, "known_at": known_at,
            "title": title, "fetch_order": str(order), "fetch": "yes", "isin": isin_filed,
            "company_isin": company_isin, "company_name": company_name, "sector": sector}


class FakeStorage:
    def __init__(self, existing=None, free=5e12):
        self.existing = dict(existing or {})
        self.free = free
        self.uploads = []
        self.about_calls = []

    def about_json(self, remote):
        self.about_calls.append(remote)
        return {"total": 5e12, "used": 1e11, "free": self.free}

    def upload(self, dest, data):
        if dest in self.existing:
            raise RuntimeError("immutable: exists")
        self.existing[dest] = bytes(data)
        self.uploads.append((dest, bytes(data)))

    def remote_size(self, dest):
        if dest in self.existing:
            return len(self.existing[dest])
        return None

    def download(self, dest):
        return self.existing.get(dest)


def _fake_probe(b):
    if not b.startswith(b"%PDF-"):
        raise ValueError("missing PDF header")
    return {"pages": 10, "slide_like": "yes"}


def _engine(tmp_path, rows, held=None, storage=None, http=None, probe=None, **kw):
    ledger = F.Ledger(str(tmp_path / "ledger.db"))
    companies = [{"isin": "INE1", "nse_symbol": "AAA", "bse_code": "500001",
                  "company_name": "Alpha Ltd", "sector": "Tech", "industry": ""}]
    master = {c["isin"]: c for c in companies}
    rows = list(rows)
    missing_by_key = {r["key"]: r for r in rows}
    defaults = dict(min_interval=0.0, refusal_wait=60.0, pilot_size=1,
                    catalogue_path=str(tmp_path / "fetched_catalogue.csv"))
    defaults.update(kw)
    eng = F.FetchEngine(
        ledger, storage or FakeStorage(), rows, master, companies, held or set(),
        "gdrive_neo:InfoArchive/deck_fetch_test", lambda m: _logs.append(m),
        http_get_fn=http or (lambda u: (200, "application/pdf", super_pdf(), "")),
        probe_fn=probe or _fake_probe,
        missing_by_key=missing_by_key, **defaults)
    return eng, ledger


_logs = []


def super_pdf(tag=b"a"):
    return b"%PDF-1.4 " + tag * 100


def test_skip_title_reason_skips_outcome_press_schedule_and_press_style():
    axis = ("Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | "
            "ANALYSTS/INSTITUTIONAL INVESTORS MEET - PRESENTATION")
    assert F.skip_title_reason(axis) == "outcome_letter"
    assert F.skip_title_reason(
        "Press Release | Some Ltd has informed the Exchange regarding a press release dated "
        "May 1, 2026, titled 'Investor Presentation'.") == ""
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Intimation | "
        "Schedule of analyst meet") == "schedule_or_call_notice"
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Investor's Presentation "
        "for Aztec Fluids & Machinery Limited Resolves Procedural Banking Classification") == ""
    # keep a real presentation that mentions a press release + enclosed presentation
    assert F.skip_title_reason(
        "Press Release | Suprajit Engineering Limited has informed the Exchange regarding a press "
        "release dated May 25, 2026, titled 'Please find enclosed Press Release and Investors "
        "Presentation dated May 25, 2026.'") == ""
    assert F.skip_title_reason("Investor Presentation | Investor Presentation") == ""
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | "
        "The presentation on the Unaudited Financial Results made to the analysts is enclosed.") == ""


def test_skip_title_reason_extended_hidden_presentation_rules():
    keep = [
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Submission of Investor Presentation for the Earnings Call scheduled on Wednesday, November 04, 2026.",
        "Investor Presentation | Automotive Axles Limited has informed the Exchange about Investor Presentation of the Automotive Axles Limited 2QFY23 Financial Performance Discussion scheduled to be held on Wednesday, 9th November, 2022 at 03:00PM (IST).",
        "Press Release | Ujjivan Small Finance Bank Limited has informed the Exchange regarding a press release dated January 23, 2025, titled \"Investor Presentation and Press Release for Q3 \".",
        "Updates | Adani Enterprises Limited has informed the Exchange regarding 'Submission of Media Release and Investor Presentation on UnauditedFinancial Results (Standalone and Consolidated) for the quarter ended30th June, 2023'.",
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Disclosure under Regulation 30 read with Schedule III of the SEBI (LODR) Regulations, 2015- Presentation on the Unaudited Financial Results for the quarter and half year ended September 30, 2026",
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | Analyst Presentation for Q3 Financial Results",
        "Outcome of Board Meeting | Financial Results and Investor Presentation as of March 31, 2025",
        "General Updates | Press Release and Corporate Presentation for Un-Audited Financial Results for the quarter and nine-month ended 31st December, 2024",
        # Held results-labelled rows skipped before: meeting-intimation / press-release / outcome presentation files
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Intimation | Investors/ Analysts Presentation for the First Quarter ended on June 30, 2022.",
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Intimation | Intimation of Investor Presentation- Q3 & 9M FY24.",
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Press Release and Presentation to Institutional Investors/Analyst - Unaudited Financial Results for the quarter ended June 30, 2023",
        "Announcement under Regulation 30 (LODR)-Investor Presentation | The fact sheet of the Consolidated Financial Data for the quarter and period ending December 31, 2022. The Company has scheduled an investor/analyst call on January 20, 2023",
        "Announcement under Regulation 30 (LODR)-Investor Presentation | In terms of Regulation 30 of the SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015, as amended from time to time, the Company has announced its Unaudited Standalone and Consolidated Financial Results",
        "Outcome of Board Meeting | Banaras Beads Limited has informed the Exchange regarding Outcome of Board Meeting held on July 25, 2024.Result Presentation for quarter ended 30.06.2024 ( Standalone Financial Performance)",
        "Press Release | Welspun Corp Limited has informed the Exchange regarding a press release dated February 02, 2023, titled \"Business Update and Investors Presentation\".",
        # BSE Investor Presentation category: title-only intimation kept (held PDFs with same title are decks)
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Intimation attached",
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Please find our attached intimation on the captioned subject.",
    ]
    for title in keep:
        assert F.skip_title_reason(title) == "", title
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Investor Presentation | Pursuant to Regulation 30 read with Part A "
        "Schedule III of the SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015 and the "
        "Company's Policy on Determination of Materiality ....") == "notice_without_presentation"
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | In furtherance of our "
        "intimation dated July 25, 2023, we wish to inform that the said Earnings Conference Call was held today "
        "i.e. July 28, 2023. The presentation made to the participants ....") == "outcome_letter"
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | Presentation made to the "
        "Analyst/Institutional Investor This is further to our letter bearing REF:NS:SEC ....") == "outcome_letter"
    assert F.skip_title_reason(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | "
        "ANALYSTS/INSTITUTIONAL INVESTORS MEET - PRESENTATION") == "outcome_letter"


def test_prepare_items_unskips_rows_now_kept_by_extended_title_rules(tmp_path):
    row = _missing_row(key="k1", order=1,
                       title="Investor Presentation | Some Ltd has informed the Exchange about Investor Presentation and Press Release")
    eng, led = _engine(tmp_path, [row])
    led.ensure_item(row)
    led.update("k1", result="skipped_title", reason="press_release")
    skipped = eng.prepare_items()
    assert skipped == []
    rec = led.get("k1")
    assert rec["result"] == "" and rec["reason"] == ""
    assert rec["url"].startswith("https://www.bseindia.com/xml-data/corpfiling/AttachHis/")
    assert [r["key"] for r in led.pending()] == ["k1"]


def test_resolve_url_and_destination_path():
    assert F.resolve_url("bse:abc.pdf") == F.BSE_ATTACH + "abc.pdf"
    assert F.resolve_url("https://nsearchives.nseindia.in/corporate/X.pdf").endswith("X.pdf")
    master = {"INE1": {"bse_code": "500001", "nse_symbol": "AAA"}}
    bse = _missing_row(url="bse:344eb6f6-ee60-40ee-a95c-096611880f78.pdf", known_at="2026-06-23T10:00:00")
    p = F.destination_path(bse, master, "gdrive_neo:InfoArchive/deck_fetch_20261222")
    assert p == "gdrive_neo:InfoArchive/deck_fetch_20261222/bse/500001/20260623_344eb6f6-ee60-40ee-a95c-096611880f78.pdf"
    nse = _missing_row(key="NSE:1", exchange="NSE", symbol="ABC", isin_filed="INE2", company_isin="INE2",
                       url="https://nsearchives.nseindia.in/corporate/ABC_29052026132043_IP.pdf",
                       known_at="2026-05-29T12:00:00")
    p2 = F.destination_path(nse, master, "gdrive_neo:InfoArchive/deck_fetch_20261222")
    assert p2 == "gdrive_neo:InfoArchive/deck_fetch_20261222/nse/ABC/20260529_ABC_29052026132043_IP.pdf"


def test_slide_like_metrics():
    assert F.slide_like_metrics(2, [0.77, 0.77]) == "no"
    assert F.slide_like_metrics(25, [1.78, 1.78]) == "yes"
    assert F.slide_like_metrics(4, [1.78]) == "no"
    assert F.slide_like_metrics(12, [0.77]) == "no"


def test_probe_rejects_non_pdf_header_without_reading():
    with pytest.raises(ValueError):
        F.probe_pdf(b"<html>captcha</html>")


def test_ledger_persists_skip_upload_and_pending(tmp_path):
    led = F.Ledger(str(tmp_path / "l.db"))
    r1 = _missing_row(key="k1", order=1)
    r2 = _missing_row(key="k2", order=2)
    led.ensure_item(r1)
    led.ensure_item(r2)
    led.update("k1", result="skipped_title", reason="press_release")
    led.update("k2", result="uploaded", sha256="abc", drive_path="d", bytes=12)
    assert [r["key"] for r in led.pending()] == []
    r3 = _missing_row(key="k3", order=3)
    led.ensure_item(r3)
    assert [r["key"] for r in led.pending()] == ["k3"]
    led.meta_set("pilot_done", "1")
    led.exchange_update("BSE", stage=1, blocked_until=123.0)
    assert led.exchange_get("BSE")["stage"] == 1
    # reopen preserves state
    led2 = F.Ledger(str(tmp_path / "l.db"))
    assert led2.get("k2")["result"] == "uploaded"
    assert led2.meta_get("pilot_done") == "1"


def test_prepare_items_lists_skips_and_keeps_plain_presentation(tmp_path):
    rows = [_missing_row(key="a", order=1, title="Investor Presentation"),
            _missing_row(key="b", order=2,
                         title="Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Outcome | "
                               "ANALYSTS/INSTITUTIONAL INVESTORS MEET - PRESENTATION")]
    eng, led = _engine(tmp_path, rows)
    skipped = eng.prepare_items()
    assert [r["key"] for r, _ in skipped] == ["b"]
    assert led.get("a")["result"] == ""
    assert led.get("b")["result"] == "skipped_title"
    out = tmp_path / "skipped.txt"
    eng.skipped_path = str(out)
    assert eng.write_skipped_list(str(out)) == 1
    assert "outcome_letter" in out.read_text(encoding="utf-8")


def test_process_upload_dedupe_held_and_invalid(tmp_path):
    st = FakeStorage()
    data1 = super_pdf(b"b")
    # http returns same bytes for first, different for second
    seq = [data1, super_pdf(b"c"), data1]
    calls = {"n": 0}

    def http_url(u):
        d = seq[calls["n"] % len(seq)]
        calls["n"] += 1
        return 200, "application/pdf", d, ""

    rows = [_missing_row(key="k1", order=1),
            _missing_row(key="k2", order=2, url="bse:22222222-2222-3333-4444-555555555555.pdf"),
            _missing_row(key="k3", order=3, url="bse:33333333-2222-3333-4444-555555555555.pdf")]
    eng, led = _engine(tmp_path, rows, storage=st, http=http_url)
    eng.prepare_items()
    assert eng.process_row(led.get("k1")) == "done"
    rec = led.get("k1")
    assert rec["result"] == "uploaded"
    sha1 = hashlib.sha256(data1).hexdigest()
    assert rec["sha256"] == sha1 and rec["bytes"] == len(data1)
    assert rec["pages"] == 10 and rec["slide_like"] == "yes"
    assert rec["drive_path"].endswith("/bse/500001/20260623_11111111-2222-3333-4444-555555555555.pdf")
    assert len(st.uploads) == 1 and st.remote_size(rec["drive_path"]) == len(data1)
    # k2 returns new bytes -> uploaded
    assert eng.process_row(led.get("k2")) == "done"
    assert led.get("k2")["result"] == "uploaded" and len(st.uploads) == 2
    # k3 returns k1 bytes -> same_as, no upload
    assert eng.process_row(led.get("k3")) == "done"
    rec3 = led.get("k3")
    assert rec3["result"] == "same_as" and rec3["same_as"] == "k1"
    assert len(st.uploads) == 2
    # held-sha match on another row -> same_as held
    data4 = super_pdf(b"d")
    eng2, led2 = _engine(tmp_path / "e2", [_missing_row(key="k4", order=1)], held={hashlib.sha256(data4).hexdigest()},
                         storage=FakeStorage(), http=lambda u: (200, "application/pdf", data4, ""))
    eng2.prepare_items()
    assert eng2.process_row(led2.get("k4")) == "done"
    assert led2.get("k4")["result"] == "same_as" and led2.get("k4")["same_as"].startswith("held:")
    assert len(eng2.storage.uploads) == 0
    # invalid PDF header -> invalid_pdf, no upload
    eng3, led3 = _engine(tmp_path / "e3", [_missing_row(key="k5", order=1)],
                         storage=FakeStorage(), http=lambda u: (200, "text/html", b"<html>no</html>", ""))
    eng3.prepare_items()
    assert eng3.process_row(led3.get("k5")) == "done"
    assert led3.get("k5")["result"] == "invalid_pdf" and len(eng3.storage.uploads) == 0


def test_refusal_blocks_60_minutes_then_second_refusal_stops_night(tmp_path):
    st = FakeStorage()
    eng, led = _engine(tmp_path, [_missing_row(key="k1", order=1)], storage=st,
                       http=lambda u: (403, "text/html", b"no", "HTTP 403 Forbidden"), refusal_wait=3600)
    eng.prepare_items()
    row = led.get("k1")
    assert eng.process_row(row) == "first"
    state = led.exchange_get("BSE")
    assert state["stage"] == 1 and state["night_stopped"] == 0
    assert state["blocked_until"] > time.time() + 3000
    assert led.get("k1")["result"] == "paused"
    # simulate 60 minutes passing and the one retry still refused
    led.exchange_update("BSE", blocked_until=0, last_request_ts=0)
    assert eng.process_row(led.get("k1")) == "night"
    state = led.exchange_get("BSE")
    assert state["night_stopped"] == 1 and state["stage"] == 2
    assert state["blocked_until"] > time.time() + 3600
    # same refusal on captcha 200
    assert F.is_refusal(200, "text/html", b"<html><title>Just a moment...</title>captcha</html>")
    assert not F.is_refusal(200, "application/pdf", b"%PDF-1.4")


def test_pilot_report_estimates_and_thresholds(tmp_path):
    rows = [_missing_row(key="a", order=1), _missing_row(key="b", order=2)]
    st = FakeStorage(free=5e12)
    eng, led = _engine(tmp_path, rows, storage=st, pilot_size=2,
                       http=lambda u: (200, "application/pdf", super_pdf(b"x"), ""))
    eng.prepare_items()
    assert eng.run_pilot() is True
    assert led.meta_get("pilot_done") == "1"
    stats = json.loads(led.meta_get("pilot_stats"))
    assert stats["n"] == 2
    assert stats["proceed"] is True and stats["slide_like"] == 2
    assert stats["total_estimate_bytes"] > stats["avg_bytes"]
    assert any("PILOT_DONE" in m for m in _logs)
    # low free space stops
    eng2, led2 = _engine(tmp_path / "low", rows, storage=FakeStorage(free=1),
                         pilot_size=2, http=lambda u: (200, "application/pdf", super_pdf(b"y"), ""),
                         probe=lambda b: {"pages": 2, "slide_like": "no"})
    eng2.prepare_items()
    assert eng2.run_pilot() is False
    assert led2.meta_get("pilot_stop") == "threshold"


def test_expired_night_stop_is_lifted_and_work_resumes(tmp_path):
    data = super_pdf(b"n")
    eng, led = _engine(tmp_path, [_missing_row(key="k1", order=1)], http=lambda u: (200, "application/pdf", data, ""))
    led.exchange_update("BSE", stage=2, night_stopped=1, blocked_until=time.time() - 10,
                        last_request_ts=0)
    eng.prepare_items()
    assert eng.process_row(led.get("k1")) == "done"
    assert led.get("k1")["result"] == "uploaded"
    st = led.exchange_get("BSE")
    assert st["night_stopped"] == 0 and st["stage"] == 0 and st["blocked_until"] == 0
    # run_pilot also lifts an expired night stop and completes the pilot
    eng2, led2 = _engine(tmp_path / "r2", [_missing_row(key="k1", order=1)], pilot_size=1,
                         http=lambda u: (200, "application/pdf", data, ""))
    led2.exchange_update("BSE", stage=2, night_stopped=1, blocked_until=time.time() - 10,
                         last_request_ts=0)
    eng2.prepare_items()
    assert eng2.run_pilot() is True
    st2 = led2.exchange_get("BSE")
    assert st2["night_stopped"] == 0 and led2.get("k1")["result"] == "uploaded"


def test_sha_reserved_under_lock_prevents_two_exchange_workers_uploading_same_pdf(tmp_path):
    data = super_pdf(b"same")
    started = threading.Event()
    release = threading.Event()
    uploads = []

    class BlockingStorage(FakeStorage):
        def upload(self, dest, data_bytes):
            uploads.append(dest)
            if len(uploads) == 1:
                started.set()
                release.wait(5)
            self.existing[dest] = bytes(data_bytes)

    st = BlockingStorage()
    rows = [
        _missing_row(key="k1", order=1, url="bse:11111111-1111-1111-1111-111111111111.pdf"),
        _missing_row(key="k2", order=2, url="bse:22222222-2222-2222-2222-222222222222.pdf"),
    ]
    eng, led = _engine(tmp_path, rows, storage=st,
                       http=lambda u: (200, "application/pdf", data, ""))
    eng.prepare_items()
    results = {}

    def worker(key):
        results[key] = eng.process_row(led.get(key))

    t1 = threading.Thread(target=worker, args=("k1",))
    t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=worker, args=("k2",))
    t2.start()
    t2.join(5)
    assert not t2.is_alive()
    release.set()
    t1.join(5)
    assert len(uploads) == 1
    assert {led.get("k1")["result"], led.get("k2")["result"]} == {"uploaded", "same_as"}
    assert led.active_reservations() == []


def test_sha_reservation_released_on_upload_failure(tmp_path):
    data = super_pdf(b"fail")

    class FailOnceStorage(FakeStorage):
        def upload(self, dest, data_bytes):
            if not getattr(self, "failed", False):
                self.failed = True
                raise RuntimeError("temporary Drive failure")
            super().upload(dest, data_bytes)

    st = FailOnceStorage()
    rows = [
        _missing_row(key="k1", order=1, url="bse:33333333-1111-1111-1111-111111111111.pdf"),
        _missing_row(key="k2", order=2, url="bse:44444444-2222-2222-2222-222222222222.pdf"),
    ]
    eng, led = _engine(tmp_path, rows, storage=st,
                       http=lambda u: (200, "application/pdf", data, ""))
    eng.prepare_items()
    assert eng.process_row(led.get("k1")) == "upload_failed"
    assert led.active_reservations() == []
    assert led.get("k1")["result"] == "uploading"
    assert eng.process_row(led.get("k2")) == "done"
    assert led.get("k2")["result"] == "uploaded"
    assert len(st.uploads) == 1


def test_sha_reservation_holds_across_ledger_connections_and_expires_after_30_minutes(tmp_path):
    db = str(tmp_path / "shared.db")
    l1 = F.Ledger(db)
    l2 = F.Ledger(db)
    sha = "a" * 64
    assert l1.reserve_sha(sha, "k1", now=1000.0) is None
    # second connection (another process) sees the live reservation
    assert l2.reserve_sha(sha, "k2", now=1005.0) == "k1"
    # reservation older than 30 minutes is released
    assert l2.reserve_sha(sha, "k2", now=1000.0 + 1801.0) is None
    assert l2.active_reservations() == [{"sha256": sha, "key": "k2", "reserved_at": 2801.0}]
    assert l1.reserve_sha(sha, "k1", now=2802.0) == "k2"
    l2.release_sha(sha, "k2")
    assert l1.reserve_sha(sha, "k1", now=2803.0) is None
    l1.release_sha(sha, "k1")
    assert l2.active_reservations() == []


def test_partner_filing_marked_on_reservation_returns_to_queue_if_upload_fails(tmp_path):
    data = super_pdf(b"partner")

    class FailFirstKeyStorage(FakeStorage):
        def upload(self, dest, data_bytes):
            if "11111111" in dest and not getattr(self, "failed", False):
                self.failed = True
                raise RuntimeError("temporary upload failure")
            super().upload(dest, data_bytes)

    st = FailFirstKeyStorage()
    rows = [
        _missing_row(key="k1", order=1, url="bse:11111111-1111-1111-1111-111111111111.pdf"),
        _missing_row(key="k2", order=2, url="bse:22222222-2222-2222-2222-222222222222.pdf"),
    ]
    eng, led = _engine(tmp_path, rows, storage=st,
                       http=lambda u: (200, "application/pdf", data, ""))
    eng.prepare_items()
    sha = hashlib.sha256(data).hexdigest()
    # k1 has reserved the sha and is uploading (another process/worker)
    assert led.reserve_sha(sha, "k1", now=time.time()) is None
    assert eng.process_row(led.get("k2")) == "done"
    r2 = led.get("k2")
    assert r2["result"] != "same_as" and r2["result"] == "retry"
    assert "k2" in [r["key"] for r in led.pending()]
    assert len(st.uploads) == 0
    # uploader fails: partner must stay pending, not final same_as
    assert eng.process_row(led.get("k1")) == "upload_failed"
    r2 = led.get("k2")
    assert r2["result"] == "retry" and not (r2.get("same_as") or "")
    assert "k2" in [r["key"] for r in led.pending()]
    # partner can still upload productively after the reservation was released
    assert eng.process_row(led.get("k2")) == "done"
    assert led.get("k2")["result"] == "uploaded"
    assert len(st.uploads) == 1


def test_401_406_503_three_in_row_pause_exchange_like_refusal(tmp_path):
    statuses = [(401, "HTTP 401 Unauthorized"), (406, "HTTP 406 Not Acceptable"),
                (503, "HTTP 503 Service Unavailable")]
    calls = {"n": 0}

    def http(u):
        code, err = statuses[min(calls["n"], len(statuses) - 1)]
        calls["n"] += 1
        return code, "text/plain", b"no", err

    eng, led = _engine(tmp_path, [_missing_row(key="k1", order=1)], http=http, refusal_wait=60.0)
    eng.prepare_items()
    assert eng.process_row(led.get("k1")) == "done"
    assert led.exchange_get("BSE")["failure_streak"] == 1
    assert led.get("k1")["result"] == "http_401"
    assert eng.process_row(led.get("k1")) == "done"
    assert led.exchange_get("BSE")["failure_streak"] == 2
    assert led.get("k1")["result"] == "http_406"
    assert eng.process_row(led.get("k1")) == "first"
    st = led.exchange_get("BSE")
    assert st["stage"] == 1 and st["night_stopped"] == 0
    assert st["blocked_until"] > time.time() + 30
    assert st["failure_streak"] == 0
    assert led.get("k1")["result"] == "paused"
    # a non-soft response resets the streak; two soft failures do not pause
    seq = [401, 401, 404, 401]
    n = {"i": 0}
    def http2(u):
        code = seq[n["i"]]
        n["i"] += 1
        return code, "text/plain", b"no", "HTTP %s" % code
    eng2, led2 = _engine(tmp_path / "reset", [_missing_row(key="k1", order=1)], http=http2)
    eng2.prepare_items()
    for _ in range(4):
        eng2.process_row(led2.get("k1"))
    st2 = led2.exchange_get("BSE")
    assert st2["stage"] == 0 and st2["blocked_until"] == 0 and st2["failure_streak"] == 1


def test_build_catalogue_rows_group_ids_stable_between_runs(tmp_path):
    companies = [
        {"isin": "INE1", "nse_symbol": "AAA", "bse_code": "500001", "company_name": "Alpha Ltd",
         "sector": "Tech", "industry": ""},
        {"isin": "INE2", "nse_symbol": "BBB", "bse_code": "500002", "company_name": "Beta Ltd",
         "sector": "Tech", "industry": ""},
    ]
    ctx = tmp_path / "ctx.csv"
    with open(ctx, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["sha256", "group", "exchange", "symbol", "isin",
                                          "known_at", "title", "company_name"])
        w.writeheader()
        w.writerow({"sha256": "ctx1", "group": "G000010", "exchange": "BSE", "symbol": "AAA",
                    "isin": "INE1", "known_at": "2026-05-10T10:00:00",
                    "title": "Investor Presentation Q1FY26", "company_name": "Alpha Ltd"})
    miss = {}
    def rec(key, exchange, sym, isin, date, title):
        row = _missing_row(key=key, exchange=exchange, symbol=sym, company_isin=isin,
                           known_at=date, title=title, company_name="")
        row["company_id"] = isin
        miss[key] = row
        return {"key": key, "sha256": "sha_" + key, "exchange": exchange,
                "known_at": date, "title": title}
    recs1 = [
        rec("b1", "BSE", "BBB", "INE2", "2026-06-10T10:00:00", "Investor Presentation Q2FY26"),
        rec("b2", "BSE", "BBB", "INE2", "2026-06-10T10:05:00", "Investor Presentation Q2FY26"),
        rec("a_dup", "BSE", "AAA", "INE1", "2026-05-10T10:00:00", "Investor Presentation Q1FY26"),
    ]
    rows1 = F.build_catalogue_rows(recs1, miss, companies, [str(ctx)])
    g1 = {r["sha256"]: r["group"] for r in rows1}
    assert g1["sha_b1"] == g1["sha_b2"] == "G000011"  # new-only cluster above existing max
    assert g1["sha_a_dup"] == "G000010"               # context group id preserved
    recs2 = recs1 + [
        rec("a_new", "BSE", "AAA", "INE1", "2026-08-10T10:00:00", "Investor Presentation Q3FY26"),
    ]
    rows2 = F.build_catalogue_rows(recs2, miss, companies, [str(ctx)])
    g2 = {r["sha256"]: r["group"] for r in rows2}
    assert g2["sha_b1"] == g2["sha_b2"] == "G000011"
    assert g2["sha_a_dup"] == "G000010"
    assert g2["sha_a_new"] == "G000012"


def test_prepare_items_uses_one_transaction(tmp_path):
    rows = []
    for i in range(20):
        rows.append(_missing_row(key="ok%d" % i, order=i + 1, title="Investor Presentation"))
        rows.append(_missing_row(key="sk%d" % i, order=100 + i, title="Press Release"))

    class Counter:
        def __init__(self, conn):
            self._conn = conn
            self.commits = 0
        def commit(self):
            self.commits += 1
            return self._conn.commit()
        def __getattr__(self, name):
            return getattr(self._conn, name)

    eng, led = _engine(tmp_path, rows)
    proxy = Counter(led.conn)
    led.conn = proxy
    skipped = eng.prepare_items()
    assert len(skipped) == 20
    assert proxy.commits == 1
    assert led.get("ok0")["result"] == ""
    assert led.get("sk0")["result"] == "skipped_title"


def test_catalogue_flush_columns_append_and_no_duplicates(tmp_path):
    rows = [_missing_row(key="a", order=1, known_at="2026-05-10T10:00:00"),
            _missing_row(key="b", order=2, known_at="2026-05-11T10:00:00")]
    eng, led = _engine(tmp_path, rows, catalogue_batch=1)
    eng.prepare_items()
    for key in ("a", "b"):
        rec = _missing_row(key=key, order=int(led.get(key)["fetch_order"]),
                           known_at=led.get(key)["known_at"])
        data = super_pdf(key.encode())
        led.update(key, result="uploaded", sha256=hashlib.sha256(data).hexdigest(),
                   bytes=len(data), pages=10, slide_like="yes", time="2026-06-23T10:00:00",
                   drive_path="x")
    eng.pending_catalogue_count = 2
    n1 = eng.flush_catalogue(force=False)
    assert n1 == 2
    out = tmp_path / "fetched_catalogue.csv"
    got = list(csv.DictReader(out.open(encoding="utf-8", newline="")))
    assert len(got) == 2 and list(got[0].keys()) == dc.FIELDS
    assert {r["sha256"] for r in got} == {hashlib.sha256(super_pdf(b"a")).hexdigest(),
                                          hashlib.sha256(super_pdf(b"b")).hexdigest()}
    assert {r["isin_filed"] for r in got} == {"INE1"}
    # second flush does not duplicate already-appended rows
    assert eng.flush_catalogue(force=True) == 0
    assert len(list(csv.DictReader(out.open(encoding="utf-8", newline="")))) == 2
