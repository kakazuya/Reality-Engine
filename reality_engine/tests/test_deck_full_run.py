"""The full run of past presentations: no page read twice, two lists never overlap, quality never stops, a price does."""
import gzip
import json
import time

import pymupdf
import pytest

from reality_engine.scripts import deck_full_run as d
from reality_engine.scripts import subq_deck_archive as s


def pdf(n: int, tag: str = "a", figures=True) -> bytes:
    doc = pymupdf.open()
    for i in range(n):
        doc.new_page().insert_text((72, 72), f"Revenue of {tag} was {1000 + i} crore" if figures else f"Disclaimer words {tag}")
    return doc.tobytes()


def deck(i: int, body: bytes, **kw) -> dict:
    return {"key": f"k{i}", "exchange": "NSE", "source_id": str(i), "symbol": f"S{i}", "scrip": None, "isin": None, "isin_source": None,
            "company": "x", "known_at": f"2026-01-{i + 1:02}T00:00:00", "title": "t", "url": f"u{i}", "sha256": s.sha(body),
            "drive": "nse/x.pdf", "size": len(body), "filings": []}


class Fake:
    """Stands in for the network: answers every batch, records the pages asked."""

    def __init__(self, price=0, good=True):
        self.asked, self.price, self.good = [], price, good

    def ask(self, body):
        s.check_entry([{"id": s.MODEL, "cost": {"input": self.price, "output": self.price}}])
        pages = [c["text"][6:-4] for c in body["input"][0]["content"][1:] if c["type"] == "input_text"]
        self.asked += [(None, p) for p in pages]
        rows = [dict.fromkeys(s.FIELDS) | {"1_page": str(int(p)), "4_amount": str(1000 + int(p) - 1), "12_status": "printed"}
                for p in pages] if self.good else []
        resp = {"status": "completed", "model": s.MODEL, "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(rows)}]}],
                "usage": {"cost": 0, "opencode": {"list_cost": 0, "allowance": 0, "billing_source": "go"}}}
        return {"final_event": json.dumps({"response": resp}), "final_type": "response.completed", "partial_text": None, "request_ids": {},
                "price_check": {}, "requested_at": s.now(), "completed_at": s.now(), "seconds": 0.1}


def run(tmp_path, decks, bodies, route, done_text=frozenset()):
    store = d.Store(tmp_path, [lambda x: bodies[x["sha256"]]])
    job = d.Full(tmp_path / "capture", route, "prompt", 2, decks, store, set(done_text))
    job.read_all()
    return job


def statuses(job):
    return {r["key"]: r["status"] for r in job.q.all("SELECT key,status FROM filing")}


def test_pages_chosen_skips_only_plain_text():
    assert d.choose(pdf(4))["spans"] == [(1, 3), (4, 4)]
    assert d.choose(pdf(4, figures=False))["spans"] == []


def test_reads_all_then_nothing_again_and_removes_pdfs(tmp_path):
    bodies = [pdf(4, "a"), pdf(5, "b")]
    decks = [deck(i, b) for i, b in enumerate(bodies)]
    by = {s.sha(b): b for b in bodies}
    first = Fake()
    job = run(tmp_path, decks, by, first)
    assert statuses(job) == {"k0": "done", "k1": "done"} and len(first.asked) == 9
    assert not list((tmp_path / "pdf").glob("*.pdf"))
    again = Fake()
    run(tmp_path, decks, by, again)
    assert again.asked == []


def test_restart_in_the_middle_of_a_deck_asks_only_the_rest(tmp_path):
    body = pdf(9)
    decks, by = [deck(0, body)], {s.sha(body): body}

    class Cut(Fake):
        def ask(self, b):
            if len(self.asked) >= 3:
                (tmp_path / "capture" / "STOP").write_text("x")
                raise s.Backoff("cut", 0)
            return super().ask(b)

    store = d.Store(tmp_path, [lambda x: by[x["sha256"]]])
    job = d.Full(tmp_path / "capture", Cut(), "prompt", 1, decks, store, set())
    job.back_off = lambda e, sent=None: None
    job.read_all()
    done = {p for _, p in job.route.asked}
    (tmp_path / "capture" / "STOP").unlink()
    second = Fake()
    job = run(tmp_path, decks, by, second)
    rest = {p for _, p in second.asked}
    assert done and rest and not done & rest and len(done | rest) == 9 and statuses(job) == {"k0": "done"}


