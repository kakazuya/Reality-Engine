"""Freeze new scoring calls before any engine hears them (T-263).

  python -m reality_engine.scripts.audio_colab_freeze CATALOGUE.csv.gz OUT_DIR --exclude isin-or-name ...

Takes company-quarters that have both a direct recording link and a filed transcript, in an
order fixed by a hash of the ISIN (nobody picks), one call per company, until `--count`
have both files downloaded. Writes OUT_DIR/frozen.json with sha256 of every file.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from reality_engine.scripts.audio_colab_text import pdf_lines, reference_turns

MEDIA = re.compile(r"https?://[^;\s]+\.(?:mp3|m4a|wav|mp4)(?:\?[^;\s]*)?", re.I)


def fetch(url: str, path: Path) -> bool:
    run = subprocess.run(["curl", "-sSfL", "--max-time", "300", "-A", "Mozilla/5.0", "-e",
                          "https://www.bseindia.com/", "-o", str(path), url], capture_output=True)
    return run.returncode == 0 and path.exists() and path.stat().st_size > 50_000


def is_audio(path: Path) -> bool:
    """A link can answer with a web page; only a file with over ten minutes of sound counts."""
    run = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return run.returncode == 0 and float(run.stdout) > 600
    except ValueError:
        return False


def pairs(catalogue: Path, exclude: list[str]) -> list[tuple[dict, str, dict]]:
    with gzip.open(catalogue, "rt", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    transcripts = {}
    for row in rows:
        if row["kind"] == "transcript" and row["exchange_link"].lower().endswith(".pdf") and row["quarter"]:
            transcripts.setdefault((row["isin"], row["quarter"]), row)
    found = {}
    for row in rows:
        media = MEDIA.search(row["urls_in_document"] + ";" + row["primary_link"])
        key = (row["isin"], row["quarter"])
        name = row["company_name"].lower()
        if media and key in transcripts and not any(x.lower() in name or x == row["isin"] for x in exclude):
            found.setdefault(key, (row, media[0], transcripts[key]))
    return sorted(found.values(), key=lambda p: hashlib.sha256((p[0]["isin"] + p[0]["quarter"]).encode()).hexdigest())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--exclude", nargs="*", default=[])
    args = parser.parse_args()
    for folder in ("audio", "pdf"):
        (args.out / folder).mkdir(parents=True, exist_ok=True)
    calls, companies, rejected = [], set(), []
    for row, url, script in pairs(args.catalogue, args.exclude):
        if len(calls) == args.count:
            break
        if row["isin"] in companies:
            continue
        cid = re.sub(r"[^a-z0-9]+", "_", f"{row['company_name']} {row['quarter']}".lower()).strip("_")
        audio = args.out / "audio" / (cid + Path(url.split("?")[0]).suffix.lower())
        pdf = args.out / "pdf" / (cid + ".pdf")
        if not (fetch(url, audio) and fetch(script["exchange_link"], pdf)):
            rejected.append([cid, "download failed", url])
            continue
        if not is_audio(audio):
            rejected.append([cid, "link does not give a recording", url])
            continue
        try:
            turns = reference_turns(pdf_lines(pdf))
        except Exception as err:
            turns = []
            rejected.append([cid, f"unreadable transcript: {err}", url])
        words = sum(len(t["text"].split()) for t in turns)
        if words < 2000 or len(turns) < 10:
            rejected.append([cid, f"transcript file is not a dialogue ({len(turns)} turns, {words} words)", url])
            continue
        companies.add(row["isin"])
        calls.append({"id": cid, "company": row["company_name"], "isin": row["isin"], "quarter": row["quarter"],
                      "url": url, "file": audio.as_posix(), "transcript_url": script["exchange_link"],
                      "pdf": pdf.as_posix(), "audio_sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
                      "transcript_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()})
    doc = {"frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"), "calls": calls, "rejected": rejected}
    (args.out / "frozen.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(doc["frozen_at"], len(calls), [c["id"] for c in calls], "rejected", len(rejected))


if __name__ == "__main__":
    main()
