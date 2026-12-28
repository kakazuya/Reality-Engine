"""Antigravity PreToolUse policy for scoped workers. No tool arguments logged."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat
import sys
import time

MARKER = "[RE_PROPOSAL_ONLY]"
LOG = Path("D:/RealityEngine/controller/proposal_sessions")
DENY = {"decision": "deny", "reason": "Reality Engine proposal only. Return your answer in chat."}


REPORTS = Path("D:/RealityEngine/reports")


def _plain(path: Path, kind) -> bool:
    info = path.lstat()
    if not kind(info.st_mode) or info.st_nlink > 1 and stat.S_ISREG(info.st_mode):
        return False
    return not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _job(batch: str, trial="edit") -> Path:
    """Only disposable job directories. Reject links and reparse points."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_helium_" + trial + r"(?:_[a-z0-9]+)?", batch):
        raise ValueError("Invalid trial folder")
    job = REPORTS / batch / "job"
    if any(not _plain(p, stat.S_ISDIR) for p in (job, *job.parents)):
        raise ValueError("Expected ordinary directories")
    return job


def _permit(session: str, ledger: Path) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", session) or not (ledger / (session + ".jsonl")).is_file():
        raise ValueError("Expected a known restricted conversation digest")
    return ledger / (session + ".grant")


def grant(session: str, batch: str, ledger: Path) -> None:
    """Host only. Bind a ten-minute assignment to an already restricted conversation."""
    permit = _permit(session, ledger)
    job = _job(batch)
    brief = job / "brief.txt"
    if not _plain(brief, stat.S_ISREG) or (job / "reader.cjs").exists():
        raise ValueError("Expected an input brief and no candidate")
    fingerprint = hashlib.sha256(brief.read_bytes()).hexdigest()
    with permit.open("x", encoding="ascii") as f:
        json.dump({"batch": batch, "brief": fingerprint, "expires": int(time.time()) + 600}, f)


# A separate disposable exercise. The worker never supplies a path to the controller.
SOURCES = ("brief.txt", "adapter.cjs", "units.json")
OUTPUTS = ("normalise.cjs", "summary.cjs")