def test_quality_failures_never_stop(tmp_path):
    bodies = [pdf(3, str(i)) for i in range(20)]
    job = run(tmp_path, [deck(i, b) for i, b in enumerate(bodies)], {s.sha(b): b for b in bodies}, Fake(good=False))
    assert set(statuses(job).values()) == {"partial"} and not (tmp_path / "capture" / "STOPPED.json").exists()


def test_a_price_above_zero_stops_at_once(tmp_path):
    bodies = [pdf(3, str(i)) for i in range(5)]
    route = Fake(price=0.1)
    run(tmp_path, [deck(i, b) for i, b in enumerate(bodies)], {s.sha(b): b for b in bodies}, route)
    assert route.asked == [] and "price" in (tmp_path / "capture" / "STOPPED.json").read_text()


def test_same_text_as_an_already_read_deck_is_not_read(tmp_path):
    body = pdf(40)
    text = s.probe(body)["text_sha256"]
    route = Fake()
    job = run(tmp_path, [deck(0, body)], {s.sha(body): body}, route, {text})
    assert statuses(job) == {"k0": "duplicate"} and not route.asked


def test_a_wrong_hash_is_never_read(tmp_path):
    body = pdf(3)
    store = d.Store(tmp_path, [lambda x: b"%PDF other"])
    with pytest.raises(ValueError):
        store.get(deck(0, body))


def listing(n):
    return [{"Path": f"nse/S{i % 7}/S{i % 7}_{i}.pdf", "Name": f"S{i % 7}_{i}.pdf", "Size": 10, "Hashes": {"sha256": f"{i:064}"}} for i in range(n)]


def filing(i, ex="NSE", at="2026-01-01T00:00:00"):
    return {"key": f"{ex}:{i}", "exchange": ex, "source_id": str(i), "symbol": f"S{i % 7}", "scrip": None, "isin": f"I{i % 7}",
            "isin_source": None, "company": "c", "known_at": at, "title": "t", "url": f"https://x/S{i % 7}_{i}.pdf", "sha256": None}


def test_lists_hold_each_deck_once_and_never_overlap():
    rows = [filing(i) for i in range(40)] + [filing(i, "BSE", "2025-12-31T00:00:00") for i in range(40)]
    lists, counts = d.build(listing(50) + listing(5), rows, {f"{3:064}"}, set())
    a, b = ({x["sha256"] for x in lists[h]} for h in ("msi", "hp"))
    assert not a & b and len(a | b) == 49 == counts["left"] and counts["already_read"] == 1
    assert not {x["symbol"] for x in lists["msi"]} & {x["symbol"] for x in lists["hp"]}
    one = next(x for x in lists["msi"] + lists["hp"] if x["sha256"] == f"{1:064}")
    assert len(one["filings"]) == 2 and one["known_at"].startswith("2025-12-31")
    assert all(x["url"] for x in lists["hp"])
    for h in lists:
        assert [x["known_at"] for x in lists[h] if x["known_at"]] == sorted((x["known_at"] for x in lists[h] if x["known_at"]), reverse=True)


def test_moved_decks_leave_one_queue_and_keep_their_read_pages(tmp_path):
    bodies = [pdf(6, "a"), pdf(6, "b")]
    decks, by = [deck(i, b) for i, b in enumerate(bodies)], {s.sha(b): b for b in bodies}
    src = d.Full(tmp_path / "a" / "capture", None, "prompt", 1, decks, d.Store(tmp_path / "a", []), set())
    src.q.do("INSERT INTO batch(sha256,prompt_sha,first,last,status,attempts) VALUES(?,?,1,3,'valid',1)", decks[0]["sha256"], src.psha)
    moved = d.give(src, decks, 1)
    assert [x["key"] for x in moved["decks"]] == ["k0"] and statuses(src) == {"k0": "moved", "k1": "new"}
    dst = d.Full(tmp_path / "b" / "capture", Fake(), "prompt", 1, [], d.Store(tmp_path / "b", [lambda x: by[x["sha256"]]]), set())
    all_ = d.take(dst, moved, [])
    dst.decks = {x["key"]: x for x in all_}
    dst.q.add([{k: x.get(k) for k in d.IDS} for x in all_])
    dst.read_all()
    assert sorted(p for _, p in dst.route.asked) == ["04", "05", "06"]


