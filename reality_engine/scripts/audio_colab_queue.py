"""Build the call audio queue from the list of calls that have only a recording (T-263).

  python -m reality_engine.scripts.audio_colab_queue RECORDING_ONLY.csv OUT_DIR [--catalogue calls_catalogue.csv.gz]

Every address is probed once, politely (first 2 kB only, one request a second per site,
certificates checked), and each row ends in exactly one class: direct (audio), page
(a document or web page: the address of the audio is still to be found), dead, refused,
not_probed (the site stopped answering us) or duplicate (same company and address).
Writes OUT_DIR/queue.jsonl (direct only, newest first), OUT_DIR/unresolved.csv (the rest)
and OUT_DIR/probe.jsonl (cache: a second run asks no site again). A call date that is not
known is "unknown" with the reason, and the filing time beside it. `--catalogue` adds audio addresses
already found inside parsed filings.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlsplit

MEDIA = re.compile(r"https?://[^;\s]+\.(?:mp3|m4a|wav|mp4)(?:\?[^;\s]*)?", re.I)
CLASSES = ("direct", "page", "dead", "refused", "not_probed", "duplicate")
GIVE_UP_AFTER = 25  # refusals in a row from one site: stop asking it


def classify(status: int, content_type: str, head: bytes) -> str:
    if status in (401, 403, 429):
        return "refused"
    if not 200 <= status < 300:
        return "dead"
    audio = (head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xf1", b"\xff\xf9")
             or head[4:8] == b"ftyp" or head[:4] == b"OggS" or (head[:4] == b"RIFF" and head[8:12] == b"WAVE")
             or content_type.lower().startswith(("audio/", "video/")))
    return "direct" if audio and not head.lstrip()[:1] == b"<" else "page"


def https(url: str) -> str:
    """Only checked connections: a plain address is asked for over TLS."""
    return re.sub(r"(?i)^http://", "https://", url.strip())


def probe(url: str, open_url=urllib.request.urlopen) -> dict:
    headers = {"User-Agent": "Mozilla/5.0", "Range": "bytes=0-2047"}
    if (urlsplit(url).hostname or "").endswith("bseindia.com"):
        headers["Referer"] = "https://www.bseindia.com/"
    try:
        request = urllib.request.Request(quote(https(url), safe=":/?&=%#+,;@!$'()*[]~-._"), headers=headers)
        with open_url(request, timeout=20) as reply:
            kind = classify(reply.status, reply.headers.get("Content-Type", ""), reply.read(2048))
            return {"url": url, "class": kind, "detail": str(reply.status), "final": reply.geturl()}
    except urllib.error.HTTPError as err:
        return {"url": url, "class": classify(err.code, "", b""), "detail": f"HTTP {err.code}", "final": url}
    except Exception as err:  # DNS, TLS, reset, timeout, bad address
        cause = type(getattr(err, "reason", err)).__name__
        # a slow site has not told us anything: not dead, and asked again by the next run
        return {"url": url, "class": "not_probed" if "Timeout" in cause else "dead", "detail": cause, "final": url}


def probe_all(urls: list[str], cache: Path, one=probe, pause: float = 1.0, log=print) -> dict[str, dict]:
    """One new request a second per site, at most four waiting for an answer."""
    done = {}
    if cache.exists():
        for line in cache.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                if row["class"] != "not_probed":
                    done[row["url"]] = row
            except (ValueError, KeyError):
                pass
    hosts = collections.defaultdict(list)
    for url in urls:
        if url not in done:
            hosts[urlsplit(url).hostname or ""].append(url)
    lock = threading.Lock()

    def site(items):
        refusals, waiting = [0], threading.Semaphore(4)

        def ask(url):
            try:
                row = one(url)
                with lock:
                    refusals[0] = refusals[0] + 1 if row["class"] == "refused" else 0
                    done[url] = row
                    with open(cache, "a", encoding="utf-8") as handle:
                        handle.write(json.dumps(row) + "\n")
                    if len(done) % 200 == 0:
                        log(f"probed {len(done)} of {len(urls)}")
            finally:
                waiting.release()

        with ThreadPoolExecutor(4) as flight:
            for url in items:
                waiting.acquire()
                if refusals[0] >= GIVE_UP_AFTER:
                    done[url] = {"url": url, "class": "not_probed", "detail": "site kept refusing", "final": url}
                    waiting.release()
                    continue
                flight.submit(ask, url)
                time.sleep(pause)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(site, hosts.values()))
    return done


def candidates(row: dict, found: dict[str, list[str]]) -> list[str]:
    extra = found.get(row.get("recording_newsid")) or found.get(row.get("recording_attachment")) or []
    return list(dict.fromkeys([*extra, row["link"].strip()]))


def build(rows: list[dict], probes: dict[str, dict], found: dict[str, list[str]]) -> tuple[list[dict], list[list[str]]]:
    def when(row):
        return (row["call_date"] or row["filing_time_ist"][:10], row["event_id"])

    jobs, rest, seen = [], [], {}
    for row in sorted(rows, key=when, reverse=True):
        results = [probes[u] for u in candidates(row, found) if u in probes]
        best = min(results, key=lambda r: CLASSES.index(r["class"]), default=None)
        kind = best["class"] if best else "not_probed"
        key = (row["isin"], https(best["final"] if best else row["link"]))
        if key in seen:
            kind, detail = "duplicate", f"same company and address as {seen[key]}"
        else:
            seen[key], detail = row["event_id"], best["detail"] if best else ""
        if kind == "direct" and not re.fullmatch(r"IN[A-Z0-9]{10}", row["isin"]):
            kind, detail = "page", "no usable ISIN"
        if kind != "direct":
            rest.append([row["event_id"], row["isin"], kind, detail, row["link"]])
            continue
        job = {"id": row["event_id"], "event_id": row["event_id"], "isin": row["isin"],
               "company": row.get("company_name", ""), "call_date": row["call_date"] or "unknown",
               "filed_at": row["filing_time_ist"], "url": https(best["final"])}
        if not row["call_date"]:
            job["call_date_note"] = "date not known: the calls list gives none"
        jobs.append(job)
    return jobs, rest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("calls", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--catalogue", type=Path)
    args = parser.parse_args()
    with open(args.calls, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    found: dict[str, list[str]] = {}
    if args.catalogue:
        with gzip.open(args.catalogue, "rt", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                media = MEDIA.findall(row["urls_in_document"] + ";" + row["primary_link"])
                for key in (row["announcement_newsid"], row["attachment"]):
                    if key and media:
                        found.setdefault(key, []).extend(media)
    args.out.mkdir(parents=True, exist_ok=True)
    urls = list(dict.fromkeys(u for row in rows for u in candidates(row, found) if u))
    probes = probe_all(urls, args.out / "probe.jsonl", log=lambda m: print(m, flush=True))
    jobs, rest = build(rows, probes, found)
    (args.out / "queue.jsonl").write_text("".join(json.dumps(j) + "\n" for j in jobs), encoding="utf-8")
    with open(args.out / "unresolved.csv", "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([["event_id", "isin", "class", "detail", "link"], *rest])
    counts = collections.Counter(r[2] for r in rest) | collections.Counter(direct=len(jobs))
    assert sum(counts.values()) == len(rows)
    print(json.dumps({"rows": len(rows), **{c: counts.get(c, 0) for c in CLASSES},
                      "direct_without_call_date": sum(j["call_date"] == "unknown" for j in jobs)}))


if __name__ == "__main__":
    main()
