"""Call recordings to text on this PC's own graphics card (transcribe.cpp, Vulkan). No Colab, no key.

  python -m reality_engine.scripts.audio_local run --queue Q.jsonl [...] --out DIR --models DIR --lib DLL
  python -m reality_engine.scripts.audio_local status --out DIR

Reads the Colab queue.jsonl and writes the same sealed `<id>.json` results, so
`audio_colab_text merge --second whisper,ultra` and `audio_colab_store` work unchanged.
One result per finished call, written under a temporary name and renamed: a call with a
sound result is never heard again, one cut off by a power cut is heard again from the start.
See docs/CALLS_AUDIO.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from reality_engine.scripts import audio_colab as colab_side
from reality_engine.scripts.audio_colab import FRONT, same_recording, sound, source_of
from reality_engine.scripts.audio_colab_check import (AUDIO_NOTE, BINDING, MODELS, flaw, problems, read_json, scrub,
                                                      seal, write_atomic)
from reality_engine.scripts.audio_colab_worker import RATE, cut_points

# engine: (GGUF repository, revision, file, SHA-256) -- conversions of the makers' own weights
GGUF = {
    "cohere": ("handy-computer/cohere-transcribe-2.0-gguf", "c5ee570b152bafdede71a08da15a10526d889209",
               "cohere-transcribe-2.0-F16.gguf", "f5a2c13d6c99ec4f86a9107c997b776bb025c934f4b517985b409b26e8bee3f2"),
    "whisper": ("handy-computer/whisper-large-v3-gguf", "274ad1d1cf680b7ee53cc70f78461394cd3a344b",
                "whisper-large-v3-F16.gguf", "e633ab1d74b0e98f4f57daedaee34291297dbbf01389bda3d890766600c1c584"),
    "ultra": ("handy-computer/parakeet-ultra-gguf", "a1539be1b849ea7463b88343e5277b373d0c4ea9",
              "parakeet-ultra-F16.gguf", "cd97f94fa50a034a9019a47e2ed7a2de3963eed8316d1df4de9efdccca6fe78d"),
    "nemotron": ("handy-computer/Nemotron-3-Diarization-gguf", "dfb4385f5adcd8a108821404b787dbf3835b4590",
                 "Nemotron-3-Diarization-F16-checkpoint-stream.gguf",
                 "0d960a3cbb5ba9381e54f3582c383ceb4a4e281b4302492b23a4000c730817fc"),
}
# The published speaker GGUF streams with the model card's 30 s preset. The Colab worker runs NeMo's diarize(),
# which uses the values stored in NVIDIA's checkpoint: wrong speaker names were 24/154 with the preset and
# 13/151 with these (Colab 10/157), on the five tuning calls.
SOURCE = ("Nemotron-3-Diarization-F16.gguf", "8d697d9e3762d53d53ae999f30bf1f3dffc2e8df741d4086cfd9190576af84a2")
STREAM = {"spkcache_len": 264, "fifo_len": 0, "chunk_len": 264, "chunk_right_context": 0, "spkcache_update_period": 264}
ENGINES = tuple(GGUF)  # cohere is the main text, nemotron the voices
MIN_FREE_RAM = 3e9
MIN_FREE_DISK = 2e9
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HERE = Path(__file__).resolve().parent


class Stop(Exception):
    """The run cannot go on; no call is blamed."""


class BadRecording(ValueError):
    """The recording itself is at fault: gone, unreadable, too short, cut off or not the queued one."""


class BadOutput(RuntimeError):
    """An engine's text failed the checks: heard again later."""


