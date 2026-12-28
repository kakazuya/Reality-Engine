"""Two-lane presentation reader: which lane, what it is shown, proof of price, the image reader's file queue, script checks. No network."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pymupdf
import pytest

from reality_engine.scripts import deck_full_run as d
from reality_engine.scripts import deck_two_lane as L
from reality_engine.scripts import subq_deck_archive as s


def pdf(draw, pages=1) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        draw(doc.new_page(width=1000, height=560))
    return doc.tobytes()


def panels(p):
    """The right panel is drawn first, as on the Tega slide of 2025."""
    for x, head, fig in ((700, "H1 FY26", "7,927"), (150, "Q2 FY26", "4,211")):
        p.insert_text((x, 200), "Total Revenue", fontsize=15)
        p.insert_text((x, 230), fig, fontsize=21)
        p.draw_rect(pymupdf.Rect(x, 90, x + 120, 125), fill=(0, 0, 1))
        p.insert_text((x, 115), head, fontsize=19)
    p.insert_text((40, 40), "Consolidated highlights of the quarter and the half year ended 30 September 2025 in Rs mn", fontsize=12)


def picture(p):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50))
    pix.clear_with(90)
    pix.set_rect(pymupdf.IRect(5, 5, 25, 25), (200, 0, 0))
    p.insert_image(p.rect, pixmap=pix)


ROWS = [{"1": "1", "3": "Total Revenue", "4": "4,211", "7": "Q2 FY26", "12": "printed"},
        {"1": "1", "3": "Total Revenue", "4": "7,927", "7": "H1 FY26", "12": "printed"},
        {"1": "1", "3": "Heading", "4": "Consolidated highlights of the quarter and the half year ended 30 September 2025 in Rs mn", "12": "printed"}]
PRICES = {"data": [{"id": L.TEXT, "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}}]}


class Reply:
    status_code, headers, text = 200, {}, ""

    def __init__(self, v):
        self.v = v

    def json(self):
        return self.v


class Net:
    def __init__(self, rows=None, prices=PRICES, usage=None, finish="stop"):
        self.rows, self.prices, self.usage, self.finish, self.sent = rows or (lambda m: ROWS), prices, usage or {}, finish, []

    def get(self, *a, **k):
        return Reply(self.prices)

    def post(self, url, headers, json, timeout):
        m = json["model"]
        self.sent.append(json)
        u = {"cost": 0, "opencode": {"billing_source": "go", "list_cost": 0, "allowance": 0}}
        u["opencode"].update(self.usage)
        u["cost"] = self.usage.get("cost", 0)
        import json as j
        return Reply({"id": "x", "model": m, "usage": u, "choices": [{"finish_reason": self.finish, "message": {"content": j.dumps(self.rows(m))}}]})


@pytest.fixture(autouse=True)
def restore(monkeypatch):
    for k in ("read_batch", "BATCH", "ROUTE"):
        monkeypatch.setattr(s, k, getattr(s, k))


def lanes(net, image=None):
    return L.Lanes("k", image, net)


TEMPLATE = "PAGES {FIRST} {LAST} {FILES} {OUT}"


def read(net, body, attempt=1, image=None):
    return L.read_page(lanes(net, image), body, {"sha256": s.sha(body), "pages": 1}, (1, 1), TEMPLATE, attempt)


def deck(body, key="k"):
    return {"key": key, "exchange": "BSE", "known_at": "2026-01-01T00:00:00", "sha256": s.sha(body), "size": len(body), "drive": "x",
            "filings": [], "url": "u"}


def make(tmp_path, decks, bodies, net=None, image=None):
    L.install()
    by = {s.sha(b): b for b in bodies}
    return d.Full(tmp_path / "c", lanes(net or Net(), image), TEMPLATE, 4, decks, d.Store(tmp_path, [lambda x: by[x["sha256"]]]), set())


def q(job, sql):
    return [tuple(r) for r in job.q.all(sql)]


def answer(folder, rows=None, model="our-reader", **change):
    """What the machine with our own model will do: one appended line per unanswered job, in the deck's reply file."""
    q = L.FileQueue(folder, [model])
    for v in q.pending():
        got = {k: v[k] for k in ("sha256", "page", "prompt_sha")}
        cells = [{**r, "1": str(v["page"])} for r in (ROWS if rows is None else rows)]
        got |= {"reply": {"raw": 1}, "text": json.dumps(cells), "finish": "stop", "usage": {}, "model": model,
                "requested_at": s.now(), "completed_at": s.now(), "seconds": 1.0} | change
        L.append_line(folder / "replies" / v["queue_file"], got)


