"""SSD write lint (T-248, Shivam 3 Dec 2026): blocks new code that wears the SSD needlessly (docs/SSD_WRITE_PROTOCOL.md).

Measured 3 Dec: an index kept up to date while unsorted rows arrive in small WAL transactions wrote x42 the DB's
size; a new-file build with rows sorted and indexes created after the load wrote x1; VACUUM wrote x3; a full store
copy x1 per copy. Rules, on Python source (AST, not text search):

  SSD-INDEX-FIRST   a function runs CREATE INDEX and then inserts rows (build indexes after the load)
  SSD-ROW-COMMIT    a loop executes single-row INSERT/UPDATE and commits inside the same loop
                    (batch with executemany, commit once per large batch)
  SSD-VACUUM        VACUUM in code (only by protocol A, as a deliberate rebuild)
  SSD-STORE-COPY    shutil copy / sqlite .backup() of a .db/.duckdb/store path (scope the work instead)

A finding is waived by `# ssd-ok: <reason>` on the flagged line or the line above (reason required).
Test code (`*/tests/*`, `test_*.py`) is exempt: fixtures are tiny.

    python -m reality_engine.scripts.ssd_write_lint --staged       # pre-commit (via doc_gate): added lines only, blocks
    python -m reality_engine.scripts.ssd_write_lint FILE [FILE...] # audit whole files, report only
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import PurePosixPath

WAIVER_RE = re.compile(r"#\s*ssd-ok:\s*\S")
INDEX_RE = re.compile(r"\bcreate\s+(unique\s+)?index\b", re.I)
INSERT_RE = re.compile(r"\b(insert|replace)\s+(or\s+\w+\s+)?into\b", re.I)
UPDATE_RE = re.compile(r"\bupdate\s+\w+\s+set\b", re.I)
VACUUM_RE = re.compile(r"\bvacuum\b", re.I)
STORE_RE = re.compile(r"(\.db\b|\.duckdb\b|\.sqlite\b|store|snapshot)", re.I)
COPY_FUNCS = {"copy", "copy2", "copyfile", "copytree"}

RULE_TEXT = {
    "SSD-INDEX-FIRST": "CREATE INDEX before the inserts: load rows first (sorted by the index key), then build indexes",
    "SSD-ROW-COMMIT": "single-row writes committed inside a loop: use executemany and commit once per large batch",
    "SSD-VACUUM": "VACUUM rewrites the whole DB (x3 writes): only as a deliberate protocol-A rebuild",
    "SSD-STORE-COPY": "full copy of a store: scope the work (fix loop --only) or rename instead of copying",
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    span: tuple[int, int] = field(default=(0, 0), compare=False)  # lines whose change makes the finding new

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {RULE_TEXT[self.rule]}"


def _exempt(path: str) -> bool:
    p = PurePosixPath(path.replace("\\", "/"))
    return "tests" in p.parts or p.name.startswith("test_")


def _consts(tree: ast.AST) -> dict[str, str]:
    """Module-level NAME = "sql text" constants, so execute(SCHEMA) resolves to its SQL."""
    out: dict[str, str] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    out[t.id] = node.value.value
    return out


def _text(node: ast.AST | None, consts: dict[str, str]) -> str:
    """Best-effort SQL text of an argument: literals, f-strings, concatenations and module constants."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id, "")
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v, consts) for v in node.values if isinstance(v, ast.Constant))
    if isinstance(node, ast.BinOp):
        return _text(node.left, consts) + _text(node.right, consts)
    return ""


