"""Feeds the presentation reader's waiting pages to our own two slide readers on a Colab T4 and appends their replies.

  python -I -B reality_engine/scripts/slide_feeder.py status --capture FOLDER
  python -I -B reality_engine/scripts/slide_feeder.py run --capture FOLDER [--settings slide_feeder.json]

``--capture`` is the folder whose ``image_reader.json`` names the queue and must list the model ``slide-paddle-gemma``.
All allocation, booking, sweeper check, machine timer, watch limits and stop are ``audio_colab``'s own code and allowance.
One lease at a time reads bundle after bundle (at most 200 pages each, rendered and held in memory) until 10 minutes before
its end or until no page is left; the next starts when the sweeper has closed the last. See docs/DECK_READER.md."""
from __future__ import annotations

import argparse
import io
import json
import math
import shutil
import subprocess
import sys
import tarfile
import time
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
if __package__ in (None, ""):                              # run as a script with -I: the repo is not on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.scripts import audio_colab as runner  # noqa: E402
from reality_engine.scripts import deck_two_lane as lanes  # noqa: E402
from reality_engine.scripts import slide_rows  # noqa: E402
from reality_engine.scripts import subq_deck_archive as s  # noqa: E402

HERE = Path(__file__).resolve().parent
MODEL = "slide-paddle-gemma"
SETTINGS = HERE / "slide_feeder.json"
MAX_BUNDLE = 200
MAX_LEASE_PAGES = 2000         # pages one lease may be given (1,000 an hour for a whole lease is under this)
AHEAD = 2                      # bundles that may wait on the machine behind the one being read
END_MARGIN_S = 600             # no page is started later than this before the lease ends
RATES = (100, 300, 600, 1000)  # pages an hour, for `estimate`
CHARGE_PER_H = 1.32            # T4 units an hour, measured 23 Dec 2026
FAILS = lanes.IMAGE_FAILURE_LIMIT  # the collector records a loss at this same limit
FAILURES_IN_A_ROW = 3
UPLOAD_S = 300                 # an upload holds up the watch (downloads, END, unit check) this long at most
MIN_FREE = 2 * 10**9           # bytes: below this no lease is taken
WAIT_S = 3 * 3600              # a stopped machine's lease stays open until the sweeper closes it, about 2 h after the start


def push(session: str, data: bytes, remote: str, timeout: float = 900) -> None:
    proc = subprocess.run([str(runner.TOOL_PYTHON), "-B", str(HERE / "slide_feeder_put.py"), session, remote], input=data,
                          capture_output=True, timeout=timeout, creationflags=runner.NO_WINDOW)
    if proc.returncode:
        raise runner.ColabError("bundle upload: " + runner.scrub(proc.stderr.decode("utf-8", "replace").strip()[-300:]))


def page_id(job: dict) -> str:
    return lanes.image_job_id(tuple(job[k] for k in lanes.PAGE_KEYS))


class Failures(dict):
    """id -> times failed, on disk as it happens, so a cut run does not forget."""

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        if path.exists():
            for raw in path.read_bytes().split(b"\n"):
                v = lanes._loads(raw) if raw.strip() else None
                if v and isinstance(v.get("id"), str):
                    dict.__setitem__(self, v["id"], self.get(v["id"], 0) + 1)
        self.why: dict[str, str] = {}
        self.on_fail = lambda i: None

    def __setitem__(self, i: str, reason: str) -> None:        # what audio_colab.watch calls for a failed/ file
        lanes.append_line(self.path, {"id": i, "reason": reason, "at": s.now()})
        self.why[i] = reason
        dict.__setitem__(self, i, self.get(i, 0) + 1)
        self.on_fail(i)