def lines(folder, sub):
    return [x for f in sorted((folder / sub).glob("*.jsonl")) for x in f.read_bytes().splitlines() if x]


@pytest.fixture
def queue(tmp_path):
    (tmp_path / "image_reader.json").write_text(json.dumps({"queue": "q", "models": ["our-reader"]}), encoding="utf-8")
    return L.image_reader(tmp_path / "c")


def test_pieces_run_from_the_top_and_from_the_left_whatever_the_drawing_order():
    doc = pymupdf.open(stream=pdf(panels), filetype="pdf")
    order = [x.split("| ")[1] for x in L.geometry(doc[0]).splitlines() if "| " in x][1:]
    assert order[1:] == ["Q2 FY26", "H1 FY26", "Total Revenue", "Total Revenue", "4,211", "7,927"]
    assert "0000ff" in L.geometry(doc[0])


def test_text_page_goes_to_the_free_lane_and_a_picture_or_second_try_waits_without_an_image_reader():
    net = Net()
    rec, rows = read(net, pdf(panels))
    assert rec["kind"] == "valid" and rec["lane"] == "text" and rows[1][3] == "7,927"
    assert "image_url" not in json.dumps(net.sent[0]) and net.sent[0]["reasoning_effort"] == "high"
    for body, attempt in ((pdf(panels), 2), (pdf(picture), 1)):
        with pytest.raises(s.Held) as e:
            read(net, body, attempt)
        assert e.value.status == "waiting"
    assert len(net.sent) == 1 and L.image_reader(__import__("pathlib").Path("no_such_folder")) is None


def test_record_keeps_the_form_every_store_program_reads():
    rec, rows = read(Net(), pdf(panels))
    resp = json.loads(rec["raw_final_event"])["response"]
    assert s.parse_rows(s.reply_text(resp)) == rows and s.sha(s.reply_text(resp).encode()) == rec["reply_sha256"]
    assert resp["model"] == L.TEXT and rec["raw_reply"]["choices"] and rec["model"]["route"] == "opencode-go/" + L.TEXT


@pytest.mark.parametrize("usage", [{"cost": .01}, {"billing_source": "balance"}, {"list_cost": .001}, {"allowance": .001}])
def test_any_charge_on_the_free_lane_stops(usage):
    with pytest.raises(s.Stop):
        read(Net(usage=usage), pdf(panels))


def test_a_price_on_the_free_model_or_its_withdrawal_stops_before_any_request():
    paid = {"data": [{**PRICES["data"][0], "cost": {"text": {"output": {"price": .1}}}}]}
    for prices in (paid, {"data": [{"id": "other"}]}):
        net = Net(prices=prices)
        with pytest.raises(s.Stop):
            read(net, pdf(panels))
        assert not net.sent


def test_cut_reply_is_never_valid():
    assert "incomplete_reply" in read(Net(finish="length"), pdf(panels))[0]["checks"]["problems"]


def row(metric, amount, period, unit=None):
    return [None, None, metric, amount, unit, None, period, *[None] * 8]


