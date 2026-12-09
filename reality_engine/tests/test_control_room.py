"""Control Room: SSD write-limit section (PC W6 limit, 10 Dec 2026 SMART in docs/DISK_HEALTH.md)."""
import json

from reality_engine.scripts import control_room


def _pc(data):
    return next(m for m in data["ssd"]["machines"] if m["model"] == "CT1000P3SSD8")


def _laptop(data):
    return next(m for m in data["ssd"]["machines"] if m["model"].startswith("PM9C1b"))


def test_missing_ledger_falls_back_to_disk_health_readings(tmp_path, monkeypatch):
    monkeypatch.setattr(control_room, "DISK_LEDGER", tmp_path / "missing.jsonl")
    data = control_room.disk_health_summary()
    pc, lap = _pc({"ssd": data}), _laptop({"ssd": data})
    assert pc["wear_pct"] == 9 and pc["tb_written"] == 30.2 and pc["rated_tbw"] == 220
    assert pc["cautious_limit_gb"] == 83.1 and pc["adopted_limit_gb"] == 84
    assert pc["daily_limit_gb"] == 103.9 and pc["w6_gate_gb_day"] == 20 and pc["passes_w6"] is True
    assert pc["c_free_pct"] == 11.9 and "fallback" in pc["source"]
    assert lap["wear_pct"] == 0 and lap["tb_written"] == 1.563 and lap["rated_tbw"] == 300
    assert lap["fallback_limit_gb"] == 192 and lap["uncapped_below_wear_pct"] == 1


def test_ledger_row_overrides_pc_limit_and_volumes(tmp_path, monkeypatch):
    ledger = tmp_path / "disk_health.jsonl"
    rows = [
        {"at": "2026-12-10T10:00:00", "host": "Perfect_Machine", "device": "/dev/sda", "model": "CT1000P3SSD8",
         "wear_pct": 50, "tb_written": 110.0, "rated_tbw": 220},
        {"at": "2026-12-10T10:00:00", "host": "Perfect_Machine", "device": "volumes",
         "volumes": [{"vol": "C", "size_gb": 804, "free_gb": 241, "free_pct": 30.0}]},
        {"at": "2026-12-10T10:00:00", "host": "agavaibh", "device": "cdi", "model": "PM9C1b Samsung 512GB",
         "wear_pct": 0, "tb_written": 2.0, "rated_tbw": 300},
        {"at": "2026-12-10T10:00:00", "host": "agavaibh", "device": "volumes",
         "volumes": [{"vol": "C", "size_gb": 509, "free_gb": 127, "free_pct": 25.0}]},
    ]
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(control_room, "DISK_LEDGER", ledger)
    data = control_room.disk_health_summary()
    pc, lap = _pc({"ssd": data}), _laptop({"ssd": data})
    assert pc["tb_written"] == 110.0 and pc["daily_limit_gb"] == 60.2 and pc["cautious_limit_gb"] == 48.2
    assert pc["c_free_pct"] == 30.0 and "ledger" in pc["source"]
    assert lap["tb_written"] == 2.0 and lap["c_free_pct"] == 25.0


def test_collect_and_render_include_pc_ssd_write_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(control_room, "DISK_LEDGER", tmp_path / "missing.jsonl")
    data = control_room.collect()
    assert _pc(data)["cautious_limit_gb"] == 83.1
    html = control_room.render(data)
    assert "Machines and SSD write limits" in html
    for text in ("CT1000P3SSD8", "30.2", "220", "83.1", "84", "103.9", "20 GB/day W6",
                 "PM9C1b", "Uncapped <1% wear"):
        assert text in html, text
