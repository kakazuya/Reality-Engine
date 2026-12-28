"""Daily BSE announcements: closed-day count proof, lower-total retry cap, held>total and changed text."""

import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from reality_engine.scripts import daily_checks as checks
from reality_engine.scripts import daily_originals as raw
from reality_engine.scripts import daily_store as store

DAY = dt.date(2026, 12, 22)
PRIOR = dt.date(2026, 12, 21)
FIXTURES = Path(__file__).parent / "fixtures" / "daily_bse"
ANN_SCHEMA = (
    "CREATE TABLE ann(NEWSID TEXT PRIMARY KEY,SCRIP_CD,ATTACHMENTNAME,NEWSSUB,HEADLINE,CATEGORYNAME,"
    "SUBCATNAME,NEWS_DT,DT_TM,News_submission_dt,DissemDT,QUARTER_ID,Fld_Attachsize,ANNOUNCEMENT_TYPE,symbol TEXT)"
)


def ann_item(newsid: str, code: int = 532461, day: str = "2026-12-22", headline: str = "Headline") -> dict:
    return {
        "NEWSID": newsid,
        "SCRIP_CD": code,
        "ATTACHMENTNAME": newsid + ".pdf",
        "NEWSSUB": "Disclosure under Regulation 30",
        "HEADLINE": headline,
        "CATEGORYNAME": "Company Update",
        "SUBCATNAME": "General",
        "NEWS_DT": f"{day}T10:00:00",
        "DT_TM": f"{day}T10:00:00",
        "News_submission_dt": f"{day}T10:00:00",
        "DissemDT": f"{day}T10:00:00",
        "QUARTER_ID": None,
        "Fld_Attachsize": 1234,
        "ANNOUNCEMENT_TYPE": "A",
    }


def ann_page(items: list[dict], total: int, page: int = 1, **extra) -> bytes:
    return json.dumps({"Table": items, "Table1": [{"ROWCNT": total}], "pageno": page, **extra}).encode()


def ann_day(items: list[dict], day: str = "2026-12-22") -> bytes:
    built = [ann_item(item["NEWSID"], item["SCRIP_CD"], day, item["HEADLINE"]) for item in items]
    page = ann_page(built, len(built), 1)
    return b"\n".join([b'{"round":true}', page, page])


def stores(tmp_path):
    main, target = tmp_path / "main.sqlite", tmp_path / "bse_announcements.db"
    with closing(sqlite3.connect(main)) as con:
        con.executescript(
            """
            CREATE TABLE security_master(bse_code TEXT, nse_symbol TEXT);
            CREATE TABLE master_companies(bse_code TEXT, nse_symbol TEXT);
            """
        )
    with closing(sqlite3.connect(target)) as con:
        con.execute(ANN_SCHEMA)
    return main, target


def seed(target, items: list[dict]) -> None:
    cols = checks.BSE_ANN_COLS + ("symbol",)
    with closing(sqlite3.connect(target)) as con, con:
        for item in items:
            con.execute(
                f"INSERT OR IGNORE INTO ann VALUES ({','.join('?' * len(cols))})",
                tuple(item.get(c) for c in cols),
            )


def note_body(note: dict, day: dt.date, today: dt.date) -> bytes:
    run = f"note-{day}"
    return b"\n".join(
        ann_page(
            [ann_item(str(i), day=str(day)) for i in read["ids"]],
            read["total"],
            read["page"],
            at=read["at"],
            run=run,
            today=str(today),
        )
        for read in note["reads"]
    )