def test_swapped_half_year_and_quarter_is_caught_and_true_ones_pass():
    bad = L.label_problems([row("Total Revenue", "7,927", "Q2 FY26"), row("Total Revenue", "4,211", "H1 FY26")])
    assert bad == ["longer_period_smaller_than_quarter"]
    assert not L.label_problems([row("Total Revenue", "4,211", "Q2 FY26"), row("Total Revenue", "7,927", "H1 FY26")])
    assert not L.label_problems([row("Revenue growth", "15", "Q2 FY26", "%"), row("Revenue growth", "10", "H1 FY26", "%")])
    assert not L.label_problems([row("EBITDA", "(40)", "Q1 FY26"), row("EBITDA", "(90)", "H1 FY26")])
    assert not L.label_problems([row("Net debt", "90", "Q2 FY26"), row("Net debt", "40", "H1 FY26")])


def test_figures_named_only_metric_are_sent_back():
    assert L.label_problems([row("Metric", str(n), "FY25") for n in range(100, 110)]) == ["figures_without_name"]
    assert not L.label_problems([row("Other Equity", str(n), "FY25") for n in range(100, 110)])


def test_a_waiting_page_costs_no_attempt_and_the_run_ends(tmp_path):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body])
    job.read_all()
    assert q(job, "SELECT status,attempts FROM batch") == [("waiting", 0)] * 3
    assert q(job, "SELECT status FROM filing") == [("waiting",)] and job.recent == []
    assert job.last == "ended: 3 pages of 1 decks wait for an image reader"
    assert job.reopen_waiting() == 0
    job.q.con.close()


def test_a_failed_text_page_waits_then_is_read_by_the_image_reader(tmp_path, queue):
    body = pdf(panels, 3)
    swapped = [{**ROWS[0], "7": "H1 FY26"}, {**ROWS[1], "7": "Q2 FY26"}, ROWS[2]]

    class ByPage(Net):
        def post(self, url, headers, json, timeout):
            n = json["messages"][1]["content"][0]["text"].split("pages/")[-1][:2].lstrip("0")
            self.rows = lambda m: [{**r, "1": n} for r in (swapped if n == "3" else ROWS)]
            return super().post(url, headers, json, timeout)

    net = ByPage()
    job = make(tmp_path, [deck(body)], [body], net, queue)
    job.rest = lambda: answer(tmp_path / "q")
    job.read_all()
    assert len(net.sent) == 3 and q(job, "SELECT status FROM filing") == [("done",)]
    assert q(job, "SELECT status,attempts FROM batch ORDER BY first") == [("valid", 1), ("valid", 1), ("valid", 2)]
    assert not list(L.FileQueue(tmp_path / "q", ["our-reader"]).pending())
    rec = [r for f in (tmp_path / "c" / "archive" / "valid").glob("*.gz") for r in s.records(f) if r["lane"] == "image"][0]
    assert rec["model"]["served"] == "our-reader" and rec["pages"]["first"] == 3
    assert s.verify(tmp_path / "c")["unlisted_model"] == 0
    (tmp_path / "image_reader.json").write_text(json.dumps({"queue": "q", "models": ["another"]}), encoding="utf-8")
    assert s.verify(tmp_path / "c")["unlisted_model"] == 1
    job.q.con.close()


@pytest.mark.parametrize("change", [{"prompt_sha": "0" * 64}, {"sha256": "0" * 64}, {"page": 9}, {"model": "unlisted"}, {"text": None}])
def test_a_reply_for_something_else_is_set_aside_and_the_page_waits(tmp_path, queue, change):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body], image=queue)
    rounds = []

    def rest():
        rounds.append(1)
        if len(rounds) == 1:
            answer(tmp_path / "q", **change)
        else:
            (tmp_path / "c" / "STOP").write_text("x")

    job.rest = rest
    job.read_all()
    assert q(job, "SELECT status,attempts FROM batch") == [("waiting", 0)] * 3
    assert len(lines(tmp_path / "q", "rejected")) == 3 and len(lines(tmp_path / "q", "jobs")) == 3
    job.q.con.close()


def test_an_empty_reply_is_quarantined_once_and_reading_goes_on(tmp_path, queue):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body], image=queue)
    job.rest = lambda: answer(tmp_path / "q", text="")
    job.read_all()
    assert q(job, "SELECT status,attempts,problems FROM batch") == [("quarantined", 1, "not_a_json_array")] * 3
    assert q(job, "SELECT status FROM filing") == [("partial",)]
    job.q.con.close()


