"""SSD health log (T-248, Shivam 3 Dec 2026): wear, total writes, temperature, unsafe shutdowns, free space.

Reads each NVMe/SATA SSD's own health log through smartmontools (`smartctl -j -a`, needs an elevated
process on Windows), appends one JSON line per drive to the ledger, and prints flags against the
limits in docs/DISK_HEALTH.md. Run daily by a scheduled task; reviewed monthly.

Where smartctl is absent (laptop agavaibh, 9 Dec: its NVMe sits behind the Intel RST VMD driver, which refuses
smartctl's NVMe query, so smartctl was uninstalled) the drive is read with CrystalDiskInfo (`DiskInfo64.exe /CopyExit`,
elevated), whose DiskInfo.txt report carries the raw NVMe health log. The laptop's ssd_budget has no daily cap while
this wear reading stays below 1% (Shivam 9 Dec, ops_rules.json), so the reading must stay fresh (<= 8 days).

    python -m reality_engine.scripts.disk_health            # record + flags
    python -m reality_engine.scripts.disk_health --show 30  # last 30 days per drive, no new record
    python -m reality_engine.scripts.disk_health --from-cdi DiskInfo.txt  # record an existing CrystalDiskInfo report
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

SMARTCTL = Path("C:/Program Files/smartmontools/bin/smartctl.exe")
CDI = Path("C:/Program Files/CrystalDiskInfo/DiskInfo64.exe")  # winget install CrystalDewWorld.CrystalDiskInfo
LEDGER = Path("C:/RealityEngine/ledger/disk_health.jsonl")  # real folder; D:/RealityEngine/ledger is a junction to it

# Rated endurance (TB written) from the maker's datasheet, by model prefix.
# PM9C1b 512 GB (laptop agavaibh): no Samsung datasheet figure found; retailers list 300 TBW. Shivam 9 Dec: assume
# 300 TB (was half, 150, since T-253). Windows and CrystalDiskInfo report the model as "PM9C1b Samsung 512GB".
RATED_TBW = {"CT1000P3SSD8": 220, "WDC PC SN520 SDAPNUW-512G": 300,
             "PM9C1b Samsung 512GB": 300, "SAMSUNG MZVL8512HFLU": 300}
YEARS_BUDGET = 5          # spread the rated writes over this many years -> daily write budget
LIMITS = {"free_pct_min": 20, "wear_pct_max": 80, "temp_c_max": 70, "spare_pct_min": 50}


def smart(dev: str, dtype: str) -> dict:
    r = subprocess.run([str(SMARTCTL), "-j", "-a", "-d", dtype, dev], capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


def rated(model: str) -> int | None:
    return next((v for k, v in RATED_TBW.items() if model.startswith(k)), None)


def volumes() -> list[dict]:
    out = []
    for letter in "CDEFG":
        root = f"{letter}:/"
        if Path(root).exists():
            u = shutil.disk_usage(root)
            out.append({"vol": letter, "size_gb": round(u.total / 1e9), "free_gb": round(u.free / 1e9),
                        "free_pct": round(100 * u.free / u.total, 1)})
    return out


def read_ledger() -> list[dict]:
    if not LEDGER.exists():
        return []
    return [json.loads(x) for x in LEDGER.read_text(encoding="utf-8").splitlines() if x.strip()]


def parse_cdi(text: str) -> list[dict]:
    """NVMe drives in a CrystalDiskInfo DiskInfo.txt report -> ledger rows (without at/host). Raw values are hex;
    data units are 512,000 bytes and the composite temperature is in kelvin (NVMe health log)."""
    rows = []
    for block in re.split(r"\n-{20,}\n \(\d+\) ", text):   # one block per drive heading "(01) <model>"
        model = next((ln.split(":", 1)[1].strip() for ln in block.splitlines() if ln.strip().startswith("Model :")), None)
        raw = {}
        for ln in block.splitlines():
            parts = ln.split(None, 2)
            if len(parts) == 3 and len(parts[0]) == 2 and len(parts[1]) == 12:
                try:
                    raw[parts[2].strip()] = int(parts[1], 16)
                except ValueError:
                    pass
        if not model or "Percentage Used" not in raw:
            continue
        serial = next((ln.split(":", 1)[1].strip() for ln in block.splitlines() if ln.strip().startswith("Serial Number :")), "")
        kelvin = raw.get("Composite Temperature")
        rows.append({"wear_pct": raw["Percentage Used"],
                     "tb_written": round(raw.get("Data Units Written", 0) * 512000 / 1e12, 3),
                     "temp_c": kelvin - 273 if kelvin else None, "spare_pct": raw.get("Available Spare"),
                     "media_errors": raw.get("Media and Data Integrity Errors"), "unsafe_shutdowns": raw.get("Unsafe Shutdowns"),
                     "power_on_hours": raw.get("Power On Hours"), "device": "cdi", "model": model,
                     "serial_tail": serial[-4:], "rated_tbw": rated(model), "reader": "CrystalDiskInfo"})
    return rows


def append(rows: list[dict]) -> None:
    if not LEDGER.parent.exists():  # exists() follows junctions; mkdir(exist_ok) trips on them
        LEDGER.parent.mkdir(parents=True)
    with LEDGER.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def record_cdi(report: Path | None = None) -> list[dict]:
    """Read the drives with CrystalDiskInfo (or an existing report) and append them, with a volumes row."""
    if report is None:
        if not CDI.exists():
            sys.exit("no reader: install smartmontools (winget install smartmontools.smartmontools) or, behind the "
                     "Intel RST VMD driver, CrystalDiskInfo (winget install CrystalDewWorld.CrystalDiskInfo)")
        subprocess.run([str(CDI), "/CopyExit"], check=False)   # writes DiskInfo.txt beside the exe; needs elevation
        report = CDI.parent / "DiskInfo.txt"
    host, now = socket.gethostname(), dt.datetime.now().isoformat(timespec="seconds")
    rows = [dict(r, at=now, host=host) for r in parse_cdi(report.read_text(encoding="utf-8", errors="replace"))]
    if not rows:
        sys.exit(f"no NVMe health log in {report} (CrystalDiskInfo not elevated?)")
    rows.append({"at": now, "host": host, "device": "volumes", "volumes": volumes()})
    append(rows)
    return rows


def record() -> list[dict]:
    if not SMARTCTL.exists():
        return record_cdi()
    scan = json.loads(subprocess.run([str(SMARTCTL), "--scan", "-j"], capture_output=True, text=True).stdout)
    host, now = socket.gethostname(), dt.datetime.now().isoformat(timespec="seconds")
    rows, seen = [], set()
    for d in scan.get("devices", []):
        j = smart(d["name"], d.get("type", "auto"))
        msgs = [m.get("string", "") for m in j.get("smartctl", {}).get("messages", [])]
        if any("access denied" in m.lower() for m in msgs):
            sys.exit("access denied: run from an elevated shell or the elevated scheduled task")
        model = j.get("model_name", "?")
        key = (model, j.get("serial_number", ""))
        if key in seen:  # smartctl --scan can list one disk twice (e.g. /dev/sdb and /dev/csmi0,0)
            continue
        seen.add(key)
        h = j.get("nvme_smart_health_information_log")
        if h:  # NVMe: data units are 512,000 bytes
            row = {"wear_pct": h.get("percentage_used"), "tb_written": round(h.get("data_units_written", 0) * 512000 / 1e12, 3),
                   "temp_c": h.get("temperature"), "spare_pct": h.get("available_spare"),
                   "media_errors": h.get("media_errors"), "unsafe_shutdowns": h.get("unsafe_shutdowns"),
                   "power_on_hours": h.get("power_on_hours")}
        else:  # SATA: rotational disks are recorded for free space only
            row = {"temp_c": j.get("temperature", {}).get("current"), "power_on_hours": j.get("power_on_time", {}).get("hours"),
                   "rotational": j.get("rotation_rate", 0) not in (0, None)}
        row.update({"at": now, "host": host, "device": d["name"], "model": model, "serial_tail": j.get("serial_number", "")[-4:],
                    "rated_tbw": rated(model)})
        rows.append(row)
    vol = {"at": now, "host": host, "device": "volumes", "volumes": volumes()}
    append(rows + [vol])
    return rows + [vol]


def flags(rows: list[dict], history: list[dict]) -> list[str]:
    out = []
    for r in rows:
        if r["device"] == "volumes":
            out += [f"{r['host']} {v['vol']}: only {v['free_pct']}% free (keep >= {LIMITS['free_pct_min']}%)"
                    for v in r["volumes"] if v["free_pct"] < LIMITS["free_pct_min"]]
            continue
        tag = f"{r['host']} {r['model']}"
        if (r.get("wear_pct") or 0) >= LIMITS["wear_pct_max"]:
            out.append(f"{tag}: {r['wear_pct']}% worn - plan a replacement")
        if r.get("media_errors"):
            out.append(f"{tag}: {r['media_errors']} media/integrity errors - back up now, plan a replacement")
        if r.get("spare_pct") is not None and r["spare_pct"] < LIMITS["spare_pct_min"]:
            out.append(f"{tag}: available spare {r['spare_pct']}%")
        if (r.get("temp_c") or 0) > LIMITS["temp_c_max"]:
            out.append(f"{tag}: {r['temp_c']} C at reading time")
        prev = [h for h in history if h.get("host") == r["host"] and h.get("device") == r["device"] and "tb_written" in h]
        if prev and r.get("tb_written") is not None and r.get("rated_tbw"):
            p = prev[-1]
            days = max((dt.datetime.fromisoformat(r["at"]) - dt.datetime.fromisoformat(p["at"])).total_seconds() / 86400, 1e-6)
            gb_day = (r["tb_written"] - p["tb_written"]) * 1000 / days
            budget = r["rated_tbw"] * 1000 / (YEARS_BUDGET * 365)
            r["gb_per_day"] = round(gb_day, 1)
            if days >= 0.9 and gb_day > budget:
                out.append(f"{tag}: wrote {gb_day:.0f} GB/day since {p['at'][:10]} (budget {budget:.0f} GB/day)")
            if (r.get("unsafe_shutdowns") or 0) > (p.get("unsafe_shutdowns") or 0):
                out.append(f"{tag}: {r['unsafe_shutdowns'] - p['unsafe_shutdowns']} new unsafe shutdown(s)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", type=int, help="print the last N days from the ledger and exit")
    ap.add_argument("--from-cdi", type=Path, help="record an existing CrystalDiskInfo DiskInfo.txt report")
    a = ap.parse_args()
    history = read_ledger()
    if a.show:
        cut = (dt.datetime.now() - dt.timedelta(days=a.show)).isoformat()
        for h in history:
            if h["at"] >= cut and h["device"] != "volumes":
                print(h["at"][:16], h["host"], h["model"], "wear", h.get("wear_pct"), "TBW", h.get("tb_written"),
                      "temp", h.get("temp_c"), "unsafe", h.get("unsafe_shutdowns"))
        return 0
    rows = record_cdi(a.from_cdi) if a.from_cdi else record()
    for r in rows:
        if r["device"] != "volumes":
            print(f"{r['host']} {r['model']}: wear {r.get('wear_pct')}%, {r.get('tb_written')} TB written"
                  f" of {r.get('rated_tbw')} rated, {r.get('temp_c')} C, unsafe shutdowns {r.get('unsafe_shutdowns')}")
    fl = flags(rows, history)
    print("FLAGS:" if fl else "no flags")
    for f in fl:
        print(" -", f)
    return 1 if fl else 0


if __name__ == "__main__":
    sys.exit(main())
