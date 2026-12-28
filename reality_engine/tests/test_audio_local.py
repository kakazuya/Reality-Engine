"""The local card runner with a fake engine: no model, no card, no network."""
import json
import math
import wave

import pytest

np = pytest.importorskip("numpy")

from reality_engine.scripts import audio_colab as runner  # noqa: E402
from reality_engine.scripts import audio_local as al  # noqa: E402
from reality_engine.scripts.audio_colab_check import flaw  # noqa: E402
from reality_engine.scripts.audio_colab_text import merge_folder  # noqa: E402


class Fake:
    info = {e: {"model": al.GGUF[e][0], "revision": al.GGUF[e][1], "versions": {}} for e in al.ENGINES}

    def __init__(self):
        self.calls, self.boom = 0, None

    def hear(self, name, audio, chunks):
        self.calls += 1
        if self.boom:
            raise self.boom
        seconds = len(audio) / al.RATE
        if name == "nemotron":
            return [[0.0, seconds, "speaker_0"]]
        return [["word", float(t), t + 0.5] for t in range(int(seconds))]


def recording(folder, name, seconds=70):
    path = folder / f"{name}.wav"
    t = np.arange(seconds * al.RATE) / al.RATE
    pcm = (np.sin(2 * math.pi * (200 + len(name) * 7) * t) * 8000).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(al.RATE)
        out.writeframes(pcm.tobytes())
    return path


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "code_commit", lambda: "c" * 40)
    monkeypatch.setattr(runner, "STATE", tmp_path / "state")
    queue = tmp_path / "queue.jsonl"
    jobs = [{"id": n, "isin": "INE000A01001", "file": str(recording(tmp_path, n))} for n in ("a", "bb")]
    queue.write_text("".join(json.dumps(j) + "\n" for j in jobs) + "not json\n", encoding="utf-8")
    return queue, tmp_path / "out"


def go(queue, out, engines, **kwargs):
    return al.run([queue], out, lambda: engines, room=lambda _: None, log=lambda _: None, **kwargs)


def test_results_pass_the_existing_merge(setup, tmp_path):
    queue, out = setup
    assert go(queue, out, Fake()) == {"queued": 2, "made": 2, "errors": 0, "refused": 1}
    doc = json.loads((out / "a.json").read_text())
    assert flaw(doc) is None and doc["sent_s"] == pytest.approx(doc["duration_s"])
    (tmp_path / "turns").mkdir()
    assert merge_folder(out, tmp_path / "turns", "cohere", ["whisper", "ultra"], "nemotron", 2, 3) == (2, [])
    assert al.status(out).startswith("stopped | results 2 | this run 2/2 errors 0")


def test_a_finished_call_is_never_heard_again_and_a_broken_one_is(setup):
    queue, out = setup
    go(queue, out, Fake())
    again = Fake()
    assert go(queue, out, again)["made"] == 0 and again.calls == 0
    (out / "a.json").write_text("{half", encoding="utf-8")
    assert go(queue, out, again)["made"] == 1
    assert len(list((out / "_quarantine").iterdir())) == 1


def test_done_elsewhere_from_end_and_limit(setup, tmp_path):
    queue, out = setup
    other = tmp_path / "other"
    go(queue, other, Fake(), limit=1)
    assert [p.name for p in other.glob("*.json")] == ["bb.json"]
    assert go(queue, out, Fake(), done_in=[other])["made"] == 1
    assert [p.name for p in out.glob("*.json")] == ["a.json"]


def test_a_bad_call_is_tried_twice_and_a_cut_leaves_no_result(setup):
    queue, out = setup
    fake = Fake()
    fake.boom = al.BadRecording("only 3 s of audio")
    assert go(queue, out, fake)["errors"] == 2
    assert go(queue, out, fake)["errors"] == 0  # waiting, not dropped
    assert not list(out.glob("*.json"))
    (out / "_run" / "failed.json").unlink()  # its waits hold in every folder
    fresh = out.parent / "cut"
    fake.boom = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go(queue, fresh, fake)
    assert not list(fresh.glob("*.json")) and go(queue, fresh, Fake())["made"] == 2


def test_one_runner_at_a_time(setup):
    queue, out = setup
    (out / "_run").mkdir(parents=True)
    lock = al.Lock(out / "_run" / "lock")
    assert lock.acquire()
    with pytest.raises(al.Stop):
        go(queue, out, Fake())
    assert al.status(out).startswith("running")
    lock.release()


def test_token_words_keep_their_times():
    class T:
        def __init__(self, text, a, b):
            self.text, self.t0_ms, self.t1_ms = text, a, b

    tokens = [T("\u2581re", 0, 80), T("venue", 80, 240), T("\u2581up", 320, 400)]
    assert al.token_words("revenue up", tokens) == [["revenue", 0, 240], ["up", 320, 400]]