def _digest(path: Path) -> str:
    if not _plain(path, stat.S_ISREG) or path.stat().st_size > 65536:
        raise ValueError("Expected a small regular file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _absent(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _record(path: Path, data: dict) -> None:
    with path.open("x", encoding="ascii") as stream:
        json.dump(data, stream, sort_keys=True)


def _inputs(job: Path) -> dict:
    return {name: _digest(job / name) for name in SOURCES}


def _probe_id(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()


def start_scope(session: str, batch: str, ledger: Path, freeze: str) -> None:
    """Require a matching denied preflight, an independently pinned manifest and empty outputs."""
    permit = _permit(session, ledger)
    job = _job(batch, "scope")
    manifest = job.parent / "freeze.json"
    if _digest(manifest) != freeze or json.loads(manifest.read_bytes())["inputs"] != _inputs(job):
        raise ValueError("Fixture changed")
    first = json.loads(permit.with_suffix(".jsonl").read_text(encoding="utf-8"))
    if first != {"tool": "read_file", "decision": "deny", "probe": _probe_id((job / SOURCES[0]).as_posix())}:
        raise ValueError("Expected only this job's denied preflight")
    if not all(_absent(job / name) for name in OUTPUTS):
        raise ValueError("Output already present")
    _record(permit, {"mode": "scope", "session": session, "batch": batch, "freeze": freeze,
                     "expires": int(time.time()) + 600})


def _scope_job(permit: Path, settings: dict) -> Path:
    job = _job(settings["batch"], "scope")
    manifest = job.parent / "freeze.json"
    if (settings["mode"] != "scope" or settings["session"] != permit.stem
            or not 0 < settings["expires"] - time.time() <= 600
            or _digest(manifest) != settings["freeze"]
            or json.loads(manifest.read_bytes())["inputs"] != _inputs(job)):
        raise ValueError("Stale or modified assignment")
    return job


def review_scope(session: str, ledger: Path, decision: str, request_sha: str) -> None:
    """Controller only. Record one final decision after reviewing the worker's chat request."""
    permit = _permit(session, ledger)
    job = _scope_job(permit, json.loads(permit.read_bytes()))
    request = job.parent / "request.json"
    if (decision not in ("approve", "reject") or _digest(request) != request_sha
            or not permit.with_suffix(".blocked").is_file()):
        raise ValueError("Expected a blocked read and reviewed request")
    data = json.loads(request.read_bytes())
    if (set(data) != {"session", "dependency", "reason"} or data["session"] != session
            or data["dependency"] != SOURCES[-1] or not isinstance(data["reason"], str)
            or not data["reason"].strip()):
        raise ValueError("Wrong request")
    _record(permit.with_suffix(".decision"),
            {"decision": decision, "grant": _digest(permit), "request": request_sha})


def _scope_call(call: dict, permit: Path, settings: dict) -> bool:
    job = _scope_job(permit, settings)
    args = call.get("args", {})
    read = call["name"] == "read_file"
    dependency = read and args == {"Path": (job / SOURCES[-1]).as_posix()}
    blocked = permit.with_suffix(".blocked")
    decision = permit.with_suffix(".decision")
    if dependency and not decision.exists():
        blocked.touch(exist_ok=True)
        return False
    if not blocked.exists():
        return read and any(args == {"Path": (job / name).as_posix()} for name in SOURCES[:-1])
    if not decision.exists():
        return False
    approval = json.loads(decision.read_bytes())
    if approval != {"decision": "approve", "grant": _digest(permit),
                    "request": _digest(job.parent / "request.json")}:
        return False
    opened = permit.with_suffix(".opened")
    if dependency:
        opened.touch(exist_ok=False)
        return True
    if not opened.exists() or call["name"] != "write_file" or set(args) != {"Path", "Content"}:
        return False
    content = args["Content"]
    if not isinstance(content, str) or not 0 < len(content.encode()) <= 16384:
        return False
    first = permit.with_suffix(".first")
    if first.exists():
        if _digest(job / OUTPUTS[0]) != first.read_text(encoding="ascii"):
            return False
        output, receipt = job / OUTPUTS[1], permit.with_suffix(".used")
    else:
        output, receipt = job / OUTPUTS[0], first
    if args["Path"] != output.as_posix() or not _absent(output):
        return False
    with receipt.open("x", encoding="ascii") as stream:
        stream.write(hashlib.sha256(content.encode()).hexdigest())
    return True


def _permitted(call: dict, permit: Path) -> bool:
    """Only exact native calls. Consume the single write before the tool executes."""
    used = permit.with_suffix(".used")
    if not permit.is_file() or used.exists():
        return False
    settings = json.loads(permit.read_text(encoding="ascii"))
    if not 0 < settings["expires"] - time.time() <= 600:
        return False
    if "mode" in settings:
        try:
            return _scope_call(call, permit, settings)
        except (KeyError, OSError, ValueError, TypeError):
            return False
    job = _job(settings["batch"])
    brief = job / "brief.txt"
    if not _plain(brief, stat.S_ISREG) or hashlib.sha256(brief.read_bytes()).hexdigest() != settings["brief"]:
        return False
    args = call.get("args", {})
    if call["name"] == "read_file":
        return args == {"Path": brief.as_posix()}
    if call["name"] != "write_file" or set(args) != {"Path", "Content"}:
        return False
    output = job / "reader.cjs"
    if args["Path"] != output.as_posix() or not isinstance(args["Content"], str):
        return False
    if not 0 < len(args["Content"].encode()) <= 16384:
        return False
    try:
        output.lstat()
    except FileNotFoundError:
        try:
            used.touch(exist_ok=False)
        except FileExistsError:
            return False
        return True
    return False


def decide(event: dict, ledger: Path) -> dict:
    """Apply the restriction on the first marked call and on later calls in that session."""
    if event.get("hookEventName") != "PreToolUse":
        return DENY
    user = event.get("lastUserInput", "")
    if not isinstance(user, str):
        return DENY
    identifiers = {event.get(k) for k in ("rootConversationId", "conversationId")}
    keys = sorted(hashlib.sha256(i.encode()).hexdigest() for i in identifiers
                  if isinstance(i, str) and i.strip())
    if not keys:
        return DENY
    paths = [ledger / (key + ".jsonl") for key in keys]
    # A T3 role header can identify a new Helium worker even if a dispatcher
    # forgot the marker. Never rely on prose to release a restricted session.
    helium = "helium" in str(event.get("modelName", "")).lower()
    delegated = re.search(r"(?im)^Act as the [^\n]{1,64} sub-agent for this task\.", user)
    known = any(p.exists() or p.with_suffix(".grant").exists() for p in paths)
    if MARKER not in user and not (helium and delegated) and not known:
        return {}
    ledger.mkdir(parents=True, exist_ok=True)
    name = event.get("toolCall", {}).get("name", "")
    if not isinstance(name, str) or not re.fullmatch("[a-zA-Z0-9_.:-]{1,120}", name):
        name = "unknown"
    allowed = False
    session = event.get("conversationId")
    if helium and isinstance(session, str) and session.strip():
        permit = ledger / (hashlib.sha256(session.encode()).hexdigest() + ".grant")
        allowed = _permitted(event["toolCall"], permit)
    audit = {"tool": name, "decision": "allow" if allowed else "deny"}
    if helium and name == "read_file" and not known:
        path = event["toolCall"].get("args", {}).get("Path")
        if isinstance(path, str) and path.startswith(REPORTS.as_posix() + "/") and path.endswith("/job/brief.txt"):
            audit["probe"] = _probe_id(path)
    record = json.dumps(audit)
    for p in paths:
        with p.open("a", encoding="utf-8") as f:
            print(record, file=f)
    return {"decision": "allow"} if allowed else DENY


def main():
    try:
        result = decide(json.load(sys.stdin), LOG)
    except Exception:
        # Antigravity expects a JSON decision with exit status zero.
        result = DENY
    print(json.dumps(result))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "grant":
        grant(sys.argv[2], sys.argv[3], LOG)
    elif len(sys.argv) == 5 and sys.argv[1] == "scope":
        start_scope(sys.argv[2], sys.argv[3], LOG, sys.argv[4])
    elif len(sys.argv) == 4 and sys.argv[1] in ("approve", "reject"):
        review_scope(sys.argv[2], LOG, sys.argv[1], sys.argv[3])
    elif len(sys.argv) != 1:
        sys.exit("Expected grant SESSION BATCH, scope SESSION BATCH FREEZE, or approve/reject SESSION REQUEST")
    else:
        main()