def test_real_22_december_note_completes_by_count(tmp_path):
    note = json.loads((FIXTURES / "bse_ann_2026-12-22.json").read_bytes())
    extra = json.loads((FIXTURES / "held_2026-12-22_extra.json").read_bytes())
    ids = sorted({str(i) for read in note["reads"] for i in read["ids"]})
    assert len(ids) == 707 and len(extra) == 100
    main, target = stores(tmp_path)
    seed(target, [ann_item(i) for i in ids + extra])
    home = tmp_path / "home"
    body = note_body(note, DAY, dt.date(2026, 12, 23))
    held = set(ids + extra)

    # Present day: only a round proves the list, even with the same two page 1 reads.
    present = checks.bse_announcements(body, DAY, {}, held_ids=held, today=DAY)
    assert present[0] and present[1:] == (False, [], 707, 807, None)
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True,
        today=dt.date(2026, 12, 23),
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is True and receipt["proof"] == "count"
    assert receipt["expected"] == receipt["loaded"] == [807]
    assert "seen" not in receipt and "held" not in receipt
    assert not store.open_conflicts(home)
    with closing(sqlite3.connect(target)) as con:
        assert store.verified(con, home, "bse_announcements", DAY)
        assert con.execute("SELECT COUNT(*) FROM ann").fetchone() == (807,)


