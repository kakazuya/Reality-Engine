"""The slide feeder on a fake Colab: the real lease, watch, booking and stop code of audio_colab and the real worker's batch
logic, with fake models. 500 pages over 40 decks, cuts at every step, mixed failures. No network, no units, no model."""
from __future__ import annotations

import base64
import io
import json
import re
import shutil
import tarfile
import time
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from reality_engine.scripts import audio_colab as runner
from reality_engine.scripts import audio_colab_sweeper as sweeper
from reality_engine.scripts import deck_two_lane as L
from reality_engine.scripts import slide_feeder as F
from reality_engine.scripts import slide_feeder_put as put
from reality_engine.scripts import slide_feeder_worker as W
from reality_engine.scripts import subq_deck_archive as s
from reality_engine.tests.fake_colab import Fake

DECKS, PAGES = 40, 500


class Cut(BaseException):
    """The PC loses power: nothing of the run's own handling catches it."""


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    monkeypatch.setattr(sweeper, "STATE", tmp_path / "state")
    monkeypatch.setattr(sweeper, "installed", lambda: True)
    monkeypatch.setattr(sweeper, "wake", lambda: False)
    monkeypatch.setattr(runner, "cli", lambda *a, **k: pytest.fail("a test reached the real Colab account"))
    monkeypatch.setattr(F, "push", lambda *a: pytest.fail("a test reached the real upload"))
    real, clock = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: real() + clock[0])

    def sleep(seconds):
        clock[0] += seconds
        for record in runner.open_leases():                 # the sweeper goes on; it closes only what is past its hard end
            sweeper.settle(tmp_path / "state", record, [], time.time())
        beat(tmp_path)

    monkeypatch.setattr(time, "sleep", sleep)
    beat(tmp_path)
    return clock


def beat(tmp_path):
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "sweeper.beat").write_text(json.dumps({"version": sweeper.VERSION, "at": time.time()}))


def grant(tmp_path, units=100.0):
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "allowance.json").write_text(json.dumps(
        {"id": "g", "units": units, "booked": 0.0, "first": None, "reason": "test", "at": time.time()}))


def settle(tmp_path, clock):
    """After a cut: the grace passes and the sweeper closes the lease that was left open."""
    clock[0] += 3 * 3600
    for _ in range(2):
        for record in runner.open_leases():
            sweeper.settle(tmp_path / "state", record, [], time.time())
        clock[0] += runner.SWEEP_S
    beat(tmp_path)
    assert not runner.open_leases()


def chart_page(n):            # deck n: every third page has a chart, so Gemma reads it too
    return n % 3 == 0