# ---------------------------------------------------------------- engines
class Engines:
    """All four models loaded once on the Vulkan card. Tests pass a fake with the same `hear` and `info`."""

    def __init__(self, models: Path, lib: Path, names: tuple = ENGINES):
        os.environ["TRANSCRIBE_LIBRARY"] = str(lib)
        sys.path.insert(0, str(lib_bindings(lib)))
        import transcribe_cpp as tc
        self.tc = tc
        tc.set_log_callback(lambda level, msg: level in (2, 3) and print(msg.rstrip(), file=sys.stderr))
        device = next((d for d in tc.backends() if d.kind == "vulkan" and d.device_type == "gpu"), None)
        if device is None:
            raise Stop("no Vulkan card found")
        self.info, self.sessions = {}, {}
        if "nemotron" in names:
            checkpoint_stream(models)
        for name in names:
            repo, revision, filename, sha = GGUF[name]
            path = models / filename
            if file_sha(path) != sha:
                raise Stop(f"{filename} is not the recorded file")
            model = tc.Model(str(path), device=device)
            self.sessions[name] = model.diarize_session() if name == "nemotron" else model.session()
            self.info[name] = {"model": repo, "revision": revision,
                               "versions": {"transcribe_cpp": tc.__version__, "file": filename, "sha256": sha,
                                            "device": device.description}}

    def _run(self, session, piece, **options):
        """A piece that loops to its token cap keeps what was heard, as the Colab worker's cap does."""
        try:
            return session.run(piece, **options)
        except self.tc.TranscribeError as err:
            partial = getattr(err, "partial_result", None)
            if partial is None:
                raise
            print(f"cut piece: {type(err).__name__}", file=sys.stderr)
            return partial

    def hear(self, name: str, audio, chunks: list) -> list:
        """Engine items as the Colab worker writes them: [word, start, end] or [start, end, voice]."""
        session = self.sessions[name]
        if name == "nemotron":
            turns = session.run(audio)
            return sorted([round(t.t0_ms / 1000, 3), round(t.t1_ms / 1000, 3), f"speaker_{t.speaker_id - 1}"]
                          for t in turns)
        words = []
        for a, b in chunks:
            piece = audio[int(a * RATE):int(b * RATE)]
            if name == "whisper":  # segment times only: each word carries the bounds of its segment
                result = self._run(session, piece, language="en", timestamps="segment",
                                   family=self.tc.WhisperRunOptions(condition_on_prev_tokens=False))
                words += [[w, *span(a, b, s.t0_ms, s.t1_ms)] for s in result.segments for w in s.text.split()]
            elif name == "cohere":
                result = self._run(session, piece, language="en", timestamps="word")
                words += [[w.text.strip(), *span(a, b, w.t0_ms, w.t1_ms)] for w in result.words]
            else:
                result = self._run(session, piece, timestamps="token")
                words += [[w, *span(a, b, s, e)] for w, s, e in token_words(result.text, result.tokens)]
        return words


def span(a: float, b: float, t0_ms: int, t1_ms: int) -> tuple[float, float]:
    start = min(a + max(0, t0_ms) / 1000, b)
    return round(start, 2), round(max(start, min(a + t1_ms / 1000, b)), 2)


def token_words(text: str, tokens: list) -> list:
    """Words of `text` with the times (ms) of the tokens that spell them."""
    words, at = [], 0
    for word in text.split():
        got, start, end = "", None, None
        while len(got) < len(word) and at < len(tokens):
            piece = tokens[at].text.replace("\u2581", "").strip()
            if piece:
                start = tokens[at].t0_ms if start is None else start
                end = tokens[at].t1_ms
                got += piece
            at += 1
        words.append([word, start or 0, end or 0])
    return words


def lib_bindings(lib: Path) -> Path:
    """The Python binding that belongs to the built library: <root>/src/transcribe.cpp beside <root>/build."""
    for parent in lib.resolve().parents:
        found = parent / "src" / "transcribe.cpp" / "bindings" / "python" / "src"
        if found.is_dir():
            return found
    raise Stop("Python binding not found beside the library")


def file_sha(path: Path) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as err:
        raise Stop(f"cannot read {path.name}") from err


def checkpoint_stream(models: Path) -> None:
    """Make the speaker file above from the published one: the same weights, five stored numbers changed."""
    import shutil

    from gguf import GGUFReader
    target = models / GGUF["nemotron"][2]
    if target.exists():
        return
    if file_sha(models / SOURCE[0]) != SOURCE[1]:
        raise Stop(f"{SOURCE[0]} is not the recorded file")
    temp = target.with_suffix(".tmp")
    shutil.copyfile(models / SOURCE[0], temp)
    reader = GGUFReader(str(temp), "r+")
    for name, value in STREAM.items():
        field = reader.fields["stt.nemotron3_diar.stream." + name]
        field.parts[field.data[0]][0] = value
    reader.data._mmap.flush()
    del reader, field
    os.replace(temp, target)