def test_real_23_december_note_is_not_complete(tmp_path):
    day = dt.date(2026, 12, 23)
    note = json.loads((FIXTURES / "bse_ann_2026-12-23.json").read_bytes())
    ids = sorted({str(i) for read in note["reads"] for i in read["ids"]})
    assert len(ids) == 887
    main, target = stores(tmp_path)
    seed(target, [ann_item(i, day=str(day)) for i in ids])
    home = tmp_path / "home"
    body = note_body(note, day, day)
    assert store.ingest(
        target, home, "bse_announcements", day, DAY, lambda *_: body, main_db=main, refresh=True, today=day
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{day}.json").read_bytes())
    assert receipt["complete"] is False and "proof" not in receipt
    assert receipt["seen"] == 887 and receipt["published"] == 987 and receipt["held"] == 887
    item = store.open_items(home, "bse_announcements", day)
    assert item["reason"] == "list not read whole"
    assert item["seen"] == 887 and item["published"] == 987 and item["held"] == 887
    # Closed the next day: page 1 stated 985 then 987 with different ids, so no count proof either.
    assert checks.bse_announcements(body, day, {}, held_ids=set(ids), today=dt.date(2026, 12, 24))[1] is False


def test_count_proof_needs_five_minutes_or_two_runs_and_no_higher_total(tmp_path):
    day, next_day = DAY, dt.date(2026, 12, 23)
    held = {"a", "b"}

    def pair(first: str, second: str, run1: str = "r1", run2: str = "r1") -> bytes:
        rows = [ann_item("a"), ann_item("b")]
        return b"\n".join(
            [
                ann_page(rows, 2, 1, at=first, run=run1, today=str(next_day)),
                ann_page(rows, 2, 1, at=second, run=run2, today=str(next_day)),
            ]
        )

    assert checks.bse_announcements(
        pair("2026-12-22T10:00:00", "2026-12-22T10:04:59"), day, {}, held_ids=held, today=next_day
    )[1] is False
    result = checks.bse_announcements(
        pair("2026-12-22T10:00:00", "2026-12-22T10:05:00"), day, {}, held_ids=held, today=next_day
    )
    assert result[1] is True and result[5] == "count"
    two_runs = checks.bse_announcements(
        pair("2026-12-22T10:00:00", "2026-12-22T10:00:30", "r1", "r2"), day, {}, held_ids=held, today=next_day
    )
    assert two_runs[1] is True and two_runs[5] == "count"
    # Present day: the same stable reads still do not count.
    present = checks.bse_announcements(
        pair("2026-12-22T10:00:00", "2026-12-22T10:05:00"), day, {}, held_ids=held, today=day
    )
    assert present[1] is False and present[5] is None
    # A page stating a higher total blocks the count proof even when the held ids and page 1 agree.
    higher = pair("2026-12-22T10:00:00", "2026-12-22T10:05:00") + b"\n" + ann_page(
        [], 3, 2, at="2026-12-22T10:05:10", run="r1", today=str(next_day)
    )
    assert checks.bse_announcements(higher, day, {}, held_ids=held, today=next_day)[1] is False
    # A round still reports proof "round".
    page = ann_page([ann_item("a"), ann_item("b")], 2, 1)
    round_body = b"\n".join([b'{"round":true}', page, page])
    round_result = checks.bse_announcements(round_body, day, {}, held_ids=held, today=next_day)
    assert round_result[1] is True and round_result[5] == "round"


def test_two_runs_complete_from_the_prior_receipt(tmp_path):
    main, target = stores(tmp_path)
    home = tmp_path / "home"
    day, today = DAY, dt.date(2026, 12, 23)
    rows = [ann_item("a"), ann_item("b"), ann_item("c")]
    first = ann_page(rows, 3, 1, at="2026-12-23T20:00:00", run="run-1", today=str(today))
    assert store.ingest(
        target, home, "bse_announcements", day, PRIOR, lambda *_: first, main_db=main, refresh=True, today=today
    ) == 3
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{day}.json").read_bytes())
    assert receipt["complete"] is False and receipt["page1"]["total"] == 3
    second = ann_page(rows, 3, 1, at="2026-12-23T20:00:30", run="run-2", today=str(today))
    assert store.ingest(
        target, home, "bse_announcements", day, PRIOR, lambda *_: second, main_db=main, refresh=True, today=today
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{day}.json").read_bytes())
    assert receipt["complete"] is True and receipt["proof"] == "count"
    assert receipt["page1"]["run"] == "run-2"


def test_lower_total_page_is_asked_at_most_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, "ANN_ROUNDS", 2)
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    live = [ann_item(f"a{i}") for i in range(100)]
    stale = live[:60]
    calls = []

    def request(url, referer):
        page = int(url.split("pageno=")[1].split("&")[0])
        calls.append(page)
        if page == 1:
            return ann_page(live[:50], 100, page)
        return ann_page(stale[50:60], 60, page)

    exchange = raw.Exchange(tmp_path, DAY)
    exchange.request = request
    rows, complete = checks.bse_announcements(exchange.fetch("bse_ann", DAY), DAY, {})[:2]
    assert complete is False
    assert calls.count(2) == 2  # at most twice per page across the whole fetch (both rounds)
    assert calls.count(1) == 2  # initial read plus the first round's page 1 again; stale cap stops round 2
    assert rows


def test_lower_total_page_cap_counts_every_request_after_first_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    live = [ann_item(f"a{i}") for i in range(100)]
    stale = live[:60]
    calls = []
    page2_calls = 0

    def request(url, referer):
        nonlocal page2_calls
        page = int(url.split("pageno=")[1].split("&")[0])
        calls.append(page)
        if page == 1:
            return ann_page(live[:50], 100, 1)
        page2_calls += 1
        if page2_calls in (1, 3):
            return ann_page(stale[50:60], 60, 2)
        return ann_page(live[:50], 100, 2)  # 100 total, ids already seen on page 1

    exchange = raw.Exchange(tmp_path, DAY)
    exchange.request = request
    rows, complete = checks.bse_announcements(exchange.fetch("bse_ann", DAY), DAY, {})[:2]
    assert complete is False
    assert page2_calls == 3 and calls == [1, 2, 2, 1, 2]  # cap stops before another page 1 read
    assert rows


def test_page1_stale_cap_holds_when_floor_falls_to_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, "step", lambda *_: None)
    monkeypatch.setattr(raw.time, "sleep", lambda *_: None)
    calls = []

    def request(url, referer):
        calls.append(int(url.split("pageno=")[1].split("&")[0]))
        if len(calls) == 1:
            return ann_page([ann_item("a")], 1, 1)
        return ann_page([], 0, 1)  # totals 1, 0, 0, 0, ...

    exchange = raw.Exchange(tmp_path, DAY)
    exchange.request = request
    rows, complete = checks.bse_announcements(exchange.fetch("bse_ann", DAY), DAY, {})[:2]
    assert complete is False
    assert calls == [1, 1, 1]  # not 7; floor zero no longer bypasses the cap
    assert [r[0] for r in rows] == ["a"]