@pytest.fixture(scope="module")
def decks():
    """40 documents, 500 pages; page k of the whole set prints the figure 10000 + k."""
    out, k = [], 0
    for d in range(DECKS):
        doc = pymupdf.open()
        for _ in range(PAGES // DECKS + (d < PAGES % DECKS)):
            p = doc.new_page(width=200, height=120)
            p.insert_text((10, 60), f"K{k} {10000 + k}", fontsize=12)
            k += 1
        out.append(doc.tobytes())
    assert k == PAGES
    return out


@pytest.fixture(scope="module")
def drawn(decks, tmp_path_factory):
    """The documents and the queue the reader would write, made once; each test works on a copy."""
    root = tmp_path_factory.mktemp("drawn")
    return root, fill_queue(root, decks)


def make_queue(tmp_path, drawn):
    root, keys = drawn
    capture = tmp_path / "capture"
    shutil.copytree(root / "capture", capture)
    for pdf in root.glob("*.pdf"):
        shutil.copyfile(pdf, tmp_path / pdf.name)
    for f in (capture / "q" / "jobs").glob("*.jsonl"):     # the jobs name their documents by path
        f.write_text(f.read_text(encoding="utf-8").replace(json.dumps(str(root))[1:-1], json.dumps(str(tmp_path))[1:-1]),
                     encoding="utf-8", newline="\n")
    return capture, dict(keys)


def fill_queue(tmp_path, decks):
    """The queue as the reader writes it, without rendering each page twice: the job holds the picture's hash."""
    capture = tmp_path / "capture"
    capture.mkdir()
    (capture / "image_reader.json").write_text(json.dumps({"queue": "q", "models": [F.MODEL]}))
    q = L.FileQueue(capture / "q", [F.MODEL])
    keys, k = {}, 0
    for d, body in enumerate(decks):
        path = tmp_path / f"deck{d}.pdf"
        path.write_bytes(body)
        with pymupdf.open(stream=body, filetype="pdf") as doc:
            for n, p in enumerate(doc, 1):
                png = p.get_pixmap(matrix=pymupdf.Matrix(1, 1)).tobytes("png")
                with pytest.raises(L.Waiting):
                    q({"sha256": s.sha(png), "page": n, "prompt_sha": s.sha(b"v6"), "prompt_id": "v6", "system": "s",
                       "template": "t", "doc_sha256": s.sha(body), "path": str(path), "width": 200, "height": 120})
                keys[(s.sha(png), n, s.sha(b"v6"))] = 10000 + k
                k += 1
    return keys


class Machine(Fake):
    """The fake Colab of the audio tests with the slide worker behind it: the real ``run_batch``, fake readers."""

    def __init__(self, tmp_path, decks_of, **faults):
        super().__init__(**faults)
        self.tmp, self.decks_of, self.asked = tmp_path, decks_of, Counter()
        self.off, self.to_ssd, self.worker, self.finished = False, 0, None, None
        self.bundle_sizes, self.uploads, self.ahead = [], Counter(), 0
        self.read_before_upload = []                # pages read when each bundle arrived

    def push(self, session, data, remote, timeout=None):
        assert session in self.machines and remote.startswith("/content/batch/in/")
        name = remote.rsplit("/", 1)[1]
        self.uploads[name.split(".")[-1]] += 1
        if name.endswith(".tar"):
            if self.uploads["tar"] in self.faults.get("upload_fails", ()):
                raise runner.ColabError("bundle upload: ConnectionError")
            self.bundle_sizes.append(len(data))
            self.read_before_upload.append(sum(n for (kind, _), n in self.asked.items() if kind == "paddle"))
        folder = self.tmp / "machine" / "batch" / "in"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        self.ahead = max(self.ahead, len(list(folder.glob("*.tar"))))

    def do_new(self, args, session):
        shutil.rmtree(self.tmp / "machine", ignore_errors=True)
        self.worker, self.finished = None, None
        return super().do_new(args, session)

    def readers(self, cfg):
        def figure(png):
            return self.decks_of[Path(png).stem]

        def paddle(todo, done):
            for i, png in todo:
                if W.late():
                    return
                assert Path(png).read_bytes()[:4] == b"\x89PNG"
                if sum(n for (kind, _), n in self.asked.items() if kind == "paddle") >= self.faults.get("paddle_stops_after", 10**9):
                    raise RuntimeError("the machine gave out")
                self.asked["paddle", i] += 1
                k = figure(png)
                time.sleep(self.faults.get("seconds_a_page", 0))
                if k in self.faults.get("always_fails", ()) or k in self.faults.get("fails_once", ()) and self.asked["paddle", i] == 1:
                    done(i, RuntimeError("crop failed"))
                    continue
                blocks = [{"label": "paragraph_title", "content": "Results (Rs in Crore)"},
                          {"label": "table", "content": f"| Particulars | Q1 FY26 |\n| Revenue | {k} |"}]
                if chart_page(k):
                    blocks.append({"label": "chart", "content": f"| | Q1 FY26 |\n| Volume | {k + 1} |"})
                done(i, {"blocks": blocks, "seconds": 2})

        def gemma(todo, done):
            for i, png in todo:
                if W.late():
                    return
                if sum(n for (kind, _), n in self.asked.items() if kind == "gemma") == self.faults.get("gemma_stops_after", -1):
                    self.asked["gemma", "died"] += 1
                    raise RuntimeError("the Gemma server died")
                self.asked["gemma", i] += 1
                k = figure(png)
                if k in self.faults.get("gemma_fails_once", ()) and self.asked["gemma", i] == 1:
                    done(i, ValueError("reply empty"))
                    continue
                done(i, {"compact": f"# Results ; unit=Crore ; currency=Rs\n| | Q1 FY26 |\n| Revenue | {k} |\n| Volume | {k + 1} |"})

        return paddle, gemma

    def op_start(self, a):
        root = self.tmp / "machine"
        self.worker = W.Worker(str(root / "batch"), str(root), self.readers)
        return {"started": True}

    def op_poll(self, a):
        """One turn of the real worker loop a poll."""
        out = self.tmp / "machine" / "batch"
        if self.finished is None:
            try:
                if not self.worker.turn():
                    self.finished = "0"
            except RuntimeError:
                self.finished = "1"
        for f in [*out.glob("parts/*.json"), *out.glob("failed/*.json")]:
            self.files[f"/content/batch/{f.parent.name}/{f.name}"] = f.read_bytes()
        return super().op_poll(a) | {"done": self.finished}

    def __call__(self, args, timeout=0):
        op = args[0]
        if self.off:                                     # the PC is dead: not even the clean-up reaches Colab
            raise Cut()
        if self.faults.get("cut_at") == (op, self.count.get(op, 0) + 1):
            self.off = True
            raise Cut()
        out = super().__call__(args, timeout)
        if op == "download":
            self.to_ssd += len(self.files[args[-2]])
        elif op in ("upload", "exec"):                   # a file the PC wrote to send it
            self.to_ssd += Path(args[args.index("-f") + 1] if op == "exec" else args[-2]).stat().st_size
        return out


def start(tmp_path, monkeypatch, capture, keys, bundle=200, **faults):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(json.loads(F.SETTINGS.read_text()) | {"bundle_pages": bundle}))
    feed = F.open_feed(capture, settings, log=lambda m: None)
    feed.refresh()
    fake = Machine(tmp_path, {F.page_id(j): keys[tuple(j[n] for n in L.PAGE_KEYS)] for j in feed.jobs.values()}, **faults)
    monkeypatch.setattr(runner, "cli", fake)
    monkeypatch.setattr(F, "push", fake.push)
    return feed, fake