# ---------------------------------------------------------------- audio
def decode(path: Path):
    """16 kHz mono float32, and the length the file states."""
    import numpy as np
    pcm = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True, timeout=1800, creationflags=NO_WINDOW)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=300, creationflags=NO_WINDOW)
    if pcm.returncode or probe.returncode:
        said = (pcm.stderr or b"").decode("utf-8", "replace").lower()
        if any(x in said for x in ("invalid data", "moov atom not found", "does not contain any stream", "no such file")):
            raise BadRecording("decode failed: not a readable recording")
        raise OSError("decode failed")  # memory or the program, not proven to be the recording
    return np.frombuffer(pcm.stdout, dtype=np.float32), float(probe.stdout.strip())


def obtain(job: dict, work: Path) -> Path:
    """The queued file, else a download with certificates checked. Errors never carry the address."""
    if job.get("file"):
        return Path(job["file"])
    target = work / (job["id"] + ".src")
    got = subprocess.run(["curl", "-sSfL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "600",
                          "--max-filesize", "400000000", "-A", "Mozilla/5.0", "-o", str(target), "-w", "%{http_code}",
                          "--", job["url"]],
                         capture_output=True, timeout=660, creationflags=NO_WINDOW)
    if got.returncode:
        target.unlink(missing_ok=True)
        page = got.stdout.decode("ascii", "replace")[-3:]
        reason = f"fetch: curl exit {got.returncode}, HTTP {page}"
        if page in ("404", "410") or got.returncode == 63:  # gone, or over the size limit
            raise BadRecording(reason)
        raise OSError(reason)
    return target


# ---------------------------------------------------------------- run
def load_jobs(queues: list[Path]) -> tuple[list[dict], dict]:
    """The queue lines as the Colab runner reads them, so both cards count the same rows."""
    jobs, bad = [], {}
    for queue in queues:
        good, refused = colab_side.load_queue(queue)
        jobs += good
        bad |= {f"{queue.name} {line}": why for line, why in refused}
    return jobs, bad


def code_commit() -> str:
    def git(*args):
        return subprocess.run(["git", "-C", str(HERE), *args], capture_output=True, text=True,
                              creationflags=NO_WINDOW).stdout.strip()
    made_by = ("audio_local.py", "audio_colab_check.py", "audio_colab_worker.py")
    head = git("log", "-1", "--format=%H", "--", *made_by)
    if not head:
        raise Stop("cannot read the code commit")
    return head + ("-dirty" if git("status", "--porcelain", "--", *made_by) else "")


def transcribe(job: dict, engines, out: Path, commit: str, names: tuple) -> dict:
    """One call to its sealed result (not yet written)."""
    source = obtain(job, out / "_work")
    try:
        sha = file_sha(source)
        if job.get("sha256") and sha != job["sha256"]:
            raise BadRecording("recording differs from the hash in the queue")
        audio, stated = decode(source)
        seconds = len(audio) / RATE
        if seconds < 60:
            raise BadRecording(f"only {seconds:.0f} s of audio")
        if abs(seconds - stated) > 0.02 * stated + 5:
            raise BadRecording(f"truncated: {seconds:.0f} s decoded of {stated:.0f} s stated")
        chunks = cut_points(audio)
        heard, spent = {}, {}
        for name in names:
            start = time.time()
            heard[name] = engines.hear(name, audio, chunks)
            spent[name] = round(time.time() - start, 1)
        bound = {"id": job["id"], "isin": job["isin"], "call_date": job["call_date"], "sha256": sha,
                 "code_commit": commit}
        doc = {**{k: bound[k] for k in BINDING}, "search_only": True, "sure": False, "audio_note": AUDIO_NOTE,
               "call_date_note": job.get("call_date_note"), "filed_at": job.get("filed_at"),
               "company": job.get("company"), "source": source_of(job), "duration_s": seconds, "chunks": chunks,
               "sent_s": sum(b - a for a, b in chunks), "drive_copy": None,
               "models": {e: engines.info[e] for e in names}, "engines": heard, "seconds": spent}
        if job.get("file"):
            doc["recording_file"] = str(Path(job["file"]).resolve())
        doc["seal"] = seal(doc)
        # the same checks as a Colab result; the model entries here name the GGUF files, pinned at load
        wrong = [p for p in problems(doc, job, names, commit)
                 if not any(p == f"{e} model entry is not the pinned one" for e in names if e in MODELS)]
        if wrong:
            raise BadOutput("check: " + "; ".join(wrong))
        return doc
    finally:
        if not job.get("file"):
            source.unlink(missing_ok=True)


