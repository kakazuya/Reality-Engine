"""Start Google's colab-mcp server so its Colab tab opens in one chosen Google account (Shivam, 10 Dec 2026).

colab-mcp always opens ``https://colab.research.google.com/notebooks/empty.ipynb#mcpProxyToken=...``, which the
browser serves with its first signed-in Google account. Colab compute units live on the Neo account, which is
account index 6 in the PC's browser, so this launcher adds ``?authuser=<COLAB_AUTHUSER>`` to that path and then
runs the server unchanged.

T3 MCP config (PC):
    command: <Python Scripts>/uv.exe
    args: run --no-project --with git+https://github.com/googlecolab/colab-mcp@<pinned commit> python <repo>/reality_engine/scripts/colab_mcp_launcher.py
    env: COLAB_AUTHUSER=6
"""
from __future__ import annotations

import os


def scratch_path(base: str, authuser: str) -> str:
    """The Colab scratchpad path with ``?authuser=`` added when an account index is given."""
    authuser = authuser.strip()
    return f"{base}?authuser={authuser}" if authuser else base


def main() -> None:
    import colab_mcp
    import colab_mcp.session as session
    import colab_mcp.websocket_server as ws

    path = scratch_path(ws.SCRATCH_PATH, os.environ.get("COLAB_AUTHUSER", ""))
    ws.SCRATCH_PATH = path
    session.SCRATCH_PATH = path  # session.py imported the name, so patch it there too
    colab_mcp.main()


if __name__ == "__main__":
    main()