def _attr(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _sql_calls(body: ast.AST, consts: dict[str, str]):
    for n in ast.walk(body):
        if isinstance(n, ast.Call) and _attr(n) in ("execute", "executemany", "executescript"):
            yield n, _attr(n), _text(n.args[0] if n.args else None, consts)


def lint_source(src: str, path: str) -> list[Finding]:
    if _exempt(path):
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    consts = _consts(tree)
    found: list[Finding] = []
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for fn in funcs:
        idx_lines, ins_lines = [], []
        for call, kind, sql in _sql_calls(fn, consts):
            if INDEX_RE.search(sql):
                idx_lines.append(call.lineno)
            if INSERT_RE.search(sql) or (kind == "executemany" and not INDEX_RE.search(sql)):
                ins_lines.append(call.lineno)
        if idx_lines and ins_lines and min(idx_lines) < max(ins_lines):
            found.append(Finding(path, min(idx_lines), "SSD-INDEX-FIRST", (min(idx_lines), max(ins_lines))))
    for loop in (n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While, ast.AsyncFor))):
        single = [c for c, kind, sql in _sql_calls(loop, consts)
                  if kind == "execute" and (INSERT_RE.search(sql) or UPDATE_RE.search(sql))]
        commits = [n for n in ast.walk(loop) if isinstance(n, ast.Call) and
                   (_attr(n) == "commit" or (_attr(n) == "execute" and
                                             re.fullmatch(r"\s*(commit|end)\s*;?\s*", _text(n.args[0] if n.args else None, consts), re.I)))]
        if single and commits:
            found.append(Finding(path, commits[0].lineno, "SSD-ROW-COMMIT", (loop.lineno, loop.end_lineno or loop.lineno)))
    for call, _kind, sql in _sql_calls(tree, consts):
        if VACUUM_RE.search(sql) and not re.search(r"auto_vacuum", sql, re.I):
            found.append(Finding(path, call.lineno, "SSD-VACUUM"))
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = _attr(n)
        args_src = " ".join(ast.get_source_segment(src, a) or "" for a in n.args)
        if name in COPY_FUNCS and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "shutil" \
                and STORE_RE.search(args_src):
            found.append(Finding(path, n.lineno, "SSD-STORE-COPY"))
        if name == "backup" and isinstance(n.func, ast.Attribute) and n.args:
            found.append(Finding(path, n.lineno, "SSD-STORE-COPY"))
    lines = src.splitlines()
    keep = []
    for f in sorted(set(found), key=lambda x: (x.path, x.line, x.rule)):
        here = lines[f.line - 1] if 0 < f.line <= len(lines) else ""
        above = lines[f.line - 2] if f.line >= 2 else ""
        if not (WAIVER_RE.search(here) or WAIVER_RE.search(above)):
            keep.append(f)
    return keep


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def added_lines(diff: str) -> dict[str, set[int]]:
    """{path: added line numbers} from `git diff -U0` output."""
    out: dict[str, set[int]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@") and path:
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                start, n = int(m.group(1)), int(m.group(2) or 1)
                out.setdefault(path, set()).update(range(start, start + n))
    return out


def staged_findings(diff: str | None = None, read=None) -> list[Finding]:
    diff = _git("diff", "--cached", "-U0", "--diff-filter=AM", "--", "*.py") if diff is None else diff
    read = read or (lambda p: _git("show", f":{p}"))
    out = []
    for path, lines in added_lines(diff).items():
        # a finding counts when its line, or the function it reports, was touched by this commit
        out += [f for f in lint_source(read(path), path)
                if f.line in lines or any(a in lines for a in range(f.span[0], f.span[1] + 1))]
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--staged"]:
        found = staged_findings()
        if not found:
            return 0
        print("ssd_write_lint: new code breaks docs/SSD_WRITE_PROTOCOL.md (waive a deliberate case with "
              "`# ssd-ok: <reason>` on the line):", file=sys.stderr)
        for f in found:
            print(f"  {f}", file=sys.stderr)
        return 1
    found = []
    for p in argv:
        try:
            found += lint_source(open(p, encoding="utf-8", errors="replace").read(), p)
        except OSError as exc:
            print(f"{p}: {exc}", file=sys.stderr)
    for f in found:
        print(f)
    print(f"{len(found)} finding(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