@pytest.mark.parametrize("lane", ["text", "image"])
def test_a_cut_between_reply_and_mark_adopts_the_quarantined_reply(tmp_path, queue, monkeypatch, lane):
    body, net = pdf(panels if lane == "text" else picture, 3), Net(finish="length")
    job = make(tmp_path, [deck(body)], [body], net, queue)
    cut = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("cut"))
    with monkeypatch.context() as m:
        m.setattr(job.q, "mark_batch", cut)
        job.rest = lambda: answer(tmp_path / "q", text="", finish="length")
        with pytest.raises(sqlite3.OperationalError):
            job.read_all()
    kept = lambda: sum(len(list(s.records(f))) for f in (tmp_path / "c" / "archive" / "quarantine").glob("*.gz"))
    assert kept() == 3 and len(net.sent) == (3 if lane == "text" else 0)
    job.rest = lambda: (tmp_path / "c" / "STOP").write_text("x")          # the text pages' second try waits for a picture reply
    job.read_all()
    assert len(net.sent) == (3 if lane == "text" else 0) and kept() == 3
    assert {r[:2] for r in q(job, "SELECT status,attempts FROM batch")} == {("waiting" if lane == "text" else "quarantined", 1)}
    job.q.con.close()


def test_the_same_page_in_two_filings_is_asked_once_and_read_for_both(tmp_path, queue):
    def two(second):
        doc = pymupdf.open()
        picture(doc.new_page(width=1000, height=560))
        for _ in range(2):
            doc.new_page(width=1000, height=560).insert_text((50, 50), second, fontsize=20)
        return doc.tobytes()

    a, b = two("alpha"), two("beta")
    job = make(tmp_path, [deck(a, "a"), deck(b, "b")], [a, b], image=queue)
    asked = []
    job.rest = lambda: (asked.append(len(lines(tmp_path / "q", "jobs"))), answer(tmp_path / "q"))
    job.read_all()
    assert asked == [1] and q(job, "SELECT status FROM filing") == [("done",)] * 2
    assert q(job, "SELECT COUNT(DISTINCT sha256),COUNT(*) FROM batch WHERE status='valid'") == [(2, 2)]
    job.q.con.close()


def page_of(i, doc=0):
    return {"sha256": f"{i:064}", "page": 1, "prompt_sha": "a" * 64, "prompt_id": "p1", "system": "s", "template": "t {FIRST}",
            "doc_sha256": f"{doc:064}", "path": "x.pdf", "drive": "d", "width": 1, "height": 1}


def test_48_threads_on_the_file_queue(tmp_path, queue):
    pages = [page_of(i % 6, i % 2) for i in range(48)]
    out, bad = [], []

    def run(p):
        try:
            out.append(queue(p)["model"])
        except L.Waiting:
            out.append("waiting")
        except Exception as e:
            bad.append(e)

    def all_():
        ts = [threading.Thread(target=run, args=(p,)) for p in pages]
        [t.start() for t in ts]
        [t.join() for t in ts]

    all_()
    assert not bad and out == ["waiting"] * 48 and len(lines(tmp_path / "q", "jobs")) == 6
    assert len(list((tmp_path / "q" / "jobs").iterdir())) <= 2
    answer(tmp_path / "q")
    out.clear()
    all_()
    assert not bad and out == ["our-reader"] * 48


def good(job, **change):
    return {k: job[k] for k in ("sha256", "page", "prompt_sha")} | {"reply": {}, "text": "[]", "finish": "stop", "usage": {},
            "model": "our-reader", "requested_at": "a", "completed_at": "b", "seconds": 1.0} | change


def waiting_job(queue, i=1):
    with pytest.raises(L.Waiting) as e:
        queue(page_of(i))
    return e.value.job, next(j for j in queue.pending() if j["sha256"] == page_of(i)["sha256"])