class Feed:
    """The queue, the saved part files and what ``audio_colab.lease``/``watch`` ask of a result store."""
    commit, engines, sources = "slide-feeder", ("slides",), {}

    def __init__(self, queue: lanes.FileQueue, work: Path, settings: dict, log=print):
        self.queue, self.parts, self.out, self.settings, self.log = queue, work, work / "_none", settings, log
        for d in ("parts", "meta", "failed", "_work"):
            (work / d).mkdir(parents=True, exist_ok=True)
        self.work = work / "_work"
        self.failures = Failures(work / "failures.jsonl")
        self.jobs: dict[str, dict] = {}
        self.bundle: bytes | None = None
        self.got: list[str] = []
        self.read = Counter()
        self.begin([], runner.LEASE_S)
        self.failures.on_fail = lambda i: self.where.pop(i, None)     # a failed page may go out again

    def begin(self, ids: list[str], lease_s: float) -> None:
        """What one lease may read, and where its bundles stand."""
        self.lease_ids, self.lease_s = ids, lease_s
        self.where: dict[str, int] = {}      # page sent and not yet read -> its bundle's number
        self.sent, self.upload_fails, self.ended = 0, 0, False

    # ------------------------------------------------ pages
    def refresh(self) -> list[str]:
        self.jobs = {page_id(j): j for j in self.queue.pending()}
        return list(self.jobs)

    def saved(self) -> list[str]:
        """Pages Paddle has read and no reply holds yet."""
        return [f.name.split(".")[0] for f in (self.parts / "parts").glob("*.paddle.json")]

    def part(self, i: str, kind: str) -> Path:
        return self.parts / "parts" / f"{i}.{kind}.json"

    def given_up(self) -> list[str]:
        return [i for i in self.jobs if self.failures.get(i, 0) >= FAILS]

    def take(self) -> list[str]:
        """Pages of the next bundle; those Paddle has read already go first."""
        todo = [i for i in self.jobs if self.failures.get(i, 0) < FAILS]
        # one document after another: its PDF is fetched from Drive once a bundle
        todo.sort(key=lambda i: (not self.part(i, "paddle").exists(), self.jobs[i]["doc_sha256"]))
        return todo

    def _read_part(self, i: str, kind: str) -> dict | None:
        """Read a saved part file, moving a truncated or unreadable one aside to ``.bad``."""
        path = self.part(i, kind)
        if not path.exists():
            return None
        doc = runner.read_json(path)
        valid = isinstance(doc, dict) and (isinstance(doc.get("blocks"), list) if kind == "paddle"
                                           else isinstance(doc.get("compact"), str))
        if not valid:
            self.quarantine(path)
            return None
        return doc

    def pack(self, todo: list[str]) -> list[str]:
        """Renders into an in-memory tar. A page that cannot be drawn counts as failed."""
        limit = bundle_size(self.settings)
        out, got, pdf = io.BytesIO(), [], (None, None)

        with tarfile.open(fileobj=out, mode="w") as tar:
            def add(name: str, data: bytes) -> None:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

            for i in todo:
                if len(got) >= limit:
                    break
                job = self.jobs[i]
                try:
                    if pdf[0] != job["doc_sha256"]:
                        pdf = (job["doc_sha256"], pdf_bytes(job))
                    add(f"png/{i}.png", lanes.job_picture(job, pdf[1]))
                    p_path = self.part(i, "paddle")
                    if self._read_part(i, "paddle") is not None:    # read before a cut: the machine does not read it again
                        add(f"saved/{i}.paddle.json", p_path.read_bytes())
                    got.append(i)
                except Exception as err:
                    self.failures[i] = f"picture: {type(err).__name__}: {str(err)[:150]}"
            add("pages.json", json.dumps([{"id": i, "page": self.jobs[i]["page"]} for i in got]).encode())
            add("settings.json", json.dumps(self.settings).encode())
            add("slide_rows.py", (HERE / "slide_rows.py").read_bytes())
        self.bundle, self.got = out.getvalue(), got
        return got

    # ------------------------------------------------ what audio_colab calls
    def active_lease(self) -> dict:
        return max((x for x in runner.open_leases() if not x["abandoned"]), key=lambda x: x["start"])

    def usable(self, job: dict) -> list[Path]:
        if self.bundle is not None:                        # first call of a lease: the machine is armed, nothing started
            try:
                self.send(self.active_lease()["name"])
            except (runner.ColabError, subprocess.TimeoutExpired, OSError) as err:     # tick() sends it
                self.upload_failed(err)
        return []

    def upload_failed(self, err: Exception) -> None:
        self.upload_fails += 1
        self.bundle = None
        self.log(f"upload failed ({self.upload_fails} in a row): {str(err)[-200:]}")

    def stop_in(self) -> float:
        """Seconds the machine may still start pages."""
        start = self.active_lease()["start"]
        return start + self.lease_s - min(END_MARGIN_S, self.lease_s * 0.4) - time.time()

    def send(self, session: str) -> None:
        """The packed bundle, then the note that says it is whole: the machine reads no bundle without its note."""
        data, self.bundle = self.bundle, None
        left, to = max(self.stop_in(), 0.0), f"{runner.REMOTE}/in/{self.sent}"
        limit = min(UPLOAD_S, max(120.0, left))
        push(session, data, to + ".tar", limit)
        push(session, json.dumps({"sha256": s.sha(data), "stop_in_s": max(self.stop_in(), 0.0)}).encode(), to + ".ok", limit)
        self.where.update(dict.fromkeys(self.got, self.sent))
        self.sent += 1

    def tick(self, session: str) -> None:
        """Called by ``audio_colab.watch`` after each poll of a running machine: send the next bundle, or say there is none.
        A failed upload is tried again at the next poll, three in a row at most; it never ends the lease."""
        todo = [i for i in self.take() if i in self.lease_ids and i not in self.where]
        try:
            if todo and self.upload_fails < FAILURES_IN_A_ROW and self.stop_in() > 0:
                if len(set(self.where.values())) <= AHEAD and self.pack(todo):
                    self.send(session)
                    self.upload_fails = 0
            elif not self.where and not self.ended:      # nothing left to send or to wait for: the machine stops now
                push(session, b"end", f"{runner.REMOTE}/in/END", 120)
                self.ended = True
        except (runner.ColabError, subprocess.TimeoutExpired, OSError) as err:
            self.upload_failed(err)

    def quarantine(self, path: Path) -> None:
        path.replace(path.with_suffix(".bad"))

    def assemble(self, job: dict) -> bool:
        """Appends the page's reply once its readings are all here; the part files then go."""
        i = job["id"]
        page = self.jobs.get(i)
        paddle = self._read_part(i, "paddle")
        if not page or not paddle:
            return False
        g_existed = self.part(i, "gemma").exists()
        gemma = self._read_part(i, "gemma")
        if g_existed and gemma is None:
            self.failures[i] = "gemma part holds no reply"
            return False
        if paddle.get("needs_gemma") and not gemma:
            return False
        key = tuple(page[k] for k in lanes.PAGE_KEYS)
        with self.queue.lock:
            if self.queue._answer(page["queue_file"], key) is None:
                self.append(page, paddle, gemma)
        self.part(i, "paddle").unlink(missing_ok=True)
        self.part(i, "gemma").unlink(missing_ok=True)
        del self.jobs[i]
        self.where.pop(i, None)
        return True

    def append(self, page: dict, paddle: dict, gemma: dict | None) -> None:
        n = page["page"]
        g_text = gemma["compact"] if gemma else ""
        read, bad = slide_rows.expand(g_text, n) if gemma else (None, [])
        rows, dropped = slide_rows.combine(slide_rows.paddle_page(paddle["blocks"], n), read,
                                           gemma_text=g_text, paddle_blocks=paddle["blocks"])
        seconds = float(paddle.get("seconds") or 0) if not gemma else float(gemma.get("seconds") or 0)
        at = s.now()
        reply = {"paddle": paddle["blocks"], "gemma": gemma["compact"] if gemma else None,
                 "gemma_asked_for": paddle.get("needs_gemma") or None, "gemma_bad_lines": bad,
                 "paddle_chart_rows_not_served": dropped,
                 "gemma_prompt_sha": s.sha(f"{slide_rows.GEMMA_SYSTEM}\n{slide_rows.GEMMA_PROMPT}".encode()) if gemma else None,
                 "models": {k: [f["sha256"] for f in (*v["files"], *filter(None, [v.get("draft")]))] for k, v in self.settings["models"].items() if k == "paddle" or gemma}}
        lanes.append_line(self.queue.replies / page["queue_file"], {
            **{k: page[k] for k in lanes.PAGE_KEYS}, "model": MODEL, "finish": "stop", "reply": reply,
            "text": json.dumps(rows, ensure_ascii=False), "seconds": max(seconds, 0.0), "requested_at": at, "completed_at": at,
            "usage": {"completion_tokens": gemma.get("completion_tokens")} if gemma else None})
        self.read["pages"] += 1
        self.read["gemma"] += bool(gemma)

    def adopt(self) -> None:
        """Parts saved before a cut: append what is complete, set aside unreadable ones, drop what is answered."""
        self.refresh()
        for f in list((self.parts / "parts").glob("*.json")):
            parts = f.name.split(".")
            if len(parts) == 3 and parts[1] in ("paddle", "gemma"):
                self._read_part(parts[0], parts[1])
        for i in self.saved():
            self.assemble({"id": i})
        for f in (self.parts / "parts").glob("*.json"):
            if f.name.split(".")[0] not in self.jobs:
                f.unlink()