# ---------------------------------------------------------------- faults that would hurt an unattended run of days
def broken_page_pdf() -> bytes:
    """Three pages; the second cannot be drawn ("Overly large image")."""
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page(width=600, height=400).insert_text((10, 72), f"Revenue {1000 + i} crore")
    doc[1].draw_line((0, 0), (1, 100))
    doc.xref_set_key(doc[1].xref, "MediaBox", "[0 0 1 500000]")
    return doc.tobytes()


def test_a_page_that_cannot_be_drawn_is_quarantined_and_reading_goes_on(tmp_path):
    bodies = [broken_page_pdf(), pdf(3, "b")]
    decks = [deck(1, bodies[0]), deck(0, bodies[1])]
    route = Fake()
    job = run(tmp_path, decks, {s.sha(b): b for b in bodies}, route)
    assert statuses(job) == {"k1": "partial", "k0": "done"} and sorted(p for _, p in route.asked) == ["01", "01", "02", "03", "03"]
    bad = job.q.all("SELECT first,problems FROM batch WHERE status='quarantined'")
    assert [r["first"] for r in bad] == [2] and bad[0]["problems"]
    assert not (tmp_path / "capture" / "STOPPED.json").exists() and list((tmp_path / "capture" / "archive" / "errors").glob("*.gz"))


def test_a_deck_that_breaks_before_reading_is_given_up_and_its_pdf_removed(tmp_path, monkeypatch):
    body = b"%PDF-1.4\nnot really a pdf"
    job = d.Full(tmp_path / "capture", Fake(), "prompt", 1, [deck(0, body)], d.Store(tmp_path, [lambda x: body]), set())
    monkeypatch.setattr(d.time, "sleep", lambda x: None)
    for _ in range(4):
        assert job.open_doc(job.q.all("SELECT * FROM filing")[0]) is None
    assert statuses(job) == {"k0": "fetch_failed"} and not job.store.path(deck(0, body)).exists()


def test_the_written_limit_ends_the_run_with_its_reason(tmp_path):
    body = pdf(3)
    (tmp_path / "written.json").write_text(json.dumps({"bytes": int(d.MAX_WRITTEN)}))
    calls = []
    job = d.Full(tmp_path / "capture", Fake(), "prompt", 1, [deck(0, body)], d.Store(tmp_path, [lambda x: calls.append(1) or body]), set())
    job.read_all()
    assert "written limit" in (tmp_path / "capture" / "STOPPED.json").read_text() and not calls and not job.route.asked


def test_little_free_space_waits_a_minute_at_a_time(tmp_path, monkeypatch):
    body = pdf(3)
    store = d.Store(tmp_path, [lambda x: body])
    job = d.Full(tmp_path / "capture", Fake(), "prompt", 1, [deck(0, body)], store, set())
    free, naps = [1, 1, 1], []
    monkeypatch.setattr(store, "low_space", lambda: bool(free))
    monkeypatch.setattr(job, "rest", lambda seconds=60: (naps.append(seconds), free.pop()))
    job.read_all()
    assert naps == [60, 60, 60] and statuses(job) == {"k0": "done"}
    naps.clear()
    monkeypatch.undo()
    monkeypatch.setattr(d.time, "sleep", lambda x: (naps.append(x), (job.root / "STOP").write_text("")))
    job.rest()
    assert naps == [5]                                        # a STOP during the wait ends it at the next look


@pytest.mark.parametrize("junk", ["", '{"by', "[]"])
def test_an_unreadable_written_file_gives_an_upper_estimate(tmp_path, junk):
    body = pdf(3)
    (tmp_path / "written.json").write_text(junk)
    store = d.Store(tmp_path, [])
    d.Full(tmp_path / "capture", None, "prompt", 1, [deck(0, body)], store, set())
    assert store.written >= 2_000_000_000 and json.loads((tmp_path / "written.json").read_text())["bytes"] == store.written


def test_drive_fetch_writes_no_temporary_copy(tmp_path, monkeypatch):
    body = pdf(3)
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd[1])
        return type("R", (), {"returncode": 0, "stdout": body})()

    monkeypatch.setattr(d.subprocess, "run", fake_run)
    store = d.Store(tmp_path, [d.drive_get])
    store.get(deck(0, body))
    assert seen == ["cat"] and store.written == len(body) and [p.name for p in (tmp_path / "pdf").iterdir()] == [f"{s.sha(body)}.pdf"]