class Lock:
    """One runner per result folder. The system drops the lock when the process or the PC stops."""

    def __init__(self, path: Path):
        self.path, self.handle = path, None

    def acquire(self) -> bool:
        self.handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            self.handle = None
            return False
        return True

    def release(self) -> None:
        if self.handle:
            self.handle.close()
            self.handle = None


def check_room(out: Path, waits: int = 30) -> None:
    """Other work on this PC may hold the RAM for a while: wait up to half an hour for it."""
    import shutil

    import psutil
    for _ in range(waits):
        if psutil.virtual_memory().available >= MIN_FREE_RAM:
            break
        time.sleep(60)
    else:
        raise Stop("under 3 GB of RAM free")
    if shutil.disk_usage(out).free < MIN_FREE_DISK:
        raise Stop("under 2 GB free for results")


def run(queues: list[Path], out: Path, load, limit: int = 0, done_in: list[Path] = (), room=check_room,
        names: tuple = ENGINES, log=print, route=lambda: "", may=lambda: True, sleep=time.sleep) -> dict:
    """Hear the list from its end. `load()` builds the engines, once and only if there is something to hear.

    The first FRONT unfinished rows are Colab's: one of them is heard only while this process holds the
    controller lock (so no batch can be picked), with no lease open and `may()` or `route()` allowing it.
    `route()` waits for this card's turn before each call."""
    for folder in ("_run", "_work", "_quarantine"):
        (out / folder).mkdir(parents=True, exist_ok=True)
    lock = Lock(out / "_run" / "lock")
    if not lock.acquire():
        raise Stop("another runner holds this folder")
    try:
        for stale in (out / "_work").iterdir():  # a download cut off by a power cut
            stale.unlink()
        jobs, bad = load_jobs(queues)
        for folder in [out, *done_in]:
            colab_side.note_dir(folder)
        table = read_json(out / "_run" / "failed.json") or {}
        source = {j["id"]: source_of(j) for j in jobs}
        table = {k: v for k, v in table.items() if k not in source or v.get("source") == source[k]}
        write_atomic(out / "_run" / "rejected.json", json.dumps(bad, indent=1))
        pause = out / "_run" / "pause.json"
        if why := colab_side.paused(pause):
            log(why)
            return {"queued": len(jobs), "made": 0, "errors": 0, "refused": len(bad)}
        engines, commit = None, code_commit()
        count = dict.fromkeys(("made", "errors", "heard", "broken"), 0)
        pending, tried = {}, set()  # failures not yet known to be the call's own; calls tried in this run
        own = out / "_run" / "failed.json"  # this card's waits; Colab's keep a call from Colab only
        first = len(colab_side.unfinished(jobs, own))

        def progress(current) -> None:
            write_atomic(out / "_run" / "progress.json", json.dumps(
                {"queued": len(jobs), "todo_at_start": first, "made": count["made"], "errors": count["errors"],
                 "to_look_at": sum(v.get("fails", 0) >= colab_side.LOOK for v in table.values()),
                 "current": current, "at": time.strftime("%F %T")}))

        def save() -> None:
            write_atomic(out / "_run" / "failed.json", json.dumps(table, indent=1))

        def flush() -> None:
            for call, reason in pending.items():
                colab_side.later(table, call, reason, source[call], log)
            pending.clear()
            save()

        def settle() -> None:
            if len(pending) > 1:  # several in a row and nothing heard between: the machine
                again = colab_side.machine_fault(pause, list(pending), next(iter(pending.values())), log)
                for call in set(pending) - set(again):
                    del pending[call]
            flush()

        def hear(job: dict) -> None:
            nonlocal engines
            progress(job["id"])
            room(out)
            engines = engines or load()
            tried.add(job["id"])
            count["heard"] += 1
            path = out / f"{job['id']}.json"
            if path.exists() and not sound(path, job):
                os.replace(path, out / "_quarantine" / f"{path.name}.{time.time_ns()}")
            start = time.time()
            try:
                doc = transcribe(job, engines, out, commit, names)
            except (Stop, MemoryError, KeyboardInterrupt):
                raise
            except Exception as err:  # one bad recording must not stop the run
                own = isinstance(err, BadRecording)
                reason = str(err) if own else f"{type(err).__name__}: {err}"
                count["errors"] += 1
                log(f"failed {job['id']}: {scrub(reason)[:160]}")
                if own or isinstance(err, BadOutput) or reason.startswith("OSError: fetch"):
                    colab_side.later(table, job["id"], reason, source[job["id"]], log)
                    save()
                else:  # the card, the memory or the program
                    pending[job["id"]] = reason
                if re.fullmatch(r"OSError: fetch: .*HTTP (401|403|406|429)", reason):
                    # the site said no: its other calls stay unasked in this run, and the machine is not at fault
                    site = urlsplit(job["url"]).netloc
                    tried.update(j["id"] for j in jobs if not j.get("file") and urlsplit(j["url"]).netloc == site)
                    log(f"site refused: {site}, its other calls wait for the next run")
                    return
                count["broken"] = 0 if own else count["broken"] + 1
                if count["broken"] >= 3:  # the network, the card or the memory, not the recordings
                    settle()
                    colab_side.machine_fault(pause, [], reason, log)
                    raise Stop("three passing faults in a row") from err
                return
            count["broken"] = 0
            write_atomic(path, json.dumps(doc))
            count["made"] += 1
            pause.unlink(missing_ok=True)
            table.pop(job["id"], None)
            flush()
            log(f"done {job['id']} {doc['duration_s'] / 60:.1f} min audio in {time.time() - start:.0f}s "
                + json.dumps(doc["seconds"]))

        def mine() -> list:
            return [j for j in colab_side.unfinished(jobs, own) if j["id"] not in tried]

        while (not limit or count["heard"] < limit) and mine():
            progress(None)
            why = route()
            batch = colab_side.batch_ids()  # looked at again after the wait
            behind = {j["id"] for j in colab_side.unfinished(jobs)[FRONT:]} - batch
            if free := [j for j in mine() if j["id"] in behind]:
                hear(free[-1])
                continue
            try:
                with colab_side.controller_lock():
                    if colab_side.lease_open() or not (why == "Colab did not start" or may()):
                        raise colab_side.Busy("Colab's rows")
                    if rows := mine():
                        hear(rows[-1])
            except colab_side.Busy:
                sleep(60)
        settle()
        progress(None)
        return {"queued": len(jobs), "made": count["made"], "errors": count["errors"], "refused": len(bad)}
    finally:
        lock.release()


