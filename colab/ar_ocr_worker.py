"""AR 2010-2020 scanned-page OCR worker for the Drive job queue (W8 / T-308, 10 Dec 2026).

Successor of the notebook loop in colab/ar_2010_2020_ocr.ipynb (cell 4) for queue jobs: docTR on the GPU
(5.3x the RapidOCR rate on the T4 benchmark, equally readable), worker slicing, most-useful-first order,
resume from every existing shard/manifest. The download/extract helpers are exec'd from the notebook's
cell 3 so there is one copy of the polite-fetch rules (<=2 requests/s in total, block stop rule, PDFs
in memory only).

Run (one job per worker): python colab/ar_ocr_worker.py --worker k --workers N --colab-dir <shared colab folder>
pip: python-doctr pymupdf pyarrow requests (torch is preinstalled on Colab GPU runtimes)

Order: bucket 0 = whole-report scans (queue page 0) 2015-2020, 1 = partial docs 2015-2020,
2 = 2010-2014 (held-back blind years last); then worklist priority, then newest year first.
Output: <colab>/outputs/ar_ocr/shard_<prefix><k>_NNNNN.parquet + manifest_<prefix><k>_NNNNN.parquet,
same columns as the notebook, method = ocr_doctr. The laptop loader globs shard_*.parquet.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

NOTEBOOK_VERSION = "ar_ocr_worker-2026-12-10.1"
REPO = Path(__file__).resolve().parents[1]
SKIP_OUTCOMES = {"ocr_empty", "http_404", "parse_error", "no_url"}
SHARD_COLUMNS = ["doc_id", "scripcode", "year", "file_key", "isin", "symbol", "page",
                 "text_zlib", "method", "pdf_sha256", "pdf_url", "fetched_at",
                 "published_date", "published_at", "notebook_version"]
MANIFEST_COLUMNS = ["doc_id", "page", "outcome", "detail", "fetched_at", "notebook_version"]


def load_helpers(colab_dir=None):
    """Exec the OCR notebook's cell-3 helpers.

    Lookup order: repo copy next to this script, then the shared Colab
    folder (--colab-dir), then the cwd. The Colab-folder fallback lets
    a locally uploaded queue copy run (jobs/scripts/ has no repo tree
    around it); the repo copy wins whenever the script runs from a
    checkout, so there is still one copy of the polite-fetch rules.
    """
    candidates = [REPO / "colab" / "ar_2010_2020_ocr.ipynb"]
    if colab_dir:
        candidates.append(Path(colab_dir) / "ar_2010_2020_ocr.ipynb")
    candidates.append(Path.cwd() / "colab" / "ar_2010_2020_ocr.ipynb")
    for nb_path in candidates:
        if nb_path.exists():
            break
    else:
        raise FileNotFoundError(
            "ar_2010_2020_ocr.ipynb not found; tried: "
            + ", ".join(str(p) for p in candidates))
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    src = "".join(nb["cells"][3]["source"])
    ns = {}
    exec(compile(src, "ar_ocr_helpers", "exec"), ns)
    return ns


COLAB_DIR_CANDIDATES = (
    "/content/drive/.shortcut-targets-by-id/17bo9HqA30jsgPkdFkNNU6_X_FAEFmDeB/colab",
    "/content/drive/MyDrive/InfoDiffusion_archive/colab",
)


def resolve_colab_dir(colab_dir=None, environ=None, candidates=None):
    """Resolve the shared Colab folder for a queue-uploaded copy.

    Explicit --colab-dir wins, then REALITY_COLAB_DIR, then the T-312
    auto-detect candidates (first populated, else first existing) --
    the same mount styles the notebooks resolve. A queue job cannot
    know which mount its session got, so the path must not be baked
    into the submitted args.
    """
    if colab_dir:
        return Path(colab_dir)
    env = environ if environ is not None else os.environ
    if env.get("REALITY_COLAB_DIR"):
        return Path(env["REALITY_COLAB_DIR"])
    cands = [Path(c) for c in candidates] if candidates is not None \
        else [Path(c) for c in COLAB_DIR_CANDIDATES]
    for cand in cands:
        try:
            if cand.exists() and any(cand.iterdir()):
                return cand
        except OSError:
            continue
    for cand in cands:
        if cand.exists():
            return cand
    raise FileNotFoundError(
        "shared Colab folder not found; tried: " + ", ".join(str(c) for c in cands)
        + ". Pass --colab-dir explicitly.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", type=int, required=True)
    ap.add_argument("--workers", type=int, required=True)
    ap.add_argument("--colab-dir", default=None,
                    help="shared colab folder (default: auto-detect, T-322)")
    ap.add_argument("--prefix", default="L")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--docs-per-shard", type=int, default=2)
    args = ap.parse_args()

    colab = resolve_colab_dir(args.colab_dir)
    h = load_helpers(colab)
    queue_dir, out_dir = colab / "outputs" / "ar_ocr_queue", colab / "outputs" / "ar_ocr"
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "BLOCKED.txt").exists():
        sys.exit("BLOCKED.txt present: BSE block earlier; not starting")

    by_doc = {}
    for q in sorted(queue_dir.glob("queue_*.parquet")):
        for r in pq.read_table(q).to_pylist():
            by_doc.setdefault(r["doc_id"], []).append(r)
    prio = {}
    wl = colab / "inputs" / "ar_2010_2020_worklist.parquet"
    if wl.exists():
        for r in pq.read_table(wl, columns=["doc_id", "priority"]).to_pylist():
            prio[r["doc_id"]] = int(r["priority"] if r["priority"] is not None else 9)

    def order_key(doc_id):
        rows = by_doc[doc_id]
        year = int(rows[0].get("year") or 0)
        whole = any(r["page"] == 0 for r in rows)
        bucket = 2 if year < 2015 else (0 if whole else 1)
        return (bucket, prio.get(doc_id, 9), -year, doc_id)

    mine = [d for d in by_doc if zlib.crc32(d.encode()) % args.workers == args.worker]
    mine.sort(key=order_key)

    done = set()
    for shard in out_dir.glob("shard_*.parquet"):
        for r in pq.read_table(shard, columns=["doc_id", "page"]).to_pylist():
            done.add((r["doc_id"], r["page"]))
    for man in out_dir.glob("manifest_*.parquet"):
        for r in pq.read_table(man).to_pylist():
            if r["outcome"] in SKIP_OUTCOMES:
                done.add((r["doc_id"], r["page"]))
    print(f"worker {args.worker}/{args.workers}: {len(mine)} docs, {len(done)} pages already done", flush=True)

    import torch
    from doctr.models import ocr_predictor
    model = ocr_predictor(pretrained=True).cuda().eval()

    def ocr_batch(imgs):
        with torch.no_grad():
            res = model(imgs)
        return [p.render() for p in res.pages]

    import pymupdf
    import requests

    def render(pdf_bytes, pages):
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            out = []
            for n in pages:
                pix = doc[n - 1].get_pixmap(dpi=args.dpi)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                out.append(img[:, :, :3].copy())
            return out
        finally:
            doc.close()

    session = requests.Session()
    tracker = h["BlockTracker"]()
    limiter = h["RateLimiter"](0.55 * args.workers)
    tag = f"{args.prefix}{args.worker}"
    idx = {"shard": 1, "manifest": 1}
    for kind in idx:
        nums = [int(p.stem.rsplit("_", 1)[1]) for p in out_dir.glob(f"{kind}_{tag}_*.parquet")]
        idx[kind] = max(nums) + 1 if nums else 1
    page_rows, man_rows = [], []
    stats = {"pages_ok": 0, "ocr_empty": 0, "http_404": 0, "fetch_error": 0, "parse_error": 0, "docs": 0}
    started = time.monotonic()

    def flush():
        nonlocal page_rows, man_rows
        if page_rows:
            pq.write_table(pa.table({c: [r[c] for r in page_rows] for c in SHARD_COLUMNS}),
                           out_dir / f"shard_{tag}_{idx['shard']:05d}.parquet")
            idx["shard"] += 1
        if man_rows:
            pq.write_table(pa.table({c: [r[c] for r in man_rows] for c in MANIFEST_COLUMNS}),
                           out_dir / f"manifest_{tag}_{idx['manifest']:05d}.parquet")
            idx["manifest"] += 1
        page_rows, man_rows = [], []

    def man(doc_id, page, outcome, detail, fetched_at):
        man_rows.append({"doc_id": doc_id, "page": page, "outcome": outcome, "detail": str(detail)[:300],
                         "fetched_at": fetched_at, "notebook_version": NOTEBOOK_VERSION})

    def fetch(doc_id):
        """Download + decide pages (runs in the prefetch thread)."""
        rows = sorted(by_doc[doc_id], key=lambda r: r["page"])
        head, fetched_at = rows[0], h["utc_now"]()
        whole = any(r["page"] == 0 for r in rows)
        wanted = None if whole else [r["page"] for r in rows if (doc_id, r["page"]) not in done]
        if wanted is not None and not wanted:
            return None
        if not head.get("pdf_url"):
            return ("no_url", doc_id, rows, head, fetched_at, None)
        try:
            pdf = h["fetch_pdf"](head["pdf_url"], session, tracker, limiter)
        except LookupError as exc:
            return ("http_404", doc_id, rows, head, fetched_at, exc)
        except h["BlockedAbort"]:
            raise
        except Exception as exc:
            return ("fetch_error", doc_id, rows, head, fetched_at, exc)
        try:
            texts = h["extract_pdf_pages"](pdf)
            if wanted is None:
                wanted = [n for n, t in enumerate(texts, 1) if not h["page_is_usable"](t) and (doc_id, n) not in done]
            wanted = [n for n in wanted if 1 <= n <= len(texts)]
        except Exception as exc:
            return ("parse_error", doc_id, rows, head, fetched_at, exc)
        return ("ok", doc_id, rows, head, fetched_at, (pdf, wanted))

    pool = ThreadPoolExecutor(max_workers=1)
    pending = pool.submit(fetch, mine[0]) if mine else None
    try:
        for i in range(len(mine)):
            got = pending.result()
            pending = pool.submit(fetch, mine[i + 1]) if i + 1 < len(mine) else None
            if got is None:
                continue
            kind, doc_id, rows, head, fetched_at, payload = got
            if kind != "ok":
                stats[kind if kind in stats else "fetch_error"] += 1
                for r in rows:
                    man(doc_id, r["page"], kind, payload or "", fetched_at)
                continue
            pdf, wanted = payload
            sha = hashlib.sha256(pdf).hexdigest()
            for s in range(0, len(wanted), args.batch):
                chunk = wanted[s:s + args.batch]
                try:
                    texts = ocr_batch(render(pdf, chunk))
                except Exception as exc:
                    for n in chunk:
                        man(doc_id, n, "parse_error", f"render/ocr: {exc}", fetched_at)
                    stats["parse_error"] += len(chunk)
                    continue
                for n, t in zip(chunk, texts):
                    t = h["clean_page_text"](t)
                    if t:
                        stats["pages_ok"] += 1
                        page_rows.append({
                            "doc_id": doc_id, "scripcode": head["scripcode"], "year": head["year"],
                            "file_key": head["file_key"], "isin": head.get("isin") or "",
                            "symbol": head.get("symbol") or "", "page": n,
                            "text_zlib": zlib.compress(t.encode("utf-8"), 6), "method": "ocr_doctr",
                            "pdf_sha256": sha, "pdf_url": head["pdf_url"], "fetched_at": fetched_at,
                            "published_date": head.get("published_date") or "",
                            "published_at": head.get("published_at") or "",
                            "notebook_version": NOTEBOOK_VERSION})
                    else:
                        stats["ocr_empty"] += 1
                        man(doc_id, n, "ocr_empty", "", fetched_at)
            del pdf
            stats["docs"] += 1
            if stats["docs"] % args.docs_per_shard == 0:
                flush()
                mins = (time.monotonic() - started) / 60
                print(f"[{tag}] {i + 1}/{len(mine)} docs, {stats['pages_ok']} pages ok, "
                      f"{stats['pages_ok'] / max(mins, 1e-6):.1f} pages/min, {stats}", flush=True)
    except h["BlockedAbort"] as exc:
        flush()
        (out_dir / "BLOCKED.txt").write_text(f"{h['utc_now']()} worker {tag}: {exc}\nstats {stats}\n")
        sys.exit(f"BLOCKED: {exc}")
    flush()
    print(f"[{tag}] DONE {stats}", flush=True)


if __name__ == "__main__":
    main()