@pytest.mark.parametrize("mode", ["keep-alive only", "silent", "good"])
def test_a_hung_request_ends_at_its_limit(monkeypatch, mode):
    """A real socket on this machine, chunked like the service: keep-alive lines only, silence, or a good reply."""
    import http.server
    import threading
    import time as t

    done = threading.Event()

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            def chunk(b):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(b), b))
                self.wfile.flush()

            try:
                if mode == "good":
                    chunk(b'data: {"type":"response.completed","response":{}}\n\ndata: [DONE]\n\n')
                    self.wfile.write(b"0\r\n\r\n")
                    return
                while not done.wait(0.2):
                    if mode == "keep-alive only":
                        chunk(b": keep-alive\n\n")
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(s, "API_URL", f"http://127.0.0.1:{srv.server_port}/")
    monkeypatch.setattr(s, "ASK_LIMIT_S", 1.5)
    monkeypatch.setattr(s, "READ_IDLE_S", 1.0)
    route = s.Route("k")
    monkeypatch.setattr(route, "price_check", lambda: {})
    start = t.time()
    try:
        if mode == "good":
            assert route.ask({})["final_type"] == "response.completed"
        else:
            with pytest.raises(s.TooSlow):
                route.ask({})
        assert t.time() - start < 6
    finally:
        done.set()
        srv.shutdown()


@pytest.mark.parametrize("hangs,backoffs", [(1, 0), (3, 0), (4, 1)])
def test_a_hung_page_is_sent_again_alone_before_anyone_backs_off(tmp_path, hangs, backoffs):
    body = pdf(3)

    class Slow(Fake):
        tried = 0

        def ask(self, b):
            self.tried += 1
            if self.tried <= hangs:
                raise s.TooSlow("hung")
            return super().ask(b)

    store = d.Store(tmp_path, [lambda x: body])
    job = d.Full(tmp_path / "capture", Slow(), "prompt", 2, [deck(0, body)], store, set())
    paused = []
    job.back_off = lambda e, sent=None: paused.append(e)
    job.read_all()
    assert statuses(job) == {"k0": "done"} and job.route.tried == hangs + 1 and len(paused) == backoffs and job.limit == 2
    assert job.status("x")["last_10_min"]["pages"] == 3


def test_later_decks_open_while_a_tail_batch_is_still_being_read(tmp_path):
    import threading

    bodies = [pdf(6, "a"), pdf(3, "b"), pdf(3, "c")]
    decks = [deck(2 - i, b) for i, b in enumerate(bodies)]          # the first body is the newest deck
    last = threading.Event()
    seen = []

    class Tail(Fake):
        def ask(self, b):
            text = b["input"][0]["content"][1]["text"]
            if text == "pages/04.png":                              # the newest deck's last batch hangs on
                seen.append(last.wait(30))
            out = super().ask(b)
            if len(self.asked) >= 9:
                last.set()
            return out

    run(tmp_path, decks, {s.sha(b): b for b in bodies}, Tail())
    assert seen == [True]


def test_one_refusal_with_many_requests_under_way_halves_the_workers_once(tmp_path):
    job = s.Job(tmp_path, None, None, "prompt", 48)
    sent = time.time()
    for _ in range(48):
        job.back_off(s.Backoff("HTTP 429"), sent)
    assert (job.limit, job.fail_run) == (24, 1) and job.pause_until < time.time() + 60
    job.back_off(s.Backoff("HTTP 429"), time.time() + 1)      # sent after the pause: a new incident
    assert (job.limit, job.fail_run) == (12, 2)
    job.back_off(s.Backoff("HTTP 429", 500), sent)            # an echo may still ask for a longer rest
    assert job.limit == 12 and job.pause_until > time.time() + 400
    job.q.con.close()


def test_damaged_members_never_hide_the_good_records_around_them(tmp_path):
    f, z = tmp_path / "x.gz", lambda i: gzip.compress(json.dumps({"a": i, "t": "x" * 300 * i}).encode() + b"\n")
    for bad in (b"\x1f\x8b\x08\x00torn_tail_garbage", z(5)[:25], z(5)[:10] + b"\x01\x00\x00\x00\x00" + b"U" * 40, b"\0" * 4096):
        f.write_bytes(z(1) + z(400) + bad)
        assert [r["a"] for r in s.records(f)] == [1, 400]
        f.write_bytes(z(1) + bad + z(2))
        assert [r["a"] for r in s.records(f)] == [1, 2]


