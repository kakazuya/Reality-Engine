"""Shared heavy-engine fixtures for the Reality Engine test-suite (test-infra only).

Why this exists: several ingestion tests build :class:`PDFIngestor`, whose default
``ocr_engine`` constructs a fresh :class:`FinancialOCREngine`, and embedding tests
touch the :class:`OnnxEmbedder` singleton. Each DirectML session build costs ~1s
(OCR) / ~0.6-2s (ONNX) and is process-global state, so per-test construction
multiplies suite wall time with byte-identical results. These session-scoped
fixtures build each engine once per worker process and hand out the same instance.

Laziness contract (the perf_guards precedent — lazy properties, graceful fallback):
* Nothing is imported from ``reality_engine`` at collection time: every heavy
  import lives inside the fixture/getter body, so ``--collect-only`` stays fast.
* Nothing is *built* until first use: the OCR engine's ``engine``/``provider``
  are lazy properties and ``OnnxEmbedder._ensure`` runs on first ``embed`` call.
  Requesting the fixture alone never touches the GPU.
* GPU/driver absence never fails collection or the fixture: ``FinancialOCREngine``
  degrades to ``engine=None``/``provider="NONE"`` and ``OnnxEmbedder`` to
  ``available=False`` (hash fallback) — the same graceful-fallback pattern the
  engines already implement. Callers keep working; they just get CPU/fallback paths.

unittest bridge: most suite files are ``unittest.TestCase``, which cannot take
pytest fixture params. Those files use :func:`get_shared_ocr_engine` /
:func:`get_shared_onnx_embedder` directly (the same cached singletons the fixtures
return). pytest-style tests should prefer the ``shared_ocr_engine`` /
``shared_onnx_session`` fixture params.

Under ``pytest -n N`` (xdist) each worker is its own process, so "session-scoped"
means one shared instance per worker — still O(workers) builds, not O(tests).
"""

from __future__ import annotations

import os
import re
import tempfile
import warnings
from pathlib import Path
from urllib.parse import parse_qs, unquote

try:
    import pytest
except ImportError:  # plain `python -m unittest` without the dev-only pytest install
    class _NoPytest:
        def fixture(self, *args, **kwargs):
            def deco(fn):
                return fn
            return deco
    pytest = _NoPytest()  # type: ignore[assignment]

_cached_ocr_engine = None
_cached_ocr_failed = False
_cached_onnx_embedder = None


def get_shared_ocr_engine():
    """Process-scoped shared FinancialOCREngine (lazy, never raises).

    Returns None only if the (cheap, flag-storing) constructor itself raises;
    callers pass the result straight into ``PDFIngestor(ocr_engine=...)``, where
    None falls back to a fresh engine — identical behavior, no sharing.
    """
    global _cached_ocr_engine, _cached_ocr_failed
    if _cached_ocr_engine is None and not _cached_ocr_failed:
        from reality_engine.processing.ocr_engine import FinancialOCREngine

        try:
            _cached_ocr_engine = FinancialOCREngine()
        except Exception:
            _cached_ocr_failed = True
            return None
    return _cached_ocr_engine


def get_shared_onnx_embedder():
    """Process ``onnx_embedder`` singleton, returned COLD (no ``_ensure`` call).

    Warming is left to the first real ``embed`` call so merely requesting the
    fixture never pays session-init or probes the network.
    """
    global _cached_onnx_embedder
    if _cached_onnx_embedder is None:
        from reality_engine.ingestion.onnx_embedder import onnx_embedder

        _cached_onnx_embedder = onnx_embedder
    return _cached_onnx_embedder


@pytest.fixture(scope="session")
def shared_ocr_engine():
    """Session-scoped shared FinancialOCREngine. Lazy; safe without GPU/drivers."""
    return get_shared_ocr_engine()


@pytest.fixture(scope="session")
def shared_onnx_session():
    """Session-scoped shared ONNX embedder (the process singleton, cold).

    Named for the DirectML session it owns; the object handed out is the
    :class:`OnnxEmbedder` whose ``_ensure`` builds that session on first use.
    """
    return get_shared_onnx_embedder()


