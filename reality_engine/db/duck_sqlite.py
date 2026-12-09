"""SQLite stores inside a DuckDB connection, with or without DuckDB's ``sqlite_scanner`` extension.

Windows Smart App Control blocks that extension on ``agavaibh`` (8 Dec 2026). When it loads, a store is ``ATTACH``-ed
with it, as before. When it does not, the tables a query names are copied through Python's ``sqlite3`` (read-only) into
a scratch DuckDB file attached under the same alias, so the SQL (``alias.table``) is unchanged. The scratch file is
deleted on :meth:`SqliteSources.close`; it never becomes part of the output database.

Column types follow the extension: INT* -> BIGINT, REAL -> DOUBLE, text -> VARCHAR, no declared type -> BLOB,
DATE / TIMESTAMP as declared. One difference: a column holding a value its declared type cannot take is copied as
VARCHAR (that column only, listed in ``text_columns``); the extension failed the whole query instead.

Usage:
    src = SqliteSources(con, scratch_dir)
    src.attach("ei", path)
    src.load_for("SELECT * FROM ei.security_master")   # no-op when the extension is in use
    ...
    src.close()
"""
from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

import duckdb
import pyarrow as pa

from reality_engine.db.readonly import connect_ro

BATCH = 100_000
READ_BUDGET_S = 7200.0   # one statement streams a whole table (ar_facts: 32M rows)
_NONE = type(None)


def column_kind(declared: str) -> str:
    """DuckDB type for a SQLite declared type; an unknown one stops the build instead of being guessed."""
    t = (declared or "").strip().upper()
    if not t:
        return "BLOB"
    if "INT" in t:
        return "BIGINT"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "VARCHAR"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    if t in ("DATE", "TIMESTAMP", "BLOB"):
        return t
    if t == "DATETIME":
        return "TIMESTAMP"
    raise ValueError(f"no DuckDB type for SQLite declared type {declared!r}")


class _Mismatch(Exception):
    def __init__(self, column: str):
        super().__init__(column)
        self.column = column


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _array(kind: str, values: tuple, column: str) -> pa.Array:
    """One Arrow column. Numbers are strict: Arrow would silently truncate 1.5 into an integer column."""
    if kind == "BIGINT":
        if not set(map(type, values)) <= {int, _NONE}:
            raise _Mismatch(column)
        return pa.array(values, pa.int64())
    if kind == "DOUBLE":
        if not set(map(type, values)) <= {float, int, _NONE}:
            raise _Mismatch(column)
        return pa.array(values, pa.float64())
    if kind == "BLOB":
        return pa.array(values, pa.large_binary())
    return pa.array(values, pa.large_string())


