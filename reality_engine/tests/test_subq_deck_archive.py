"""The free deck reader keeps reading when quality checks fail, and still stops when the reading might cost money."""
import json

import pytest

from reality_engine.scripts import subq_deck_archive as s


def job(tmp_path):
    return s.Job(tmp_path, None, None, "prompt", 4, max_docs=1)


def test_failed_checks_only_warn(tmp_path, capsys):
    j = job(tmp_path)
    for _ in range(3 * s.WARN_WINDOW):
        j.recent = (j.recent + [False])[-s.WARN_WINDOW:]
        j.quality_warning()
    assert capsys.readouterr().out.count("still reading") == 1  # said once, not once per batch
    assert not j.halted() and not (tmp_path / "STOPPED.json").exists()


def test_warning_returns_after_a_recovery(tmp_path, capsys):
    j = job(tmp_path)
    for ok in (False, True, False):
        j.recent = [ok] * s.WARN_WINDOW
        j.quality_warning()
    assert capsys.readouterr().out.count("still reading") == 2


def test_no_stop_is_raised_for_quality():
    src = open(s.__file__, encoding="utf-8").read()
    assert 'Stop(f"quality' not in src and "BREAKER" not in src


def test_a_stop_file_still_halts(tmp_path):
    j = job(tmp_path)
    (tmp_path / "STOPPED.json").write_text(json.dumps({"reason": "price"}), encoding="utf-8")
    assert j.halted()


def test_a_paid_price_still_stops_the_run(tmp_path, monkeypatch):
    j = job(tmp_path)
    monkeypatch.setattr(j, "open_doc", lambda f: (_ for _ in ()).throw(s.Stop("price is not 0")))
    j.q.add([dict.fromkeys("exchange source_id symbol scrip isin isin_source company title url".split(), "x") | {"key": "k", "known_at": "2026-01-01"}])
    j.run()
    assert "price" in json.loads((tmp_path / "STOPPED.json").read_text(encoding="utf-8"))["reason"]


def test_the_prompt_in_the_repo_is_the_tested_one():
    assert s.sha(s.PROMPT.read_text(encoding="utf-8").encode()) in s.TESTED_PROMPTS


@pytest.mark.parametrize("name", ["MODEL", "ROUTE"])
def test_only_the_free_model_is_named(name):
    assert getattr(s, name).endswith("-free")


def page(no, text=""):
    return {"page": no, "text": text, "unseen": []}


def line(no, metric="Revenue", amount="10"):
    return [str(no), "table", metric, amount, "", "", "", "", "", "", "", "printed", "", "", ""]


def test_a_scan_skipped_inside_a_batch_is_asked_for_again():
    v = s.validate([line(1), line(3)], [page(1), page(2), page(3)])
    assert "page_missing" in v["problems"]
    assert s.validate([], [page(2)])["problems"] == []  # asked for alone and still empty: a blank page


@pytest.mark.parametrize("resp", [{"model": "gpt-5-paid"}, {"model": s.MODEL, "usage": {"cost": 1.25}},
                                  {"model": s.MODEL, "usage": {"opencode": {"list_cost": 0.1}}}])
def test_a_failed_reply_that_was_charged_or_rerouted_stops(resp):
    with pytest.raises(s.Stop):
        s.check_failed(resp)


def test_a_plain_failure_is_only_retried(monkeypatch):
    s.check_failed({"model": s.MODEL, "error": {"code": "upstream_error"}})
    s.check_failed({})


def test_true_and_false_are_not_prices():
    with pytest.raises(s.Stop):
        s.check_reply({"model": s.MODEL, "usage": {"cost": False, "opencode": {"list_cost": 0, "allowance": 0, "billing_source": "go"}}})


class Http:
    def __init__(self, body):
        self.body = body

    def get(self, *a, **k):
        return type("R", (), {"status_code": 200, "text": "", "headers": {}, "json": lambda _: self.body})()


@pytest.mark.parametrize("body", [{"data": None}, {"data": []}, {}])
def test_an_empty_price_list_sends_no_request(body):
    with pytest.raises(s.Backoff):
        s.Route("k", Http(body)).price_check()


def test_a_price_above_zero_stops():
    with pytest.raises(s.Stop):
        s.Route("k", Http({"data": [{"id": s.MODEL, "cost": {"input": 0, "output": 0.1}}]})).price_check()


def test_workers_are_back_after_two_rounds_of_good_replies():
    """One 503 at the start kept a laptop at half its workers for 220 good replies (held4, 22 Dec): 17% of its time."""
    for full in (1, 2, 22, 44, 48):
        limit, rounds = max(1, full // 2), 0
        while limit < full:
            limit, rounds = min(full, limit + s.recovery_step(full)), rounds + 1
        assert rounds <= 3 and s.recovery_step(full) <= max(1, full // 4)


@pytest.mark.parametrize("extra,expected", [
    ({"NEWSSUB": "Announcement under Regulation 30 (LODR)-Investor Presentation"}, None),
    ({"NEWSSUB": "Announcement under Regulation 30 (LODR)-Investor Presentation", "SLONGNAME": "Uflex Ltd"}, "Uflex Ltd"),
    ({"NEWSSUB": "Uflex Ltd - 500148 - Announcement under Regulation 30"}, "Uflex Ltd"),
    ({"NEWSSUB": "Intimation - Investor Presentation"}, None),
])
def test_bse_company_is_never_the_filing_title(extra, expected):
    row = {"NEWSID": "x", "SCRIP_CD": 500148, "ATTACHMENTNAME": "a.pdf", "SUBCATNAME": "Investor Presentation", **extra}
    assert next(s.bse_rows([row], {}))["company"] == expected