@pytest.mark.parametrize("change", [{"page": True}, {"seconds": True}, {"seconds": float("nan")}, {"seconds": float("inf")},
                                    {"seconds": -5}, {"usage": [1]}, {"finish": 1}, {"reply": float("nan")}])
def test_a_reply_with_wrong_types_is_rejected(tmp_path, queue, change):
    job_id, job = waiting_job(queue)
    path = tmp_path / "q" / "replies" / job["queue_file"]
    path.write_bytes(json.dumps(good(job, **change)).encode() + b"\n")
    with pytest.raises(L.Waiting):
        queue(page_of(1))
    assert len(lines(tmp_path / "q", "rejected")) == 1 and not queue.ready(job_id)
    L.append_line(path, good(job))
    assert queue.ready(job_id) and queue(page_of(1))["seconds"] == 1.0


@pytest.mark.parametrize("cut", [b'{"sha256": "00', b"\xff\xfe", b"\x00" * 40])
def test_a_young_unreadable_line_is_left_alone_and_an_old_one_rejected(tmp_path, queue, cut):
    job_id, job = waiting_job(queue)
    path = tmp_path / "q" / "replies" / job["queue_file"]
    path.write_bytes(cut)
    with pytest.raises(L.Waiting):
        queue(page_of(1))
    assert not lines(tmp_path / "q", "rejected") and not queue.ready(job_id)
    old = time.time() - 120
    os.utime(path, (old, old))
    assert not queue.ready(job_id) and len(lines(tmp_path / "q", "rejected")) == 1
    L.append_line(path, good(job))                    # after a cut line the next one still reads
    assert queue.ready(job_id) and queue(page_of(1))["model"] == "our-reader"
    assert len(lines(tmp_path / "q", "rejected")) == 1


def test_a_job_lost_or_cut_is_written_again_and_old_tmp_files_are_swept(tmp_path, queue):
    job_id, job = waiting_job(queue)
    path = tmp_path / "q" / "jobs" / job["queue_file"]
    path.write_bytes(path.read_bytes()[:40])
    assert queue.ready(job_id)
    again, _ = waiting_job(queue)
    assert again == job_id and not queue.ready(job_id)
    stale, fresh = tmp_path / "q" / "prompts" / "a.tmp", tmp_path / "q" / "jobs" / "b.tmp"
    stale.write_text("x")
    fresh.write_text("x")
    os.utime(stale, (time.time() - 120,) * 2)
    L.image_reader(tmp_path / "c")
    assert not stale.exists() and fresh.exists()


def test_the_job_holds_no_picture_and_renders_it_on_demand(tmp_path, queue):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body], image=queue)
    job.rest = lambda: (tmp_path / "c" / "STOP").write_text("x")
    job.read_all()
    job.q.con.close()
    jobs = lines(tmp_path / "q", "jobs")
    assert len(jobs) == 3 and max(map(len, jobs)) < 1024 and len(list((tmp_path / "q" / "jobs").iterdir())) == 1
    assert len(list((tmp_path / "q" / "prompts").iterdir())) == 1
    one = next(queue.pending())
    png = L.job_picture(one)                            # the PDF of a waiting deck is kept for this
    assert s.sha(png) == one["sha256"] and L.job_picture(one, body) == png
    system, user = queue.prompt(one)
    assert s.sha(f"{system}\n{user}".encode()) == one["prompt_sha"]
    with pytest.raises(ValueError):
        L.job_picture({**one, "sha256": "0" * 64})