def replies(capture):
    return [json.loads(x) for f in sorted((capture / "q" / "replies").glob("*.jsonl")) for x in f.read_bytes().split(b"\n") if x]


def check(capture, keys, unread=()):
    """Each page once, with its own figures: nothing lost, doubled or mixed up, and the reader takes every line."""
    got = replies(capture)
    seen = Counter(tuple(r[n] for n in L.PAGE_KEYS) for r in got)
    assert max(seen.values()) == 1, "a page was answered twice"
    assert set(seen) == {k for k, v in keys.items() if v not in unread}, "lost or unknown pages"
    q = L.FileQueue(capture / "q", [F.MODEL])
    assert len(list(q.pending())) == len(unread)
    assert not list((capture / "q" / "rejected").glob("*"))
    for r in got:
        k = keys[tuple(r[n] for n in L.PAGE_KEYS)]
        rows = json.loads(r["text"])
        figures = sorted(x["4"] for x in rows if x["3"] != "text")
        assert figures == sorted([str(k)] + ([str(k + 1)] if chart_page(k) else [])), (k, rows)
        assert all(x["1"] == str(r["page"]) and re.search(r"read_by=(paddle|gemma); agreed=", x["15"]) for x in rows)
        assert bool(r["reply"]["paddle"]) and bool(r["reply"]["gemma"]) == chart_page(k)
    return got


def test_one_lease_reads_500_pages_bundle_after_bundle(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    out = F.run(feed)
    assert (out["stopped"], out["pages"], out["waiting"], out["failed_twice"], out["leases"]) == ("queue empty", 500, 0, {}, 1)
    assert out["units_booked"] == round(runner.BOOKING, 3) and not fake.machines
    assert fake.uploads["tar"] == 3 and fake.uploads["END".split(".")[-1]] == 1 and fake.ahead <= F.AHEAD + 1
    assert fake.read_before_upload[1] == 200, "the second bundle goes up while the machine works on, not after the lease"
    assert fake.finished == "0", "an empty queue ends the worker at once, not at the lease end"
    got = check(capture, keys)
    rows = json.loads(got[0]["text"])
    assert rows[0]["3"] == "text" and not list((capture / "q" / "feeder" / "parts").iterdir())
    written = sum(f.stat().st_size for f in (capture / "q" / "replies").glob("*.jsonl"))
    print(f"\nbytes per page: replies {written / 500:.0f}, other files {fake.to_ssd / 500:.0f}, "
          f"bundles held in memory {sum(fake.bundle_sizes) / 500:.0f}")


CUTS = [("new", 1), ("upload", 1), ("exec", 1), ("exec", 2), ("exec", 3), ("download", 1), ("download", 57), ("download", 140),
        ("stop", 1), ("exec", 5), ("download", 400), ("download", 600)]


@pytest.mark.parametrize("cut", CUTS, ids=[f"{a}-{b}" for a, b in CUTS])
def test_a_cut_at_any_step_loses_and_doubles_nothing(tmp_path, monkeypatch, drawn, isolated, cut):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, cut_at=cut)
    with pytest.raises(Cut):
        F.run(feed)
    settle(tmp_path, isolated)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    out = F.run(feed)
    assert out["stopped"] == "queue empty" and out["waiting"] == 0
    check(capture, keys)


@pytest.mark.parametrize("where", ["append", "unlink"])
def test_a_cut_between_the_reply_and_the_removal_of_its_parts(tmp_path, monkeypatch, drawn, isolated, where):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    real, n = F.Feed.append, [0]

    def append(self, *a):
        n[0] += 1
        if n[0] == 30 and where == "append":
            raise Cut()
        real(self, *a)
        if n[0] == 30:
            raise Cut()

    monkeypatch.setattr(F.Feed, "append", append)
    with pytest.raises(Cut):
        F.run(feed)
    monkeypatch.setattr(F.Feed, "append", real)
    settle(tmp_path, isolated)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    assert F.run(feed)["stopped"] == "queue empty"
    check(capture, keys)


def test_two_leases_with_mixed_failures(tmp_path, monkeypatch, drawn):
    """Failed once, failed always, and a machine that gives out in either reader: paid pages are not read twice."""
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, fails_once={10001, 10201}, gemma_fails_once={10002 + 1},
                       always_fails={10007, 10404}, gemma_stops_after=20)
    out = F.run(feed)
    assert out["stopped"] == "queue empty" and len(out["failed_twice"]) == 2
    assert all("crop failed" in why and ".jsonl p" in why for why in out["failed_twice"].values())
    check(capture, keys, unread={10007, 10404})
    again = [n for (kind, i), n in fake.asked.items() if kind == "paddle" and fake.decks_of[i] not in (10001, 10201, 10007, 10404)]
    assert max(again) == 1, "a page Paddle had read was read again"


def test_three_leases_without_a_page_end_the_run(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, paddle_stops_after=0)
    out = F.run(feed)
    assert out["stopped"] == "3 failures in a row" and out["pages"] == 0 and out["waiting"] == 500 and not out["failed_twice"]
    assert not fake.machines and not replies(capture)