def bundle_size(settings: dict) -> int:
    """Pages a bundle. When the two models cannot stay loaded together, each bundle costs one swap (``swap_s``), so the bundle
    is made large enough for swapping to stay under 10% of the time, as far as the 200-page cap allows."""
    n = settings["bundle_pages"]
    if not settings.get("models_together"):
        n = max(n, math.ceil(9 * settings["swap_s"] * settings["pages_per_hour"] / 3600))
    return min(n, MAX_BUNDLE)


def estimate(settings: dict, lease_s: float = runner.LEASE_S) -> list[dict]:
    """Pages a lease and units per 1,000 pages at each reading speed (speed with the model loaded, unmeasured so far)."""
    reading = lease_s - END_MARGIN_S - settings["setup_s"]
    charged = CHARGE_PER_H * (lease_s - END_MARGIN_S) / 3600
    out = []
    for rate in RATES:
        swap, n = 0.0, bundle_size(settings | {"pages_per_hour": rate})
        if not settings.get("models_together"):
            swap = settings["swap_s"] / n
        pages = reading / (3600 / rate + swap)
        out.append({"pages_per_hour": rate, "bundle": n, "swap_share": swap / (3600 / rate + swap), "pages_per_lease": int(pages),
                    "booked_per_1000": round(runner.BOOKING * 1000 / pages, 2), "charged_per_1000": round(charged * 1000 / pages, 2)})
    return out