def test_three_engine_errors_in_a_row_stop_the_run(setup, tmp_path):
    queue, out = setup
    queue.write_text("".join(json.dumps({"id": f"c{i}", "isin": "INE000A01001", "file": str(recording(tmp_path, f"c{i}"))})
                             + "\n" for i in range(4)), encoding="utf-8")
    fake = Fake()
    fake.boom = RuntimeError("card lost")
    with pytest.raises(al.Stop):
        go(queue, out, fake)
    assert fake.calls == 3


def test_a_downloaded_call_is_not_heard_again(setup, tmp_path, monkeypatch):
    queue, out = setup
    queue.write_text(json.dumps({"id": "u", "isin": "INE000A01001", "url": "https://example.invalid/u.mp3"}),
                     encoding="utf-8")
    source = recording(tmp_path, "u")

    def obtain(job, work):
        copy = work / "u.src"
        copy.write_bytes(source.read_bytes())
        return copy

    monkeypatch.setattr(al, "obtain", obtain)
    assert go(queue, out, Fake())["made"] == 1
    again = Fake()
    assert go(queue, out, again)["made"] == 0 and again.calls == 0
    assert not list((out / "_quarantine").iterdir()) and not list((out / "_work").iterdir())


def no_waits(monkeypatch):
    monkeypatch.setattr(runner, "WAITS", (0, 0, 0, 0))


def test_nothing_is_ever_retired_and_an_outage_paces_the_runs(setup, tmp_path, monkeypatch):
    queue, out = setup
    jobs = [{"id": f"u{i}", "isin": "INE000A01001", "url": f"https://example.invalid/{i}.mp3"} for i in range(5)]
    queue.write_text("".join(json.dumps(j) + "\n" for j in jobs), encoding="utf-8")
    real, answer = al.subprocess.run, {"code": 6, "page": b"000"}

    def fake_run(cmd, **kw):
        if cmd[0] != "curl":
            return real(cmd, **kw)
        return al.subprocess.CompletedProcess(cmd, answer["code"], answer["page"], b"")

    monkeypatch.setattr(al.subprocess, "run", fake_run)
    with pytest.raises(al.Stop):
        go(queue, out, Fake())
    assert len(al.read_json(out / "_run" / "failed.json")) == 3
    assert go(queue, out, Fake())["errors"] == 0  # the next start is an hour later
    no_waits(monkeypatch)
    answer.update(code=22, page=b"404")
    for _ in range(5):
        (out / "_run" / "pause.json").unlink(missing_ok=True)
        al.write_atomic(out / "_run" / "failed.json", json.dumps(
            {k: v | {"not_before": 0} for k, v in al.read_json(out / "_run" / "failed.json").items()}))
        assert go(queue, out, Fake())["errors"] == 5  # gone or not, asked again after its wait
    assert set(al.read_json(tmp_path / "state" / "needs_a_look.json")) == {j["id"] for j in jobs}


def test_a_sick_card_sets_no_waiting_time_on_calls(setup, monkeypatch):
    queue, out = setup
    no_waits(monkeypatch)
    fake = Fake()
    fake.boom = RuntimeError("card")
    go(queue, out, fake)
    assert al.read_json(out / "_run" / "failed.json") == {}
    assert go(queue, out, Fake())["made"] == 2


def test_an_empty_engine_output_never_retires_a_call(setup, monkeypatch):
    queue, out = setup
    no_waits(monkeypatch)
    fake = Fake()
    hear = fake.hear
    fake.hear = lambda name, audio, chunks: [] if name == "whisper" else hear(name, audio, chunks)
    for _ in range(4):
        go(queue, out, fake)
    failed = al.read_json(out / "_run" / "failed.json")
    assert all(v["fails"] == 4 and "whisper empty" in v["reason"] for v in failed.values())
    assert go(queue, out, Fake())["made"] == 2


def test_a_refusing_site_is_asked_once_and_the_run_goes_on(setup, tmp_path, monkeypatch):
    queue, out = setup
    rows = [json.loads(line) for line in queue.read_text(encoding="utf8").splitlines() if line.startswith("{")]
    refused = [dict(rows[0], id=f"CE9{n}", url=f"https://no.example/{n}.mp3") for n in range(4)]
    for row in refused:
        row.pop("file", None)
    queue.write_text("".join(json.dumps(r) + "\n" for r in rows + refused), encoding="utf8")
    asked = []
    real = al.obtain

    def obtain(job, work):
        if "no.example" in job.get("url", ""):
            asked.append(job["id"])
            raise OSError("fetch: curl exit 22, HTTP 406")
        return real(job, work)

    monkeypatch.setattr(al, "obtain", obtain)
    done = go(queue, out, Fake())
    assert len(asked) == 1
    assert done["made"] == len(rows) and done["errors"] == 1
