"""Offline watchdog freshness and scheduler definition checks."""
import os
from pathlib import Path
import subprocess

from reality_engine.scripts import patrol


def test_age_boundary_and_missing_report(tmp_path):
    p = tmp_path / "report.md"
    assert patrol.watchdog_alert(p, 1000)["state"] == "failed"
    p.touch()
    os.utime(p, (400, 400))
    assert patrol.watchdog_alert(p, 1000) is None
    row = patrol.watchdog_alert(p, 1001)
    assert patrol.check(row)["machine"] == "PC"
    lines, *_ = patrol.changes([row], {}, {}, {}, 1001)
    assert len(lines.splitlines()) == 1 and "resource-watchdog" in lines
    assert patrol.present([row], {}, {}, {}, 1001)[0][0]["kind"] == "failed"


def test_hidden_definition():
    if os.name != "nt":
        return
    script = Path(patrol.__file__).with_name("install_watchdog_task.ps1")
    subprocess.run(["pwsh.exe", "-NoProfile", "-NonInteractive", "-File", str(script),
                    "-CheckOnly"], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
