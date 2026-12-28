#!/usr/bin/env python3
"""Populate the full runner's local PDF cache from gdrive_neo without exchange calls.

The runner's Store._get checks <root>/pdf/<sha256>.pdf first and verifies its sha256
before it ever tries a network source; after reading (or skipping a non-readable
document) it deletes that local file.  This tool prefetches the verified bytes from
gdrive_neo into that exact location, so the runner never asks the exchange again.
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys

DEFAULT_REMOTE = "gdrive_neo:InfoDiffusion_archive"
DEFAULT_RCLONE = shutil.which("rclone") or r"rclone"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def load_list(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def ledger_check(ledger_path, key, expected_sha):
    if not ledger_path:
        return None
    url = "file:%s?mode=ro" % os.path.abspath(ledger_path).replace("\\", "/")
    c = sqlite3.connect(url, uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    try:
        r = c.execute("SELECT result, sha256, drive_path, bytes FROM ledger WHERE key=?", (key,)).fetchone()
    finally:
        c.close()
    if not r:
        raise ValueError("key not in ledger: %s" % key)
    if r["result"] != "uploaded":
        raise ValueError("ledger result for %s is %s (not uploaded)" % (key, r["result"]))
    if r["sha256"] != expected_sha:
        raise ValueError("ledger sha mismatch for %s" % key)
    return dict(r)


def safe_drive_rel(drive):
    p = str(drive or "").replace("\\", "/").lstrip("/")
    if not p or ".." in p.split("/") or p.startswith("/") or ":" in p.split("/")[0]:
        raise ValueError("unsafe drive path: %r" % drive)
    return p


def prefetch_one(deck, root, remote_root=DEFAULT_REMOTE, rclone_bin=DEFAULT_RCLONE,
                 ledger_path=None, run_cat=None):
    """Fetch one PDF from Drive into <root>/pdf/<sha>.pdf after verifying sha256.

    Returns (status, local_path, size): status in already/prefetched.
    Never leaves an unverified file at the destination.
    """
    sha = str(deck.get("sha256") or "")
    if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha.lower()):
        raise ValueError("bad sha256 for %s" % deck.get("key"))
    sha = sha.lower()
    key = deck.get("key") or ""
    if ledger_path:
        ledger_check(ledger_path, key, sha)
    rel = safe_drive_rel(deck.get("drive"))
    root = os.path.abspath(root)
    pdf_dir = os.path.join(root, "pdf")
    os.makedirs(pdf_dir, exist_ok=True)
    local = os.path.join(pdf_dir, sha + ".pdf")
    if os.path.exists(local):
        with open(local, "rb") as f:
            have = f.read()
        if sha256_bytes(have) == sha:
            return "already", local, len(have)
        # bad stale local file: do not return it; replace only after a verified download
    remote = remote_root.rstrip("/") + "/" + rel
    if run_cat is None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([rclone_bin, "cat", remote], capture_output=True, timeout=600,
                           creationflags=flags)
        if r.returncode != 0:
            raise RuntimeError("rclone cat failed (%s): %s" % (r.returncode,
                                                               r.stderr.decode("utf-8", "ignore")[:250]))
        data = r.stdout
    else:
        data = run_cat(remote)
    if not data:
        raise ValueError("empty Drive response for %s" % key)
    got = sha256_bytes(data)
    if got != sha:
        raise ValueError("sha256 mismatch for %s: got %s expected %s" % (key, got, sha))
    tmp = local + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, local)
    return "prefetched", local, len(data)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", required=True, help="reading-list JSON in runner format")
    ap.add_argument("--root", required=True, help="full runner root (its pdf/ dir is populated)")
    ap.add_argument("--ledger", default=None, help="optional fetch ledger to cross-check sha/result")
    ap.add_argument("--remote", default=DEFAULT_REMOTE)
    ap.add_argument("--rclone", default=DEFAULT_RCLONE)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)

    obj = load_list(args.list)
    decks = obj.get("decks", [])
    if args.limit and args.limit > 0:
        decks = decks[:args.limit]
    ok = 0
    errors = 0
    for deck in decks:
        try:
            status, local, size = prefetch_one(
                deck, args.root, args.remote, args.rclone, args.ledger)
            ok += 1
            print("%s %s %s %d %s" % (status, deck.get("key"), deck.get("sha256", "")[:12],
                                       size, local), flush=True)
        except Exception as e:
            errors += 1
            print("ERROR %s %s: %s" % (deck.get("key"), deck.get("sha256", "")[:12], e), flush=True)
    print("prefetch summary: ok=%d errors=%d total=%d" % (ok, errors, len(decks)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
