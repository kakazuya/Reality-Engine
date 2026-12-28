"""A stand-in for the `colab` command and the machine behind it (T-263 tests). No network, no units."""
from __future__ import annotations

import json
import re
from pathlib import Path

from reality_engine.scripts.audio_colab_check import MODELS

ENGINES = ("whisper", "parakeet", "cohere", "nemotron")
SHA = "a" * 64


def engine_items(engine: str, duration: float) -> list:
    if engine == "nemotron":
        return [[0.0, duration, "speaker_0"]]
    step = duration / 500
    return [["word", i * step, (i + 1) * step] for i in range(500)]


class Fake:
    def __init__(self, state: Path | None = None, **faults):
        self.state, self.faults = state, faults
        self.calls, self.files, self.balance, self.count = [], {}, 100.0, {}
        saved = json.loads(state.read_text()) if state and state.exists() else {}
        self.machines = saved.get("machines", {})
        self.heard: list[tuple[str, str]] = []  # (call, engine) the machine actually ran

    def save(self):
        if self.state:
            self.state.write_text(json.dumps({"machines": self.machines, "calls": self.calls}))

    def __call__(self, args: list[str], timeout: float = 0) -> tuple[int, str]:
        op = args[0]
        self.calls.append(op)
        self.count[op] = self.count.get(op, 0) + 1
        session = args[args.index("-s") + 1] if "-s" in args else None
        out = getattr(self, "do_" + op)(args, session)
        self.save()
        return out

    def do_usage(self, args, session):
        if self.faults.get("usage_fails") or self.count["usage"] in self.faults.get("usage_fails_at", ()):
            return 1, "[colab] Warning: failed to fetch compute-unit info"
        balance = self.balance
        if self.count.get("exec", 0) >= self.faults.get("floor_after", 10**9):
            balance = 19.0
        rate = self.faults.get("rate", 1.32) if self.machines else 0
        return 0, f"Current balance: {balance} compute units\nUsage rate: {rate}/hr\nActive assignments: {len(self.machines)}"

    def do_sessions(self, args, session):
        if self.faults.get("invisible") or self.count["sessions"] in self.faults.get("list_empty_at", ()):
            return 0, "[colab] No active sessions found on server."
        if self.faults.get("list_fails"):
            return 1, "boom"
        if not self.machines:
            return 0, "[colab] No active sessions found on server."
        return 0, "\n".join(f"[{n}] {e} | Hardware: T4 | Shape: Standard | Variant: GPU"
                            for n, e in self.machines.items())

    def do_new(self, args, session):
        if self.faults.get("new_503"):
            self.machines[session] = "ep-" + session  # given, then the details could not be fetched
            return 1, "[colab] HTTP 503 while fetching session details."
        if self.faults.get("new_times_out"):
            self.machines[session] = "ep-" + session  # it was given although the answer never came
            return 1, "[colab] Allocation request for T4 timed out."
        if self.faults.get("refused"):
            return 1, "[colab] Backend returned HTTP 503 while allocating T4."
        self.machines[session] = "ep-" + session
        self.files = {}
        return 0, "[colab] Session READY."

    def do_stop(self, args, session):
        if self.faults.get("stop_fails"):
            return 1, "failed"
        for name, endpoint in [] if self.faults.get("invisible") else list(self.machines.items()):
            if session in (name, endpoint):
                del self.machines[name]
                return 0, "[colab] Session terminated."
        return 1, f"[colab] Session '{session}' not found."

    def do_upload(self, args, session):
        self.files[args[-1]] = Path(args[-2]).read_bytes()
        return 0, f"[colab] Uploaded '{args[-2]}' to '{args[-1]}'"

    def do_download(self, args, session):
        data = self.files[args[-2]]
        if self.faults.get("corrupt"):
            data = b"x" * len(data)
        Path(args[-1]).write_bytes(data)
        return 0, f"[colab] Downloaded '{args[-2]}' to '{args[-1]}'"

    def do_exec(self, args, session):
        code = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
        op, payload = re.match(r"# op:(\w+) (.*)", code).groups()
        if self.faults.get("dead") == op:
            return 1, "500 Server Error for url: https://x/y?colab-runtime-proxy-token=eyJab.cd.ef"
        return 0, "OK::" + json.dumps(getattr(self, "op_" + op)(json.loads(payload)))

    def op_arm(self, a):
        return {"armed": not self.faults.get("unarmed"), "gpu": self.faults.get("gpu", "Tesla T4")}

    def put(self, name, data):
        self.files["/content/batch/" + name] = json.dumps(data).encode()

    def op_start(self, a):
        self.started = True
        if self.faults.get("hang"):
            return {"started": True}
        jobs = json.loads(self.files["/content/batch/jobs.json"])
        for job in jobs:
            call, duration = job["id"], 600.0
            refused = self.faults.get("fetch_refused") == call and f"/content/batch/in/{call}.src" not in self.files
            if refused:
                self.put(f"failed/{call}.json", {"reason": "fetch: curl exit 60"})
                continue
            if call in self.faults.get("fails", ()):
                self.put(f"failed/{call}.json", {"reason": self.faults.get("reason", "cohere: RuntimeError: cannot decode")})
                continue
            sha = self.faults.get("sha", {}).get(call, SHA if call == "c1" else call.encode().hex().ljust(64, "0")[:64])
            bound = {"id": call, "isin": job["isin"], "call_date": job["call_date"], "sha256": sha,
                     "code_commit": job["code_commit"]}
            old = self.files.get(f"/content/batch/meta/{call}.json")
            if old and json.loads(old)["sha256"] != sha:  # the worker drops parts of another recording
                for name in [k for k in self.files if k.startswith(f"/content/batch/parts/{call}.")]:
                    del self.files[name]
            self.put(f"meta/{call}.json", {**bound, "duration_s": duration, "chunks": [[0, duration]]})
            for engine in self.faults.get("engines", a["engines"].split(",")):
                have = self.files.get(f"/content/batch/parts/{call}.{engine}.json")
                if have and all(json.loads(have).get(k) == v for k, v in bound.items()):
                    continue  # already heard: the worker does not run that engine again
                self.heard.append((call, engine))
                self.put(f"parts/{call}.{engine}.json", {**bound, "items": engine_items(engine, duration),
                                                         "seconds": 1, "model": MODELS[engine][0],
                                                         "revision": MODELS[engine][1]})
            self.files.pop(f"/content/batch/failed/{call}.json", None)
        return {"started": True}

    def op_poll(self, a):
        prefix = "/content/batch/"
        files = {k[len(prefix):]: [len(v), hash(v)] for k, v in self.files.items()
                 if k.startswith(tuple(prefix + d for d in ("meta/", "parts/", "failed/")))}
        return {"files": files, "steps": [], "done": None if self.faults.get("hang") else "0", "free_gb": 50}
