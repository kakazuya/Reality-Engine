"""Local command tools. Dispatch only returns arguments. Land defaults to a dry run."""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))
from reality_engine.scripts import command_board, doc_gate, doc_ledger, role_router as router, ssd_write_lint
from reality_engine.scripts.role_router import require

COMMAND = command_board.BOARD.parent
STATE = doc_gate.STATE
ROLES = {"complex_solo": "implementation", "implementation": "implementation",
         "review": "review", "test": "test", "routine_research": "research"}
ASTRA = {"providerInstanceId": "codex", "model": "gpt-6.3-astra",
         "options": {"reasoningEffort": "medium", "serviceTier": "default"}}
DEEP = {"providerInstanceId": "opencode", "model": "opencode-go/deepseek-v4.1-flash",
        "options": {"variant": "max"}}


def now():
    return datetime.now(router.UTC)


def status(job, machine):
    proc = subprocess.run([sys.executable, "-I", "-B", str(Path(router.__file__)),
                           "--machine", machine, "--status", job], capture_output=True)
    require(proc.returncode == 0, f"check router status for {job} on {machine}")
    return json.loads(proc.stdout)


def queue():
    text = (COMMAND / "RELEASE_QUEUE.md").read_text(encoding="utf-8")
    require("| Item | Branch / commit | State | Checker | Due |" in text, "missing queue header")
    return text


def replace_queue(old, new):
    path = COMMAND / "RELEASE_QUEUE.md"
    with tempfile.NamedTemporaryFile(dir=COMMAND, delete=False) as tmp:
        name = Path(tmp.name)
        tmp.write(new.encode())
    try:
        require(queue() == old, "queue changed during operation")
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def machines(machine, portable):
    require(machine in ("auto", "HP", "MSI", "PC"), "unknown machine")
    require(portable or machine in ("PC", "auto"), "remote jobs need Self-contained: yes")
    if machine != "auto":
        return [machine]
    return ["HP", "MSI", "PC"] if portable else ["PC"]


def checked_target(result, authors, cfg):
    target = result["target"]
    family = router.target_family(target)
    require(family not in authors, "author cannot check own work")
    if family == "gpt":
        require(target == ASTRA, "Astra requires medium and default tier")
    elif family == "deepseek":
        require(target == DEEP, "DeepSeek requires standard max")
        require(not router.qa.peak(cfg["allocator"]["blocked_ist"]["deepseek"], now()),
                "DeepSeek peak hours")
    alias = result["ranked"][0]["name"]
    expected = cfg["targets"][alias]["target"]
    require(target == (ASTRA if alias == "astra_medium" else expected), "unexpected target")
    return family


def dispatch(role: str, author_family: str, task_file: str, machine: str = "auto") -> dict:
    """Reserve one brief under the command directory and return fresh delegate_task arguments."""
    require(role in ROLES, "unknown role")
    brief = COMMAND / task_file
    require(brief.is_relative_to(COMMAND) and ".." not in brief.parts, "outside command directory")
    path = brief.resolve(strict=True)
    require(path.is_relative_to(COMMAND.resolve()) and path.suffix.lower() in (".md", ".txt"),
            "expected a command brief")
    task = path.read_text(encoding="utf-8-sig").strip()
    require(task, "empty brief")
    headers = task.splitlines()[:4]
    commits = [line[8:] for line in headers if line.startswith("Review: ")]
    if role == "review":
        require(len(commits) == 1 and re.fullmatch("[a-f0-9]{40}", commits[0]), "need Review: full SHA")
    else:
        require(not commits, "review brief needs review role")
    cfg = router.read(router.POLICY)
    authors = router.author_families(author_family, cfg)
    require(len(authors) == 1, "name one author family")
    author = next(iter(authors))
    cfg["roles"][role] = [a for a in cfg["roles"][role] if a != "astra"]
    choices = machines(machine, "Self-contained: yes" in headers)
    msi = os.environ.get("T3_MSI_ENVIRONMENT_ID", "").strip()
    # Keep a stable prefix in the router itself, even if writing the queue fails.
    key = commits[0] if commits else task
    prefix = hashlib.sha256(f"{role}\0{key}".encode()).hexdigest()[:24]
    with router.ledger(COMMAND / "ops.json", write=False, create_lock=True):
        old = queue()
        with router.ledger(router.LEDGER, write=False) as jobs:
            for name, entry in jobs.items():
                if name.partition("-")[2].startswith(prefix) and entry != "cancelled" and not entry["finished"]:
                    raise ValueError(f"duplicate dispatch: check hold {name}")
        for line in old.splitlines():
            cells = [v.strip() for v in line.split("|")]
            if len(cells) != 7 or not cells[3].startswith(f"reserved {role} "):
                continue
            if cells[1].partition("-")[2].startswith(prefix) or cells[2] in commits:
                require(now() >= router.instant(cells[5]), f"duplicate dispatch: check {cells[1]}")
        return reserve(cfg, choices, role, author, authors, task, commits, prefix, msi, old)