def test_the_stop_file_is_written_whole(tmp_path):
    s.write_stopped(tmp_path, s.Stop("why"))
    assert json.loads((tmp_path / "STOPPED.json").read_text())["reason"] == "why" and not list(tmp_path.glob("*.tmp"))


def test_after_a_pause_only_the_reduced_number_of_requests_goes_out(tmp_path):
    import threading

    bodies = [pdf(24, str(i)) for i in range(2)]                    # 16 batches for 8 workers
    lock, first = threading.Lock(), threading.Barrier(8, timeout=20)
    seen = {"calls": 0, "now": 0, "peak": 0}

    class Service(Fake):
        def ask(self, b):
            with lock:
                seen["calls"] += 1
                burst = seen["calls"] <= 8
            if burst:
                first.wait()                                        # all 8 are under way when the service refuses
                raise s.Backoff("HTTP 429")
            with lock:
                seen["now"] += 1
                seen["peak"] = max(seen["peak"], seen["now"])
            try:
                time.sleep(0.3)
                return super().ask(b)
            finally:
                with lock:
                    seen["now"] -= 1

    store = d.Store(tmp_path, [lambda x: {s.sha(b): b for b in bodies}[x["sha256"]]])
    job = d.Full(tmp_path / "capture", Service(), "prompt", 8, [deck(i, b) for i, b in enumerate(bodies)], store, set())
    real = job.back_off

    def short(e, sent=None):
        real(e, sent)
        job.pause_until = min(job.pause_until, time.time() + 0.5)

    job.back_off = short
    job.read_all()
    assert set(statuses(job).values()) == {"done"} and job.busy == 0
    assert job.limit == 4 and 1 < seen["peak"] <= 4                 # under 20 good replies: the limit has not climbed yet


def test_a_late_answer_to_an_old_request_does_not_end_the_incident(tmp_path):
    body = pdf(3)

    class Late(Fake):
        def ask(self, b):
            job.back_off(s.Backoff("HTTP 429"), time.time() + 1)    # somebody else is refused while this one is under way
            return super().ask(b)

    job = d.Full(tmp_path / "capture", Late(), "prompt", 8, [deck(0, body)], d.Store(tmp_path, [lambda x: body]), set())
    job.read_all()
    assert statuses(job) == {"k0": "done"} and (job.limit, job.fail_run, job.good) == (4, 1, 0)


def test_one_page_that_always_hangs_never_slows_the_others(tmp_path):
    bodies = [pdf(3, "bad"), pdf(30, "good")]
    bad = s.sha(bodies[0])
    tried = []
    job = d.Full(tmp_path / "capture", Fake(), "prompt", 4, [deck(i, b) for i, b in enumerate(bodies)],
                 d.Store(tmp_path, [lambda x: {s.sha(b): b for b in bodies}[x["sha256"]]]), set())
    real = s.read_batch

    def read(route, body, doc, span, template, n):
        if doc["sha256"] == bad and span[0] <= 2 <= span[1]:
            tried.append(span)
            time.sleep(0.05)
            job.outcomes.append((time.time(), ("other",), True))    # the other deck is being answered all the while
            raise s.TooSlow("hung")
        return real(route, body, doc, span, template, n)

    s.read_batch = read
    try:
        job.read_all()
    finally:
        s.read_batch = real
    assert statuses(job) == {"k0": "partial", "k1": "done"} and job.limit == 4 and job.fail_run == 0
    assert tried.count((1, 3)) == s.HUNG_RETRIES + 1 and tried.count((2, 2)) == s.MECH_TRIES * (s.HUNG_RETRIES + 1)
    job.q.con.close()


def test_hangs_slow_the_run_gently_and_refusals_strictly(tmp_path):
    job = s.Job(tmp_path, None, None, "prompt", 48)
    for i in range(1, 9):
        job.back_off(s.Hanging("hung"), time.time() + i)
    assert (job.limit, job.fail_run) == (12, 0) and job.pause_until < time.time() + 31
    for i in range(1, 9):
        job.back_off(s.Backoff("HTTP 429"), time.time() + 10 + i)
    assert (job.limit, job.fail_run) == (1, 8) and job.pause_until > time.time() + 1700
    job.back_off(s.Hanging("hung"), time.time() + 30)               # a hang never raises the limit
    assert job.limit == 1
    job.q.con.close()