def pdf_bytes(job: dict) -> bytes:
    try:
        return Path(job["path"]).read_bytes()
    except (FileNotFoundError, TypeError):
        if not job.get("drive"):
            raise
        return lanes._from_drive(job)


def shim(folder: Path) -> Path:
    """``audio_colab.lease`` uploads its own file names from ``HERE``: ours under those names."""
    folder.mkdir(exist_ok=True)
    shutil.copyfile(runner.HERE / "audio_colab_guard.py", folder / "audio_colab_guard.py")
    shutil.copyfile(HERE / "slide_feeder_worker.py", folder / "audio_colab_worker.py")
    (folder / "audio_colab_check.py").write_text("# not used by the slide feeder\n")
    return folder


def one_lease(feed: Feed, todo: list[str], lease_s: float, poll_s: float) -> str | None:
    """-> why nothing was leased, or None after a lease (however it ended)."""
    with runner.controller_lock():
        if runner.blocking_leases():
            return "a lease is open (another run); it releases after proven stop, or the sweeper closes it after its hard end plus 30 minutes"
        if why := runner.cannot_start():
            return why
        runner.write_atomic(runner.state_dir() / "batch.json", "[]")     # no audio batch is running under our lock
        feed.begin(todo[:MAX_LEASE_PAGES], lease_s)
        got = feed.pack(feed.lease_ids)
        if not got:
            return None
        keep, runner.HERE = runner.HERE, shim(feed.work / "shim")
        try:
            listed = [{"id": i} for i in feed.lease_ids if i in feed.jobs]
            why = runner.lease(listed, feed, feed.work, lease_s=lease_s, floor=runner.UNIT_FLOOR,
                               poll_s=poll_s, stall_s=runner.STALL_S, log=feed.log)
            feed.log(f"lease with {feed.sent} bundles ended: {why}")
        except runner.ColabError as err:
            feed.log(f"lease failed: {str(err)[-300:]}")
        finally:
            runner.HERE = keep
            feed.bundle = None
    return None


