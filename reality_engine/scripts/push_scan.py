"""Gate before an unattended push: the GitHub repo is public (checked 8 Dec 2026).

Scans the lines added in ``origin/main..main`` for credential shapes, private keys and the values of
secret-looking environment variables. Prints the kinds found (never the values); exit 1 means do not push.

    python -m reality_engine.scripts.push_scan
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

PATTERNS = {
    "api key": r"\b(sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|"
               r"xox[abprs]-[A-Za-z0-9-]{10,}|hf_[A-Za-z0-9]{30,}|nvapi-[A-Za-z0-9_-]{20,})",
    "secret assignment": r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*['\"][A-Za-z0-9_\-/+]{16,}['\"]",
    "private key": r"BEGIN [A-Z ]*PRIVATE KEY",
}


def scan(patch: str, environ: dict[str, str]) -> list[str]:
    added = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++"))
    found = [name for name, pattern in PATTERNS.items() if re.search(pattern, added)]
    found += [f"value of {k}" for k, v in environ.items()
              if re.search("KEY|TOKEN|SECRET|PASSWORD", k) and len(v) >= 16 and v in patch]
    return found


def main() -> int:
    done = subprocess.run(["git", "log", "-p", "--no-color", "-m", "origin/main..main"], capture_output=True)
    if done.returncode:
        print("push_scan: git log failed; do not push")
        return 1
    found = scan(done.stdout.decode("utf-8", "replace"), dict(os.environ))
    print("push_scan: " + ("DO NOT PUSH: " + ", ".join(found) if found else "clean"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
