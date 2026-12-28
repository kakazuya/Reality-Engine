"""Produce or consume a page request list over a pipe. No raw PDF on disk."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def requests(scan, folder):
    from reality_engine.db.readonly import connect_ro
    from reality_engine.scripts import ar_text

    db = connect_ro(scan)
    groups = {}
    for doc, page, sha in db.execute("""
         SELECT DISTINCT doc,page,sha FROM settlement JOIN reports USING(doc)
         WHERE reason='awaiting page' ORDER BY doc,page"""):
        groups.setdefault((doc, sha), []).append(page)
    for (doc, sha), pages in groups.items():
        cached = folder / f"{doc}.json.gz"
        if cached.exists():
            digest, evidence = json.loads(gzip.decompress(cached.read_bytes()))
            if digest == sha and all(str(p) in evidence for p in pages):
                continue
        loc, expected = ar_text.doc_meta(doc)
        if sha != expected:
            raise ValueError(f"source changed: {doc}")
        # Use existing Drive routing. Only the archive path and public folder selector travel.
        args = ar_text.rclone_cmd(loc, exe="rclone")[2:]
        print(json.dumps([doc, sha, pages, args]))
    db.close()


def fetch(request):
    import pymupdf

    doc, sha, pages, args = json.loads(request)
    path = Path(f"{int(doc)}.json.gz")
    if path.exists():
        return doc, "cached"
    if not (len(args) in (1, 2) and args[0].startswith(("gdrive:InfoDiffusion_archive/", "gdrive_ro:"))
            and args[0].lower().endswith(".pdf") and ".." not in args[0]
            and (len(args) == 1 or args[1].startswith("--drive-root-folder-id="))):
        return doc, "bad location"
    try:
        pdf = subprocess.run(["rclone", "cat", *args], timeout=120, check=True, capture_output=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        if hashlib.sha256(pdf).hexdigest() != sha:
            return doc, "digest mismatch"
        with pymupdf.open(stream=pdf, filetype="pdf") as source:
            data = {}
            for p in pages:
                if 1 <= p <= len(source):
                    page = source[p - 1]
                    data[p] = [page.rect.width, [w[:5] for w in page.get_text("words")]]
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps([sha, data]).encode(), mtime=0))
        tmp.replace(path)
        return doc, "ok"
    except Exception as error:
        return doc, type(error).__name__


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("."))
    parser.add_argument("--workers", type=int, default=3)
    opts = parser.parse_args()
    if opts.requests:
        requests(opts.requests, opts.cache)
    else:
        with ProcessPoolExecutor(opts.workers) as pool:
            for result in pool.map(fetch, sys.stdin):
                print(*result, flush=True)