def status(out: Path) -> str:
    if not (out / "_run").is_dir():
        return "not started"
    lock = Lock(out / "_run" / "lock")
    running = not lock.acquire()
    lock.release()
    p = read_json(out / "_run" / "progress.json") or {}
    results = sum(1 for f in out.glob("*.json"))
    return (f"{'running' if running else 'stopped'} | results {results} | this run {p.get('made', 0)}/"
            f"{p.get('todo_at_start', 0)} errors {p.get('errors', 0)} | to look at {p.get('to_look_at', 0)} | "
            f"now {p.get('current') if running else '-'} | {p.get('at', '-')}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="run", choices=["run", "status"])
    parser.add_argument("--status", action="store_true", help="one line, then exit")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--queue", type=Path, nargs="+")
    parser.add_argument("--models", type=Path)
    parser.add_argument("--lib", type=Path, help="transcribe.dll built with Vulkan")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--from-end", action="store_true", help="ignored: this card always starts at the queue's end")
    parser.add_argument("--done-in", type=Path, nargs="*", default=[], help="other result folders, read only")
    args = parser.parse_args()
    if args.status or args.command == "status":
        print(status(args.out))
        return
    if not (args.queue and args.models and args.lib):
        parser.error("run needs --queue, --models and --lib")
    from reality_engine.scripts import gpu_route

    try:
        summary = run(args.queue, args.out, lambda: Engines(args.models, args.lib), args.limit, args.done_in, log=lambda line: print(line, flush=True),
                      route=lambda: gpu_route.wait_local("audio-transcription"),
                      may=lambda: gpu_route.may_run_local("audio-transcription")[0])
    except Stop as why:
        print(f"stopped: {why}", flush=True)
        sys.exit(2)
    print(json.dumps(summary))
    if summary["errors"] or summary["refused"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