def test_honest_announcement_day_makes_the_same_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(raw, "step", lambda *_: None)
    live = [ann_item(f"a{i}") for i in range(120)]
    calls = []

    def request(url, referer):
        page = int(url.split("pageno=")[1].split("&")[0])
        calls.append(page)
        return ann_page(live[(page - 1) * 50 : page * 50], 120, page)

    exchange = raw.Exchange(tmp_path, DAY)
    exchange.request = request
    rows, complete = checks.bse_announcements(exchange.fetch("bse_ann", DAY), DAY, {})[:2]
    assert complete is True and len(rows) == 120
    assert calls == [1, 2, 3, 1]  # initial page 1, pages 2-3, page 1 again


def test_more_ids_held_than_total_is_not_complete_and_reported(tmp_path):
    main, target = stores(tmp_path)
    seed(target, [ann_item(i) for i in ("a", "b", "c", "d")])
    home = tmp_path / "home"
    today = dt.date(2026, 12, 23)
    rows = [ann_item(i) for i in ("a", "b", "c")]
    body = b"\n".join(
        [
            ann_page(rows, 3, 1, at="2026-12-22T10:00:00", run="r1", today=str(today)),
            ann_page(rows, 3, 1, at="2026-12-22T10:06:00", run="r1", today=str(today)),
        ]
    )
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True, today=today
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["held"] == 4 and receipt["published"] == 3
    assert "proof" not in receipt
    item = store.open_items(home, "bse_announcements", DAY)
    assert item["reason"] == "more ids held than published" and item["held"] == 4
    round_rows = [ann_item("a"), ann_item("b"), ann_item("c")]
    round_page = ann_page(round_rows, 3, 1)
    round_body = b"\n".join([b'{"round":true}', round_page, round_page])
    assert checks.bse_announcements(
        round_body, DAY, {}, held_ids={"a", "b", "c", "d"}, today=today
    )[1] is False


def test_changed_text_under_same_id_keeps_first_and_conflict_keeps_new(tmp_path):
    main, target = stores(tmp_path)
    home = tmp_path / "home"
    first_id, second_id = "43c0b49a-478d-47e9-aa45-a1fa3190a388", "6c2bc0cd-d76b-4f93-8e94-f0c6c4cd3ae9"
    old = {
        first_id: "The Exchange has received the revised disclosure under Regulation 29(1) for Mace Venture & PAC",
        second_id: "The Exchange has received the revised disclosure under Regulation 29(1) for Monet Securities Pvt Ltd",
    }
    new = {key: value.replace("revised", "Re- revised") for key, value in old.items()}
    old_items = [ann_item(key, headline=text) for key, text in old.items()] + [ann_item("other")]
    new_items = [ann_item(key, headline=text) for key, text in new.items()] + [ann_item("other")]
    today = dt.date(2026, 12, 23)
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: ann_day(old_items), main_db=main, today=today,
    ) == 3
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is True and receipt["proof"] == "round"
    # The closed-day refresh proves the list by count (stable page 1 305 s apart), not a round:
    # BSE's stale page copies cannot give equal totals on every page.
    changed = b"\n".join(
        ann_page(
            new_items, 3, 1, at=stamp, run="closed-read", today=str(today)
        )
        for stamp in ("2026-12-23T23:25:39", "2026-12-23T23:30:44")
    )
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: changed, main_db=main, refresh=True, today=today,
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is True and receipt["proof"] == "count" and receipt["conflicts"] == 2
    with closing(sqlite3.connect(target)) as con:
        headlines = dict(con.execute("SELECT NEWSID, HEADLINE FROM ann").fetchall())
    assert headlines[first_id] == old[first_id] and headlines[second_id] == old[second_id]
    conflict_path = home / "conflicts" / "bse_announcements" / f"{DAY}.json"
    conflicts = json.loads(conflict_path.read_bytes())
    assert {c["held"][0] for c in conflicts} == {first_id, second_id}
    assert {c["incoming"][4] for c in conflicts} == set(new.values())
    assert store.open_conflicts(home) == {f"bse_announcements/{DAY}": 2}
    conflict_path.rename(conflict_path.with_name(f"{DAY}.reviewed.json"))
    assert not store.open_conflicts(home)
    with closing(sqlite3.connect(target)) as con:
        assert store.verified(con, home, "bse_announcements", DAY)