def test_who_is_blamed_for_hung_requests(tmp_path):
    job = s.Job(tmp_path, None, None, "prompt", 48)
    me, t = ("d", 1, 3), time.time()

    def seen(good, hung):
        job.outcomes.clear()
        job.outcomes.extend([(t + 1, me, False)] * 4 + [(t + 1, ("x", i), True) for i in range(good)] + [(t + 1, ("y", i), False) for i in range(hung)])
        return job.fault(me, t)

    assert [seen(0, 0), seen(1, 0), seen(40, 10), seen(39, 10), seen(1, 47), seen(0, 5)] == ["unclear", "pages", "pages", "service", "service", "service"]
    assert job.fault(me, t + 2) == "unclear"                        # what happened before this batch began to hang does not count
    job.outcomes.clear()
    job.outcomes.extend([(t + 1, ("x", i), True) for i in range(40)] + [(t + 1 + k, ("bad", i), False) for i in range(10) for k in range(4)])
    assert job.fault(me, t) == "pages"                              # ten bad batches count ten times, not forty
    job.outcomes.append((t + 9, ("bad", 0), True))                  # and one that was answered in the end counts as good
    assert job.fault(me, t) == "pages" and job.outcomes[-1][2]
    job.outcomes.clear()
    job.waiting = 3                                                 # down to one worker, the others stand in the queue
    assert job.fault(me, t + 2) == "service"
    job.q.con.close()


@pytest.mark.parametrize("answers", [10, 10 ** 9])                  # one of ten requests is answered, or none at all
def test_a_service_that_hangs_slows_the_run_and_loses_no_page(tmp_path, answers):
    import threading

    bodies = [pdf(12)]
    lock, calls = threading.Lock(), []

    class Brownout(Fake):
        def ask(self, b):
            with lock:
                calls.append(1)
                n = len(calls)
            time.sleep(0.01)
            if job.limit > 1 and n % answers:                       # until the run is down to one worker
                raise s.TooSlow("hung")
            return super().ask(b)

    store = d.Store(tmp_path, [lambda x: {s.sha(b): b for b in bodies}[x["sha256"]]])
    job = d.Full(tmp_path / "capture", Brownout(), "prompt", 4, [deck(i, b) for i, b in enumerate(bodies)], store, set())
    real, limits = job.back_off, []

    def short(e, sent=None):
        real(e, sent)
        limits.append(job.limit)
        job.pause_until = min(job.pause_until, time.time() + 0.05)

    job.back_off = short
    job.read_all()
    assert set(statuses(job).values()) == {"done"} and min(limits) == 1
    assert not job.q.all("SELECT 1 FROM batch WHERE status IN ('split','quarantined')")


def test_a_pdf_that_kills_the_drawing_program_is_set_aside_and_the_rest_is_read(tmp_path, monkeypatch):
    bodies = [pdf(4, "a"), pdf(5, "b")]
    decks, by = [deck(i, b) for i, b in enumerate(bodies)], {s.sha(b): b for b in bodies}
    store, route = d.Store(tmp_path, [lambda x: by[x["sha256"]]]), Fake()
    job = d.Full(tmp_path / "capture", route, "prompt", 2, decks, store, set())
    for x in decks:
        store.get(x)
    monkeypatch.setattr(d, "crashes", lambda p: p == store.path(decks[1]))
    assert job.weed() == ["k1"] and not store.path(decks[1]).exists()
    job.read_all()
    assert statuses(job) == {"k0": "done", "k1": "pdf_crash"} and len(route.asked) == 4


def test_only_a_native_crash_counts(tmp_path, monkeypatch):
    good, junk = tmp_path / "good.pdf", tmp_path / "junk.pdf"
    good.write_bytes(pdf(2))
    junk.write_bytes(b"no pdf")
    assert not d.crashes(good) and not d.crashes(junk)
    real = d.subprocess.run
    monkeypatch.setattr(d.subprocess, "run", lambda c, **k: real([d.sys.executable, "-c", "import os;os._exit(0xC0000374-(1<<32))"], **k))
    assert d.crashes(good)