def reserve(cfg, choices, role, author, authors, task, commits, prefix, msi, old):
    refused = {}
    for host in choices:
        if host == "HP" and "deepseek" not in cfg["roles"][role]:
            refused[host] = "role has no HP target"
            continue
        if (host == "HP" and not router.hp_go.linked()) or (host == "MSI" and not msi):
            refused[host] = "missing verified machine link"
            continue
        job = host.lower() + "-" + prefix + uuid.uuid4().hex[:8]
        try:
            result = router.reserve_and_verify(cfg, router.CACHE, router.LEDGER, role,
                                               job=job, machine=host, author=author)
            if result["status"] == "unavailable":
                refused[host] = result.get("reason") or result["blocked"]
                continue
            require(result["status"] == "reserved", "reservation failed")
            held = status(job, host)
            require(held["status"] == "open_held" and held["dispatch_before"] == result["dispatch_before"],
                    "missing fresh hold")
            family = checked_target(result, authors, cfg)
            target = result["target"]
            if host == "HP":
                target = router.hp_dispatch_target(router.LEDGER, job, result, now=now())
            elif host == "MSI":
                target = {**target, "environmentId": msi}
            deadline = result["dispatch_before"]
            require(now() < router.instant(deadline), "expired reservation")
            row = (f"| {job} | {commits[0] if commits else '-'} | reserved {role} {author} "
                   f"| {family} | {deadline} |")
            require(job not in old, "duplicate job")
            replace_queue(old, old.rstrip() + "\n" + row + "\n")
            require(now() < router.instant(deadline), "expired reservation")
            args = {"task": task, "target": target, "role": ROLES[role], "title": job,
                    "isolation": "worktree" if ROLES[role] == "implementation" else "shared"}
            return {"job": job, "machine": host, "dispatch_before": deadline, "delegate_task": args}
        except (ValueError, OSError, KeyError) as exc:
            raise ValueError(f"{job} on {host}: check hold before retrying. {exc}") from exc
    raise ValueError(f"no route: {refused}")


def git(*args, cwd=None):
    sparse = ["-c", "core.sparseCheckout=true", "-c", "core.sparseCheckoutCone=false"] if cwd else []
    env = os.environ.copy()
    if cwd:
        # Candidate hooks must never inherit live output destinations.
        env["REALITY_REPORTS_DIR"] = str(cwd / ".git/reports")
        env["DSH_RULE_EVENTS"] = str(cwd / ".git/rule_events.jsonl")
    literal = [] if args[0] == "commit" else ["--literal-pathspecs"]
    p = subprocess.run(["git", *literal, *sparse, *args], cwd=cwd or ROOT,
                       env=env, capture_output=True)
    if p.returncode:
        raise ValueError(f"git {args[0]} failed: {p.stderr.decode(errors='replace')[:300]}")
    return p.stdout.decode("utf-8").rstrip("\n")


