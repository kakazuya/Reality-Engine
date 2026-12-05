"""One place for OpenCode Go credentials and request headers (T-234, Shivam 4 Dec 2026).

Every OpenCode Go call uses key 2 (``OPENCODE_GO_API_KEY_2``) from 4 Dec: key 1's subscription lapsed (HTTP 403
"payment method needs authorization"). Key 1 (``OPENCODE_GO_API_KEY``) stays only as the fallback when key 2 is unset.

OpenCode Go refuses a chat call without ``x-opencode-session`` (HTTP 400 MissingSessionID) and asks each client to send
its own User-Agent. ``go_headers`` builds Authorization, Content-Type, ``x-opencode-session`` and
``User-Agent: reality-engine/1.0`` together. Callers that already derive a stable session id
(``reality_engine.scripts.go_session.session_id``) pass it as ``session``; otherwise one id is made per process.

Key values are read only from the environment mapping given (default ``os.environ``) and are never printed or logged.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Mapping

GO_KEY_ENV = "OPENCODE_GO_API_KEY_2"
GO_KEY_ENV_FALLBACK = "OPENCODE_GO_API_KEY"
GO_KEY_ENVS = (GO_KEY_ENV, GO_KEY_ENV_FALLBACK)   # resolution order
USER_AGENT = "reality-engine/1.0"
GO_BASE = "https://opencode.ai/zen/go/v1"

_PROCESS_SESSION = "re-" + uuid.uuid4().hex     # one stable id per process when the caller gives none


def go_key_env(env: Mapping[str, str] | None = None) -> str:
    """Name of the env var that holds the Go key to use: key 2 if set, else key 1 (key 2's name when neither is)."""
    env = os.environ if env is None else env
    return next((name for name in GO_KEY_ENVS if env.get(name)), GO_KEY_ENV)


def go_key(env: Mapping[str, str] | None = None) -> str:
    """The Go key: key 2 if set, else key 1, else ''. Never print it."""
    env = os.environ if env is None else env
    return next((env[name] for name in GO_KEY_ENVS if env.get(name)), "")


def is_go_key_env(name: str | None) -> bool:
    return name in GO_KEY_ENVS


def resolve_key(key_env: str | None, env: Mapping[str, str] | None = None) -> str:
    """A caller's ``key_env`` setting: a Go key name resolves to key 2 first (key 1 fallback); any other name as is."""
    env = os.environ if env is None else env
    if not key_env or is_go_key_env(key_env):
        return go_key(env)
    return env.get(key_env, "")


def is_go_url(url: str | None) -> bool:
    """True for the OpenCode Go endpoints (opencode.ai/zen/go and opencode.ai/inference/go)."""
    u = str(url or "").lower()
    return "opencode.ai/zen/go" in u or "opencode.ai/inference/go" in u


def go_headers(session: str | None = None, key: str | None = None) -> dict[str, str]:
    """Headers for one OpenCode Go request. ``key`` defaults to ``go_key()``; ``session`` to the per-process id."""
    return {
        "Authorization": f"Bearer {go_key() if key is None else key}",
        "Content-Type": "application/json",
        "x-opencode-session": session or _PROCESS_SESSION,
        "User-Agent": USER_AGENT,
    }