def test_divergent_ids_not_stored_keep_day_incomplete_after_review(tmp_path):
    main, target = stores(tmp_path)
    home = tmp_path / "home"
    ids = ("dup1", "dup2")
    first = [ann_item(key, headline="First text") for key in ids]
    second = [ann_item(key, headline="Second text") for key in ids]
    page = ann_page(first, 2, 1)
    body = b"\n".join([ann_page(second, 2, 1), b'{"round":true}', page, page])
    assert checks.bse_announcements(body, DAY, {})[1] is False
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["loaded"] == [0] and receipt["held"] == 0
    assert receipt["reason"] == "missing conflicting ids"
    item = store.open_items(home, "bse_announcements", DAY)
    assert item["reason"] == "missing conflicting ids" and item["held"] == 0
    conflict_path = home / "conflicts" / "bse_announcements" / f"{DAY}.json"
    assert conflict_path.exists()
    conflict_path.rename(conflict_path.with_name(f"{DAY}.reviewed.json"))
    assert not store.open_conflicts(home)
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True
    ) == 0
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["held"] == 0
    assert store.open_items(home, "bse_announcements", DAY)["reason"] == "missing conflicting ids"
    with closing(sqlite3.connect(target)) as con:
        assert con.execute("SELECT COUNT(*) FROM ann").fetchone() == (0,)


def test_stored_extra_id_with_round_reports_post_write_count_and_is_incomplete(tmp_path):
    main, target = stores(tmp_path)
    seed(target, [ann_item("a"), ann_item("c")])
    home = tmp_path / "home"
    body = ann_day([ann_item("a"), ann_item("b")])
    assert checks.bse_announcements(body, DAY, {}, held_ids={"a", "c"})[1] is False
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True
    ) == 1  # b is new and stored; c stays held
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["loaded"] == [3] and receipt["held"] == 3
    assert receipt["published"] == 2 and receipt["reason"] == "more ids held than published"
    item = store.open_items(home, "bse_announcements", DAY)
    assert item["reason"] == "more ids held than published" and item["held"] == 3
    with closing(sqlite3.connect(target)) as con:
        assert {row[0] for row in con.execute("SELECT NEWSID FROM ann")} == {"a", "b", "c"}


def test_count_proof_latest_page1_total_rules(tmp_path):
    main, target = stores(tmp_path)
    home = tmp_path / "home"
    rows = [ann_item("a"), ann_item("b")]
    body = b"\n".join(
        [
            ann_page(rows, 2, 1, at="2026-12-22T10:00:00", run="r", today="2026-12-23"),
            ann_page(rows, 2, 1, at="2026-12-22T10:06:00", run="r", today="2026-12-23"),
            ann_page([ann_item("a")], 1, 1, at="2026-12-22T10:07:00", run="r", today="2026-12-23"),
        ]
    )
    assert checks.bse_announcements(
        body, DAY, {}, held_ids={"a", "b"}, today=dt.date(2026, 12, 23)
    )[1] is False
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True,
        today=dt.date(2026, 12, 23),
    ) == 2
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["held"] == 2 and receipt["published"] == 1
    assert receipt["reason"] == "more ids held than published"


def test_larger_total_before_round_blocks_completeness(tmp_path):
    main, target = stores(tmp_path)
    home = tmp_path / "home"
    rows = [ann_item(f"r{i}") for i in range(50)]
    round_page = ann_page(rows, 50, 1)
    body = b"\n".join([ann_page(rows, 51, 1), b'{"round":true}', round_page, round_page])
    assert checks.bse_announcements(body, DAY, {})[1] is False
    assert store.ingest(
        target, home, "bse_announcements", DAY, PRIOR, lambda *_: body, main_db=main, refresh=True
    ) == 50
    receipt = json.loads((home / "receipts" / "bse_announcements" / f"{DAY}.json").read_bytes())
    assert receipt["complete"] is False and receipt["held"] == 50 and receipt["published"] == 50
    assert receipt["reason"] == "higher total seen earlier"
    assert store.open_items(home, "bse_announcements", DAY)["reason"] == "higher total seen earlier"