def test_a_used_up_allowance_ends_the_run(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    monkeypatch.setattr(F, "MAX_LEASE_PAGES", 200)
    grant(tmp_path, units=runner.BOOKING * 1.5)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    out = F.run(feed)
    assert out["stopped"].startswith("allowance") and out["leases"] == 1 and out["pages"] == 200 and out["waiting"] == 300


def test_a_queue_that_does_not_list_the_model_is_refused(tmp_path):
    (tmp_path / "image_reader.json").write_text(json.dumps({"queue": "q", "models": ["other"]}))
    with pytest.raises(SystemExit):
        F.open_feed(tmp_path, F.SETTINGS)


def test_a_missing_document_counts_as_a_failure_and_is_reported(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    (tmp_path / "deck0.pdf").unlink()
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    out = F.run(feed)
    lost = {v for v in keys.values() if v < 10000 + 13}
    assert out["stopped"] == "queue empty" and len(out["failed_twice"]) == len(lost) == out["waiting"]
    check(capture, keys, unread=lost)


def test_more_bundles_than_wait_at_once_and_never_more_than_two_waiting(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, bundle=40)
    feed.settings["models_together"] = True
    out = F.run(feed)
    assert (out["stopped"], out["pages"], out["leases"]) == ("queue empty", 500, 1)
    assert fake.uploads["tar"] == 13 and fake.ahead <= F.AHEAD + 1 and fake.read_before_upload[3] < 160
    check(capture, keys)


@pytest.mark.parametrize("failing", [(2,), (2, 3, 4)], ids=["once", "three-in-a-row"])
def test_a_failed_upload_does_not_end_the_lease(tmp_path, monkeypatch, drawn, failing):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, upload_fails=failing)
    if len(failing) == 1:
        out = F.run(feed)
        assert (out["stopped"], out["pages"], out["leases"]) == ("queue empty", 500, 1)
        check(capture, keys)
    else:                                       # the machine finishes what it has, then the lease ends; the rest waits
        monkeypatch.setattr(F, "await_lease", lambda log, wait: "enough" if runner.all_leases() else None)
        out = F.run(feed)
        assert (out["pages"], out["waiting"], fake.finished, fake.uploads["tar"]) == (200, 300, "0", 4)
        assert not fake.machines


def test_no_page_is_started_in_the_last_ten_minutes(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, seconds_a_page=30)
    monkeypatch.setattr(F, "await_lease", lambda log, wait: "enough" if runner.all_leases() else None)
    began = time.time()
    out = F.run(feed)
    read = sum(n for (kind, _), n in fake.asked.items() if kind == "paddle")
    assert read <= (runner.LEASE_S - F.END_MARGIN_S) / 30 + 1 and time.time() - began < runner.LEASE_S
    assert out["pages"] and out["waiting"] == 500 - out["pages"] and not out["failed_twice"]


def test_an_empty_queue_takes_no_lease(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    shutil.rmtree(capture / "q" / "jobs")
    out = F.run(feed)
    assert (out["stopped"], out["leases"], out["units_booked"]) == ("queue empty", 0, 0)


def test_bulk_reading_is_held_until_the_release_gate_names_a_passed_report(tmp_path):
    cfg = json.loads(F.SETTINGS.read_text())
    assert cfg["release_gate"] == "" and F.held(cfg, cfg["pilot_pages"]) is None
    assert "release gate" in F.held(cfg, cfg["pilot_pages"] + 1)
    report = tmp_path / "gate.md"
    assert F.held(cfg | {"release_gate": str(report)}, 10**6)
    report.write_text("FAILED\n")
    assert F.held(cfg | {"release_gate": str(report)}, 10**6)
    report.write_text("PASSED\n40 of 40\n")
    assert F.held(cfg | {"release_gate": str(report)}, 10**6) is None


def test_estimate_per_speed_and_the_swap_share_stays_under_a_tenth():
    cfg = json.loads(F.SETTINGS.read_text())
    rows = F.estimate(cfg)
    assert [r["pages_per_hour"] for r in rows] == [100, 300, 600, 1000]
    assert all(r["swap_share"] <= 0.101 for r in rows if r["bundle"] < F.MAX_BUNDLE)
    assert all(a["booked_per_1000"] > b["booked_per_1000"] for a, b in zip(rows, rows[1:]))


# ---------------------------------------------------------------- the worker on the machine (review 25 Dec, faults 5-10, 13)
class Proc:
    def __init__(self, code=None):
        self.code = code
        self.stdin = io.StringIO()

    def poll(self):
        return self.code


def paddle_that(tmp_path, monkeypatch, behave):
    """A Paddle whose child is played by ``behave(paths, out_dir) -> exit code or None``."""
    monkeypatch.setattr(W, "ROOT", str(tmp_path))
    monkeypatch.setattr(W, "DEADLINE", [float("inf")])
    reader = W.Paddle({})
    reader.out = str(tmp_path / "out")
    Path(reader.out).mkdir()

    def load():
        child = Proc()

        def write(line):
            asked = json.loads(line)
            child.code = behave(asked["paths"], reader.out)
            if child.code is None:
                W.write(asked["marker"], {})

        child.stdin.write = write
        reader.child, reader.server = child, type("S", (), {"dead": lambda s: False, "stop": lambda s: None})()

    monkeypatch.setattr(reader, "load", load)
    return reader


def answer(out, path, doc=None):
    W.write(f"{out}/{Path(path).stem}.json", doc or {"blocks": [], "seconds": 1})


@pytest.mark.parametrize("poison", [0, 2], ids=["first", "third"])
def test_a_page_that_kills_the_paddle_child_is_blamed_and_the_rest_are_read(tmp_path, monkeypatch, poison):
    todo = [(f"i{n}", f"i{n}.png") for n in range(5)]

    def behave(paths, out):
        for p in paths:
            if Path(p).stem == f"i{poison}":
                return 139
            answer(out, p)

    got = {}
    paddle_that(tmp_path, monkeypatch, behave)(todo, got.__setitem__)
    assert sorted(got) == [i for i, _ in todo]
    assert [i for i, v in got.items() if isinstance(v, Exception)] == [f"i{poison}"]


def test_a_paddle_child_that_reads_nothing_at_all_does_not_fail_every_page(tmp_path, monkeypatch):
    got = {}
    with pytest.raises(RuntimeError):
        paddle_that(tmp_path, monkeypatch, lambda paths, out: 1)([(f"i{n}", f"i{n}.png") for n in range(5)], got.__setitem__)
    assert len(got) <= 1


def test_a_page_with_a_failed_or_cut_crop_is_failed(tmp_path, monkeypatch):
    got = {}
    paddle_that(tmp_path, monkeypatch, lambda paths, out: [answer(out, p, {"error": "1 crop cut"}) for p in paths] and None)(
        [("a", "a.png")], got.__setitem__)
    assert isinstance(got["a"], Exception) and "crop" in str(got["a"])


def test_the_child_attributes_a_failed_crop_to_its_page():
    bad, calls = [], []

    def predict(paths):
        calls.append(list(paths))
        for p in paths:
            if p == "b":
                bad.append("length")
            yield p, {"page": p}

    got = {}
    W.read_pages(predict, ["a", "b", "c"], bad, got.__setitem__, chunk=3)
    assert got["a"] == {"page": "a"} and got["c"] == {"page": "c"} and "crop" in got["b"]["error"]
    assert calls == [["a", "b", "c"], ["a"], ["b"], ["c"]]


def test_a_taken_port_and_a_wrong_model_are_refused(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(W, "ROOT", str(tmp_path))
    monkeypatch.setattr(W, "runtime", lambda cfg: ("llama-server", {}))
    monkeypatch.setattr(W, "fetch", lambda item, folder: item)
    cfg = {"models": {"gemma": {"files": ["g", "m"]}}}
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        with pytest.raises(RuntimeError, match="port is already taken"):
            W.Server(cfg, "gemma", [], taken.getsockname()[1], "gemma")
    stopped = []

    class P(Proc):
        def kill(self):
            stopped.append(1)

        def wait(self):
            pass

    monkeypatch.setattr(W.subprocess, "Popen", lambda *a, **k: P())
    monkeypatch.setattr(W, "get", lambda url, body=None, timeout=0: b'{"data": [{"id": "paddle"}]}')
    with pytest.raises(RuntimeError, match="not gemma"):
        W.Server(cfg, "gemma", [], 1, "gemma")
    assert stopped


def test_the_runtime_is_unpacked_once_and_a_model_hashed_once(tmp_path, monkeypatch):
    import hashlib
    path = tmp_path / "m.gguf"
    path.write_bytes(b"abc")
    item = {"name": "m.gguf", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}
    hashed = []
    monkeypatch.setattr(W, "HASHED", {})
    monkeypatch.setattr(W, "FAILS", {})
    real = hashlib.sha256
    monkeypatch.setattr(W.hashlib, "sha256", lambda *a: hashed.append(1) or real(*a))
    W.fetch(item, str(tmp_path))
    W.fetch(item, str(tmp_path))
    assert len(hashed) == 1
    built = []
    monkeypatch.setattr(W, "RUNTIME", {})
    monkeypatch.setattr(W, "ROOT", str(tmp_path))
    monkeypatch.setattr(W, "fetch", lambda i, f: built.append(i) or str(tmp_path / "a.tar"))
    with tarfile.open(tmp_path / "a.tar", "w"):
        pass
    monkeypatch.setattr(W, "server_in", lambda folder: ("llama-server", {}))
    cfg = {"llama": {"assets": [1, 2]}}
    assert W.runtime(cfg) == W.runtime(cfg) and built == [1, 2]


def test_the_cpu_wheel_is_removed_before_the_gpu_one_and_a_long_install_says_it_runs(monkeypatch):
    done, said = [], []

    class P:
        def __init__(self, cmd, **k):
            done.append(cmd[3:])
            self.waits = 2

        def wait(self, timeout=None):
            self.waits -= 1
            if self.waits:
                raise W.subprocess.TimeoutExpired("pip", timeout)
            return 0

    monkeypatch.setattr(W.subprocess, "Popen", P)
    monkeypatch.setattr(W, "step", said.append)
    W.install("gpu:0", ["paddlepaddle==1", "paddleocr==2"])
    assert done[0][:1] == ["uninstall"] and "paddlepaddle" in done[0] and "paddlepaddle-gpu==3.3.1" in done[1]
    assert any("running" in x for x in said)


# ---------------------------------------------------------------- the feeder (faults 9, 11, 12, 13)
def test_a_failed_first_upload_does_not_end_the_lease(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys, upload_fails={1})
    out = F.run(feed)
    assert (out["stopped"], out["pages"], out["leases"]) == ("queue empty", 500, 1)
    check(capture, keys)


def test_an_upload_blocks_the_watch_five_minutes_at_most(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    limits = []
    monkeypatch.setattr(F, "push", lambda s_, d, r, timeout=900: limits.append(timeout) or fake.push(s_, d, r))
    F.run(feed)
    assert max(limits) <= 300


def test_pages_of_one_document_go_together(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    feed.jobs = dict(sorted(feed.jobs.items()))                # ids are hashes: documents interleaved
    docs = [feed.jobs[i]["doc_sha256"] for i in feed.take()]
    assert len([1 for a, b in zip(docs, docs[1:]) if a != b]) == DECKS - 1


def test_a_full_disk_stops_the_run_and_a_broken_gemma_part_is_set_aside(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    i = feed.take()[0]
    feed.part(i, "paddle").write_text(json.dumps({"blocks": [], "needs_gemma": "chart"}))
    feed.part(i, "gemma").write_text(json.dumps({"text": "no compact"}))
    assert feed.assemble({"id": i}) is False and not feed.part(i, "gemma").exists()
    monkeypatch.setattr(F.shutil, "disk_usage", lambda p: type("U", (), {"free": 10**9})())
    out = F.run(feed)
    assert "2 GB" in out["stopped"] and out["leases"] == 0


def test_a_truncated_part_file_is_quarantined_and_never_packed(tmp_path, monkeypatch, drawn):
    capture, keys = make_queue(tmp_path, drawn)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    i, j = feed.take()[:2]
    feed.part(i, "paddle").write_text('{"blocks": [', encoding="utf-8")
    feed.part(j, "gemma").write_text('{"compact": "half', encoding="utf-8")
    feed.adopt()
    assert not feed.part(i, "paddle").exists() and feed.part(i, "paddle").with_suffix(".bad").exists()
    assert not feed.part(j, "gemma").exists() and feed.part(j, "gemma").with_suffix(".bad").exists()
    # Even if a truncated part appears after adopt(), pack() refuses to send it in saved/.
    feed.part(i, "paddle").write_text('{"blocks": [', encoding="utf-8")
    assert feed.pack([i]) == [i]
    with tarfile.open(fileobj=io.BytesIO(feed.bundle)) as tar:
        assert f"saved/{i}.paddle.json" not in tar.getnames()
    assert not feed.part(i, "paddle").exists() and feed.part(i, "paddle").with_suffix(".bad").exists()


def test_worker_rereads_when_saved_part_is_truncated(tmp_path):
    bund = tmp_path / "b"
    (bund / "saved").mkdir(parents=True)
    (bund / "png").mkdir()
    (bund / "pages.json").write_text(json.dumps([{"id": "j1", "page": 1}, {"id": "j2", "page": 2}]), encoding="utf-8")
    (bund / "slide_rows.py").write_bytes((Path(W.__file__).with_name("slide_rows.py")).read_bytes())
    (bund / "saved" / "j1.paddle.json").write_text('{"blocks": [', encoding="utf-8")
    (bund / "saved" / "j2.paddle.json").write_text(json.dumps({"blocks": [], "needs_gemma": "chart"}), encoding="utf-8")
    (bund / "saved" / "j2.gemma.json").write_text('{"compact":', encoding="utf-8")
    seen_p, seen_g = [], []

    def paddle(todo, done):
        for i, _ in todo:
            seen_p.append(i)
            done(i, {"blocks": [], "seconds": 1})

    def gemma(todo, done):
        for i, _ in todo:
            seen_g.append(i)
            done(i, {"compact": "- ok", "seconds": 1})

    W.run_batch(str(tmp_path / "batch"), [str(bund)], paddle, gemma)
    assert seen_p == ["j1"] and seen_g == ["j2"]
    assert json.loads((tmp_path / "batch" / "parts" / "j1.paddle.json").read_text(encoding="utf-8"))["id"] == "j1"
    assert json.loads((tmp_path / "batch" / "parts" / "j2.gemma.json").read_text(encoding="utf-8"))["id"] == "j2"


def test_gemma_starts_with_the_pinned_drafter_and_works_without_one(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "ROOT", str(tmp_path))
    monkeypatch.setattr(W, "fetch", lambda item, folder: f"{folder}/{item['name']}")
    monkeypatch.setitem(__import__("sys").modules, "slide_rows", object())  # beside the worker on the machine
    seen = []

    class S:
        def __init__(self, cfg, model, args, port, alias):
            seen.append(args)

        def dead(self):
            return False

        def stop(self):
            pass

    monkeypatch.setattr(W, "Server", S)
    cfg = json.loads(F.SETTINGS.read_text())
    W.Gemma(cfg)([], None)
    draft = cfg["models"]["gemma"].pop("draft")
    W.Gemma(cfg)([], None)
    at = seen[0].index("--model-draft")
    assert seen[0][at + 1].endswith(draft["name"]) and seen[0][at + 2:at + 8] == [
        "--spec-type", "draft-mtp", "--spec-draft-n-max", "4", "--spec-draft-ngl", "99"]
    assert len(draft["sha256"]) == 64 and "--model-draft" not in seen[1]


def test_slide_feeder_waits_without_proof_and_starts_after_proof_with_sorted_name(tmp_path, monkeypatch, drawn, isolated):
    import types
    capture, keys = make_queue(tmp_path, drawn)
    grant(tmp_path)
    first = runner.open_lease("audio-ffff9999", "g", 100.0)
    (tmp_path / "state" / "allowance.json").write_text(json.dumps(
        {"id": "g", "units": 100.0, "booked": runner.BOOKING, "first": 100.0, "reason": "test", "at": time.time()}))
    # without proof, await_lease times out and one_lease refuses
    assert "still open" in F.await_lease(lambda m: None, 0)
    feed, fake = start(tmp_path, monkeypatch, capture, keys)
    assert "lease is open" in F.one_lease(feed, feed.take(), runner.LEASE_S, 45)
    # mark abandoned and write valid stopped proof; first sorts AFTER second's forced name
    runner.lease_file(first["name"], "abandoned").touch()
    runner.lease_file(first["name"], "stopped").write_text(json.dumps(
        {"stop_at": first["start"], "first_empty": first["start"], "second_empty": first["start"] + runner.PROOF_GAP_S}))
    isolated[0] += runner.PROOF_GAP_S + 5
    beat(tmp_path)
    assert F.await_lease(lambda m: None, 0) is None
    monkeypatch.setattr(runner.uuid, "uuid4", lambda: types.SimpleNamespace(hex="00000001" + "0" * 24))
    pushed = []
    real_push = F.push
    monkeypatch.setattr(F, "push", lambda session, *a: pushed.append(session) or real_push(session, *a))
    out = F.run(feed)
    assert out["stopped"] == "queue empty" and out["leases"] == 1
    assert pushed and set(pushed) == {"audio-00000001"}  # NOT audio-ffff9999
    assert len(runner.open_leases()) == 2
    assert runner.allowance()["booked"] == 2 * runner.BOOKING


def test_rebuild_recreates_archive_with_same_ids_and_checks_without_touching_source(tmp_path):
    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=200)
    pg.insert_text((20, 40), "Europe Market\nGroup Revenue Contribution\nQ1 FY25 2,566 Q1 FY26 3,302 29% YoY", fontsize=12)
    pdf_bytes = doc.tobytes()
    doc_sha = s.sha(pdf_bytes)
    pdf_dir = tmp_path / "pdf"
    pdf_dir.mkdir()
    (pdf_dir / f"{doc_sha}.pdf").write_bytes(pdf_bytes)

    src = tmp_path / "src_capture"
    arc = s.Archive(src / "archive")
    g_text = (
        "Europe Market\n"
        "# Group Revenue Contribution ; unit=Mn ; currency=Rs ; entity=Group\n"
        "| | Q1 FY25 | Q1 FY26 |\n"
        "| Revenue | 2,566 | 3,302 |\n"
        "- 29% YoY\n"
    )
    p_blocks = [
        {"label": "paragraph_title", "content": "Europe Market"},
        {"label": "paragraph_title", "content": "Group Revenue Contribution"},
        {"label": "chart", "content": "Quarter | Value | Percentage\nQ1 FY25 | 2566 | \nQ1 FY26 | 3302 | 29% YoY"},
    ]
    old_rows = [{"1": "1", "2": "Group Revenue Contribution", "3": "Revenue", "4": "3,302", "5": "Mn", "6": "Rs", "7": "Q1 FY26", "15": "read_by=gemma; agreed=one reader only"}]
    v6_old = json.dumps([dict(zip(s.FIELDS, [r.get(k) for k in L.KEYS])) for r in old_rows])
    ev_old = {"type": "response.completed", "response": {"id": "id1", "model": F.MODEL, "usage": None, "status": "completed",
                                                        "output": [{"type": "message", "content": [{"type": "output_text", "text": v6_old}]}]}}
    rec = {
        "schema": "subq_deck_raw/1", "record_id": "rec123", "kind": "quarantine",
        "doc": {"sha256": doc_sha, "pages": 1}, "pages": {"first": 1, "last": 1, "of": 1},
        "images": [{"page": 1, "sha256": "imgsha", "width": 400, "height": 200}],
        "render": {"rule": "PyMuPDF 2048px wide PNG", "pymupdf": pymupdf.__version__},
        "prompt": {"template_sha256": "tsha"}, "model": {"requested": F.MODEL, "served": F.MODEL},
        "lane": "image", "attempt": 1, "requested_at": "2026-12-25T00:00:00Z", "completed_at": "2026-12-25T00:00:01Z",
        "seconds": 1.0, "checks": {"problems": ["low_number_recall"]},
        "raw_final_event": json.dumps(ev_old), "raw_partial_text": None,
        "raw_reply": {"paddle": p_blocks, "gemma": g_text, "gemma_asked_for": "chart", "gemma_bad_lines": [],
                      "paddle_chart_rows_not_served": [], "gemma_prompt_sha": "gpsha", "models": {}},
        "reply_sha256": s.sha(v6_old.encode()), "verification": "unverified raw reading", "final": True,
    }
    arc.add("quarantine", rec)
    before_files = sorted(str(p.relative_to(src)) for p in src.rglob("*") if p.is_file())
    out_dir = tmp_path / "rebuilt"
    summary = F.rebuild(src, out_dir, pdf_dir=pdf_dir)
    assert summary["records"] == 1 and summary["rebuilt"] == 1
    assert summary["quarantine_before"] == 1 and summary["valid_after"] == 1
    assert summary["unquarantined"] == [f"{doc_sha[:8]}:p1"]
    assert sorted(str(p.relative_to(src)) for p in src.rglob("*") if p.is_file()) == before_files
    rebuilt_files = list((out_dir / "archive" / "valid").glob("*.gz"))
    assert len(rebuilt_files) == 1
    new_rec = list(s.records(rebuilt_files[0]))[0]
    assert new_rec["record_id"] == "rec123" and new_rec["images"] == rec["images"] and new_rec["prompt"] == rec["prompt"]
    assert new_rec["kind"] == "valid" and new_rec["checks"]["problems"] == []
    new_text = json.loads(new_rec["raw_final_event"])["response"]["output"][0]["content"][0]["text"]
    new_rows = json.loads(new_text)
    badge = [r for r in new_rows if r["3_metric"] == "Revenue growth"]
    assert len(badge) == 1 and badge[0]["4_amount"] == "29%" and badge[0]["7_period"] == "Q1 FY26"
    assert badge[0]["2_region"] == "Group Revenue Contribution"
    assert any(r["2_region"] == "slide_title" and r["3_metric"] == "text" and r["4_amount"] == "Europe Market" for r in new_rows)
    # Output inside source is rejected
    with pytest.raises(ValueError):
        F.rebuild(src, src / "nested", pdf_dir=pdf_dir)
    assert "missing_pdf" not in summary
    # Output ending in .part is refused by name
    with pytest.raises(ValueError, match="partial"):
        F.rebuild(src, tmp_path / "bad.part", pdf_dir=pdf_dir)
    # Missing PDF leaves .part behind, does not create final out, and rerun refuses .part by name
    iso_src = tmp_path / "iso" / "src_capture"
    shutil.copytree(src, iso_src)
    missing_out = tmp_path / "iso" / "incomplete"
    with pytest.raises(FileNotFoundError):
        F.rebuild(iso_src, missing_out, pdf_dir=tmp_path / "empty_pdf")
    assert not missing_out.exists()
    assert (tmp_path / "iso" / "incomplete.part").is_dir()
    with pytest.raises(FileExistsError, match="partial"):
        F.rebuild(iso_src, missing_out, pdf_dir=pdf_dir)
    # .part folder refused as source too (direct and nested archive)
    with pytest.raises(ValueError, match="partial"):
        F.rebuild(tmp_path / "iso" / "incomplete.part", tmp_path / "iso" / "pub", pdf_dir=pdf_dir)
    with pytest.raises(ValueError, match="partial"):
        F.rebuild(tmp_path / "iso" / "incomplete.part" / "archive", tmp_path / "iso" / "pub2", pdf_dir=pdf_dir)
    # One documented retry step: remove .part and rerun rebuild cleanly
    shutil.rmtree(tmp_path / "iso" / "incomplete.part")
    retried = F.rebuild(iso_src, missing_out, pdf_dir=pdf_dir)
    assert retried["rebuilt"] == 1 and missing_out.is_dir() and not (tmp_path / "iso" / "incomplete.part").exists()


# ------------------------------------------------ the upload in pieces
class PieceMachine:
    """Appends as the machine's file service does: chunk 1 starts the file, any other is added to it."""

    def __init__(self, cut_at=()):
        self.file, self.calls, self.cut_at = b"", 0, set(cut_at)

    def request(self, method, path, json_data):
        self.calls += 1
        part = base64.b64decode(json_data["content"])
        self.file = part if json_data["chunk"] == 1 else self.file + part
        self.last = json_data["chunk"]
        if self.calls in self.cut_at:
            raise ConnectionError("cut after the piece was written")


@pytest.mark.parametrize("size", [0, 1, 9, 10, 11, 20, 95])
def test_a_bundle_goes_up_in_pieces_and_arrives_whole(size):
    data, m = bytes(range(size)), PieceMachine()
    put.put(m.request, data, "/content/in/0.tar", size=10)
    assert m.file == data and m.last == (-1 if size > 10 else 1)


def test_a_cut_piece_starts_the_file_again_and_is_never_doubled():
    data, m = bytes(range(95)), PieceMachine(cut_at=(3, 7))
    put.put(m.request, data, "/content/in/0.tar", size=10, wait=lambda s: None)
    assert m.file == data


def test_an_upload_that_is_always_cut_fails():
    m = PieceMachine(cut_at=range(99))
    with pytest.raises(ConnectionError):
        put.put(m.request, b"x" * 30, "/content/in/0.tar", size=10, wait=lambda s: None)
    assert m.calls == put.TRIES