def pytest_configure(config):
    """Register the `slow` marker: the tests that build the whole pilot3 database (or another full store).

    Fix rounds run ``pytest reality_engine/tests -q -k pilot3 -m "not slow"``; the full suite runs at merge.
    """
    config.addinivalue_line(
        "markers",
        "slow: builds the whole pilot3 database or reads the full stores; excluded by -m 'not slow' in fix rounds",
    )


@pytest.fixture(autouse=True)
def _shp_files_stay_local(monkeypatch):
    """T-218 R-004: ``pilot3.stores.build_shp`` looks up a shareholding file its index names on Drive.  A test never
    reads the machine's Drive manifest: an already-imported ``stores`` gets a raw store with no manifest (a test that
    wants a Drive file sets ``stores._shp_raw_store`` itself).  Nothing is imported here."""
    import sys
    from pathlib import Path

    mod = sys.modules.get("reality_engine.pilot3.stores")
    if mod is not None and hasattr(mod, "_shp_raw_store"):
        monkeypatch.setattr(mod, "_shp_raw_store",
                            lambda: mod.raw_store.RawStore(manifest=Path("no_such_manifest_for_tests.db")))


# --------------------------------------------------------------------------- #
# T-255: a test run never writes the live stores.
#
# Why: the live stores (``reality_engine/data/*.db`` of this checkout and the
# main checkout, plus the ``D:\RealityEngine`` store root) are the one master
# copy.  A test suite that
# opens one for writing corrupts the truth store for every parallel worktree.
# So the suite (a) points every store path at a throwaway directory before a
# test module imports ``reality_engine.config`` and (b) refuses, for the whole
# session, any ``sqlite3.connect`` that would open a file inside a live root
# for writing.  Read-only ``mode=ro``/``immutable=1`` URIs and ``:memory:``
# stay allowed: reading a live store is how fixtures compare against it.
#
# The rule is path-based: this checkout's data dir, the main checkout's, and
# the default store roots on D:/C: count as live.  A scratch checkout that only
# looks similar (the dsh-worker tests build ``.../test-tmp/.../reality_engine/data``)
# is a fixture and stays writable.
# --------------------------------------------------------------------------- #
_LIVE_ABS_ROOTS = (
    Path(r"D:\RealityEngine"),
    Path(r"C:\RealityEngine"),
    Path(r"C:\RealityEngine_D"),
    Path(r"C:\Users\warri\Downloads\Info_Diffusion_Model\reality_engine\data"),
)
_ISOLATION_NOTE: str | None = None
_IMPORT_SCRATCH: Path | None = None


def live_data_roots() -> tuple[Path, ...]:
    """Every directory whose ``*.db`` files a test must never open for writing."""
    repo_data = Path(__file__).resolve().parents[2] / "reality_engine" / "data"
    return (repo_data,) + _LIVE_ABS_ROOTS


def is_live_store_path(path) -> bool:
    """True when ``path`` resolves inside a live store root (see :func:`live_data_roots`).

    Only the known live roots count.  A scratch checkout that merely *looks*
    like one (``.../test-tmp/.../reality_engine/data``, which the dsh-worker
    tests build) is a fixture and stays writable.
    """
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, ValueError):
        return False
    for root in live_data_roots():
        try:
            if resolved == root or resolved.is_relative_to(root):
                return True
        except AttributeError:  # Python < 3.9: no Path.is_relative_to
            parts = tuple(p.lower() for p in resolved.parts)
            root_parts = tuple(p.lower() for p in root.resolve().parts)
            if parts[: len(root_parts)] == root_parts:
                return True
    return False


def _connect_target(database, kwargs):
    """``(path, mode)`` for a ``sqlite3.connect`` call, or None when no file is opened."""
    if isinstance(database, (bytes, bytearray)):
        return None
    raw = str(database)
    if not raw or raw == ":memory:":
        return None
    is_uri = bool(kwargs.get("uri")) or raw.startswith("file:")
    if not is_uri:
        return Path(raw), "rwc"
    body = raw[5:] if raw.startswith("file:") else raw
    path_part, _, query = body.partition("?")
    params = parse_qs(query)
    mode = (params.get("mode") or ["rwc"])[0].lower()
    if params.get("immutable", ["0"])[0] == "1":
        mode = "ro"
    # ``file:///C:/x.db`` on Windows carries three slashes before the drive.
    if re.match(r"^/+[A-Za-z]:", path_part):
        path_part = path_part.lstrip("/")
    return Path(unquote(path_part)), mode