def test_ten_thousand_waiting_pages(tmp_path, queue):
    for i in range(10_000):
        with pytest.raises(L.Waiting):
            queue(page_of(i, i // 20))
    assert len(list((tmp_path / "q" / "jobs").iterdir())) == 500
    again = L.image_reader(tmp_path / "c")
    ids = [f"{0:064}.jsonl:{i:064}:1:{'a' * 64}" for i in range(20)]
    assert len(list(again.pending())) == 10_000 and not any(again.ready(x) for x in ids)


def figure(p):
    p.insert_text((50, 100), "Revenue 500 Cr", fontsize=20)


def dated(p):
    p.insert_text((50, 100), "30 September 2025", fontsize=20)


def test_a_page_with_a_figure_and_no_rows_is_never_valid(tmp_path, queue):
    body = pdf(figure, 3)
    net = Net(rows=lambda m: [])
    job = make(tmp_path, [deck(body)], [body], net, queue)
    job.spans = lambda doc: [(1, 1)]
    job.rest = lambda: (tmp_path / "c" / "STOP").write_text("x")
    job.read_all()
    assert len(net.sent) == 1 and q(job, "SELECT status,attempts FROM batch") == [("waiting", 1)]
    (tmp_path / "c" / "STOP").unlink()
    job.rest = lambda: answer(tmp_path / "q", rows=[])
    job.read_all()
    assert q(job, "SELECT status,problems FROM batch") == [("quarantined", "page_missing")]
    job.q.con.close()


def test_dates_and_page_numbers_are_not_figures():
    assert read(Net(rows=lambda m: []), pdf(dated))[0]["kind"] == "valid"
    assert read(Net(rows=lambda m: []), pdf(figure))[0]["checks"]["problems"] == ["page_missing"]


@pytest.mark.parametrize("cost", [{"cost": False}, {"list_cost": 5.0}, {"allowance": 1.0}, {"cost": None}])
def test_verify_checks_all_three_money_fields_of_the_free_lane(tmp_path, cost):
    rec = read(Net(), pdf(panels))[0]
    ev = json.loads(rec["raw_final_event"])
    u = ev["response"]["usage"]
    (u if "cost" in cost else u["opencode"]).update(cost)
    rec["raw_final_event"] = json.dumps(ev)
    s.Archive(tmp_path / "c" / "archive").add("valid", rec)
    assert s.verify(tmp_path / "c")["not_free"] == 1


@pytest.mark.parametrize("day,flagged", [("2026-12-23", 0), ("2026-12-27", 1)])
def test_an_old_hy4_record_is_readable_and_a_new_one_flagged(tmp_path, day, flagged):
    rec = read(Net(), pdf(panels))[0]
    ev = json.loads(rec["raw_final_event"])
    ev["response"]["model"] = "hy4-flash"
    rec |= {"raw_final_event": json.dumps(ev), "completed_at": f"{day}T10:00:00+05:30"}
    s.Archive(tmp_path / "c" / "archive").add("valid", rec)
    v = s.verify(tmp_path / "c")
    assert (v["not_free"], v["unlisted_model"]) == (0, flagged)


def test_the_watch_flags_a_new_hy4_record():
    from reality_engine.scripts import deck_reading_watch as W
    assert W.model_name("hy4-flash", "2026-12-23T10:00:00+05:30") == "hy4-flash"
    assert W.model_name("hy4-flash", "2026-12-27T10:00:00+05:30") not in W.EXPECTED_MODELS


def test_check_looks_for_the_image_reader_where_run_does(tmp_path, monkeypatch):
    seen = []
    (tmp_path / "list_msi.json").write_text('{"decks": [], "done_text": []}')
    rt = type("R", (), {"image": None, "price_check": lambda self: {"cost": 0}})()
    monkeypatch.setattr(d, "free_route", lambda role, root: (seen.append(root), (rt, "x"))[1])
    d.main(["check", "--role", "msi", "--root", str(tmp_path)])
    assert seen == [tmp_path.resolve() / "capture"]


def marker(p):
    p.insert_text((480, 540), "Page 1 of 20", fontsize=12)


def white(p):
    p.draw_rect(pymupdf.Rect(100, 100, 300, 300), color=(1, 1, 1), fill=(1, 1, 1))


@pytest.mark.parametrize("draw", [marker, white])
def test_a_blank_page_has_its_own_state_and_nothing_is_sent(tmp_path, queue, draw):
    body, net = pdf(draw, 3), Net()
    job = make(tmp_path, [deck(body)], [body], net, queue)
    if draw is marker:                                             # plain text without a drawing is chosen for its digits
        job.spans = lambda doc: [(1, 1)]
    job.read_all()
    assert not net.sent and not lines(tmp_path / "q", "jobs")
    assert {b[0] for b in q(job, "SELECT status FROM batch")} == {"blank"} and q(job, "SELECT status FROM filing") == [("done",)]
    assert not (tmp_path / "c" / "archive" / "valid").exists()
    job.q.con.close()


def test_an_unlisted_filing_with_a_waiting_page_neither_fails_nor_loops(tmp_path, queue):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body], image=queue)
    job.rest = lambda: (tmp_path / "c" / "STOP").write_text("x")
    job.read_all()
    job.q.con.close()
    (tmp_path / "c" / "STOP").unlink()
    job = make(tmp_path, [], [], image=queue)
    job.rest = lambda: pytest.fail("waits for a filing it does not hold")
    job.read_all()
    assert q(job, "SELECT status FROM filing") == [("not_listed",)] and job.ahead(5) == []
    job.q.con.close()
    job = make(tmp_path, [deck(body)], [body], image=queue)
    job.rest = lambda: answer(tmp_path / "q")
    job.read_all()
    assert q(job, "SELECT status FROM filing") == [("done",)]
    job.q.con.close()


