"""Runs on the Colab machine (T-263): `python worker.py BATCH_DIR --engines whisper,parakeet,cohere,nemotron`.

Every second of audio is sent to every engine: the file is cut into consecutive pieces at
quiet points, with no voice filter and no gaps. Writes BATCH_DIR/meta/<id>.json (recording
hash, length, pieces), one BATCH_DIR/parts/<id>.<engine>.json per call and engine as each
finishes, and BATCH_DIR/failed/<id>.json with a reason. The PC assembles and checks them.
A line starting STEP is progress. No address or token is printed.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

try:  # on the machine the check module is uploaded beside this file
    from audio_colab_check import BINDING, DIAR, MODELS, ULTRA_PROCESSOR, scrub
except ImportError:
    from reality_engine.scripts.audio_colab_check import BINDING, DIAR, MODELS, ULTRA_PROCESSOR, scrub

RATE = 16000
NEMO_PY = "/content/nemo/bin/python"
BASE_ENGINES = {"whisper", "cohere", "turbo", "ultra"}
NEMO_ENGINES = {"parakeet", "nemotron"}
PACKAGES = ("torch", "transformers", "faster-whisper", "ctranslate2", "nemo_toolkit")


def step(text: str) -> None:
    print("STEP " + text, flush=True)


def sh(cmd: str) -> None:
    subprocess.run(cmd, shell=True, check=True)


def load_audio(path: str):
    import soundfile as sf
    audio, rate = sf.read(path, dtype="float32")
    assert rate == RATE
    return audio


def cut_points(audio, low: float = 22.0, high: float = 30.0) -> list[tuple[float, float]]:
    """Consecutive pieces of at most `high` seconds, cut at the quietest 0.2 s in [low, high]."""
    import numpy as np
    total, pos, spans = len(audio), 0, []
    while total - pos > high * RATE:
        a, b, width = pos + int(low * RATE), pos + int(high * RATE), int(0.2 * RATE)
        frames = audio[a:b - (b - a) % width].reshape(-1, width)
        cut = a + int(np.argmin((frames ** 2).mean(axis=1))) * width + width // 2
        spans.append((pos / RATE, cut / RATE))
        pos = cut
    spans.append((pos / RATE, total / RATE))
    return spans


def fail(batch: Path, call_id: str, reason: str) -> None:
    (batch / "failed" / (call_id + ".json")).write_text(json.dumps({"reason": scrub(reason)[:300]}), encoding="utf-8")
    step(f"failed {call_id}: {scrub(reason)[:120]}")


def write(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temp, path)


def media_seconds(path: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, timeout=300).stdout
    return float(out.strip())


def obtain(batch: Path, job: dict) -> str:
    """The uploaded file if there is one, else a download. Errors never carry the address."""
    src = batch / "in" / (job["id"] + ".src")
    if src.exists():
        return str(src)
    if not job.get("url"):
        raise ValueError("fetch: no file and no address")
    temp = src.with_suffix(".tmp")
    got = subprocess.run(["curl", "-sSfL", "--max-time", "600", "--max-filesize", "400000000", "-A", "Mozilla/5.0",
                          "-o", str(temp), "--", job["url"]], capture_output=True, timeout=660)
    if got.returncode:
        raise ValueError(f"fetch: curl exit {got.returncode}")
    os.replace(temp, src)
    return str(src)


def prepare(batch: Path, jobs: list[dict]) -> list[dict]:
    ready = []
    for job in jobs:
        try:
            (batch / "failed" / (job["id"] + ".json")).unlink(missing_ok=True)
            src = obtain(batch, job)
            with open(src, "rb") as handle:
                sha = hashlib.file_digest(handle, "sha256").hexdigest()
            if job.get("sha256") and sha != job["sha256"]:
                raise ValueError("recording differs from the hash in the queue")
            wav = str(batch / "in" / (job["id"] + ".16k.wav"))
            sh(f"ffmpeg -loglevel error -y -i '{src}' -ac 1 -ar {RATE} '{wav}'")
            audio = load_audio(wav)
            seconds, stated = len(audio) / RATE, media_seconds(src)
            if seconds < 60:
                raise ValueError(f"only {seconds:.0f} s of audio")
            if abs(seconds - stated) > 0.02 * stated + 5:
                raise ValueError(f"truncated: {seconds:.0f} s decoded of {stated:.0f} s stated")
            if job.get("duration_s") and abs(seconds - job["duration_s"]) > 0.02 * job["duration_s"] + 5:
                raise ValueError(f"length {seconds:.0f} s is not the expected {job['duration_s']:.0f} s")
            chunks = cut_points(audio)
            meta = batch / "meta" / (job["id"] + ".json")
            old = json.loads(meta.read_text()) if meta.exists() else None
            if old and old["sha256"] != sha:  # another recording: saved parts no longer apply
                for stale in (batch / "parts").glob(job["id"] + ".*.json"):
                    stale.unlink()
            kept = old if old and old["sha256"] == sha else {}  # e.g. where the PC put its Drive copy
            bound = {"id": job["id"], "isin": job.get("isin"), "call_date": job.get("call_date"), "sha256": sha,
                     "code_commit": job.get("code_commit")}
            write(meta, {**kept, **bound, "duration_s": seconds, "chunks": chunks})
            ready.append({**bound, "wav": wav, "duration_s": seconds, "chunks": chunks})
        except Exception as err:  # one bad recording must not stop the batch
            fail(batch, job["id"], str(err) if isinstance(err, ValueError) else type(err).__name__)
    return ready


def part(batch: Path, call: dict, engine: str) -> Path:
    return batch / "parts" / f"{call['id']}.{engine}.json"


def versions() -> dict:
    found = {}
    for name in PACKAGES:
        with contextlib.suppress(metadata.PackageNotFoundError):
            found[name] = metadata.version(name)
    return found


def save(batch: Path, call: dict, engine: str, items: list, seconds: float) -> None:
    write(part(batch, call, engine), {**{k: call[k] for k in BINDING}, "items": items, "seconds": seconds,
                                      "model": MODELS[engine][0], "revision": MODELS[engine][1],
                                      "versions": versions()})


@contextlib.contextmanager
def guarded(batch: Path, call: dict, engine: str):
    try:
        yield
    except Exception as err:
        fail(batch, call["id"], f"{engine}: {type(err).__name__}: {err}")


def model_path(engine: str, filename: str | None = None) -> str:
    from huggingface_hub import hf_hub_download, snapshot_download
    repo, revision = MODELS[engine]
    if filename:
        return hf_hub_download(repo, filename, revision=revision)
    return snapshot_download(repo, revision=revision)


def run_whisper(batch: Path, calls: list[dict]) -> None:
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    model = BatchedInferencePipeline(WhisperModel(model_path("whisper"), device="cuda", compute_type="float16"))
    for call in calls:
        with guarded(batch, call, "whisper"):
            start = time.time()
            clips = [{"start": a, "end": b} for a, b in call["chunks"]]
            segments, _ = model.transcribe(load_audio(call["wav"]), language="en", batch_size=16, beam_size=5,
                                           word_timestamps=True, vad_filter=False, clip_timestamps=clips,
                                           without_timestamps=False)
            words = [[w.word.strip(), round(w.start, 2), round(w.end, 2)] for s in segments for w in s.words]
            save(batch, call, "whisper", words, time.time() - start)
            step(f"whisper {call['id']} {len(words)} words {time.time() - start:.0f}s")


def run_cohere(batch: Path, calls: list[dict]) -> None:
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
    path = model_path("cohere")
    processor = AutoProcessor.from_pretrained(path)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(path, device_map="cuda", dtype=torch.float16).eval()
    for call in calls:
        with guarded(batch, call, "cohere"):
            start, words = time.time(), []
            audio = load_audio(call["wav"])
            for i in range(0, len(call["chunks"]), 16):
                spans = call["chunks"][i:i + 16]
                clips = [audio[int(a * RATE):int(b * RATE)] for a, b in spans]
                inputs = processor.apply_transcription_request(clips, language="en").to(model.device, dtype=model.dtype)
                with torch.inference_mode():
                    out = model.generate(**inputs, max_new_tokens=448, return_alignment_logits=True)
                texts = processor.decode(out.sequences, skip_special_tokens=True)
                stamps = processor.align_word_timestamps(texts, out.alignment_logits, inputs["attention_mask"], language="en",
                                                         audio_chunk_index=inputs["audio_chunk_index"])
                for (a, _), one in zip(spans, stamps, strict=True):
                    words += [[c["text"].strip(), round(a + c["timestamp"][0], 2), round(a + c["timestamp"][1], 2)]
                              for c in one["chunks"]]
            save(batch, call, "cohere", words, time.time() - start)
            step(f"cohere {call['id']} {len(words)} words {time.time() - start:.0f}s")


def run_parakeet(batch: Path, calls: list[dict]) -> None:
    import soundfile as sf
    import nemo.collections.asr as nemo_asr
    model = nemo_asr.models.ASRModel.restore_from(model_path("parakeet", "parakeet-tdt-0.6b-v2.nemo")).cuda().eval()
    for call in calls:
        with guarded(batch, call, "parakeet"):
            start, words, paths = time.time(), [], []
            audio = load_audio(call["wav"])
            for n, (a, b) in enumerate(call["chunks"]):
                paths.append(f"{call['wav']}.{n}.wav")
                sf.write(paths[-1], audio[int(a * RATE):int(b * RATE)], RATE)
            heard = model.transcribe(paths, batch_size=16, timestamps=True, verbose=False)
            for (a, _), hyp in zip(call["chunks"], heard, strict=True):
                words += [[w["word"], round(a + w["start"], 2), round(a + w["end"], 2)] for w in hyp.timestamp["word"]]
            for p in paths:
                os.remove(p)
            save(batch, call, "parakeet", words, time.time() - start)
            step(f"parakeet {call['id']} {len(words)} words {time.time() - start:.0f}s")


def run_turbo(batch: Path, calls: list[dict]) -> None:
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor, pipeline
    path = model_path("turbo")
    processor = AutoProcessor.from_pretrained(path)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(path, dtype=torch.float16).cuda().eval()
    hear = pipeline("automatic-speech-recognition", model=model, tokenizer=processor.tokenizer,
                    feature_extractor=processor.feature_extractor, device=model.device, dtype=torch.float16)
    for call in calls:
        with guarded(batch, call, "turbo"):
            start, words = time.time(), []
            audio = load_audio(call["wav"])
            clips = [{"raw": audio[int(a * RATE):int(b * RATE)], "sampling_rate": RATE} for a, b in call["chunks"]]
            heard = hear(clips, batch_size=4, return_timestamps="word",  # 16 ran a 16 GB T4 out of memory
                         generate_kwargs={"language": "en", "task": "transcribe"})
            for (a, b), one in zip(call["chunks"], heard, strict=True):
                for piece in one["chunks"]:
                    begin, end = piece["timestamp"]
                    end = b - a if end is None else end
                    words.append([piece["text"].strip(), round(a + begin, 2), round(a + max(begin, end), 2)])
            save(batch, call, "turbo", words, time.time() - start)
            step(f"turbo {call['id']} {len(words)} words {time.time() - start:.0f}s")


def words_from_tokens(text: str, tokens: list[dict]) -> list:
    """Timed words from a text and its timed pieces of words, matched character by character."""
    words, at = [], 0
    for word in text.split():
        got, start, end = "", None, None
        while len(got) < len(word) and at < len(tokens):
            piece = tokens[at]["token"].replace("\u2581", "").strip()
            if piece:
                start = tokens[at]["start"] if start is None else start
                end = tokens[at]["end"]
                got += piece
            at += 1
        if start is not None:
            words.append([word, round(start, 2), round(end, 2)])
    return words


def run_ultra(batch: Path, calls: list[dict]) -> None:
    import torch
    from huggingface_hub import snapshot_download
    from transformers import AutoModelForTDT, AutoProcessor, GenerationConfig
    repo, revision = ULTRA_PROCESSOR
    v3 = snapshot_download(repo, revision=revision,
                           allow_patterns=["processor_config.json", "tokenizer*.json", "generation_config.json"])
    processor = AutoProcessor.from_pretrained(v3)
    model = AutoModelForTDT.from_pretrained(model_path("ultra"), dtype=torch.float32).cuda().eval()
    # ultra ships no generation settings either; without them generate() has no start token
    model.generation_config = GenerationConfig.from_pretrained(v3)
    for call in calls:
        with guarded(batch, call, "ultra"):
            start, words = time.time(), []
            audio = load_audio(call["wav"])
            for i in range(0, len(call["chunks"]), 16):
                spans = call["chunks"][i:i + 16]
                clips = [audio[int(a * RATE):int(b * RATE)] for a, b in spans]
                inputs = processor(clips, sampling_rate=RATE).to(model.device, dtype=model.dtype)
                with torch.inference_mode():
                    out = model.generate(**inputs, return_dict_in_generate=True)
                texts, stamps = processor.decode(out.sequences, durations=out.durations, skip_special_tokens=True)
                for (a, _), text, tokens in zip(spans, texts, stamps, strict=True):
                    words += [[w, round(a + s, 2), round(a + e, 2)] for w, s, e in words_from_tokens(text, tokens)]
            save(batch, call, "ultra", words, time.time() - start)
            step(f"ultra {call['id']} {len(words)} words {time.time() - start:.0f}s")


def run_nemotron(batch: Path, calls: list[dict]) -> None:
    from nemo.collections.asr.models import SortformerEncLabelModel
    model = SortformerEncLabelModel.restore_from(
        model_path("nemotron", "Nemotron-3-Diarization.nemo")).cuda().eval()
    for call in calls:
        with guarded(batch, call, "nemotron"):
            start = time.time()
            lines = model.diarize(audio=[call["wav"]], batch_size=1, verbose=False)[0]
            segments = [[float(a), float(b), c] for a, b, c in (line.split() for line in lines)]
            save(batch, call, "nemotron", segments, time.time() - start)
            step(f"nemotron {call['id']} {len(segments)} segments {time.time() - start:.0f}s")


def stage(batch: Path, engine: str) -> None:
    calls = json.loads((batch / "calls.json").read_text())
    calls = [c for c in calls if not saved(batch, c, engine)]
    if not calls:
        return
    try:
        globals()["run_" + engine](batch, calls)
    except Exception as err:  # the model did not load: every waiting call carries the reason
        step(f"{engine} FAILED: {type(err).__name__}: {scrub(err)[:200]}")
        for call in calls:
            fail(batch, call["id"], f"{engine}: {type(err).__name__}: {err}")


def saved(batch: Path, call: dict, engine: str) -> bool:
    """Only an output made for this very call, recording, code and model revision counts."""
    try:
        old = json.loads(part(batch, call, engine).read_text())
        return all(old[k] == call[k] for k in BINDING) and old["revision"] == MODELS[engine][1]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def setup(engines: list[str]) -> None:
    start = time.time()
    if BASE_ENGINES & set(engines) and not Path("/content/.base_ready").exists():
        sh('pip install -q faster-whisper soundfile accelerate nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*" "transformers==5.27.1" sentencepiece > /content/pip_base.log 2>&1')
        Path("/content/.base_ready").touch()
    if NEMO_ENGINES & set(engines) and not Path("/content/.nemo_ready").exists():
        # an isolated environment: the machine's own numba and torch break NeMo (seen 23 Dec 2026)
        sh("(pip install -q uv && uv venv -q --python 3.12 /content/nemo && uv pip install -q "
           f"--python {NEMO_PY} 'torch==2.8.*' 'torchaudio==2.8.*' 'nemo_toolkit[asr]' soundfile) > /content/pip_nemo.log 2>&1")
        Path("/content/.nemo_ready").touch()
    step(f"setup {time.time() - start:.0f}s")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("batch", type=Path)
    parser.add_argument("--engines", default="whisper,parakeet,cohere,nemotron")
    parser.add_argument("--stage", help="internal: run one engine in this interpreter")
    args = parser.parse_args()
    if args.stage:
        stage(args.batch, args.stage)
        return
    engines = args.engines.split(",")
    if not set(engines) <= set(MODELS):
        raise SystemExit("unknown engine")
    for name in ("meta", "parts", "failed", "in"):
        (args.batch / name).mkdir(exist_ok=True)
    setup(engines)
    os.environ["LD_LIBRARY_PATH"] = ":".join(
        [str(p) for p in Path("/usr/local/lib").glob("python3*/dist-packages/nvidia/*/lib")]
        + [os.environ.get("LD_LIBRARY_PATH", "")])
    start = time.time()
    calls = prepare(args.batch, json.loads((args.batch / "jobs.json").read_text()))
    (args.batch / "calls.json").write_text(json.dumps(calls))
    step(f"prepared {len(calls)} calls, {sum(c['duration_s'] for c in calls) / 3600:.2f} audio hours "
         f"{time.time() - start:.0f}s")
    for engine in engines:
        start = time.time()
        python = NEMO_PY if engine in NEMO_ENGINES else sys.executable
        code = subprocess.run([python, __file__, str(args.batch), "--stage", engine]).returncode
        if code:  # killed, e.g. out of memory
            for call in calls:
                if not saved(args.batch, call, engine):
                    fail(args.batch, call["id"], f"{engine}: process ended with {code}")
        step(f"stage {engine} {time.time() - start:.0f}s")


if __name__ == "__main__":
    main()
