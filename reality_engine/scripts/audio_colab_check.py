"""What a finished call result must hold before it counts (T-263). Model-free.

Also the one place that names the models and revisions, what binds a saved output to its
call, and how an audio text store is recognised. Uploaded to the machine with the worker.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import inspect
import json
import os
import re
import sqlite3
from pathlib import Path

# repository and revision, read from the model hub on 23 Dec 2026
MODELS = {"whisper": ("Systran/faster-whisper-large-v3", "edaa852ec7e145841d8ffdb056a99866b5f0a478"),
          "cohere": ("CohereLabs/cohere-transcribe-2.0", "e7a14c47621a0b2f905fe22e42f601ac0e218201"),
          "parakeet": ("nvidia/parakeet-tdt-0.6b-v2", "c00e38779b028d48624b08ab3d9909952db43901"),
          "nemotron": ("nvidia/Nemotron-3-Diarization", "52a432672732425e4c19765b9fec9b5810e6f4ba"),
          # witnesses that can be switched on with --engines; both pages say CC-BY-4.0, no key
          "turbo": ("TheStageAI/thewhisper-large-v3-turbo", "6990767a4b1c15bd7d3a77ba6953236bc8acdb1d"),
          "ultra": ("moondream/parakeet-ultra", "73175eb7aeb0d82f1e2a6b53b3aabc10a90bcd0b")}
# parakeet-ultra ships no processor or generation files; it names the same tokenizer as parakeet v3
ULTRA_PROCESSOR = ("nvidia/parakeet-tdt-0.6b-v3", "541d1f99c6b0c3cd0b11a95167540bb8edefd82b")
ENGINES = ("whisper", "parakeet", "cohere", "nemotron")  # default set; cohere is the main text
DIAR = ("nemotron",)
BINDING = ("id", "isin", "call_date", "sha256", "code_commit")
SLACK_S = 35.0     # an engine may stamp a last word slightly past the end of its piece
WINDOW_S = 300.0   # words and speakers must be present in every stretch of this length
SECRET = re.compile(r"https?://[^\s'\"<>]+|(?:token=|Bearer\s+|key=|Signature=)[^\s&'\"]+|eyJ[\w-]+\.[\w-]+\.[\w-]+",
                    re.I)
DEFAULT_STORE = "out/calls.db"  # call_ask.DEFAULT_DB
AUDIO_FOLDER = "call_audio_search"
AUDIO_SUFFIX = ".search_only.db"
AUDIO_TABLE = "audio_search_only"
AUDIO_NOTE = ("text heard from audio by machines: for finding passages only; "
              "not a source for any figure or for who said it")


def unsure(value):
    """Every record of a reply from audio text, nested ones too, says it is not sure and why."""
    if isinstance(value, list):
        return [unsure(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {k: unsure(v) for k, v in value.items()}
    return out | {"sure": False, "search_only": True, "audio_note": AUDIO_NOTE}


def guard_audio(function):
    """For a reader of a call store (its argument is `db` or `db_path`): marked at the source."""
    signature = inspect.signature(function)

    @functools.wraps(function)
    def read(*args, **kwargs):
        out = function(*args, **kwargs)
        given = signature.bind(*args, **kwargs).arguments
        path = given.get("db_path") or given.get("db") or os.environ.get("CALL_STORE")
        if not path and os.path.exists(DEFAULT_STORE):  # what call_ask opens when none is named
            path = DEFAULT_STORE
        if not path or not is_audio_store(path):
            return out
        return unsure(out)

    return read


def scrub(text: str) -> str:
    """No address (signed or not) and no token leaves a process."""
    return SECRET.sub("<redacted>", str(text))


def write_atomic(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def is_audio_store(path) -> bool:
    """Text heard by machines. Known by where it lies or what it holds, never by a flag in a row.

    The schema is asked of SQLite itself. A file that is missing or cannot be read counts as audio."""
    try:
        path = Path(path).resolve()
        if path.name.casefold().endswith(AUDIO_SUFFIX) or AUDIO_FOLDER in [p.casefold() for p in path.parts]:
            return True
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ? COLLATE NOCASE",
                                (AUDIO_TABLE,)).fetchone() is not None
    except (sqlite3.Error, OSError, ValueError):  # missing or unreadable: closed
        return True


def seal(doc: dict) -> str:
    """SHA-256 over everything a result holds but the seal itself."""
    body = {k: v for k, v in doc.items() if k != "seal"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def flaw(doc: dict) -> str | None:
    """Why a result may not pass to the next step. Both SHA-256 values are recomputed where they can be:
    the seal always, the recording's own when the result names a file on this PC."""
    sha = doc.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        return "no well-formed recording SHA-256"
    if doc.get("seal") != seal(doc):
        return "the content does not match its SHA-256 seal"
    if doc.get("recording_file"):
        try:
            with open(doc["recording_file"], "rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != sha:
                    return "the recording file has another SHA-256"
        except (OSError, TypeError):
            return "the recording file cannot be read"
    return None


def windows(duration: float) -> list[tuple[float, float]]:
    count = max(1, int(duration // WINDOW_S))
    return [(i * duration / count, (i + 1) * duration / count) for i in range(count)]


def thin_words(items: list, duration: float) -> bool:
    """Under 40 words a minute overall, or a stretch of five minutes or more under 20."""
    starts = [item[1] for item in items if str(item[0]).strip()]
    if len(starts) < 40 * duration / 60:
        return True
    return any(sum(a <= s < b for s in starts) < 20 * (b - a) / 60 for a, b in windows(duration))


def thin_speakers(segments: list, duration: float) -> bool:
    """A stretch with a voice label on under a fifth of it."""
    merged: list[list[float]] = []
    for start, end in sorted((s[0], s[1]) for s in segments if str(s[2]).strip()):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return any(sum(max(0.0, min(b, e) - max(a, s)) for s, e in merged) < 0.2 * (b - a)
               for a, b in windows(duration))


def problems(doc: dict, job: dict, engines=ENGINES, commit: str | None = None) -> list[str]:
    found = []
    try:
        duration = float(doc["duration_s"])
        if doc.get("search_only") is not True:
            found.append("search_only mark missing")
        if not re.fullmatch(r"[0-9a-f]{64}", doc.get("sha256", "")):
            found.append("no recording hash")
        if job.get("sha256") and doc.get("sha256") != job["sha256"]:
            found.append("another recording than the queue names")
        for key in ("id", "isin", "call_date"):
            if doc.get(key) != job.get(key):
                found.append(f"{key} differs from the queue")
        if not doc.get("code_commit") or (commit and doc["code_commit"] != commit):
            found.append("made by other code")
        for engine in engines:
            entry = doc["models"].get(engine) or {}
            if (entry.get("model"), entry.get("revision")) != MODELS[engine]:
                found.append(f"{engine} model entry is not the pinned one")
        if duration < 60:
            found.append("under 60 s of audio")
        if job.get("duration_s") and abs(duration - job["duration_s"]) > 0.02 * job["duration_s"] + 5:
            found.append("duration differs from the queue")
        at = 0.0
        for a, b in doc["chunks"]:
            if abs(a - at) > 0.01 or b <= a:
                found.append("pieces are not consecutive")
                break
            at = b
        if abs(at - duration) > 1:
            found.append("pieces do not cover the recording")
        for engine in engines:
            items = doc["engines"].get(engine)
            if not items:
                found.append(f"{engine} empty")
                continue
            for item in items:
                start, end = (item[0], item[1]) if engine in DIAR else (item[1], item[2])
                if not -0.01 <= start <= end <= duration + SLACK_S:
                    found.append(f"{engine} times outside the recording")
                    break
            if (thin_speakers if engine in DIAR else thin_words)(items, duration):
                found.append(f"{engine} does not cover the whole length")
    except Exception:  # any shape that cannot be read is a failed check, never a crash
        found.append("malformed")
    return found