def test_the_watch_counts_neither_waiting_nor_blank_pages_as_refused(tmp_path):
    import datetime as dt

    from reality_engine.scripts import deck_reading_watch as W
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body])
    job.read_all()
    job.q.con.close()
    rows, current = W.hourly_rows(tmp_path, tmp_path / "c", dt.datetime.now().astimezone() + dt.timedelta(minutes=1))
    assert rows == [] and current["presentations_left"] == 0


def test_filing_outside_the_list_is_left_alone_and_returns_with_the_list(tmp_path):
    L.install()
    body = pdf(panels, 3)
    deck = {"key": "k", "exchange": "BSE", "known_at": "2026-01-01T00:00:00", "sha256": s.sha(body), "size": len(body), "drive": "x", "filings": [], "url": "u"}
    make = lambda decks: d.Full(tmp_path / "c", lanes(Net()), "T", 1, decks, d.Store(tmp_path, []), set())
    states = []
    for decks in ([deck], [], [deck]):
        job = make(decks)
        states.append(job.q.all("SELECT status FROM filing")[0][0])
        assert len(job.ahead(5)) == len(decks)
        job.q.con.close()
    assert states == ["new", "not_listed", "new"]


# ---------------------------------------------------------------- review 4 of the branch (25 Dec)
APPEND = """
import sys; from pathlib import Path
from reality_engine.scripts.deck_two_lane import append_line
for i in range(150):
    append_line(Path(sys.argv[1]), {"w": sys.argv[2], "i": i, "pad": "x" * 8000}, sync=False)
"""


def test_two_processes_appending_to_one_file_lose_no_line(tmp_path):
    f = tmp_path / "r.jsonl"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    both = [subprocess.Popen([sys.executable, "-B", "-c", APPEND, str(f), w], env=env) for w in "ab"]
    assert [p.wait(120) for p in both] == [0, 0]
    got = [json.loads(x) for x in f.read_bytes().split(b"\n") if x]
    assert sorted((v["w"], v["i"]) for v in got) == sorted((w, i) for w in "ab" for i in range(150))


@pytest.mark.parametrize("at", ["2026-12-25T12:00:00+05:30", ""])
def test_a_hy4_record_of_the_removal_day_or_without_a_time_is_flagged(at):
    from reality_engine.scripts import deck_reading_watch as W
    assert W.model_name("hy4-flash", at) not in W.EXPECTED_MODELS


@pytest.mark.parametrize("page", [0, -1, 2])
def test_job_picture_refuses_a_page_outside_the_document(tmp_path, page):
    body = pdf(figure)
    with pytest.raises(ValueError, match="page"):
        L.job_picture({"doc_sha256": s.sha(body), "page": page, "sha256": "x", "render": {"width": 100, "pymupdf": "x"}}, body)