def await_lease(log, wait_s: float) -> str | None:
    """audio_colab allows the next request only when every open lease is proven stopped or closed by the sweeper. -> why not to go on."""
    end, said = time.time() + wait_s, False
    while True:
        if why := runner.used_up(runner.allowance()):      # no reason to wait for a request that cannot be made
            return why
        if not runner.blocking_leases():
            return None
        if time.time() >= end:
            return f"a lease is still open after {wait_s / 3600:g} h; see the sweeper's log"
        if not said:
            log("waiting for the last lease to be proven stopped or closed by the sweeper")
            said = True
        time.sleep(60)


def booked() -> float:
    v = runner.read_json(runner.state_dir() / "allowance.json") or {}
    return float(v.get("booked") or 0)


def run(feed: Feed, *, lease_s: float = runner.LEASE_S, poll_s: float = 45, wait_s: float = WAIT_S) -> dict:
    began, units, row, leases = time.time(), booked(), 0, 0
    try:
        while True:
            feed.adopt()
            todo = feed.take()
            if not todo:
                why = "queue empty"
                break
            if shutil.disk_usage(feed.parts).free < MIN_FREE:
                why = "less than 2 GB free where the replies go"
                break
            before = feed.read["pages"], len(feed.saved()), booked()
            try:
                stop = await_lease(feed.log, wait_s) or one_lease(feed, todo, lease_s, poll_s)
            except (runner.Abort, runner.Busy) as err:
                stop = f"stopped by a guard: {err}"
            if stop:
                why = stop
                feed.adopt()
                break
            feed.adopt()
            leases += booked() > before[2]
            row = 0 if feed.read["pages"] > before[0] or len(feed.saved()) > before[1] else row + 1
            if row >= FAILURES_IN_A_ROW:
                why = f"{row} failures in a row"
                break
    finally:
        feed.refresh()                                     # what is left, for the summary
    return {"stopped": why, "pages": feed.read["pages"], "with_gemma": feed.read["gemma"], "leases": leases,
            "minutes": round((time.time() - began) / 60, 1), "units_booked": round(booked() - units, 3),
            "waiting": len(feed.jobs), "failed_twice": {i: feed.failures.why.get(i, "earlier run") + f" [{feed.jobs[i]['queue_file']} p{feed.jobs[i]['page']}]"
                                                        for i in feed.given_up()}}


def open_feed(capture: Path, settings: Path, log=print) -> Feed:
    c = s.image_config(capture)
    if not c or MODEL not in c["models"]:
        raise SystemExit(f"image_reader.json of {capture} must name the queue and list the model {MODEL}")
    cfg = json.loads(settings.read_text(encoding="utf-8"))
    return Feed(lanes.FileQueue(c["queue"], c["models"]), Path(c["queue"]) / "feeder", cfg, log)


def held(settings: dict, waiting: int) -> str | None:
    """Bulk reading of presentations waits for the answer-quality gate (Owner, 25 Dec 2026; docs/DECK_READER.md): until
    ``release_gate`` names the passed report, only a queue of at most ``pilot_pages`` pages may run."""
    report, most = settings.get("release_gate") or "", settings.get("pilot_pages", 0)
    if report and Path(report).is_file() and Path(report).read_text(encoding="utf-8").splitlines()[:1] == ["PASSED"]:
        return None
    return None if waiting <= most else f"{waiting} pages waiting, but only pilots up to {most} pages may run before the release gate has passed"


