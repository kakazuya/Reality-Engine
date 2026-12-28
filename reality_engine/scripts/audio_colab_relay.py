"""A recording Colab cannot fetch: PC memory to gdrive_neo and to the machine (T-263).

  <colab tool python> audio_colab_relay.py SESSION REMOTE_PATH DRIVE_PREFIX   (address on stdin)

No copy on the SSD. TLS certificates are checked. The Drive copy is verified by size and
MD5 before the machine gets the bytes. Prints one JSON line. Standalone on purpose: it
runs under the Colab tool's Python, which has the upload client.
"""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import urllib.request

LIMIT = 400_000_000


def read_capped(url: str, open_url=urllib.request.urlopen) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    chunks, size = [], 0
    with open_url(request, timeout=120) as reply:  # default context: certificates verified
        length = reply.headers.get("Content-Length")
        while chunk := reply.read(1 << 20):
            chunks.append(chunk)
            size += len(chunk)
            if size > LIMIT:
                raise ValueError("recording over 400 MB")
    if length and int(length) != size:
        raise ValueError("short download")
    if not size:
        raise ValueError("empty download")
    return b"".join(chunks)


def to_drive(data: bytes, prefix: str, run=subprocess.run) -> dict:
    sha = hashlib.sha256(data).hexdigest()
    target = f"{prefix}_{sha[:16]}.src"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if run(["rclone", "rcat", target], input=data, capture_output=True, timeout=600, creationflags=flags).returncode:
        raise ValueError("Drive upload failed")
    listed = run(["rclone", "lsjson", "--hash", target], capture_output=True, timeout=120, creationflags=flags)
    rows = json.loads(listed.stdout or b"[]")
    hashes = {k.lower(): v for k, v in (rows[0].get("Hashes") or {}).items()} if len(rows) == 1 else {}
    if not rows or rows[0].get("Size") != len(data) or hashes.get("md5") != hashlib.md5(data).hexdigest():
        raise ValueError("Drive copy does not verify")
    return {"sha256": sha, "bytes": len(data), "drive": target}


def to_machine(data: bytes, session: str, remote_path: str) -> None:
    from colab_cli.common import state
    from colab_cli.contents import ContentsClient
    ContentsClient(state.get_session(session))._request("PUT", remote_path, json_data={
        "name": remote_path.rsplit("/", 1)[-1], "path": remote_path, "type": "file", "format": "base64",
        "content": base64.b64encode(data).decode("ascii"), "chunk": 1})


def main() -> None:
    session, remote_path, prefix = sys.argv[1:4]
    try:
        data = read_capped(sys.stdin.read().strip())
        copy = to_drive(data, prefix)
        to_machine(data, session, remote_path)
    except Exception as err:  # the message can carry an address or token: only the kind of error leaves
        sys.exit(f"{type(err).__name__}: {err if type(err) is ValueError else ''}")
    print(json.dumps(copy))


if __name__ == "__main__":
    main()