def test_a_removed_waiting_pdf_is_fetched_again_from_drive_in_memory(tmp_path):
    body = pdf(picture)
    job = waiting_job_of(tmp_path / "q2", body, path=tmp_path / "gone.pdf", drive="x/y.pdf")
    assert s.sha(L.job_picture(job, fetch=lambda j: body)) == job["sha256"]
    assert not (tmp_path / "gone.pdf").exists()


def waiting_job_of(folder, body, path, drive):
    page = s.render(body, 1, 1)[0]
    q = L.FileQueue(folder, ["m"])
    with pytest.raises(L.Waiting):
        q({**page, "system": "s", "template": "t", "prompt_sha": s.sha(b"x"), "prompt_id": "p", "doc_sha256": s.sha(body),
           "path": str(path), "drive": drive})
    return next(q.pending())


def test_a_waiting_deck_dropped_for_room_is_not_written_or_counted_again(tmp_path):
    body = pdf(figure)
    deck_ = {"sha256": s.sha(body), "drive": "a.pdf"}
    st = d.Store(tmp_path, [lambda x: body])
    assert st.get(deck_) == body and st.written == len(body)
    st.drop(deck_["sha256"], waiting=True)
    again = d.Store(tmp_path, [lambda x: body])                     # a restart remembers it
    assert again.get(deck_) == body
    assert again.written == len(body) and not again.path(deck_).exists()


def test_partial_image_collection_preserves_wait_and_terminal_loss(tmp_path, queue):
    body = pdf(picture, 3)
    job = make(tmp_path, [deck(body)], [body], image=queue)
    folder = tmp_path / "q"
    job.run()
    assert job.waiting_pages() == (3, 1)
    answer(folder)
    replies, = (folder / "replies").glob("*.jsonl")
    rows = sorted(map(json.loads, replies.read_bytes().splitlines()), key=lambda r: r["page"])
    replies.write_bytes(b"")
    L.append_line(replies, rows[0])
    assert job.reopen_waiting() == 1
    job.run()
    assert job.waiting_pages() == (2, 1)
    assert job.reopen_waiting() == 0
    assert q(job, "SELECT status,attempts FROM batch ORDER BY first") == [
        ("valid", 1), ("waiting", 0), ("waiting", 0)]
    failures = folder / "feeder" / "failures.jsonl"
    failures.parent.mkdir()
    key = ":".join(str(rows[1][k]) for k in L.PAGE_KEYS)
    failure = {"id": s.sha(key.encode())[:24], "reason": "cut: length", "at": s.now()}
    L.append_line(failures, failure)
    assert job.reopen_waiting() == 0
    L.append_line(failures, failure)
    assert job.reopen_waiting() == 1
    job.run()
    assert job.waiting_pages() == (1, 1)
    assert job.reopen_waiting() == 0
    job.q.con.close()
    L.append_line(replies, rows[2])
    job = make(tmp_path, [deck(body)], [body], image=L.image_reader(tmp_path / "c"))
    assert job.reopen_waiting() == 1
    job.run()
    assert q(job, "SELECT status FROM filing") == [("partial",)]
    assert q(job, "SELECT status FROM batch ORDER BY first") == [("valid",), ("quarantined",), ("valid",)]
    assert "cut: length" in q(job, "SELECT problems FROM batch WHERE first=2")[0][0]
    assert job.waiting_pages() == (0, 0) and job.reopen_waiting() == 0
    assert len(lines(folder, "jobs")) == 3
    job.q.con.close()


def test_existing_reply_wins_over_failure_history_for_same_job(tmp_path, queue):
    page = page_of(1)
    with pytest.raises(L.Waiting) as wait:
        queue(page)
    failures = tmp_path / "q" / "feeder" / "failures.jsonl"
    failures.parent.mkdir()
    key = tuple(page[k] for k in L.PAGE_KEYS)
    for _ in range(2):
        L.append_line(failures, {"id": L.image_job_id(key), "reason": "cut: length"})
    assert queue.ready(wait.value.job)
    answer(tmp_path / "q")
    assert queue(page)["model"] == "our-reader"