def _pdf_map(pdf_dir: Path | None, manifest: Path | None, src_arc: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if manifest and manifest.exists():
        for item in json.loads(manifest.read_text(encoding="utf-8")):
            sha, p = item.get("sha256"), item.get("local_pdf")
            if sha and p and Path(p).is_file():
                out[sha] = Path(p)
    roots = [d for d in (pdf_dir, src_arc.parent.parent / "pdf" if src_arc.name == "archive" else None) if d and d.is_dir()]
    for root in roots:
        for f in root.glob("*.pdf"):
            out.setdefault(f.stem, f)
    return out


def rebuild(src: Path, out: Path, *, pdf_dir: Path | None = None, manifest: Path | None = None) -> dict:
    """Rebuild saved slide-paddle-gemma archive records using today's ``slide_rows`` into ``<out>.part``, then rename."""
    src_r, out_r = src.resolve(), out.resolve()
    if any(p.name.endswith(".part") for p in (src_r, *src_r.parents)):
        raise ValueError(f"refusing partial rebuild source folder: {src_r}")
    if any(p.name.endswith(".part") for p in (out_r, *out_r.parents)):
        raise ValueError(f"refusing partial rebuild output folder: {out_r}")
    part_r = out_r.with_name(f"{out_r.name}.part")
    if out_r == src_r or src_r in out_r.parents or part_r == src_r or src_r in part_r.parents:
        raise ValueError("rebuild output folder must be outside the source folder")
    if part_r.exists():
        raise FileExistsError(f"partial rebuild folder exists (remove it before retrying): {part_r}")
    if (src_r / "archive").is_dir():
        src_arc, part_arc_dir = src_r / "archive", part_r / "archive"
    else:
        src_arc, part_arc_dir = src_r, part_r
    if out_r.exists() and any(out_r.iterdir()):
        raise ValueError(f"rebuild output folder is not empty: {out_r}")
    part_arc_dir.mkdir(parents=True, exist_ok=True)
    if (src_arc / "documents").is_dir():
        shutil.copytree(src_arc / "documents", part_arc_dir / "documents", dirs_exist_ok=True)
    pdfs = _pdf_map(pdf_dir, manifest, src_arc)
    pdf_cache: dict[str, bytes] = {}
    arc = s.Archive(part_arc_dir)
    stats = Counter()
    unquarantined: list[str] = []
    newly_quarantined: list[str] = []
    for folder in ("valid", "quarantine"):
        d = src_arc / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.gz")):
            for rec in s.records(f):
                stats["records"] += 1
                old_kind = rec.get("kind") or folder
                stats[f"{old_kind}_before"] += 1
                rr = rec.get("raw_reply")
                if isinstance(rr, str):
                    try:
                        rr = json.loads(rr)
                    except ValueError:
                        rr = None
                if not (isinstance(rr, dict) and isinstance(rr.get("paddle"), list)):
                    arc.add(old_kind, rec)
                    stats["copied"] += 1
                    stats[f"{old_kind}_after"] += 1
                    continue
                doc_sha = rec["doc"]["sha256"]
                page_no = int(rec["pages"]["first"])
                if doc_sha not in pdfs:
                    raise FileNotFoundError(f"no PDF found for {doc_sha} (pass --pdf-dir or --manifest)")
                if doc_sha not in pdf_cache:
                    pdf_cache = {doc_sha: pdfs[doc_sha].read_bytes()}
                page_info = s.render(pdf_cache[doc_sha], page_no, page_no)[0]
                g_text = rr.get("gemma")
                read, bad = slide_rows.expand(g_text, page_no) if isinstance(g_text, str) else (None, [])
                rows_num, dropped = slide_rows.combine(
                    slide_rows.paddle_page(rr["paddle"], page_no),
                    read,
                    gemma_text=g_text if isinstance(g_text, str) else "",
                    paddle_blocks=rr["paddle"],
                )
                rows = [[r.get(k) for k in lanes.KEYS] if isinstance(r, dict) and set(r) <= set(lanes.KEYS) else r for r in rows_num]
                v6 = json.dumps([dict(zip(s.FIELDS, r)) if isinstance(r, list) else r for r in rows], ensure_ascii=False)
                val = s.validate(rows, [page_info])
                ev = json.loads(rec["raw_final_event"]) if rec.get("raw_final_event") else {"type": "response.completed", "response": {}}
                resp = ev.get("response") or {}
                if resp.get("status") != "completed":
                    val["problems"].insert(0, "incomplete_reply")
                new_ev = {
                    **ev,
                    "response": {
                        **resp,
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": v6}]}],
                    },
                }
                new_kind = "valid" if not val["problems"] else "quarantine"
                new_rr = {**rr, "gemma_bad_lines": bad, "paddle_chart_rows_not_served": dropped}
                new_rec = {
                    **rec,
                    "kind": new_kind,
                    "checks": val,
                    "raw_final_event": json.dumps(new_ev, ensure_ascii=False),
                    "raw_reply": new_rr,
                    "reply_sha256": s.sha(v6.encode()),
                }
                arc.add(new_kind, new_rec)
                stats["rebuilt"] += 1
                stats[f"{new_kind}_after"] += 1
                if old_kind == "quarantine" and new_kind == "valid":
                    unquarantined.append(f"{doc_sha[:8]}:p{page_no}")
                elif old_kind == "valid" and new_kind == "quarantine":
                    newly_quarantined.append(f"{doc_sha[:8]}:p{page_no}")
    if out_r.exists():
        out_r.rmdir()
    part_r.rename(out_r)
    return {
        **dict(stats),
        "unquarantined": unquarantined,
        "newly_quarantined": newly_quarantined,
    }


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser()
    a.add_argument("stage", choices=["status", "run", "estimate", "rebuild"])
    a.add_argument("--capture", type=Path, help="needed for status and run")
    a.add_argument("--settings", type=Path, default=SETTINGS)
    a.add_argument("--src", type=Path, help="source capture or archive folder (rebuild)")
    a.add_argument("--out", type=Path, help="new output folder (rebuild)")
    a.add_argument("--pdf-dir", type=Path, help="folder with <sha256>.pdf files (rebuild)")
    a.add_argument("--manifest", type=Path, help="pdf_manifest.json with sha256/local_pdf entries (rebuild)")
    args = a.parse_args(argv)
    if args.stage == "rebuild":
        if not args.src or not args.out:
            a.error("--src and --out are needed for rebuild")
        print(json.dumps(rebuild(args.src, args.out, pdf_dir=args.pdf_dir, manifest=args.manifest)))
        return 0
    if args.stage == "estimate":
        cfg = json.loads(args.settings.read_text(encoding="utf-8"))
        print(f"lease {runner.LEASE_S / 60:.0f} min, setup {cfg['setup_s'] / 60:.0f} min (assumed), stop {END_MARGIN_S / 60:.0f} "
              f"min early; models {'together' if cfg.get('models_together') else 'swapped, %s s a bundle (assumed)' % cfg['swap_s']}")
        print(f"{'pages/h':>8} {'bundle':>6} {'swap':>5} {'pages/lease':>11} {'units booked/1000':>18} {'units charged/1000':>19}")
        for r in estimate(cfg):
            print(f"{r['pages_per_hour']:>8} {r['bundle']:>6} {r['swap_share']:>5.0%} {r['pages_per_lease']:>11} "
                  f"{r['booked_per_1000']:>18} {r['charged_per_1000']:>19}")
        return 0
    if not args.capture:
        a.error("--capture is needed")
    feed = open_feed(args.capture, args.settings)
    if args.stage == "status":
        feed.refresh()
        print(f"{len(feed.jobs)} pages waiting, {len(feed.given_up())} of them failed {FAILS} times")
        return 0
    feed.refresh()
    if why := held(feed.settings, len(feed.jobs)):
        print(f"held: {why}")
        return 3
    if not feed.settings.get("filled_from_speed_trial"):
        print("settings are provisional: not yet filled from the speed trial")
    out = run(feed)
    bad = out.pop("failed_twice")
    print(json.dumps(out))
    for i, why in bad.items():
        print(f"not read, failed twice: {why}")
    return 0 if out["stopped"] == "queue empty" and not bad else 2


if __name__ == "__main__":
    sys.exit(main())