def _ensure_isolated_data_root(fallback_dir=None) -> Path:
    """Point ``REALITY_DATA_ROOT``/``REALITY_ENGINE_DATA_DIR`` at a scratch directory.

    Keeps an existing value only when it is already outside every live root;
    otherwise creates (or reuses ``fallback_dir``) a throwaway directory.  Safe
    to call more than once: the second call sees an isolated value and returns.
    """
    global _ISOLATION_NOTE, _IMPORT_SCRATCH
    current = os.environ.get("REALITY_DATA_ROOT") or os.environ.get("REALITY_ENGINE_DATA_DIR")
    if current and not is_live_store_path(current):
        os.environ.setdefault("REALITY_DATA_ROOT", current)
        os.environ.setdefault("REALITY_ENGINE_DATA_DIR", current)
        return Path(current)
    if fallback_dir is not None:
        scratch = Path(fallback_dir)
        scratch.mkdir(parents=True, exist_ok=True)
    else:
        scratch = Path(tempfile.mkdtemp(prefix="reality_t255_data_"))
        _IMPORT_SCRATCH = scratch
    os.environ["REALITY_DATA_ROOT"] = str(scratch)
    os.environ["REALITY_ENGINE_DATA_DIR"] = str(scratch)
    # ``config.DB_PATH`` is a separate env override; drop it so it follows DATA_DIR.
    if os.environ.get("REALITY_ENGINE_DB_PATH") and is_live_store_path(os.environ["REALITY_ENGINE_DB_PATH"]):
        os.environ.pop("REALITY_ENGINE_DB_PATH", None)
    if current:
        _ISOLATION_NOTE = (
            f"T-255: REALITY_DATA_ROOT pointed at a live store root ({current}); "
            f"the test session uses the scratch directory {scratch} instead. "
            "Set REALITY_DATA_ROOT to an empty directory to silence this warning."
        )
    return scratch


# Redirect before any test module can import ``reality_engine.config``, whose
# DATA_DIR/DB_PATH constants bind at import time.
_ensure_isolated_data_root()


def _install_sqlite_write_guard():
    """Wrap ``sqlite3.connect`` so a write connection inside a live root raises."""
    import sqlite3

    original = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        target = _connect_target(database, kwargs)
        if target is not None:
            path, mode = target
            if mode not in ("ro", "memory") and is_live_store_path(path):
                raise RuntimeError(
                    f"T-255: refusing to open live store {path} for writing (mode={mode!r}). "
                    "Tests must write under tmp_path or REALITY_DATA_ROOT (an empty scratch dir); "
                    "open a live store read-only with a 'file:...?mode=ro' URI."
                )
        return original(database, *args, **kwargs)

    sqlite3.connect = guarded_connect  # type: ignore[assignment]
    return original


@pytest.fixture(scope="session", autouse=True)
def _t255_isolated_store_root(tmp_path_factory):
    """Session guard: scratch data root plus no-write ``sqlite3.connect``.

    Autouse so every test in the suite inherits it, including plain
    ``unittest.TestCase`` files.  The environment is already redirected at
    import; this re-checks it (a plugin could have moved it) and warns once
    when the caller pointed ``REALITY_DATA_ROOT`` at a live store.
    """
    current = os.environ.get("REALITY_DATA_ROOT") or os.environ.get("REALITY_ENGINE_DATA_DIR")
    if current and not is_live_store_path(current):
        scratch = _ensure_isolated_data_root()
    else:
        scratch = _ensure_isolated_data_root(tmp_path_factory.mktemp("reality_data_root"))
    if _ISOLATION_NOTE:
        warnings.warn(_ISOLATION_NOTE, UserWarning, stacklevel=1)
    original = _install_sqlite_write_guard()
    try:
        yield scratch
    finally:
        import sqlite3

        sqlite3.connect = original  # type: ignore[assignment]
        if _IMPORT_SCRATCH is not None:
            import shutil

            shutil.rmtree(_IMPORT_SCRATCH, ignore_errors=True)
