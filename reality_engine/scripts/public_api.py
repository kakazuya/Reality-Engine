"""Bounded Responses runner for pre-reviewed public filings and plain source only."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from http.client import HTTPException
from email.utils import parsedate_to_datetime
import time
from threading import Lock
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

IST = timezone(timedelta(hours=5, minutes=30))
CAP = 250_000
MODEL = "gpt-6.3-astra"
AUTH = Path("C:/Users/user1/.codex-api/auth.json")
LEDGER = Path("D:/RealityEngine/controller/role_router/api_usage.jsonl")
PRIOR = (Path("D:/RealityEngine/experiments/deck_trial_20261222/exam_grade/usage.jsonl"),
         Path("D:/RealityEngine/experiments/material_judge60/usage.jsonl"))


def daily_cap(day):
    return 400_000 if day == "2026-12-23" else CAP


SECRET = re.compile(r"(?i)(?<![a-z0-9])sk-[a-z0-9_-]{12,}|bearer\s+\S+|-----BEGIN .*PRIVATE KEY|"
                    r"(?:api[_-]?key|password|access_token)\s*[:=]|owner_private|\.codex-api")
TASKS = {"judge": "Judge the supplied public material against its stated criterion.",
         "extract": "Extract the requested facts from the supplied public material."}


class Stop(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


DAY_CODES = {"insufficient_quota", "billing_hard_limit_reached", "invalid_api_key",
             "billing_not_active", "account_deactivated", "quota_exceeded"}


class RequestError(ValueError):
    def __init__(self, status, code, delay=None):
        self.status = status
        self.delay = delay
        safe = code if isinstance(code, str) and re.fullmatch("[a-z_]{1,64}", code) else "unknown"
        super().__init__(f"HTTP {status} {safe}")


MAX_RETRY_SECONDS = 120


def retry_delay(value):
    """Return an over-limit sentinel without converting unbounded decimal strings."""
    if not isinstance(value, str):
        return 1
    value = value.strip()
    if re.fullmatch("[0-9]+", value):
        digits = value.lstrip("0") or "0"
        return int(digits) if len(digits) <= 3 else MAX_RETRY_SECONDS + 1
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError, IndexError):
        return 1


def error_code(result):
    error = result.get("error") if isinstance(result, dict) else None
    if isinstance(error, dict):
        code = error.get("code") or error.get("type")
        if isinstance(code, str):
            return code
    return "unknown"


def post(endpoint, data):
    if owner_held():
        raise Stop("OpenAI API held by owner ruling")
    try:
        key = json.loads(AUTH.read_bytes())["OPENAI_API_KEY"].strip()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Stop("missing credential") from None
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise Stop("invalid credential")
    try:
        req = Request("https://api.openai.com/v1/responses" + endpoint,
                      json.dumps(data).encode(), {"Authorization": "Bearer " + key,
                                                  "Content-Type": "application/json"})
        with build_opener(NoRedirect).open(req, timeout=90 + data.get("max_output_tokens", 0)/32) as response:
            result = json.load(response)
    except HTTPError as exc:
        try:
            code = error_code(json.load(exc))
        except (HTTPException, OSError, ValueError, TypeError, AttributeError):
            code = "unknown"
        if exc.code == 429 and code == "rate_limit_exceeded":
            raise RequestError(429, code, retry_delay((exc.headers or {}).get("Retry-After"))) from None
        if exc.code in (401, 402, 403, 429) or code in DAY_CODES:
            raise Stop(f"HTTP {exc.code} refusal") from None
        raise RequestError(exc.code, code) from None
    except ValueError:
        raise ValueError("invalid transport or response") from None
    return result


def reported(result):
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return 0
    values = [usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens")]
    a, b, total = [v if type(v) is int and v >= 0 else None for v in values]
    components = a + b if a is not None and b is not None else 0
    return max(components, total or 0)


def stamp():
    return datetime.now(IST).isoformat()


def lines(path):
    if path.exists():
        with path.open(encoding="utf-8-sig") as src:
            for line in src:
                yield json.loads(line)


def append(path, record):
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        out.flush()
        os.fsync(out.fileno())


def count(n):
    if type(n) is not int or n < 0:
        raise Stop("invalid usage")
    return n


def usage(day, ledger=LEDGER, prior=PRIOR):
    used, blocked, last = 0, False, None
    for row in (r for path in prior for r in lines(path)):
        last = max(last or "", row["at"])
        if row["at"][:10] == day:
            used += count(row["in"]) + count(row["out"])
    states, charges = {}, {}
    for row in lines(ledger):
        last = max(last or "", row["at"])
        states[row["id"]] = row
        if row["at"][:10] == day:
            charges[row["id"]] = count(row["tokens"])
            blocked |= row["state"] == "refused"
    used += sum(charges.values())
    return used, blocked, last, states


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def holds(ledger, job=None):
    with lock(ledger):
        states = usage(stamp()[:10], ledger, ())[3]
        pending = {k: v["tokens"] for k, v in states.items() if v["state"] == "pending"}
        if job is not None:
            if job not in pending:
                raise Stop("no such pending hold")
            append(ledger, dict(states[job], state="settled", settled_at=stamp()))
            return {job: pending[job]}
        return pending


def preflight(source, options, completed):
    ready, bad = {}, []
    with source.open("rb") as src:
        for number, raw in enumerate(src, 1):
            if not raw.strip():
                continue
            job = None
            try:
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise Stop("expected object")
                candidate = row.get("id")
                if (isinstance(candidate, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", candidate)
                        and not SECRET.search(candidate)):
                    job = candidate
                if not job:
                    raise Stop("invalid id")
                digest, body = prepare(row, options)
                if job in ready or job in completed:
                    old = completed[job] if job in completed else ready[job][1]
                    if old != digest:
                        raise Stop("changed input")
                    continue
                ready[job] = job, digest, body, row["max_output_tokens"]
            except (Stop, ValueError, TypeError) as exc:
                bad.append(dict(line=number, id=job, reason=str(exc) if isinstance(exc, Stop) else "invalid JSON"))
    if bad:
        print(json.dumps({"invalid": bad}), file=sys.stderr)
    return ready.values(), bad


def prepare(row, options):
    if (set(row) != {"id", "kind", "task", "text", "max_output_tokens"}
            or not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", row["id"])
            or row["kind"] not in ("public_filing", "project_code")
            or row["task"] not in TASKS or not isinstance(row["text"], str)
            or not row["text"].strip() or SECRET.search(row["text"])
            or not 16 <= count(row["max_output_tokens"]) <= 16384):
        raise Stop("invalid or sensitive input")
    payload = dict(row, options=options) if options else row
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    body = dict(model=MODEL, instructions=options.get("criterion", TASKS[row["task"]]), input=row["text"])
    if "schema" in options:
        body["text"] = {"format": dict(type="json_schema", name="answer", strict=True, schema=options["schema"])}
    return digest, body


def run(source, output, cap=None, *, ledger=LEDGER, prior=PRIOR, request=post,
        workers=1, options=None):
    options = {} if options is None else options
    if (type(workers) is not int or not 1 <= workers <= 8 or not isinstance(options, dict)
            or options.keys() - {"criterion", "schema"} or SECRET.search(json.dumps(options))
            or ("criterion" in options and (not isinstance(options["criterion"], str)
                                            or not options["criterion"].strip()))
            or ("schema" in options and (not isinstance(options["schema"], dict)
                                         or options["schema"].get("type") != "object"))):
        raise Stop("invalid batch options")
    if len({p.resolve() for p in (source, output, ledger, *prior, AUTH)}) != 4 + len(prior):
        raise Stop("paths must be distinct")
    if request is post and owner_held():
        raise Stop("OpenAI API held by owner ruling")  # before any token hold is recorded
    with lock(ledger):
        day = stamp()[:10]
        cap = daily_cap(day) if cap is None else cap
        if not 0 < cap <= daily_cap(day):
            raise Stop("invalid daily cap")
        used, blocked, _, states = usage(day, ledger, prior)
        completed = {r["id"]: r["digest"] for r in lines(output)}
        if blocked:
            raise Stop("daily stop")
        mutex = Lock()
        failures = []
        fatal = []
        ready, bad = preflight(source, options, completed)
        waiting = []

        def release(entry):
            """Caller holds mutex. No generation occurred, so this ID can be retried."""
            nonlocal used
            if entry["tokens"]:
                append(ledger, dict(entry, state="released", tokens=0))
                used -= entry["tokens"]

        def call(entry, endpoint, body):
            """Only the transport can signal a global refusal. Never swallow ledger errors."""
            nonlocal used
            for attempt in range(3):
                if fatal or stamp()[:10] != day:
                    with mutex:
                        release(entry)
                        failures.append((entry["id"], "dispatch stopped"))
                    return None
                try:
                    result = request(endpoint, body)
                    if not isinstance(result, dict):
                        raise ValueError("invalid response")
                except RequestError as exc:
                    limited = exc.status == 429 and exc.delay is not None
                    if limited and attempt < 2 and 0 <= exc.delay <= MAX_RETRY_SECONDS:
                        time.sleep(exc.delay)
                        continue
                    with mutex:
                        if limited or exc.status in (400, 404):
                            release(entry)
                        failures.append((entry["id"], str(exc)))
                        if limited or (exc.status == 400 and "schema" in options):
                            fatal.append(f"batch stopped: {exc}")
                    return None
                except Stop as exc:
                    with mutex:
                        fatal.append(str(exc))
                        append(ledger, dict(entry, state="refused", tokens=0))
                        used -= entry["tokens"]
                    return None
                except (HTTPException, URLError, OSError, ValueError, KeyError, TypeError) as exc:
                    timeout = isinstance(getattr(exc, "reason", exc), TimeoutError)
                    with mutex:
                        failures.append((entry["id"], "timeout" if timeout else "request error"))
                    return None
                if error_code(result) in DAY_CODES:
                    with mutex:
                        charge = reported(result) or entry["tokens"]
                        append(ledger, dict(entry, state="refused", tokens=charge))
                        used += charge - entry["tokens"]
                        fatal.append("billing or credential refusal")
                    return None
                return result

        def process(item):
            nonlocal used
            job, digest, body, limit = item
            with mutex:
                if fatal:
                    return
                if stamp()[:10] != day or used + limit >= cap:
                    waiting.append(item)
                    return
            entry = dict(id=job, at=stamp(), digest=digest, tokens=0, state="pending")
            estimate = call(entry, "/input_tokens", body)
            if estimate is None:
                return
            n = estimate.get("input_tokens") if isinstance(estimate, dict) else None
            with mutex:
                if fatal:
                    return
                if type(n) is not int or n <= 0:
                    failures.append((job, "invalid count"))
                    return
                if stamp()[:10] != day or used + n + limit > cap:
                    waiting.append(item)
                    return
                entry["tokens"] = n + limit
                append(ledger, entry)
                used += entry["tokens"]
            result = call(entry, "", dict(body, store=False, reasoning={"effort": "low"},
                                          max_output_tokens=limit))
            if result is None:
                return
            charge = reported(result)
            refusal = result.get("error") or any(
                isinstance(part, dict) and part.get("type") == "refusal"
                for msg in (result.get("output") if isinstance(result.get("output"), list) else [])
                if isinstance(msg, dict) and isinstance(msg.get("content"), list)
                for part in (msg.get("content") or []))
            if refusal:
                with mutex:
                    if charge:
                        append(ledger, dict(entry, state="unresolved", tokens=charge))
                        used += charge - entry["tokens"]
                    failures.append((job, "refusal"))
                return
            try:
                u = result["usage"]
                total = count(u["input_tokens"]) + count(u["output_tokens"])
                if not total or total != u["total_tokens"]:
                    raise ValueError("inconsistent usage")
                text = "".join(part["text"] for msg in result["output"] if msg["type"] == "message"
                               for part in msg["content"] if part["type"] == "output_text")
                if result["status"] != "completed" or not text.strip():
                    raise ValueError("incomplete")
                if "schema" in options and not isinstance(json.loads(text), dict):
                    raise ValueError("expected object")
            except (Stop, ValueError, TypeError, KeyError):
                with mutex:
                    if charge > entry["tokens"]:
                        append(ledger, dict(entry, state="unresolved", tokens=charge))
                        used += charge - entry["tokens"]
                    failures.append((job, "invalid response"))
                return
            with mutex:
                append(output, dict(id=job, digest=digest, text=text))
                append(ledger, dict(entry, state="done", tokens=total,
                                    input=u["input_tokens"], output=u["output_tokens"]))
                used += total - entry["tokens"]

        pending = []
        for item in ready:
            job = item[0]
            if job in states and states[job]["state"] not in ("refused", "released"):
                failures.append((job, "reconcile existing job before retry"))
            else:
                pending.append(item)
        pending = iter(pending)
        deferred = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            if "schema" in options:
                first = next(pending, None)
                if first:
                    process(first)
                    deferred.extend(item[0] for item in waiting)
            while not fatal and (batch := list(islice(pending, workers))):
                while batch and not fatal:
                    waiting = []
                    list(pool.map(process, batch))
                    if len(waiting) == len(batch):
                        deferred.extend(item[0] for item in waiting)
                        break
                    batch = waiting
        if failures:
            print(json.dumps({"unresolved": failures}), file=sys.stderr)
        if fatal:
            raise Stop(fatal[0])
        if deferred:
            print(json.dumps({"deferred": deferred}), file=sys.stderr)
            raise Stop("daily stop")
        if failures:
            active = usage(day, ledger, ())[3]
            if any(active.get(job, {}).get("state") == "pending" for job, _ in failures):
                raise Stop("reconcile pending jobs before retry")
            raise Stop("review unresolved jobs")
        if bad:
            raise Stop("invalid or changed input rows")
    return used


def owner_held(policy=Path(__file__).with_name("role_router.json")):
    """True while the owner forbids OpenAI API use. An unreadable policy also holds."""
    try:
        return "openai_api" in json.loads(policy.read_bytes()).get("owner_hold", [])
    except (OSError, ValueError, AttributeError, TypeError):
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:2] == ["holds"]:
        parser.add_argument("--settle", metavar="ID")
        args = parser.parse_args(sys.argv[2:])
        try:
            print(json.dumps(holds(LEDGER, args.settle)))
            return 0
        except (Stop, ValueError, OSError, KeyError, TypeError):
            print("Pending hold unavailable or ledger invalid", file=sys.stderr)
            return 1
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cap", type=int)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--options", type=Path, help="file containing optional criterion and schema")
    parser.add_argument("--reviewed-public", required=True, action="store_true")
    args = parser.parse_args()
    if owner_held():
        print("OpenAI API held by owner ruling", file=sys.stderr)
        return 1
    try:
        options = json.loads(args.options.read_bytes()) if args.options else {}
        print("Daily tokens including holds", run(args.input, args.output, args.cap,
                                                  workers=args.workers, options=options))
    except Stop as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Check input, credential, network and pending holds. No automatic retry.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