class SqliteSources:
    """The SQLite stores one DuckDB connection reads. ``native=None`` tries the extension first."""

    def __init__(self, con: duckdb.DuckDBPyConnection, scratch_dir: Path | None = None, log=print,
                 native: bool | None = None):
        self.con, self.log = con, log
        self.native = self._load_extension() if native is None else native
        self.scratch_dir = Path(scratch_dir or tempfile.gettempdir())
        self.paths: dict[str, Path] = {}
        self.counts: dict[str, tuple[int, int]] = {}    # "alias.table" -> source rows before / after its copy
        self.text_columns: list[str] = []               # "alias.table.column" copied as text (mixed values)
        self._files: list[Path] = []

    def _load_extension(self) -> bool:
        try:
            self.con.execute("INSTALL sqlite; LOAD sqlite;")
            return True
        except duckdb.Error as e:
            self.log(f"  sqlite extension unavailable ({str(e).splitlines()[0][:200]}); copying through Python sqlite3")
            return False

    def attach(self, alias: str, path: Path) -> None:
        if alias in [r[0] for r in self.con.execute("SELECT database_name FROM duckdb_databases()").fetchall()]:
            return
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"SQLite source for '{alias}' is missing: {path}")
        self.paths[alias] = path
        if self.native:
            self.con.execute(f"ATTACH '{path.as_posix()}' AS {alias} (TYPE sqlite, READ_ONLY)")
            return
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        scratch = self.scratch_dir / f"sqlite_copy_{os.getpid()}_{id(self)}_{alias}.duckdb"
        scratch.unlink(missing_ok=True)
        self.con.execute(f"ATTACH '{scratch.as_posix()}' AS {alias}")
        self._files.append(scratch)

    def load_for(self, sql: str) -> None:
        """Copy every ``alias.table`` named in ``sql`` that is not copied yet."""
        if self.native or not self.paths:
            return
        aliases = "|".join(map(re.escape, self.paths))
        for alias, table in dict.fromkeys(re.findall(rf"\b({aliases})\.([A-Za-z_]\w*)", sql)):
            self.load(alias, table)

    def load(self, alias: str, *tables: str) -> None:
        if self.native:
            return
        for table in tables:
            if f"{alias}.{table}" not in self.counts:
                self._copy(alias, table)

    def load_filtered(self, alias: str, table: str, where: str | None = None, params: tuple = ()) -> None:
        """Copy one table through a WHERE filter (W1 silo slice dry runs: copy only the slice,
        not the whole live table, when the DuckDB sqlite extension is unavailable)."""
        if self.native:
            return
        if f"{alias}.{table}" not in self.counts:
            self._copy(alias, table, where, params)

    def _copy(self, alias: str, table: str, where: str | None = None, params: tuple = ()) -> None:
        ref, t0 = f"{alias}.{table}", time.time()
        src = connect_ro(self.paths[alias], READ_BUDGET_S)
        try:
            info = src.execute(f"PRAGMA table_info({_q(table)})").fetchall()
            if not info:
                return   # not a table (a file name such as bse_ann.db inside a string); DuckDB reports a real miss
            cols = [(r[1], column_kind(r[2])) for r in info]
            as_text: set[str] = set()
            filt = f" WHERE {where}" if where else ""
            before = src.execute(f"SELECT count(*) FROM {_q(table)}{filt}", params).fetchone()[0]
            while True:
                try:
                    self._stream(src, alias, table, cols, as_text, filt, params)
                    break
                except _Mismatch as e:
                    as_text.add(e.column)
                    self.log(f"  {ref}.{e.column}: values do not fit the declared type; copying that column as text")
            after = src.execute(f"SELECT count(*) FROM {_q(table)}").fetchone()[0]
        finally:
            src.close()
        self.counts[ref] = (before, after)
        self.text_columns += [f"{ref}.{c}" for c in sorted(as_text)]
        self.log(f"  copied {ref}: {before:,} rows ({time.time() - t0:.0f}s)")

    def _stream(self, src, alias: str, table: str, cols: list[tuple[str, str]], as_text: set[str],
                filt: str = "", params: tuple = ()) -> None:
        cols = [(name, "VARCHAR" if name in as_text else kind) for name, kind in cols]
        # SQLite itself renders text and bytes, so a number in a text column reads exactly as SQLite prints it.
        select = ", ".join(
            f"CAST({_q(n)} AS BLOB)" if k == "BLOB" else _q(n) if k in ("BIGINT", "DOUBLE") else f"CAST({_q(n)} AS TEXT)"
            for n, k in cols)
        casts = ", ".join(
            f"CAST({_q(n)} AS {k}) AS {_q(n)}" if k in ("DATE", "TIMESTAMP") else _q(n) for n, k in cols)
        target = f"{alias}.{_q(table)}"
        self.con.execute(f"CREATE OR REPLACE TABLE {target} (" + ", ".join(f"{_q(n)} {k}" for n, k in cols) + ")")
        cur = src.execute(f"SELECT {select} FROM {_q(table)}{filt}", params)
        names = [n for n, _ in cols]
        while rows := cur.fetchmany(BATCH):
            arrays = [_array(k, values, n) for (n, k), values in zip(cols, zip(*rows))]
            self.con.register("_sqlite_batch", pa.Table.from_arrays(arrays, names=names))
            try:
                self.con.execute(f"INSERT INTO {target} SELECT {casts} FROM _sqlite_batch")
            finally:
                self.con.unregister("_sqlite_batch")

    def close(self) -> None:
        """Detach every store and delete the scratch copies."""
        for alias in list(self.paths):
            self.con.execute(f"DETACH {alias}")
        self.paths.clear()
        self.counts.clear()
        for f in self._files:
            for p in (f, f.with_name(f.name + ".wal")):
                p.unlink(missing_ok=True)
        self._files.clear()
