"""Unit tests for reality_engine.research.first_release (T-266): two times per quarter.

No live writes; all fixtures are synthetic.
"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from reality_engine.research import first_release as fr

IST = timezone(timedelta(hours=5, minutes=30))
PE = date(2021, 12, 31)
RES, OUT, PRESS = "Financial Results", "Outcome of Board Meeting", "Press Release / Media Release"
DONE = "Board approved the unaudited financial results for the quarter ended 31st December, 2021"


def _ts(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


def _days():
    d, out = date(2022, 1, 3), []
    while d <= date(2022, 7, 29):
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


CLOSES = fr.build_session_closes(_days())
OPENS = fr.build_session_opens(_days())


def _filing(broadcast, board="2022-01-20"):
    return {"row_id": "x.xml", "period_end": PE, "board_meeting": board, "broadcast_ts": broadcast, "dissem_ts": None}


def _n(ts, text=DONE, sub=OUT, rid="n1"):
    return (ts, rid, sub, text)


def _win(filings, notices, closes=CLOSES):
    return fr.window(PE, filings, sorted(notices), closes)


@pytest.mark.parametrize("text,expected", [
    ("Unaudited Financial Results for the quarter ended 31st December, 2021", date(2021, 12, 31)),
    ("Audited Financial Results for the quarter and year ended March 31, 2025", date(2025, 3, 31)),
    ("Financial Results for period ending 30.09.2024", date(2024, 9, 30)),
    ("Q2 CY2021 results press release", date(2021, 6, 30)),
    ("Press Release on Q4 and FY24 Financial Results", date(2024, 3, 31)),
    ("Press Release Q1 FY25 financial results", date(2024, 6, 30)),
    ("Press Release - Q3 FY2021-22 results", date(2021, 12, 31)),
    ("Financial Results for the half year ended September 2024", date(2024, 9, 30)),
    ("Financial Results for Q4 2021", None),  # ambiguous FY vs CY
    ("Results for quarter ended 30 June 2024 and quarter ended 30 September 2024", None),
    ("Board meeting held on January 12, 2022 to approve results", None),
    ("Financial results for the third quarter ended 31st Dec, 2021 (Q3 FY22)", date(2021, 12, 31)),
    ("Results for the Financial Year 2024-25", date(2025, 3, 31)),
    ("Results for Q4 and FY 2025", date(2025, 3, 31)),
    ("Financial Results For 31St March 2024", date(2024, 3, 31)),
    ("Results_Financial Results For March,31, 2024", date(2024, 3, 31)),
    ("Un Audited Financial Results As On 30.06.2022", date(2022, 6, 30)),
    ("Results - Audited Financial Results For March 2026", date(2026, 3, 31)),
    ("Unaudited Financial Results For QE/HYE Sept 30, 2026", date(2026, 9, 30)),
    ("Result- Financial Result For 31St March, 2026", date(2026, 3, 31)),
    ("Un Audited Financial Results As On June 30,2026", date(2026, 6, 30)),
    ("Unaudited Financial Results For QE Dec 31, 2025", date(2025, 12, 31)),
    ("Unaudited Financial Results As Of December 31, 2025", date(2025, 12, 31)),
    ("Board Meeting Outcome for Financial Results For 31St March 2024 held on 29 May 2024", date(2024, 3, 31)),
    ("Board Meeting Outcome for Meeting held on 31 March 2024", None),
    # Repair 1 period forms
    ("Press Release of Financial Results for Quarter 3 (Q3) of Financial Year 2025-26.", date(2025, 12, 31)),
    ("Unaudited financial results for the first quarter of FY 2025-26", date(2025, 6, 30)),
    ("Financial results for Q1 of FY 2025-26", date(2025, 6, 30)),
    ("Q3 of Financial Year 2025-26", date(2025, 12, 31)),
    ("Unaudited results for the first quarter of the financial year 2025-26", date(2025, 6, 30)),
    ("results for Q2 and H1 FY 2025-26", date(2025, 9, 30)),
    ("for the quarter ended June 30 of FY 2025-26", date(2025, 6, 30)),
    ("Un-Audited Financial Results For Q3/9M - 31.12.2021", date(2021, 12, 31)),
    ("Results - March 2025", date(2025, 3, 31)),
    ("Results - Audited Financial Results for Q3 of FY 2025-26", date(2025, 12, 31)),
    ("Results for the third quarter of Financial Year 2025-26", date(2025, 12, 31)),
    ("Results for the second quarter of FY 25-26", date(2025, 9, 30)),
    ("Results for quarter 2 (Q2) of FY 2025-26", date(2025, 9, 30)),
    # FY end must NOT be chosen when a quarter is named beside it without a valid date
    ("Financial results for the first quarter of the financial year 2025-26", date(2025, 6, 30)),
    ("Financial results for quarter ended XX of FY 2025-26", None),
    ("Results for Q1 and FY 2025-26", None),
])
def test_parse_period_end(text, expected):
    assert fr.parse_period_end(text) == expected


def test_board_day_outcome_and_filing_next_day():
    row = _win([_filing("2022-01-21T11:00:00")], [_n(_ts(2022, 1, 20, 17))])
    assert (row["not_before"], row["public_by"]) == (_ts(2022, 1, 20, 17), _ts(2022, 1, 20, 17))
    assert (row["state"], row["day_state"], row["public_by_source"]) == ("usable", "ok", "notice")
    assert fr.reaction_start(row, CLOSES) == _ts(2022, 1, 20, 15, 30)
    assert fr.entry_open(row, OPENS) == _ts(2022, 1, 21, 9, 15)


@pytest.mark.parametrize("sub,text", [
    (PRESS, "Press Release relating to Earnings Call for financial results for the quarter ended 31 December 2021"),
    (PRESS, DONE),  # a press release alone never proves it
    (OUT, "Outcome of Board Meeting"),
    (RES, "Intimation of Board Meeting to approve the financial results for the quarter ended 31 December 2021"),
    (RES, "The results for the quarter ended 31 December 2021 could not be approved"),
    (RES, "Novelis Inc., a subsidiary, declared its financial results for the quarter ended 31 December 2021"),
    ("Closure of Trading Window", DONE),
    (RES, "Submitted the statement of investor complaints for the quarter ended 31 December 2021"),
])
def test_not_proof_of_release(sub, text):
    row = _win([_filing("2022-01-21T11:00:00")], [_n(_ts(2022, 1, 20, 12), text, sub)])
    assert row["public_by"] == _ts(2022, 1, 21, 11)
    assert row["public_by_source"] == "nse_broadcast"
    assert row["not_before"] <= _ts(2022, 1, 20, 12)


def test_notice_before_board_day_never_proves():
    row = _win([_filing("2022-01-20T18:00:00")], [_n(_ts(2022, 1, 18, 12), "Outcome of Board Meeting")])
    assert row["public_by"] == _ts(2022, 1, 20, 18)
    assert row["not_before"] == _ts(2022, 1, 18, 12)  # but it may already hold the figures


def test_earlier_explicit_words_make_day_doubtful():
    row = _win([_filing("2022-02-10T18:00:00", "2022-02-10")], [_n(_ts(2022, 1, 14, 12))])
    assert row["not_before"] == _ts(2022, 1, 14, 12)
    assert (row["day_state"], row["state"]) == ("doubtful", "wide")


@pytest.mark.parametrize("board,state", [(None, "missing"), ("2021-12-31", "doubtful"), ("2022-02-21", "doubtful")])
def test_three_session_rule(board, state):
    start = _ts(2022, 1, 17, 12) if state == "missing" else _ts(2022, 1, 17)  # doubtful: the whole window
    seen = _n(_ts(2022, 1, 17, 12), "Outcome of Board Meeting")  # 3 sessions before Thu 20th
    old = _n(_ts(2022, 1, 14, 12), "Outcome of Board Meeting held for allotment", rid="n0")
    row = _win([_filing("2022-01-20T18:00:00", board)], [seen, old])
    assert (row["not_before"], row["day_state"], row["state"]) == (start, state, "wide")


def test_cut_off_outcome_lowers_not_before_without_a_board_day():
    old = _n(_ts(2022, 1, 12, 12), "The Board at its meeting held today approved the following: 1. ....")
    row = _win([_filing("2022-01-20T18:00:00", None)], [old])
    assert (row["not_before"], row["state"]) == (_ts(2022, 1, 12, 12), "wide")


def test_board_day_far_before_public_by_is_doubtful():
    row = _win([_filing("2022-02-10T18:00:00", "2022-01-20")], [])
    assert row["day_state"] == "doubtful"
    assert row["not_before"] == _ts(2022, 1, 20)


def test_a_board_day_from_a_later_filing_is_not_used():
    first, later = _filing("2022-01-20T18:00:00", None), _filing("2022-04-20T18:00:00", "2022-01-20")
    assert _win([first, later], []) == _win([first], [])


def test_the_earliest_board_day_of_filings_out_together_counts():
    row = _win([_filing("2022-01-20T18:00:00", "2022-01-20"), _filing("2022-01-20T18:00:00", "2022-01-19")], [])
    assert row["board_day"] == date(2022, 1, 19)


def test_a_reupload_after_a_demerger_is_not_usable():
    row = _win([_filing("2022-02-10T21:00:00", "2022-01-20")], [_n(_ts(2022, 2, 10, 20, 50))])
    assert (row["not_before"], row["state"]) == (_ts(2022, 1, 20), "wide")


def test_words_prove_nothing_beside_a_doubtful_board_day():
    row = _win([_filing("2022-01-20T18:00:00", "2022-02-21")], [_n(_ts(2022, 1, 19, 12))])
    assert row["public_by"] == _ts(2022, 1, 20, 18)


@pytest.mark.parametrize("day,state", [(14, "wide"), (5, "usable")])
def test_a_possible_results_notice_up_to_ten_days_before_the_board_day(day, state):
    row = _win([_filing("2022-01-20T18:00:00")], [_n(_ts(2022, 1, day, 12), "Outcome of Board Meeting")])
    assert row["state"] == state


def test_text_only_and_none():
    row = _win([], [_n(_ts(2022, 1, 20, 17))])
    assert (row["state"], row["public_by"]) == ("text_only", _ts(2022, 1, 20, 17))
    assert _win([], [_n(_ts(2022, 1, 20, 17), "Outcome of Board Meeting")])["state"] == "none"


def test_times_stay_inside_quarter_end_plus_180_days():
    assert _win([_filing("2021-12-31T12:00:00")], [])["state"] == "none"  # filed before the quarter ended
    assert _win([_filing("2022-07-15T12:00:00", None)], [])["state"] == "none"


def test_update_is_flagged_not_counted():
    up = _n(_ts(2022, 1, 20, 9), "Business update: deposits for the quarter", PRESS, "u")
    row = _win([_filing("2022-01-20T18:00:00")], [up])
    assert row["early_update_at"] == _ts(2022, 1, 20, 9)
    assert row["not_before"] == _ts(2022, 1, 20)


@pytest.mark.parametrize("public_by,apart_state", [
    (_ts(2022, 1, 21, 12), "usable"),  # one close between
    (_ts(2022, 1, 21, 16), "wide"),    # two closes between
])
def test_usable_is_at_most_one_session(public_by, apart_state):
    row = _win([_filing(public_by.isoformat())], [_n(_ts(2022, 1, 20, 12), "Outcome of Board Meeting")])
    assert row["state"] == apart_state


def test_as_of_hides_later_evidence_and_first_release_alias():
    row = _win([_filing("2022-01-21T11:00:00")], [_n(_ts(2022, 1, 20, 17))])
    table = fr.build_index([{**row, "entity_id": "E", "isin": "I"}])
    assert fr.release_window("I", PE, as_of=_ts(2022, 1, 20, 18), table=table) is None  # filing not yet seen
    assert fr.release_window("E", PE, as_of=_ts(2022, 1, 21, 11), table=table)
    assert fr.first_release("E", PE, table=table)["first_public_at"] == _ts(2022, 1, 20, 17)


@pytest.mark.parametrize("at,start,enter", [
    ("2022-01-20T09:00:00", _ts(2022, 1, 19, 15, 30), _ts(2022, 1, 20, 9, 15)),
    ("2022-01-20T09:15:00", _ts(2022, 1, 19, 15, 30), _ts(2022, 1, 21, 9, 15)),
    ("2022-01-20T15:30:00", _ts(2022, 1, 19, 15, 30), _ts(2022, 1, 21, 9, 15)),
    ("2022-01-22T12:00:00", _ts(2022, 1, 21, 15, 30), _ts(2022, 1, 24, 9, 15)),
])
def test_reaction_start_and_entry_open(at, start, enter):
    row = {"not_before": at, "public_by": at}
    assert fr.reaction_start(row, CLOSES) == start
    assert fr.entry_open(row, OPENS) == enter


def test_muhurat_evening_is_neither_a_prior_close_nor_an_open():
    days = [date(2024, 10, 31), date(2024, 11, 1), date(2024, 11, 4)]
    row = {"not_before": "2024-11-01T19:30:00", "public_by": "2024-10-31T18:00:00"}
    assert fr.reaction_start(row, fr.build_session_closes(days)).date() == date(2024, 10, 31)
    assert fr.entry_open(row, fr.build_session_opens(days)).date() == date(2024, 11, 4)


def test_quarter_without_evidence_is_kept_as_none():
    rows = fr.resolve_entity("E", "I", [], [], {PE: date(2022, 2, 1)}, CLOSES)
    assert [(r["period_end"], r["state"]) for r in rows] == [(PE, "none")]


def test_isin_resolver_and_ambiguity():
    sm = [("INE000A01011", "E1", "AAA", "500001", "2020-01-01", None),
          ("INE111A01011", "E2", "BBB", "500001", "2020-01-01", None)]
    res = fr.IsinResolver(sm)
    assert res.resolve(isin="INE000A01011")[0] == "E1"
    assert res.resolve(scrip_code="500001")[2] == "isin_ambiguous"


def test_csv_is_byte_identical(tmp_path):
    row = {**_win([_filing("2022-01-21T11:00:00")], [_n(_ts(2022, 1, 20, 17))]), "entity_id": "E", "isin": "I"}
    for name in ("a.gz", "b.gz"):
        fr.write_csv_gz([row], tmp_path / name)
    assert (tmp_path / "a.gz").read_bytes() == (tmp_path / "b.gz").read_bytes()


def _table_rows():
    at = _ts(2022, 1, 20, 18)
    return [{"entity_id": "E1", "isin": "INE000A01011", "period_end": PE, "state": "usable",
             "not_before": _ts(2022, 1, 20), "public_by": at, "known_at": at,
             "reaction_start": date(2022, 1, 19), "price_eligible": True}]


def test_load_table_gives_the_index_release_window_needs(tmp_path):
    path = tmp_path / "first_release.csv.gz"
    fr.write_csv_gz(_table_rows(), path)
    table = fr.load_table(path)
    row = fr.release_window("INE000A01011", PE, table=table)
    assert row is fr.release_window("E1", PE, table=table)
    assert row["public_by"] == _ts(2022, 1, 20, 18) and row["reaction_start"] == date(2022, 1, 19)
    assert row["period_end"] == PE and row["price_eligible"] is True and row["early_update_at"] is None
    assert fr.reaction_start(row, CLOSES).date() == date(2022, 1, 19)
    assert fr.load_table(path) is table  # cached by file time
    fr.write_csv_gz([], path)
    assert fr.load_table(path) == {}


def test_missing_table_names_the_build_command(tmp_path):
    with pytest.raises(FileNotFoundError, match="build_first_release.py"):
        fr.load_table(tmp_path / "absent.csv.gz")


def test_no_table_is_refused_not_answered_with_none():
    for call in (fr.release_window, fr.first_release):
        with pytest.raises(ValueError, match="load_table"):
            call("INE000A01011", PE)


def test_failed_write_keeps_the_last_good_table(tmp_path):
    path = tmp_path / "first_release.csv.gz"
    fr.write_csv_gz(_table_rows(), path)
    good = path.read_bytes()
    with pytest.raises(KeyError):
        fr.write_csv_gz([{"entity_id": "E1"}], path)
    assert path.read_bytes() == good and [p.name for p in tmp_path.iterdir()] == [path.name]


def test_builder_defaults_to_the_live_table_and_newest_snapshot(tmp_path):
    from reality_engine.scripts import build_first_release as bfr
    for name in ("truth_2026-12-24.duckdb", "truth_2026-12-26.duckdb", "truth_x.duckdb"):
        (tmp_path / name).touch()
    assert bfr.newest_snapshot(tmp_path).name == "truth_2026-12-26.duckdb"
    args = bfr.parser().parse_args([])
    assert Path(args.out_dir) == fr.TABLE_PATH.parent and args.snapshot is None
