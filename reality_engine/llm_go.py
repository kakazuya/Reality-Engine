"""One place for OpenCode Go credentials and request headers (T-234, Shivam 4 Dec 2026; T-253, 5 Dec 2026).

Shivam 5 Dec: the Go keys rotate monthly, so every OpenCode Go call uses whichever key answers now. The two names are
``OPENCODE_GO_API_KEY_2`` and ``OPENCODE_GO_API_KEY`` (tried in that order when nothing is known yet). The process
remembers which NAME answered (never a key value) for ``KEY_MEMORY_SECONDS``; a name refused with HTTP 401/403 is
skipped for the same time, and ``go_post`` retries such a refusal once with the other key. Nothing is written to disk.

OpenCode Go refuses a chat call without ``x-opencode-session`` (HTTP 400 MissingSessionID) and asks each client to send
its own User-Agent. ``go_headers`` builds Authorization, Content-Type, ``x-opencode-session`` and
``User-Agent: reality-engine/1.0`` together. Callers that already derive a stable session id
(``reality_engine.scripts.go_session.session_id``) pass it as ``session``; otherwise one id is made per process.

Callers that post through ``go_post`` get the one retry (``v2/observations.post_once``, ``v2/reference_pages``
``_model_call``); callers that build their own request with ``go_headers``/``go_key``/``resolve_key`` get the key
that answered last in this process, and may report a status with ``note_status`` so the next call switches.

Key values are read only from the environment mapping given (default ``os.environ``) and are never printed or logged.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

GO_KEY_ENV = "OPENCODE_GO_API_KEY_2"
GO_KEY_ENV_FALLBACK = "OPENCODE_GO_API_KEY"
GO_KEY_ENVS = (GO_KEY_ENV, GO_KEY_ENV_FALLBACK)   # order tried when the process knows nothing yet
USER_AGENT = "reality-engine/1.0"
GO_BASE = "https://opencode.ai/zen/go/v1"
KEY_MEMORY_SECONDS = 1800.0                       # how long a working / refused key NAME is remembered
REFUSED = frozenset({401, 403})

_PROCESS_SESSION = "re-" + uuid.uuid4().hex     # one stable id per process when the caller gives none
_LOCK = threading.Lock()
_MEMORY: dict[str, Any] = {"good": None, "good_at": 0.0, "refused": {}}   # env-var NAMES and times only


def reset_memory() -> None:
    """Forget which key answered or was refused (tests; a new month's keys)."""
    with _LOCK:
        _MEMORY.update(good=None, good_at=0.0, refused={})


def _fresh(at: float, now: float) -> bool:
    return now - at < KEY_MEMORY_SECONDS


def _order(env: Mapping[str, str], now: float | None = None) -> list[str]:
    """Go key names that are set, best first: the one that answered last, then the rest, refused names last."""
    now = time.time() if now is None else now
    names = [n for n in GO_KEY_ENVS if env.get(n)]
    with _LOCK:
        good = _MEMORY["good"] if _fresh(_MEMORY["good_at"], now) else None
        refused = {n for n, at in _MEMORY["refused"].items() if _fresh(at, now)}
    return sorted(names, key=lambda n: (n != good, n in refused, GO_KEY_ENVS.index(n)))


def note_status(name: str | None, status: int | None) -> None:
    """Record how the Go key named ``name`` fared: a 2xx makes it the one to use; 401/403 sets it aside."""
    if name not in GO_KEY_ENVS or status is None:
        return
    now = time.time()
    with _LOCK:
        if 200 <= int(status) < 300:
            _MEMORY.update(good=name, good_at=now)
            _MEMORY["refused"].pop(name, None)
        elif int(status) in REFUSED:
            _MEMORY["refused"][name] = now
            if _MEMORY["good"] == name:
                _MEMORY.update(good=None, good_at=0.0)


def go_key_env(env: Mapping[str, str] | None = None) -> str:
    """Name of the env var whose Go key to use now (the one that answered last; key 2's name when none is set)."""
    env = os.environ if env is None else env
    order = _order(env)
    return order[0] if order else GO_KEY_ENV


def go_key(env: Mapping[str, str] | None = None) -> str:
    """The Go key to use now, or ''. Never print it."""
    env = os.environ if env is None else env
    return env.get(go_key_env(env), "") or ""


def other_key_env(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """The other set Go key name with a different value, for the one retry after a 401/403; None when there is none."""
    env = os.environ if env is None else env
    for other in _order(env):
        if other != name and env.get(other) and env.get(other) != env.get(name):
            return other
    return None


def is_go_key_env(name: str | None) -> bool:
    return name in GO_KEY_ENVS


def resolve_key(key_env: str | None, env: Mapping[str, str] | None = None) -> str:
    """A caller's ``key_env`` setting: a Go key name (or none) resolves to the Go key in use; any other name as is."""
    env = os.environ if env is None else env
    if not key_env or is_go_key_env(key_env):
        return go_key(env)
    return env.get(key_env, "")


def is_go_url(url: str | None) -> bool:
    """True for the OpenCode Go endpoints (opencode.ai/zen/go and opencode.ai/inference/go)."""
    u = str(url or "").lower()
    return "opencode.ai/zen/go" in u or "opencode.ai/inference/go" in u


def stored_env() -> Mapping[str, str]:
    """The environment plus keys saved in the Windows registry after this process started."""
    try:
        from reality_engine.scripts.resource_watchdog import user_env  # noqa: PLC0415

        return user_env()
    except Exception:  # a non-Windows shell has no registry to read
        return dict(os.environ)


def _name_of(key: str, env: Mapping[str, str]) -> str | None:
    return next((n for n in GO_KEY_ENVS if key and env.get(n) == key), None)


def current_key(key: str, env: Mapping[str, str] | None = None) -> str:
    """For a caller holding a key value: the Go key to use now. A value that is not a stored Go key is returned as is."""
    env = stored_env() if env is None else env
    return go_key(env) if _name_of(key, env) else key


def note_key(key: str, status: int | None, env: Mapping[str, str] | None = None) -> None:
    """``note_status`` for a caller holding the key value instead of its name."""
    env = stored_env() if env is None else env
    note_status(_name_of(key, env), status)


def go_headers(session: str | None = None, key: str | None = None) -> dict[str, str]:
    """Headers for one OpenCode Go request. ``key`` defaults to ``go_key()``; ``session`` to the per-process id."""
    return {
        "Authorization": f"Bearer {go_key() if key is None else key}",
        "Content-Type": "application/json",
        "x-opencode-session": session or _PROCESS_SESSION,
        "User-Agent": USER_AGENT,
    }


def go_post(url: str, *, json: Any, session: str | None = None, timeout: float = 300,
            env: Mapping[str, str] | None = None, post: Callable[..., Any] | None = None) -> Any:
    """POST to an OpenCode Go endpoint with the key in use; on 401/403 retry once with the other key.

    Returns the last response (``status_code`` and the rest as ``requests`` gives them). ``post`` defaults to
    ``requests.post`` looked up at call time, so a test that patches ``requests.post`` reaches it; no test may call the
    network. A request exception is raised as ``requests`` raises it.
    """
    env = os.environ if env is None else env
    if post is None:
        import requests  # noqa: PLC0415 - lazy: header-only callers need no HTTP client

        post = requests.post
    name = go_key_env(env)
    response = post(url, headers=go_headers(session, env.get(name, "")), json=json, timeout=timeout)
    note_status(name, getattr(response, "status_code", None))
    if getattr(response, "status_code", None) in REFUSED:
        other = other_key_env(name, env)
        if other:
            response = post(url, headers=go_headers(session, env.get(other, "")), json=json, timeout=timeout)
            note_status(other, getattr(response, "status_code", None))
    return response