def review(job, old):
    require(re.fullmatch("(hp|msi|pc)-[0-9a-f]{32}", job), "invalid review job")
    rows = [line for line in old.splitlines() if line.startswith(f"| {job} |")]
    require(len(rows) == 1, "need one queue row")
    _, _, sha, stage, checker, _, _ = (s.strip() for s in rows[0].split("|"))
    require(re.fullmatch("[a-f0-9]{40}", sha), "missing review commit")
    report = router.read(COMMAND / "jobs" / f"{job}.json")
    require(set(report) - {"files"} == {"verdict", "commit", "branch", "author", "reviewer", "state"},
            "invalid GO fields")
    require(report.get("verdict") == "GO" and report.get("commit") == sha, "need GO for queued commit")
    author = report["author"]
    require(stage == f"reserved review {author}" and report["reviewer"] == checker, "review mismatch")
    cfg = router.read(router.POLICY)
    require(router.author_families(author, cfg).isdisjoint(router.author_families(checker, cfg)),
            "self-check refused")
    host = job.split("-")[0].upper()
    require(status(job, host)["status"] == "finished", "review execution unverified")
    with router.ledger(router.LEDGER, write=False) as jobs:
        entry = jobs[job]
        before = entry["before"]
        require(before["role"] == "review" and entry["verified"] is True and entry["finished"]
                and router.target_family(cfg["targets"][before["alias"]]["target"]) == checker,
                "wrong review reservation")
    return rows[0], sha, report


def paths(*args):
    return set(filter(None, git("diff", "--name-only", "--no-renames", "-z", *args).split("\0")))


def ledger_files(scope):
    outputs = {doc_ledger.ledger_path(name, ROOT).relative_to(ROOT).as_posix()
               for name in doc_ledger.LIMITED if name in scope}
    if "tasks/RULINGS.md" in scope:
        outputs.add(doc_ledger.FULL_RULINGS.as_posix())
    return outputs


def preflight(sha, report):
    require(git("branch", "--show-current") == "main", "land only on main")
    require(not git("diff", "--cached", "--name-only"), "index already staged")
    git_dir = Path(git("rev-parse", "--absolute-git-dir"))
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        require(not (git_dir / marker).exists(), "Git operation in progress")
    head = git("rev-parse", "HEAD")
    branch = report["branch"]
    git("check-ref-format", "refs/heads/" + branch)
    require(git("rev-parse", "--verify", "refs/heads/" + branch) == sha, "branch moved after GO")
    base = git("merge-base", head, sha)
    require(base != sha, "already merged")
    selected = report.get("files")
    if "files" in report:
        require(isinstance(selected, list) and selected and all(isinstance(p, str) for p in selected),
                "empty file selection")
        files = set(selected)
        require(files <= paths(base, sha) and STATE not in files, "select exact changed files only")
        require(not paths(base, head, "--", *files), "main changed a selected file")
        tree = sha
    else:
        tree = git("merge-tree", "--write-tree", head, sha).splitlines()[0]
        files = paths(head, tree)
    require(files and all(not p.lower().endswith((".db", ".sqlite", ".sqlite3", ".duckdb")) for p in files),
            "empty change or database")
    scope = sorted(files | {STATE})
    affected = set(scope) | ledger_files(scope)
    require(not git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", *affected),
            "dirty landing paths")
    require((ROOT / STATE).is_file() and not (ROOT / STATE).is_symlink()
            and (ROOT / STATE).resolve().is_relative_to(ROOT), "missing STATE")
    tree_files = git("ls-tree", "-z", tree, "--", *files).split("\0")
    regular = {line.split("\t", 1)[1] for line in tree_files if line.startswith(("100644 ", "100755 "))}
    for item in files:
        dest = ROOT / item
        for parent in dest.relative_to(ROOT).parents:
            folder = ROOT / parent
            require(not folder.is_symlink() and (not folder.exists() or folder.is_dir()),
                    f"blocked landing directory: {parent}")
        require(dest.resolve().is_relative_to(ROOT) and not dest.is_symlink()
                and item in regular,
                f"need regular file: {item}")
    require(any(p.endswith(".md") and p != STATE and not p.startswith(doc_gate.NOT_DOCS)
                for p in files), "missing docs")
    note = report["state"]
    require(isinstance(note, str) and note.strip() and len(note.splitlines()) == 1, "need one STATE line")
    source = head if selected else tree
    require(git("ls-tree", source, "--", STATE).startswith("100644 "), "missing regular STATE")
    current = git("show", f"{source}:{STATE}")
    require(current.splitlines().count("## Next action") == 1, "missing STATE section")
    require(len(note) < doc_gate.CHAR_LIMITS[STATE], "STATE note too long")
    # Only reclaim the single line owned by land. Keep the complete note in Git.
    current = re.sub(r"(?m)^- Land [0-9a-f]{9}(?: .*)?\n", "", current + "\n", count=1)
    room = doc_gate.CHAR_LIMITS[STATE] - len(current) - 1
    marker = f"- Land {sha[:9]}"
    require(room >= len(marker), "no room for STATE release marker")
    line = f"{marker} {note.strip()}"
    if len(line) > room:
        line = marker if room < len(marker) + 5 else line[:room-3] + "..."
    state = re.sub(r"(?m)^## Next action$", lambda m: f"{m[0]}\n{line}", current)

    def read(name):
        return state if name == STATE else git("show", f"{tree}:{name}") + "\n"

    # Materialise the proposed tracker pair and its optional authoritative sidecar.
    with tempfile.TemporaryDirectory(prefix="ops-check-") as scratch:
        proposed = Path(scratch)
        inputs = [*doc_gate.TRACKERS, "tasks/tickets.jsonl"] if files.intersection(doc_gate.TRACKERS) else []
        if branch.startswith("dsh/"):
            inputs.append(doc_gate.REVIEWS)
        for name in inputs:
            ref = tree if name in files or not selected else head
            if git("ls-tree", ref, "--", name):
                dest = proposed / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(git("show", f"{ref}:{name}"), encoding="utf-8")
        problem = doc_gate.check(scope, branch="main", merging=True, root=proposed, merge_branch=branch,
                                 read=read, added=git("diff", "-U0", head, tree, "--", *files))
    if problem:
        raise ValueError(problem)
    # Preview the same SSD rule before running hooks.
    python_files = [p for p in files if p.endswith(".py")]
    if python_files:
        diff = git("diff", "-U0", "--diff-filter=AM", head, tree, "--", *python_files)
        findings = ssd_write_lint.staged_findings(diff, read)
        require(not findings, f"ssd_write_lint: {findings}")
    return head, tree, scope, state


