"""The page bundle from PC memory to the Colab machine, never to the SSD.

  <colab tool python> slide_feeder_put.py SESSION REMOTE_PATH      (bytes on stdin)

One request of a whole 120-page bundle (about 100 MB, 130 MB as base64) was cut by Colab three times out of four on
25 Dec 2026, so the file goes in pieces: ``chunk`` 1 starts it, 2, 3, ... append, -1 is the last. A cut piece may or may not
have been appended, so a failure starts the file again from piece 1; the machine checks the hash of the whole."""
from __future__ import annotations

import base64
import sys
import time

PIECE = 8 * 10**6
TRIES = 4


def pieces(data: bytes, size: int = PIECE) -> list[tuple[int, bytes]]:
    parts = [data[i:i + size] for i in range(0, len(data), size)] or [b""]
    return [(-1 if n == len(parts) > 1 else n, part) for n, part in enumerate(parts, 1)]


def put(request, data: bytes, remote: str, size: int = PIECE, tries: int = TRIES, wait=time.sleep) -> None:
    """``request`` is ``ContentsClient._request``."""
    for attempt in range(1, tries + 1):
        try:
            for chunk, part in pieces(data, size):
                request("PUT", remote, json_data={
                    "name": remote.rsplit("/", 1)[-1], "path": remote, "type": "file", "format": "base64",
                    "content": base64.b64encode(part).decode("ascii"), "chunk": chunk})
            return
        except Exception:
            if attempt == tries:
                raise
            wait(3 * attempt)


if __name__ == "__main__":
    try:
        from colab_cli.common import state
        from colab_cli.contents import ContentsClient
        put(ContentsClient(state.get_session(sys.argv[1]))._request, sys.stdin.buffer.read(), sys.argv[2])
    except Exception as err:                       # the message can carry an address or token: only its kind leaves
        sys.exit(type(err).__name__)