def build_commit(job, report, head, tree, scope, state):
    """Use private refs and index so installed hooks see main without moving shared main."""
    sha = report["commit"]
    with tempfile.TemporaryDirectory(prefix="ops-land-") as scratch:
        work = Path(scratch)

        def run(*args):
            return git(*args, cwd=work)

        run("init", "-b", "main")
        objects = git("rev-parse", "--path-format=absolute", "--git-path", "objects")
        (work / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8", newline="\n")
        hooks = git("rev-parse", "--path-format=absolute", "--git-path", "hooks")
        run("config", "core.hooksPath", hooks)
        for field in ("user.name", "user.email"):
            run("config", field, git("config", "--get", field))
        run("update-ref", "refs/heads/main", head)
        run("update-ref", "refs/heads/" + report["branch"], sha)
        # Keep tracked database fixtures out of the temporary checkout.
        patterns = Path(run("rev-parse", "--absolute-git-dir")) / "info" / "sparse-checkout"
        patterns.parent.mkdir(exist_ok=True)
        patterns.write_text("/*\n!*.db\n!*.sqlite\n!*.sqlite3\n!*.duckdb\n", encoding="utf-8")
        run("read-tree", "-mu", head)
        if "files" in report:
            run("restore", "--source", sha, "--staged", "--worktree", "--", *report["files"])
        else:
            run("merge", "--no-ff", "--no-commit", "--no-autostash", sha)
        (work / STATE).write_text(state, encoding="utf-8")
        run("add", "--", STATE)
        staged = run("write-tree")

        def changes(*refs):
            return set(filter(None, run("diff", "--name-only", "--no-renames", "-z", *refs).split("\0")))

        require(changes(head, staged) == set(scope)
                and not changes(tree, staged, "--", *[p for p in scope if p != STATE]),
                "unexpected staged paths or content")
        problem = doc_gate.tracker_problem(scope, work)
        if problem:
            raise ValueError(problem)
        # Minimal repositories without the project hook still need the ledgers.
        if not (Path(hooks) / "pre-commit").is_file() or not (work / "reality_engine/scripts/doc_ledger.py").is_file():
            doc_ledger.staged(work)
        run("commit", "-m", f"Land reviewed {sha}\n\n{report['state'].strip()}\n\nNo-ticket: command release {job}")
        commit = run("rev-parse", "HEAD")
        parents = head if "files" in report else f"{head} {sha}"
        generated = ledger_files(scope)
        require(run("show", "-s", "--format=%P", commit) == parents
                and changes(staged, commit) == generated, "unexpected hook changes or missing ledger")
        # Import just the local candidate objects. Never update a shared ref here.
        git("fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
            "--no-auto-maintenance", str(work), "HEAD")
        events = work / ".git/rule_events.jsonl"
        return commit, events.read_bytes() if events.is_file() else b""


def publish_outputs(scope, events):
    """Publish from the confirmed checkout. Output failures cannot undo a landing."""
    failures = []
    if events:
        log = Path(os.environ.get("DSH_RULE_EVENTS") or ROOT / "tasks/efficiency/rule_events.jsonl")
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("ab") as stream:
                stream.write(events)
        except OSError:
            failures.append("gate event log")
    scripts = []
    if any(name.startswith("tasks/TASKS") for name in scope):
        scripts.append("ticket_board_report.py")
    if "tasks/RULINGS.md" in scope:
        scripts.append("standing_rules_report.py")
    for script in scripts:
        try:
            subprocess.run([sys.executable, "-B", str(ROOT / "reality_engine/scripts" / script)],
                           cwd=ROOT, capture_output=True, check=True)
        except (OSError, subprocess.CalledProcessError):
            failures.append(script)
    return failures


def land(job: str, apply: bool = False) -> dict:
    """Check one verified review job. Only apply=true changes main and the release queue."""
    require(type(apply) is bool, "apply must be boolean")
    with router.ledger(COMMAND / "ops.json", write=False, create_lock=True):
        old = queue()
        row, sha, report = review(job, old)
        head, tree, scope, state = preflight(sha, report)
        affected = sorted(set(scope) | ledger_files(scope))
        plan = {"job": job, "reviewed": sha, "paths": affected, "state_chars": len(state)}
        if not apply:
            return dict(plan, status="dry_run", unchecked=["installed Git hooks"],
                        checked=["doc_gate", "ssd_write_lint"])
        commit, events = build_commit(job, report, head, tree, scope, state)
        require(queue() == old
                and git("rev-parse", "refs/heads/" + report["branch"]) == sha
                and router.read(COMMAND / "jobs" / f"{job}.json") == report
                and not git("diff", "--cached", "--name-only")
                and not git("status", "--porcelain", "--ignored", "--", *affected)
                and git("branch", "--show-current") == "main"
                and git("rev-parse", "HEAD") == head, "landing inputs changed")
        git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", commit)
        require(git("rev-parse", "HEAD") == commit, "verify main and reconcile queue")
        failures = publish_outputs(scope, events)
        if failures:
            plan["output_failures"] = failures
        try:
            replace_queue(old, old.replace(row, row.replace("reserved review", f"MERGED {commit}")))
        except (OSError, ValueError) as exc:
            raise ValueError(f"committed {commit}, reconcile queue for {job}") from exc
        return dict(plan, status="merged", commit=commit)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="operation", required=True)
    send = sub.add_parser("dispatch", allow_abbrev=False)
    send.add_argument("role", choices=ROLES)
    send.add_argument("author_family")
    send.add_argument("task_file")
    send.add_argument("--machine", default="auto")
    check = sub.add_parser("land", allow_abbrev=False)
    check.add_argument("job")
    check.add_argument("--apply", action="store_true")
    sub.add_parser("serve")
    args = vars(parser.parse_args())
    op = args.pop("operation")
    if op == "serve":
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
        from inspect import signature

        class StrictServer(MCPServer):
            async def call_tool(self, name, arguments, context=None):
                # SDK validation otherwise silently discards tier overrides.
                try:
                    signature({"dispatch": dispatch, "land": land}[name]).bind(**arguments)
                    if "apply" in arguments and type(arguments["apply"]) is not bool:
                        raise TypeError("apply must be boolean")
                except (KeyError, TypeError) as exc:
                    raise ToolError(str(exc)) from exc
                try:
                    return await super().call_tool(name, arguments, context)
                except UnexpectedToolError as exc:
                    if isinstance(exc.__cause__, (ValueError, KeyError, OSError)):
                        raise ToolError(str(exc.__cause__)) from exc
                    raise

        server = StrictServer("command-ops")
        server.tool()(dispatch)
        server.tool()(land)
        server.run(transport="stdio")
        return
    try:
        print(json.dumps((dispatch if op == "dispatch" else land)(**args)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
