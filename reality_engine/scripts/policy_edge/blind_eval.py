"""Blind 10-policy test: freeze policies and evaluate frozen predictions.

Subcommands::

    python -B -m reality_engine.scripts.policy_edge.blind_eval freeze-policies \
        --out-dir D:/RealityEngine/experiments/policy_edge_20261223
    python -B -m reality_engine.scripts.policy_edge.blind_eval evaluate \
        --predictions SIDE/predictions.json --predictions-sha256 <hex> \
        --policies SIDE/blind_policies.json --policies-sha256 <hex> \
        --out-dir SIDE

All production stores are opened read-only through ``connect_ro``.  Outputs are
guarded by :func:`reality_engine.scripts.policy_edge.guard_output_path`.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import re
import sqlite3
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from reality_engine.db.readonly import QueryTimeout, connect_ro
from reality_engine.scripts.policy_edge import (
    DEFAULT_ANN_DB,
    DEFAULT_EI_DB,
    DEFAULT_SIDE_DIR,
    ensure_side_dir,
    guard_output_path,
)


class BlindEvalError(ValueError):
    """Raised when blind-test inputs, hashes or policies violate the protocol."""


# ---------------------------------------------------------------------------
# Exact 10 policies from POLICY_EDGE_PLAN.md Section 5
# ---------------------------------------------------------------------------

POLICY_SPECS: tuple[dict[str, Any], ...] = (
    {
        "policy_id": "P01",
        "t0": "2024-07-23",
        "first_td": "2024-07-23",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [771, 8534],
        "label": "Union Budget: Gold & silver BCD cut 15% -> 6%",
        "primary_stress": "Two-sided: jeweller demand (+) vs unhedged inventory/gold-loan LTV (-)",
    },
    {
        "policy_id": "P02",
        "t0": "2024-07-23",
        "first_td": "2024-07-23",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [589],
        "label": "Union Budget: Prawn/shrimp & fish feed BCD cut 15% -> 5%",
        "primary_stress": "Non-index small/mid-cap discovery + feed vs exporter pass-through",
    },
    {
        "policy_id": "P03",
        "t0": "2024-07-23",
        "first_td": "2024-07-23",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [601, 763],
        "label": "Union Budget: Solar cell/module capital goods BCD 7.5% -> Nil",
        "primary_stress": "Module/cell makers (+) vs 2nd-order glass/EPC & importers",
    },
    {
        "policy_id": "P04",
        "t0": "2025-02-01",
        "first_td": "2025-02-03",
        "announcement_timing": "pre_or_intraday",
        "source_table": "macro_events",
        "source_ids": ["NUCLEAR_MISSION"],
        "label": "Union Budget: Nuclear Energy Mission (Rs 20,000 cr SMRs, 100 GW/2047)",
        "primary_stress": "1st/2nd-order nuclear EPC/alloys + long-horizon timing cap",
    },
    {
        "policy_id": "P05",
        "t0": "2025-02-07",
        "first_td": "2025-02-07",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [21223, 21296],
        "label": "RBI MPC: Policy repo rate cut 25 bps (6.50% -> 6.25%)",
        "primary_stress": "Opposite signs: EBLR banks (NIM -) vs fixed-rate NBFCs / realty (+)",
    },
    {
        "policy_id": "P06",
        "t0": "2025-03-07",
        "first_td": "2025-03-07",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [5158],
        "label": "Karnataka Budget: Rs 200 cap on cinema ticket prices",
        "primary_stress": "Pure negative + state-level geography share (Karnataka screens only)",
    },
    {
        "policy_id": "P07",
        "t0": "2025-04-21",
        "first_td": "2025-04-21",
        "announcement_timing": "post_close",
        "source_table": "macro_events",
        "source_ids": ["STEEL_SAFEGUARD_DUTY"],
        "label": "12% Safeguard Duty on flat steel imports (stainless excluded)",
        "primary_stress": "1st-order steelmakers (+) vs 2nd-order wagon/auto OEMs (-) & exception",
    },
    {
        "policy_id": "P08",
        "t0": "2026-01-29",
        "first_td": "2026-01-29",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [13598],
        "label": "PLI MMF & Technical Textiles thresholds halved (300->150 cr, 25%->10%)",
        "primary_stress": "Segment specificity: MMF/tech-textiles (+) vs pure cotton spinners (none)",
    },
    {
        "policy_id": "P09",
        "t0": "2026-02-01",
        "first_td": "2026-02-02",
        "announcement_timing": "pre_or_intraday",
        "source_table": "policy_events",
        "source_ids": [8769, 10507, 10511, 10518],
        "label": "Union Budget: Electronics Components/White Goods/Auto PLI hikes; MeitY PLI cut",
        "primary_stress": "Within-sector contrast: component makers (+) vs mobile-assembly taper (-)",
    },
    {
        "policy_id": "P10",
        "t0": "2026-02-03",
        "first_td": "2026-02-03",
        "announcement_timing": "pre_or_intraday",
        "source_table": "macro_events",
        "source_ids": ["US_TARIFF_TEXTILE_RELIEF"],
        "label": "India-US interim trade deal: US tariff cut 50% -> 18%",
        "primary_stress": "Geography share: US-export apparel/home-textiles (+) + 2nd-order yarn/machinery",
    },
)

POLICY_IDS: tuple[str, ...] = tuple(s["policy_id"] for s in POLICY_SPECS)


# ---------------------------------------------------------------------------
# Hash / frozen file helpers
# ---------------------------------------------------------------------------

_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_sha(value: str) -> str:
    value = str(value).strip()
    if not _SHA_RE.match(value):
        raise BlindEvalError(f"invalid SHA-256 hex digest: {value!r}")
    return value.lower()


def read_sha256_file(path: str | Path) -> str:
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise BlindEvalError(f"empty SHA-256 file: {path}")
    return _normalize_sha(text.split()[0])


def _resolve_expected_sha(
    path: Path,
    *,
    expected_sha: str | None,
    sha_file: str | Path | None,
    sidecar_names: Iterable[str],
) -> str:
    if expected_sha:
        return _normalize_sha(expected_sha)
    if sha_file:
        sha_path = Path(sha_file)
        if not sha_path.exists():
            raise BlindEvalError(f"SHA-256 file not found: {sha_path}")
        return read_sha256_file(sha_path)
    for name in sidecar_names:
        candidate = path.parent / name if not str(name).startswith(str(path)) else Path(name)
        if candidate.exists():
            return read_sha256_file(candidate)
    raise BlindEvalError(
        f"SHA-256 verification required for {path}: pass expected digest or a sidecar (.sha256) file"
    )


def verify_file_sha256(path: str | Path, expected_sha: str) -> str:
    p = Path(path)
    if not p.exists():
        raise BlindEvalError(f"file not found: {p}")
    expected = _normalize_sha(expected_sha)
    actual = sha256_file(p)
    if actual != expected:
        raise BlindEvalError(f"SHA-256 mismatch for {p}: expected {expected}, got {actual}")
    return actual


# ---------------------------------------------------------------------------
# Text-date parsing, cleaning and PIT guard
# ---------------------------------------------------------------------------

_MONTH_PATTERN = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_NUM = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_ISO_FULL_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_PATTERN + r"\.?,?\s+(\d{4})(?!\d)", re.I)
_MDY_RE = re.compile(_MONTH_PATTERN + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\d)", re.I)

_AUDIT_TEXT_RE = re.compile(
    r"(sources?\s*:|macro_event_sources|ripple_effects|unverified|fixture|"
    r"primary\s+effect|\brelief\s+\d+(?:\.\d+)?\s*%|audit\s+annotation)",
    re.I,
)


def _safe_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _extract_full_dates(text: Any) -> list[str]:
    """Extract ISO and natural-language full calendar dates from *text*."""

    s = str(text or "")
    found: set[str] = set()
    for m in _ISO_FULL_RE.finditer(s):
        iso = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            found.add(iso)
    for m in _DMY_RE.finditer(s):
        month = _MONTH_NUM.get(m.group(2).lower())
        if month:
            iso = _safe_date(int(m.group(3)), month, int(m.group(1)))
            if iso:
                found.add(iso)
    for m in _MDY_RE.finditer(s):
        month = _MONTH_NUM.get(m.group(1).lower())
        if month:
            iso = _safe_date(int(m.group(3)), month, int(m.group(2)))
            if iso:
                found.add(iso)
    return sorted(found)


def _clean_source_text(text: Any, t0: str) -> str:
    """Drop audit annotations and clauses containing post-t0 dates from source prose."""

    raw = str(text or "").strip()
    if not raw:
        return ""
    parts = [p.strip() for p in re.split(r"(?<=[.;])\s+|\s*\|\s*|\s*;\s*", raw) if p and p.strip()]
    kept: list[str] = []
    for part in parts:
        if _AUDIT_TEXT_RE.search(part):
            continue
        if any(d > t0 for d in _extract_full_dates(part)):
            continue
        kept.append(part)
    return "; ".join(kept).strip()


def _assert_no_post_t0_dates(obj: Any, t0: str, policy_id: str, path: str = "document") -> None:
    """Fail closed if any string field in the frozen payload contains a date > t0."""

    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_post_t0_dates(v, t0, policy_id, f"{path}.{k}")
        return
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_post_t0_dates(item, t0, policy_id, f"{path}[{i}]")
        return
    if isinstance(obj, str):
        for iso in _extract_full_dates(obj):
            if iso > t0:
                raise BlindEvalError(
                    f"{policy_id} post-t0 date {iso} in frozen source field {path} "
                    f"(t0={t0}): {obj[:160]!r}"
                )


# ---------------------------------------------------------------------------
# Freeze policies
# ---------------------------------------------------------------------------


def extract_frozen_policies(ei_db: str | Path = DEFAULT_EI_DB) -> dict[str, Any]:
    """Extract P01-P10 clean source rows with every date strictly <= t0."""

    con = connect_ro(ei_db, timeout_s=20.0)
    try:
        policies: list[dict[str, Any]] = []
        for spec in POLICY_SPECS:
            t0 = spec["t0"]
            timing = spec.get("announcement_timing")
            if timing not in {"pre_or_intraday", "post_close"}:
                raise BlindEvalError(f"{spec['policy_id']} invalid announcement_timing {timing!r}")
            docs: list[dict[str, Any]] = []
            if spec["source_table"] == "policy_events":
                for sid in spec["source_ids"]:
                    row = con.execute(
                        "SELECT id, published_at, title, policy_name, instrument, stage, "
                        "direction_for_industry, sectors, companies, products, amount_inr_crore, "
                        "old_value, new_value, unit, effective_date, end_date, geography, quote, "
                        "quote_ok FROM policy_events WHERE id = ? AND substr(published_at, 1, 10) <= ?",
                        (int(sid), t0),
                    ).fetchone()
                    if row is None:
                        exists = con.execute(
                            "SELECT published_at FROM policy_events WHERE id = ?", (int(sid),)
                        ).fetchone()
                        if exists is not None and str(exists[0])[:10] > t0:
                            raise BlindEvalError(
                                f"{spec['policy_id']} source policy_events#{sid} is dated "
                                f"{exists[0]} > t0 {t0}"
                            )
                        raise BlindEvalError(
                            f"{spec['policy_id']} source policy_events#{sid} missing from {ei_db}"
                        )
                    published = str(row[1] or "")
                    if published[:10] > t0:
                        raise BlindEvalError(f"{spec['policy_id']} post-t0 document rejected")
                    quote_ok = row[18]
                    quote = row[17] if (quote_ok == 1 and row[17]) else None
                    effective_date = row[14]
                    if effective_date and _extract_full_dates(effective_date) and any(
                        d > t0 for d in _extract_full_dates(effective_date)
                    ):
                        effective_date = None
                    end_date = row[15]
                    if end_date and _extract_full_dates(end_date) and any(
                        d > t0 for d in _extract_full_dates(end_date)
                    ):
                        end_date = None
                    doc = {
                        "source_table": "policy_events",
                        "source_id": int(row[0]),
                        "published_at": row[1],
                        "title": row[2],
                        "policy_name": row[3],
                        "instrument": row[4],
                        "stage": row[5],
                        "direction_for_industry": row[6],
                        "sectors": row[7],
                        "companies": row[8],
                        "products": row[9],
                        "amount_inr_crore": row[10],
                        "old_value": row[11],
                        "new_value": row[12],
                        "unit": row[13],
                        "effective_date": effective_date,
                        "end_date": end_date,
                        "geography": row[16],
                        "quote": quote,
                        "quote_ok": quote_ok,
                    }
                    _assert_no_post_t0_dates(doc, t0, spec["policy_id"])
                    docs.append(doc)
            elif spec["source_table"] == "macro_events":
                for sid in spec["source_ids"]:
                    row = con.execute(
                        "SELECT event_id, event_name, category, event_date, summary "
                        "FROM macro_events WHERE event_id = ? AND substr(event_date, 1, 10) <= ?",
                        (str(sid), t0),
                    ).fetchone()
                    if row is None:
                        exists = con.execute(
                            "SELECT event_date FROM macro_events WHERE event_id = ?", (str(sid),)
                        ).fetchone()
                        if exists is not None and str(exists[0])[:10] > t0:
                            raise BlindEvalError(
                                f"{spec['policy_id']} source macro_events:{sid} is dated "
                                f"{exists[0]} > t0 {t0}"
                            )
                        raise BlindEvalError(
                            f"{spec['policy_id']} source macro_events:{sid} missing from {ei_db}"
                        )
                    if str(row[3])[:10] > t0:
                        raise BlindEvalError(f"{spec['policy_id']} post-t0 document rejected")
                    cleaned_summary = _clean_source_text(row[4], t0)
                    doc = {
                        "source_table": "macro_events",
                        "source_id": row[0],
                        "event_name": row[1],
                        "category": row[2],
                        "event_date": row[3],
                        "summary": cleaned_summary,
                    }
                    _assert_no_post_t0_dates(doc, t0, spec["policy_id"])
                    docs.append(doc)
            else:
                raise BlindEvalError(f"unknown source_table {spec['source_table']!r}")
            policy_rec = {
                "policy_id": spec["policy_id"],
                "t0": t0,
                "announcement_timing": timing,
                "label": spec["label"],
                "primary_stress": spec["primary_stress"],
                "source_table": spec["source_table"],
                "source_ids": spec["source_ids"],
                "documents": docs,
            }
            _assert_no_post_t0_dates(policy_rec, t0, spec["policy_id"])
            policies.append(policy_rec)
    finally:
        con.close()
    return {
        "schema_version": 1,
        "blind_test": "POLICY_EDGE_PLAN Section 5: 10 past Indian policies (2024-2026)",
        "cutoff_rule": "every source document date <= policy t0; zero post-t0 dates or audit text",
        "policies": policies,
    }


def freeze_policies(
    ei_db: str | Path = DEFAULT_EI_DB,
    out_dir: str | Path = DEFAULT_SIDE_DIR,
) -> dict[str, Any]:
    """Write ``blind_policies.json`` + ``BLIND_POLICIES.sha256`` under guarded side dir."""

    payload = extract_frozen_policies(ei_db)
    out_path = guard_output_path(Path(out_dir) / "blind_policies.json")
    sha_path = guard_output_path(Path(out_dir) / "BLIND_POLICIES.sha256")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    out_path.write_text(text, encoding="utf-8")
    digest = sha256_file(out_path)
    sha_path.write_text(f"{digest}  blind_policies.json\n", encoding="utf-8")
    return {
        "policies_path": str(out_path),
        "sha256_path": str(sha_path),
        "sha256": digest,
        "policy_count": len(payload["policies"]),
        "policy_ids": [p["policy_id"] for p in payload["policies"]],
    }


def load_frozen_policies(
    policies_path: str | Path,
    *,
    expected_sha256: str | None = None,
    sha_file: str | Path | None = None,
) -> tuple[dict[str, Any], str]:
    p = Path(policies_path)
    if not p.exists():
        raise BlindEvalError(f"frozen policies not found: {p}")
    expected = _resolve_expected_sha(
        p,
        expected_sha=expected_sha256,
        sha_file=sha_file,
        sidecar_names=(p.name + ".sha256", p.with_suffix(".sha256").name, "BLIND_POLICIES.sha256"),
    )
    actual = verify_file_sha256(p, expected)
    payload = json.loads(p.read_text(encoding="utf-8"))
    policies = payload.get("policies") or []
    ids = [x.get("policy_id") for x in policies]
    if ids != list(POLICY_IDS):
        raise BlindEvalError(f"frozen policies must contain {list(POLICY_IDS)} in order; got {ids}")
    for p in policies:
        if p.get("announcement_timing") not in {"pre_or_intraday", "post_close"}:
            raise BlindEvalError(
                f"frozen policy {p.get('policy_id')} missing valid announcement_timing"
            )
    return payload, actual


# ---------------------------------------------------------------------------
# Predictions validation
# ---------------------------------------------------------------------------

ALLOWED_DIRECTIONS = {"gain", "lose", "mixed", "insufficient_proof"}
ALLOWED_CONFIDENCE = {"high", "medium", "low"}
ALLOWED_ORDERS = {"1st", "2nd"}

HORIZON_MAP = {
    "short_1_20d": 5,
    "medium_1_4q": 20,
    "long_1y_plus": 60,
    "1_5d": 5,
    "1_3m": 20,
    "6_12m": 60,
    "t+5": 5,
    "t+20": 20,
    "t+60": 60,
}


def normalize_horizon(value: Any) -> int:
    if isinstance(value, bool):
        raise BlindEvalError(f"invalid horizon {value!r}")
    if isinstance(value, int):
        if 1 <= value <= 60:
            return value
        raise BlindEvalError(f"horizon days must be 1..60, got {value!r}")
    s = str(value or "").strip().lower()
    if s in HORIZON_MAP:
        return HORIZON_MAP[s]
    m = re.match(r"^t\+(\d+)$", s)
    if m and 1 <= int(m.group(1)) <= 60:
        return int(m.group(1))
    if s.isdigit() and 1 <= int(s) <= 60:
        return int(s)
    raise BlindEvalError(f"unsupported horizon {value!r}")


def load_predictions(
    predictions_path: str | Path,
    *,
    expected_sha256: str | None = None,
    sha_file: str | Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    p = Path(predictions_path)
    if not p.exists():
        raise BlindEvalError(f"predictions file not found: {p}")
    expected = _resolve_expected_sha(
        p,
        expected_sha=expected_sha256,
        sha_file=sha_file,
        sidecar_names=(p.name + ".sha256", p.with_suffix(".sha256").name, "PREDICTIONS.sha256"),
    )
    actual = verify_file_sha256(p, expected)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        payload = {"predictions": raw}
    elif isinstance(raw, dict):
        payload = raw
    else:
        raise BlindEvalError("predictions JSON must be an object or list")
    preds_in = payload.get("predictions")
    if not isinstance(preds_in, list):
        raise BlindEvalError("predictions JSON must contain a 'predictions' list")

    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for i, item in enumerate(preds_in):
        if not isinstance(item, dict):
            raise BlindEvalError(f"prediction #{i} must be an object")
        missing = [
            k
            for k in (
                "policy_id",
                "isin",
                "order",
                "direction",
                "horizon",
                "confidence",
                "probability",
                "reason",
            )
            if k not in item
        ]
        if missing:
            raise BlindEvalError(f"prediction #{i} missing required keys: {missing}")
        pid = str(item["policy_id"]).strip()
        if pid not in POLICY_IDS:
            raise BlindEvalError(f"prediction #{i} unknown policy_id {pid!r}")
        isin = str(item["isin"]).strip().upper()
        if not isin:
            raise BlindEvalError(f"prediction #{i} blank isin")
        order = str(item["order"]).strip()
        if order not in ALLOWED_ORDERS:
            raise BlindEvalError(f"prediction #{i} order must be 1st or 2nd, got {order!r}")
        direction = str(item["direction"]).strip()
        if direction not in ALLOWED_DIRECTIONS:
            raise BlindEvalError(f"prediction #{i} invalid direction {direction!r}")
        confidence = str(item["confidence"]).strip()
        if confidence not in ALLOWED_CONFIDENCE:
            raise BlindEvalError(f"prediction #{i} invalid confidence {confidence!r}")
        horizon_days = normalize_horizon(item["horizon"])
        prob = item["probability"]
        if direction == "insufficient_proof":
            if prob is not None:
                if isinstance(prob, bool) or not isinstance(prob, (int, float)) or not (0 <= float(prob) <= 1):
                    raise BlindEvalError(f"prediction #{i} probability must be 0..1 or null")
                prob = float(prob)
        else:
            if isinstance(prob, bool) or not isinstance(prob, (int, float)):
                raise BlindEvalError(
                    f"prediction #{i} probability 0..1 is required for direction {direction}"
                )
            prob = float(prob)
            if not (0.0 <= prob <= 1.0):
                raise BlindEvalError(f"prediction #{i} probability out of range: {prob}")
            if confidence == "low" and prob > 0.55 + 1e-9:
                raise BlindEvalError(
                    f"prediction #{i} low confidence probability must be capped <= 0.55, got {prob}"
                )
        reason = str(item["reason"] or "").strip()
        if not reason:
            raise BlindEvalError(f"prediction #{i} reason is required")
        key = (pid, isin, order)
        if key in seen:
            raise BlindEvalError(f"duplicate prediction key {key}")
        seen.add(key)
        entry = dict(item)
        entry.update(
            {
                "policy_id": pid,
                "isin": isin,
                "order": order,
                "direction": direction,
                "confidence": confidence,
                "horizon": item["horizon"],
                "horizon_days": horizon_days,
                "probability": prob,
                "reason": reason,
            }
        )
        cleaned.append(entry)
    meta = {k: v for k, v in payload.items() if k != "predictions"}
    return cleaned, meta, actual


def _load_negative_controls(
    payload_meta: dict[str, Any], controls_path: str | Path | None = None
) -> list[dict[str, Any]]:
    controls: list[dict[str, Any]] = []
    raw_controls = payload_meta.get("negative_controls") or []
    if controls_path:
        extra = json.loads(Path(controls_path).read_text(encoding="utf-8"))
        if isinstance(extra, dict):
            extra = extra.get("negative_controls") or []
        if not isinstance(extra, list):
            raise BlindEvalError("controls JSON must be a list or object with negative_controls")
        raw_controls = list(raw_controls) + list(extra)
    for i, c in enumerate(raw_controls):
        if not isinstance(c, dict) or "policy_id" not in c or "isin" not in c:
            raise BlindEvalError(f"negative control #{i} must have policy_id and isin")
        pid = str(c["policy_id"]).strip()
        if pid not in POLICY_IDS:
            raise BlindEvalError(f"negative control #{i} unknown policy_id {pid!r}")
        controls.append(
            {
                "policy_id": pid,
                "isin": str(c["isin"]).strip().upper(),
                "reason": str(c.get("reason") or ""),
            }
        )
    return controls


# ---------------------------------------------------------------------------
# Price / benchmark / confounder helpers
# ---------------------------------------------------------------------------


def _parse_iso(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1)).isoformat()
    except ValueError:
        return None


def _load_benchmark(
    ei_con: sqlite3.Connection,
    benchmark_index: str,
    start_date: str,
    end_date: str,
) -> tuple[dict[str, float], list[str], str]:
    """Return (date->close, sorted calendar dates, source label)."""

    candidates = [benchmark_index]
    if benchmark_index.lower() not in {"nifty 500", "nifty 50"}:
        candidates += ["Nifty 500", "Nifty 50"]
    elif benchmark_index.lower() == "nifty 500":
        candidates.append("Nifty 50")

    for name in candidates:
        try:
            rows = ei_con.execute(
                "SELECT date, close FROM mkt_nse_index_daily "
                "WHERE index_name = ? AND date >= ? AND date <= ? ORDER BY date",
                (name, start_date, end_date),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        series: dict[str, float] = {}
        for d, close in rows:
            iso = _parse_iso(d)
            if iso and close is not None:
                try:
                    series[iso] = float(close)
                except (TypeError, ValueError):
                    pass
        if len(series) >= 2:
            return series, sorted(series.keys()), f"mkt_nse_index_daily:{name}"

    # Graceful fallback: use price-delivery dates as calendar, zero benchmark return.
    try:
        rows = ei_con.execute(
            "SELECT DISTINCT date FROM daily_price_delivery WHERE date >= ? AND date <= ? ORDER BY date",
            (start_date, end_date),
        ).fetchall()
        dates = sorted({iso for r in rows if (iso := _parse_iso(r[0]))})
    except sqlite3.Error:
        dates = []
    return {}, dates, "missing_zero"


def _load_price_history(
    ei_con: sqlite3.Connection, isin: str, t0: str
) -> list[dict[str, Any]]:
    d = date.fromisoformat(t0)
    start = (d - timedelta(days=200)).isoformat()
    end = (d + timedelta(days=260)).isoformat()
    rows = ei_con.execute(
        "SELECT symbol, date, close, prev_close, turnover_lacs FROM daily_price_delivery "
        "WHERE isin = ? AND date BETWEEN ? AND ? ORDER BY date",
        (isin, start, end),
    ).fetchall()
    out = []
    for r in rows:
        iso = _parse_iso(r[1])
        if not iso or r[2] is None:
            continue
        try:
            close = float(r[2])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(close) or close <= 0:
            continue
        prev = None
        try:
            if r[3] is not None and float(r[3]) > 0:
                prev = float(r[3])
        except (TypeError, ValueError):
            prev = None
        out.append(
            {
                "symbol": str(r[0] or ""),
                "date": iso,
                "close": close,
                "prev_close": prev,
                "close_raw": close,
            }
        )
    return out


def _sigma_60d(history: list[dict[str, Any]], t0: str) -> float | None:
    """Pre-t0 learned noise: strictly ``date < t0`` (never the t0 move)."""

    pre = [r for r in history if r["date"] < t0]
    if len(pre) < 2:
        return None
    returns: list[float] = []
    for i in range(1, len(pre)):
        prev_close = pre[i - 1]["close"]
        if prev_close and prev_close > 0:
            ret = pre[i]["close"] / prev_close - 1.0
            if math.isfinite(ret):
                returns.append(ret)
    returns = returns[-60:]
    if len(returns) < 5:
        return None
    try:
        return float(statistics.stdev(returns))
    except statistics.StatisticsError:
        return None


def _floor_round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


# ---------------------------------------------------------------------------
# Corporate actions / split-bonus adjustment
# ---------------------------------------------------------------------------

_SPLIT_FROM_TO_RE = re.compile(
    r"from\s+(?:rs\.?|re\.?|inr|₹)?\s*([0-9]+(?:\.[0-9]+)?)[^0-9]{0,40}?to\s+"
    r"(?:rs\.?|re\.?|inr|₹)?\s*([0-9]+(?:\.[0-9]+)?)",
    re.I,
)
_SPLIT_RS_TO_RE = re.compile(
    r"(?:rs\.?|re\.?|inr|₹)\s*([0-9]+(?:\.[0-9]+)?)\s*(?:/-)?\s*(?:per\s+share)?\s*to\s*"
    r"(?:rs\.?|re\.?|inr|₹)?\s*([0-9]+(?:\.[0-9]+)?)",
    re.I,
)
_BONUS_RE = re.compile(r"\bbonus\b[^0-9]*([0-9]+(?:\.[0-9]+)?)\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.I)


def _corporate_action_factor(action: dict[str, Any]) -> float | None:
    """Return the factor multiplying pre-ex-date prices (new/old for split, 1/(1+b:a))."""

    if action.get("_factor") is not None:
        try:
            f = float(action["_factor"])
            if math.isfinite(f) and 0 < f < 1:
                return f
        except (TypeError, ValueError):
            pass
    action_type = str(action.get("action_type") or "").upper()
    subject = str(action.get("subject") or "")
    if action_type == "DEMERGER" or "demerger" in subject.lower():
        return None
    if action_type == "SPLIT":
        m = _SPLIT_FROM_TO_RE.search(subject) or _SPLIT_RS_TO_RE.search(subject)
        if m:
            old, new = float(m.group(1)), float(m.group(2))
            if 0 < new < old:
                return new / old
        return None
    if action_type == "BONUS":
        m = _BONUS_RE.search(subject)
        if m:
            bonus, held = float(m.group(1)), float(m.group(2))
            if bonus > 0 and held > 0:
                # Bonus a:b means a new shares for every b held.
                return held / (bonus + held)
        return None
    return None


def _load_corporate_actions(
    ei_con: sqlite3.Connection, start_date: str, end_date: str
) -> tuple[list[dict[str, Any]], bool]:
    try:
        rows = ei_con.execute(
            "SELECT isin, symbol, action_type, ex_date, subject FROM corporate_actions "
            "WHERE ex_date >= ? AND ex_date <= ? ORDER BY ex_date",
            (start_date, end_date),
        ).fetchall()
    except sqlite3.Error:
        return [], False
    actions: list[dict[str, Any]] = []
    for isin, symbol, action_type, ex_date, subject in rows:
        iso = _parse_iso(ex_date)
        if not iso:
            continue
        actions.append(
            {
                "isin": str(isin or ""),
                "symbol": str(symbol or ""),
                "action_type": str(action_type or "").upper(),
                "ex_date": iso,
                "subject": str(subject or ""),
                "source": "corporate_actions",
            }
        )
    return actions, True


def _load_duckdb_context(duckdb_path: str | Path | None) -> dict[str, Any] | None:
    """Optional DuckDB adjusted-price source (``adj_factor`` / ``px_nse_adj``)."""

    if not duckdb_path:
        return None
    path = Path(duckdb_path)
    if not path.exists():
        raise BlindEvalError(f"DuckDB snapshot not found: {path}")
    try:
        import duckdb  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise BlindEvalError("--duckdb supplied but python package 'duckdb' is not installed") from exc
    try:
        con = duckdb.connect(str(path), read_only=True)
        tables = {
            str(r[0])
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables"
            ).fetchall()
        }
    except Exception as exc:
        raise BlindEvalError(f"could not open DuckDB snapshot {path}: {exc}") from exc
    factors: dict[str, list[dict[str, Any]]] = {}
    if "adj_factor" in tables:
        try:
            for entity_id, ex_date, kind, price_factor in con.execute(
                "SELECT entity_id, ex_date, kind, price_factor FROM adj_factor"
            ).fetchall():
                iso = _parse_iso(ex_date)
                if not iso or price_factor is None:
                    continue
                kind_s = str(kind or "").upper()
                action_type = "SPLIT" if "split" in kind_s.lower() else (
                    "BONUS" if "bonus" in kind_s.lower() else (
                        "DEMERGER" if "demerg" in kind_s.lower() else kind_s
                    )
                )
                factors.setdefault(str(entity_id or ""), []).append(
                    {
                        "action_type": action_type,
                        "ex_date": iso,
                        "subject": f"duckdb adj_factor:{kind_s.lower()}",
                        "_factor": float(price_factor),
                        "source": "duckdb_adj_factor",
                    }
                )
        except Exception:
            factors = {}
    return {
        "con": con,
        "has_px_nse_adj": "px_nse_adj" in tables,
        "factors": factors,
    }


def _duckdb_actions_for(ctx: dict[str, Any] | None, isin: str) -> list[dict[str, Any]]:
    if not ctx or not ctx.get("factors"):
        return []
    prefixes = {isin[:7], isin[:6]}
    out: list[dict[str, Any]] = []
    for prefix in prefixes:
        for a in ctx["factors"].get(prefix, []):
            item = dict(a)
            item["isin"] = isin
            out.append(item)
    return out


def _duckdb_adj_closes(
    ctx: dict[str, Any] | None,
    isin: str,
    symbols: list[str],
    start_date: str,
    end_date: str,
) -> dict[str, float]:
    if not ctx or not ctx.get("has_px_nse_adj"):
        return {}
    con = ctx["con"]
    queries = [
        ("SELECT date, adj_close FROM px_nse_adj WHERE isin = ? AND date >= ? AND date <= ? ORDER BY date",
         (isin, start_date, end_date)),
    ]
    for sym in symbols[:2]:
        if sym:
            queries.append(
                (
                    "SELECT date, adj_close FROM px_nse_adj WHERE symbol = ? AND date >= ? AND date <= ? ORDER BY date",
                    (sym, start_date, end_date),
                )
            )
    for sql, params in queries:
        try:
            rows = con.execute(sql, params).fetchall()
        except Exception:
            rows = []
        out: dict[str, float] = {}
        for d, adj in rows:
            iso = _parse_iso(d)
            if iso and adj is not None:
                try:
                    v = float(adj)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(v) and v > 0:
                    out[iso] = v
        if len(out) >= 2:
            return out
    return {}


def _actions_for_security(
    actions: list[dict[str, Any]],
    duckdb_actions: list[dict[str, Any]],
    isin: str,
    symbols: set[str],
) -> list[dict[str, Any]]:
    syms = {s.strip().upper() for s in symbols if s and str(s).strip()}
    selected: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    # DuckDB factors supplied explicitly take priority over subject parsing.
    for a in duckdb_actions:
        key = (a.get("ex_date") or "", a.get("action_type") or "")
        if key not in seen:
            seen.add(key)
            selected.append(dict(a))
    for a in actions:
        a_isin = str(a.get("isin") or "").upper()
        a_sym = str(a.get("symbol") or "").upper()
        if a_isin != isin.upper() and a_sym not in syms:
            continue
        key = (a.get("ex_date") or "", a.get("action_type") or "")
        if key in seen:
            continue
        seen.add(key)
        selected.append(dict(a))
    selected.sort(key=lambda x: x.get("ex_date") or "")
    return selected


def _adjust_price_history(
    history: list[dict[str, Any]],
    security_actions: list[dict[str, Any]],
    *,
    earliest_used_date: str,
    max_target_date: str,
    ca_table_available: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return adjusted history, applied actions, and unadjusted corporate-action flags."""

    adjusted = [dict(r) for r in history]
    first_hist_date = min((r["date"] for r in adjusted), default=earliest_used_date)
    applied: list[dict[str, Any]] = []
    unadjusted: list[dict[str, Any]] = []
    factor_actions: list[tuple[str, float, dict[str, Any]]] = []

    for a in security_actions:
        ex_date = a.get("ex_date")
        if not ex_date or ex_date <= first_hist_date or ex_date > max_target_date:
            continue
        atype = str(a.get("action_type") or "").upper()
        is_relevant = atype in {"SPLIT", "BONUS", "DEMERGER"} or "demerger" in str(
            a.get("subject") or ""
        ).lower()
        if not is_relevant:
            continue
        factor = _corporate_action_factor(a)
        if factor is None:
            if earliest_used_date < ex_date <= max_target_date:
                unadjusted.append(
                    {
                        "ex_date": ex_date,
                        "action_type": atype,
                        "subject": a.get("subject"),
                        "source": a.get("source"),
                        "reason": "unparseable_or_unadjusted_action",
                    }
                )
            continue
        factor_actions.append((ex_date, factor, a))
        if earliest_used_date < ex_date <= max_target_date:
            applied.append(
                {
                    "ex_date": ex_date,
                    "action_type": atype,
                    "subject": a.get("subject"),
                    "source": a.get("source"),
                    "factor": round(factor, 8),
                }
            )

    for row in adjusted:
        factor = 1.0
        for ex_date, f, _a in factor_actions:
            if row["date"] < ex_date:
                factor *= f
        if factor != 1.0:
            row["close"] = row["close"] * factor
            row["close_adjusted_factor"] = factor

    # Raw close/prev_close discontinuity matching a corporate action without a factor.
    for i, raw in enumerate(history):
        day = raw["date"]
        if not (earliest_used_date < day <= max_target_date):
            continue
        prev_close = None
        if i > 0 and history[i - 1]["close_raw"] > 0:
            prev_close = history[i - 1]["close_raw"]
        if raw.get("prev_close"):
            prev_close = raw["prev_close"]
        if not prev_close or prev_close <= 0:
            continue
        raw_ret = raw["close_raw"] / prev_close - 1.0
        if raw_ret > -0.30:
            continue
        # If a parsed split/bonus action covers this ex-date, the adjustment handled it.
        covered = any(
            abs((date.fromisoformat(ex_date) - date.fromisoformat(day)).days) <= 5
            for ex_date, _f, _a in factor_actions
        )
        if covered:
            continue
        nearby_action = any(
            bool(a.get("ex_date"))
            and abs((date.fromisoformat(a["ex_date"]) - date.fromisoformat(day)).days) <= 10
            and (
                str(a.get("action_type") or "").upper() in {"SPLIT", "BONUS", "DEMERGER"}
                or "demerger" in str(a.get("subject") or "").lower()
            )
            for a in security_actions
        )
        if nearby_action or not ca_table_available:
            unadjusted.append(
                {
                    "ex_date": day,
                    "action_type": "RAW_DISCONTINUITY",
                    "subject": f"raw close/prev_close return {raw_ret:.4f}",
                    "source": "price_discontinuity",
                    "reason": "raw_discontinuity_matching_corporate_action",
                }
            )

    # Deduplicate unadjusted events.
    uniq_unadj: list[dict[str, Any]] = []
    seen_u: set[tuple[str, str, str]] = set()
    for u in unadjusted:
        key = (str(u.get("ex_date")), str(u.get("action_type")), str(u.get("reason")))
        if key not in seen_u:
            seen_u.add(key)
            uniq_unadj.append(u)
    return adjusted, applied, uniq_unadj


# ---------------------------------------------------------------------------
# Confounders
# ---------------------------------------------------------------------------

# Material corporate events that ALWAYS qualify as confounders (never dropped by procedural exclusions).
_MATERIAL_CORP_EVENT_RE = re.compile(
    r"("
    r"merger|amalgamation|acquisition|scheme\s+of\s+arrangement|open\s+offer|buyback|"
    r"block\s+deal|bulk\s+deal|stake\s+(?:sale|purchase|acquisition)|"
    r"sebi\s+(?:order|penalty|show\s+cause)|regulatory\s+action|penalty|"
    r"insolvency|nclt|rights\s+issue|qip|fund\s+raise|demerger|bonus\s+issue|stock\s+split"
    r")",
    re.I,
)

# Results / earnings / promoter-activity keywords (subject to procedural exclusions when CATEGORYNAME != 'Result').
_RESULTS_OR_PROMOTER_RE = re.compile(
    r"("
    r"financial\s+results|quarterly\s+results|un.?audited\s+results|audited\s+results|"
    r"results\s+for\s+the\s+(?:quarter|year|period)|earnings|promoter"
    r")",
    re.I,
)

_CONFOUND_RE = re.compile(
    f"(?:{_MATERIAL_CORP_EVENT_RE.pattern})|(?:{_RESULTS_OR_PROMOTER_RE.pattern})",
    re.I,
)

# Procedural/administrative exchange filings that mention earnings/results/promoter
# without being a material corporate confounder in [t-1, t+5]. Never applied when
# CATEGORYNAME is 'Result' OR when _MATERIAL_CORP_EVENT_RE matches.
_CONFOUND_EXCLUDE_RE = re.compile(
    r"("
    r"newspaper\s+(?:publication|advertisement|clipping|extract)|"
    r"publication\s+of\s+(?:un.?audited|audited)?\s*financial\s+results\s+in\s+newspaper|"
    r"(?:transcript|audio\s+recording|video\s+recording)\s+of\b|"
    r"earnings\s+call\s+transcript|transcript\s+of\s+.*?(?:earnings|investor)\s+call|"
    r"(?:intimation|schedule)\s+(?:of|regarding|for)\s+(?:analyst|investor|conference\s+call|earnings\s+call)|"
    r"reclassification\s+(?:of|from)\s+promoter|promoter\s+(?:group\s+)?reclassification|"
    r"closure\s+of\s+trading\s+window|trading\s+window"
    r")",
    re.I,
)


def _confounder_events(
    ann_con: sqlite3.Connection | None,
    symbols: list[str] | set[str] | None,
    bse_code: str | int | None,
    t0: str,
) -> list[dict[str, Any]]:
    if ann_con is None:
        return []
    d = date.fromisoformat(t0)
    start = (d - timedelta(days=1)).isoformat()
    end = (d + timedelta(days=5)).isoformat()
    rows: list[tuple[Any, ...]] = []
    seen_rows: set[tuple[Any, ...]] = set()
    candidates: list[str] = []
    for s in symbols or []:
        if s and str(s).strip():
            candidates.append(str(s).strip())
    for sym in dict.fromkeys(candidates):
        try:
            got = ann_con.execute(
                "SELECT NEWSSUB, HEADLINE, CATEGORYNAME, SUBCATNAME, DissemDT FROM ann "
                "WHERE symbol = ? AND DissemDT >= ? AND DissemDT <= ? LIMIT 100",
                (sym, f"{start}T00:00:00", f"{end}T23:59:59.999999"),
            ).fetchall()
        except (sqlite3.Error, QueryTimeout):
            got = []
        for r in got:
            key = tuple(r)
            if key not in seen_rows:
                seen_rows.add(key)
                rows.append(r)
    # BSE-only fallback: SCRIP_CD with NULL symbol (indexed via symbol IS NULL + DissemDT).
    if bse_code not in (None, "") and not rows:
        code_val: Any = str(bse_code).strip()
        if str(code_val).isdigit():
            code_val = int(code_val)
        try:
            got = ann_con.execute(
                "SELECT NEWSSUB, HEADLINE, CATEGORYNAME, SUBCATNAME, DissemDT FROM ann "
                "WHERE symbol IS NULL AND SCRIP_CD = ? AND DissemDT >= ? AND DissemDT <= ? LIMIT 100",
                (code_val, f"{start}T00:00:00", f"{end}T23:59:59.999999"),
            ).fetchall()
        except (sqlite3.Error, QueryTimeout):
            got = []
        for r in got:
            key = tuple(r)
            if key not in seen_rows:
                seen_rows.add(key)
                rows.append(r)
    events: list[dict[str, Any]] = []
    for row in rows:
        dissem = str(row[4] or "")
        day = dissem[:10]
        if not (start <= day <= end):
            continue
        cat_l = str(row[2] or "").strip().lower()
        sub_head = " | ".join(str(x or "") for x in row[:2])
        text = " | ".join(str(x or "") for x in row[:4])
        # Explicit material corporate events (open offer, acquisition, SEBI order, etc.)
        # take strict precedence over procedural exclusions.
        is_material = bool(_MATERIAL_CORP_EVENT_RE.search(text))
        if not is_material:
            if cat_l != "result" and _CONFOUND_EXCLUDE_RE.search(sub_head):
                continue
            if not (cat_l == "result" or _RESULTS_OR_PROMOTER_RE.search(text)):
                continue
        events.append(
            {
                "dissem_date": day,
                "news_sub": row[0],
                "headline": row[1],
                "category": row[2],
                "subcategory": row[3],
            }
        )
    return events


# ---------------------------------------------------------------------------
# PIT leak detection
# ---------------------------------------------------------------------------

_DATE_KEYS = {
    "profile_as_of",
    "profiles_as_of",
    "as_of",
    "known_at",
    "filed_date",
    "evidence_filed_date",
    "source_known_at",
    "source_filed_date",
    "published_at",
    "event_date",
    "effective_date",
    "result_date",
}


def _collect_pit_leaks(
    prediction: dict[str, Any], meta: dict[str, Any], t0: str, policy_id: str
) -> list[dict[str, Any]]:
    leaks: list[dict[str, Any]] = []

    def add_leak(field: str, value: Any) -> None:
        leaks.append(
            {
                "policy_id": policy_id,
                "isin": prediction.get("isin"),
                "field": field,
                "value": value,
                "t0": t0,
            }
        )

    def scan(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "probability" or k == "horizon":
                    continue
                k_l = str(k).lower()
                if k_l in _DATE_KEYS and isinstance(v, (str, int, float)):
                    for iso in _extract_full_dates(v):
                        if iso > t0:
                            add_leak(f"{path}.{k}" if path else k, v)
                            break
                elif k_l in {"reason", "evidence", "notes"} and isinstance(v, str):
                    for iso in _extract_full_dates(v):
                        if iso > t0:
                            add_leak(f"{path}.{k}_date" if path else f"{k}_date", iso)
                elif isinstance(v, (dict, list)):
                    scan(v, f"{path}.{k}" if path else str(k))
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                scan(item, f"{path}[{i}]")

    scan(prediction, "prediction")
    # Top-level metadata applies to every prediction for the policy.
    for key in _DATE_KEYS:
        if key in meta and isinstance(meta[key], (str, int, float)):
            for iso in _extract_full_dates(meta[key]):
                if iso > t0:
                    add_leak(f"predictions_meta.{key}", meta[key])
                    break
    return leaks


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------


def _round_metrics(result: dict[str, Any]) -> dict[str, Any]:
    out = dict(result)
    for key in ("stock_return", "benchmark_return", "abnormal_return", "sigma_60d", "noise_floor"):
        if out.get(key) is not None:
            out[key] = round(float(out[key]), 6)
    return out


def _benchmark_return_to(
    bench_series: dict[str, float], base_bench_close: float | None, end_date: str | None
) -> float:
    if not (base_bench_close and base_bench_close > 0 and end_date and bench_series):
        return 0.0
    bench_close = bench_series.get(end_date)
    if bench_close is None:
        avail = [d for d in bench_series if d <= end_date]
        bench_close = bench_series[max(avail)] if avail else None
    if bench_close is None:
        return 0.0
    return bench_close / base_bench_close - 1.0


def _compute_horizon_result(
    *,
    prediction: dict[str, Any],
    history: list[dict[str, Any]],
    base_row: dict[str, Any] | None,
    base_bench_close: float | None,
    target_date: str | None,
    bench_series: dict[str, float],
    horizon_days: int,
    sigma_60d: float | None,
    confounded: bool,
    confounder_events: list[dict[str, Any]],
    unadjusted_corp_action: bool = False,
    unadjusted_events: list[dict[str, Any]] | None = None,
    corporate_actions_applied: list[dict[str, Any]] | None = None,
    price_source: str = "daily_price_delivery_adjusted",
) -> dict[str, Any]:
    direction = prediction["direction"]
    confidence = prediction["confidence"]
    base_payload = {
        "horizon_days": horizon_days,
        "confounded": confounded,
        "confounder_events": confounder_events,
        "unadjusted_corp_action": unadjusted_corp_action,
        "unadjusted_events": unadjusted_events or [],
        "corporate_actions_applied": corporate_actions_applied or [],
        "price_source": price_source,
    }
    if unadjusted_corp_action:
        return {
            **base_payload,
            "scored": False,
            "reason": "unadjusted_corp_action",
            "excluded_from_scoring_reason": "unadjusted_corp_action",
            "base_date": base_row["date"] if base_row else None,
            "target_date": target_date,
            "sigma_60d": None,
            "noise_floor": None,
            "hit": None,
            "confident_wrong": False,
        }
    if base_row is None:
        return {
            **base_payload,
            "scored": False,
            "reason": "no_base_price",
            "excluded_from_scoring_reason": "no_base_price",
        }
    base_date = base_row["date"]
    base_close = base_row["close"]

    post = [r for r in history if r["date"] > base_date]
    if target_date is not None:
        post = [r for r in post if r["date"] <= target_date]
    if post:
        last_row = post[-1]
        last_date = last_row["date"]
        last_close = last_row["close"]
        no_post = False
    else:
        last_row = base_row
        last_date = base_date
        last_close = base_close
        no_post = True

    stopped_before_horizon = bool(
        no_post
        or target_date is None
        or (target_date is not None and last_date < target_date)
    )
    stock_return = last_close / base_close - 1.0
    # Match benchmark end date to the stock's terminal trading date when it stopped/delisted.
    bench_end_date = last_date if stopped_before_horizon and not no_post else target_date
    if no_post:
        bench_end_date = base_date
    bench_return = _benchmark_return_to(bench_series, base_bench_close, bench_end_date)
    abnormal_return = stock_return - bench_return

    if sigma_60d is not None:
        noise_floor = sigma_60d * math.sqrt(horizon_days)
        threshold = abs(noise_floor)
    else:
        noise_floor = None
        threshold = 0.0

    if abnormal_return > threshold:
        realized = "up"
    elif abnormal_return < -threshold:
        realized = "down"
    else:
        realized = "flat"

    hit: bool | None = None
    if direction in ("gain", "lose") and realized != "flat":
        hit = (direction == "gain" and realized == "up") or (
            direction == "lose" and realized == "down"
        )

    confident_wrong = False
    if confidence in ("high", "medium") and direction in ("gain", "lose"):
        if threshold > 0:
            confident_wrong = (direction == "gain" and abnormal_return < -threshold) or (
                direction == "lose" and abnormal_return > threshold
            )
        else:
            confident_wrong = (direction == "gain" and abnormal_return < 0) or (
                direction == "lose" and abnormal_return > 0
            )

    return {
        **base_payload,
        "horizon_days": horizon_days,
        "scored": True,
        "base_date": base_date,
        "base_close": base_close,
        "target_date": target_date,
        "last_price_date": last_date,
        "last_close": last_close,
        "benchmark_end_date": bench_end_date,
        "stock_return": stock_return,
        "benchmark_return": bench_return,
        "abnormal_return": abnormal_return,
        "sigma_60d": sigma_60d,
        "noise_floor": noise_floor,
        "realized_direction": realized,
        "stopped_trading_before_horizon": stopped_before_horizon,
        "no_post_t0_price": no_post,
        "confounded": confounded,
        "confounder_events": confounder_events,
        "hit": hit,
        "confident_wrong": confident_wrong,
    }


def _select_predictions(
    evaluated: list[dict[str, Any]],
    *,
    order: str | None = None,
    confidence: set[str] | None = None,
    direction: set[str] | None = None,
    ex_confounders: bool = True,
) -> list[dict[str, Any]]:
    out = []
    for row in evaluated:
        if order is not None and row["order"] != order:
            continue
        if confidence is not None and row["confidence"] not in confidence:
            continue
        if direction is not None and row["direction"] not in direction:
            continue
        if ex_confounders and row["confounded"]:
            continue
        out.append(row)
    return out


def _horizon_hit_summary(rows: list[dict[str, Any]], h: int, ex_confounders: bool) -> dict[str, Any]:
    key = f"t+{h}"
    scored = 0
    hits = 0
    flats = 0
    for row in rows:
        if ex_confounders and row["confounded"]:
            continue
        res = row["horizons"].get(key)
        if not res or not res.get("scored"):
            continue
        if res.get("realized_direction") == "flat":
            flats += 1
            continue
        if res.get("hit") is None:
            continue
        scored += 1
        if res["hit"]:
            hits += 1
    return {
        "scored_nonflat": scored,
        "hits": hits,
        "flat_noisy": flats,
        "hit_rate": round(hits / scored, 4) if scored else None,
    }


def _spread_by_policy(
    rows: list[dict[str, Any]],
    h: int,
    *,
    order: str | None,
    ex_confounders: bool,
) -> dict[str, Any]:
    """High/medium gain basket mean AR minus lose basket mean AR per policy."""

    key = f"t+{h}"
    by_policy: dict[str, dict[str, Any]] = {}
    positive = 0
    with_both = 0
    eligible = 0
    for row in rows:
        if order is not None and row["order"] != order:
            continue
        if row["confidence"] not in {"high", "medium"}:
            continue
        if row["direction"] not in {"gain", "lose"}:
            continue
        if ex_confounders and row["confounded"]:
            continue
        res = row["horizons"].get(key)
        if not res or not res.get("scored"):
            continue
        eligible += 1
        pid = row["policy_id"]
        d = by_policy.setdefault(
            pid,
            {"gain_ar": [], "lose_ar": [], "n_gain": 0, "n_lose": 0, "spread": None, "positive": None},
        )
        if row["direction"] == "gain":
            d["gain_ar"].append(res["abnormal_return"])
            d["n_gain"] += 1
        else:
            d["lose_ar"].append(res["abnormal_return"])
            d["n_lose"] += 1
    for pid, d in by_policy.items():
        if d["gain_ar"] and d["lose_ar"]:
            gain_mean = sum(d["gain_ar"]) / len(d["gain_ar"])
            lose_mean = sum(d["lose_ar"]) / len(d["lose_ar"])
            spread = gain_mean - lose_mean
            d["gain_mean_ar"] = round(gain_mean, 6)
            d["lose_mean_ar"] = round(lose_mean, 6)
            d["spread"] = round(spread, 6)
            d["positive"] = spread > 0
            with_both += 1
            if spread > 0:
                positive += 1
        else:
            d["gain_mean_ar"] = round(sum(d["gain_ar"]) / len(d["gain_ar"]), 6) if d["gain_ar"] else None
            d["lose_mean_ar"] = round(sum(d["lose_ar"]) / len(d["lose_ar"]), 6) if d["lose_ar"] else None
        d["gain_ar"] = [round(x, 6) for x in d["gain_ar"]]
        d["lose_ar"] = [round(x, 6) for x in d["lose_ar"]]
    return {
        "horizon": key,
        "order": order or "all",
        "ex_confounders": ex_confounders,
        "eligible_calls": eligible,
        "policies_with_both_sides": with_both,
        "positive_spread_policies": positive,
        "negative_or_zero_spread_policies": with_both - positive,
        "meets_7_of_10": positive >= 7,
        "by_policy": dict(sorted(by_policy.items())),
    }


def _policy_headline_sign(policy: dict[str, Any]) -> int:
    """Simple sector rule direction (+1 gain, -1 lose) from the policy's own industry direction."""

    dirs = [
        str(d.get("direction_for_industry") or "").strip().lower()
        for d in (policy.get("documents") or [])
        if d.get("direction_for_industry")
    ]
    if dirs and all(x == "negative" for x in dirs):
        return -1
    return 1


def _per_policy_and_baseline_summary(
    rows: list[dict[str, Any]],
    policy_by_id: dict[str, dict[str, Any]],
    control_pairs: set[tuple[str, str]],
    h: int,
    *,
    ex_confounders: bool,
) -> dict[str, Any]:
    """Policy-level (not row-weighted) summary + sector-move & naive sector-rule baselines."""

    key = f"t+{h}"
    by_policy: dict[str, dict[str, Any]] = {}
    policies_with_calls = 0
    policies_won = 0
    policies_beating_sector = 0
    policies_beating_naive = 0
    naive_same_rows_policies_won = 0
    naive_full_basket_policies_won = 0
    naive_control_fps = 0

    for pid in POLICY_IDS:
        policy = policy_by_id[pid]
        naive_sign = _policy_headline_sign(policy)
        naive_dir = "gain" if naive_sign > 0 else "lose"
        p_rows = [
            r
            for r in rows
            if r["policy_id"] == pid
            and (not ex_confounders or not r["confounded"])
            and (r["horizons"].get(key) or {}).get("scored")
        ]
        # Sector basket move: equal-weighted mean AR of all scored rows evaluated for this policy.
        sector_ars = [float(r["horizons"][key]["abnormal_return"]) for r in p_rows]
        sector_mean_ar = sum(sector_ars) / len(sector_ars) if sector_ars else None

        dir_rows = [r for r in p_rows if r["direction"] in {"gain", "lose"}]
        signed_ars: list[float] = []
        vs_sector_signed_ars: list[float] = []
        n1_nf = n1_hit = n2_nf = n2_hit = 0
        # Naive sector rule on the EXACT SAME directional rows as the model (fair head-to-head).
        naive_same_signed_ars: list[float] = []
        naive_same_nf = 0
        naive_same_hits = 0
        for r in dir_rows:
            res = r["horizons"][key]
            ar = float(res["abnormal_return"])
            sgn = 1.0 if r["direction"] == "gain" else -1.0
            signed_ars.append(sgn * ar)
            naive_same_signed_ars.append(naive_sign * ar)
            if sector_mean_ar is not None:
                vs_sector_signed_ars.append(sgn * (ar - sector_mean_ar))
            rdir = res.get("realized_direction")
            if rdir in ("up", "down"):
                naive_same_nf += 1
                if (naive_sign > 0 and rdir == "up") or (naive_sign < 0 and rdir == "down"):
                    naive_same_hits += 1
            if rdir != "flat" and res.get("hit") is not None:
                if r["order"] == "1st":
                    n1_nf += 1
                    if res["hit"]:
                        n1_hit += 1
                else:
                    n2_nf += 1
                    if res["hit"]:
                        n2_hit += 1

        # Full evaluated basket (incl. insufficient_proof/mixed) reported separately to show control FPs.
        naive_full_signed_ars = [naive_sign * float(r["horizons"][key]["abnormal_return"]) for r in p_rows]
        naive_full_nf = 0
        naive_full_hits = 0
        p_naive_ctrl_fps = 0
        for r in p_rows:
            res = r["horizons"][key]
            if (pid, r["isin"]) in control_pairs:
                p_naive_ctrl_fps += 1
            rdir = res.get("realized_direction")
            if rdir in ("up", "down"):
                naive_full_nf += 1
                if (naive_sign > 0 and rdir == "up") or (naive_sign < 0 and rdir == "down"):
                    naive_full_hits += 1
        naive_control_fps += p_naive_ctrl_fps

        model_mean = (sum(signed_ars) / len(signed_ars)) if signed_ars else None
        vs_sec_mean = (sum(vs_sector_signed_ars) / len(vs_sector_signed_ars)) if vs_sector_signed_ars else None
        naive_same_mean = (sum(naive_same_signed_ars) / len(naive_same_signed_ars)) if naive_same_signed_ars else None
        naive_full_mean = (sum(naive_full_signed_ars) / len(naive_full_signed_ars)) if naive_full_signed_ars else None

        win = (model_mean > 0) if model_mean is not None else None
        beat_sec = (vs_sec_mean > 0) if vs_sec_mean is not None else None
        beat_naive = (
            (model_mean > naive_same_mean + 1e-12)
            if (model_mean is not None and naive_same_mean is not None)
            else None
        )
        naive_same_win = (naive_same_mean > 0) if naive_same_mean is not None else None
        naive_full_win = (naive_full_mean > 0) if naive_full_mean is not None else None
        if dir_rows:
            policies_with_calls += 1
            if win:
                policies_won += 1
            if beat_sec:
                policies_beating_sector += 1
            if beat_naive:
                policies_beating_naive += 1
            if naive_same_win:
                naive_same_rows_policies_won += 1
        if p_rows and naive_full_win:
            naive_full_basket_policies_won += 1

        by_policy[pid] = {
            "t0": policy["t0"],
            "scored_rows": len(p_rows),
            "directional_calls": len(dir_rows),
            "first_order_hits": n1_hit,
            "first_order_nonflat": n1_nf,
            "second_order_hits": n2_hit,
            "second_order_nonflat": n2_nf,
            "sector_basket_mean_ar": round(sector_mean_ar, 6) if sector_mean_ar is not None else None,
            "model_mean_signed_ar": round(model_mean, 6) if model_mean is not None else None,
            "model_excess_vs_sector_ar": round(vs_sec_mean, 6) if vs_sec_mean is not None else None,
            "naive_rule_direction": naive_dir,
            "naive_rule_same_rows_mean_signed_ar": round(naive_same_mean, 6) if naive_same_mean is not None else None,
            "naive_rule_same_rows_hits": naive_same_hits,
            "naive_rule_same_rows_nonflat": naive_same_nf,
            "naive_rule_full_basket_mean_signed_ar": round(naive_full_mean, 6) if naive_full_mean is not None else None,
            "naive_rule_full_basket_hits": naive_full_hits,
            "naive_rule_full_basket_nonflat": naive_full_nf,
            "naive_rule_control_fps": p_naive_ctrl_fps,
            "policy_win": win,
            "beats_sector_basket": beat_sec,
            "beats_naive_sector_rule": beat_naive,
        }

    return {
        "horizon": key,
        "ex_confounders": ex_confounders,
        "policies_with_directional_calls": policies_with_calls,
        "policies_won": policies_won,
        "policies_beating_sector_basket": policies_beating_sector,
        "policies_beating_naive_sector_rule": policies_beating_naive,
        "naive_sector_rule_same_rows_policies_won": naive_same_rows_policies_won,
        "naive_sector_rule_full_basket_policies_won": naive_full_basket_policies_won,
        "naive_sector_rule_control_fps": naive_control_fps,
        "by_policy": by_policy,
    }


def _knowledge_cutoff_audit(
    policy_by_id: dict[str, dict[str, Any]],
    *,
    maker_cutoff: str | None,
    masked_entities_and_dates: bool,
) -> dict[str, Any]:
    cutoff_iso = _parse_iso(maker_cutoff) if maker_cutoff else None
    per_policy: dict[str, dict[str, Any]] = {}
    counts = {
        "post_cutoff": 0,
        "pre_cutoff_masked": 0,
        "pre_cutoff_unmasked": 0,
        "cutoff_unknown": 0,
    }
    for pid in POLICY_IDS:
        t0 = policy_by_id[pid]["t0"]
        if cutoff_iso is None:
            status = "cutoff_unknown"
        elif t0 > cutoff_iso:
            status = "post_cutoff"
        elif masked_entities_and_dates:
            status = "pre_cutoff_masked"
        else:
            status = "pre_cutoff_unmasked"
        counts[status] += 1
        per_policy[pid] = {"t0": t0, "maker_cutoff": cutoff_iso, "status": status}
    return {
        "maker_knowledge_cutoff": cutoff_iso,
        "masked_entities_and_dates": bool(masked_entities_and_dates),
        "counts": counts,
        "all_blind_proven": (
            cutoff_iso is not None
            and counts["pre_cutoff_unmasked"] == 0
            and counts["cutoff_unknown"] == 0
        ),
        "per_policy": per_policy,
    }


def _brier_stats(rows: list[dict[str, Any]], *, ex_confounders: bool) -> dict[str, Any]:
    """Brier score / calibration on primary horizon non-flat gain/lose calls."""

    scored: list[dict[str, Any]] = []
    for row in rows:
        if row["direction"] not in {"gain", "lose"}:
            continue
        if row["probability"] is None:
            continue
        if ex_confounders and row["confounded"]:
            continue
        res = row["primary_result"]
        if not res or not res.get("scored"):
            continue
        if res.get("realized_direction") == "flat":
            continue
        if res.get("hit") is None:
            continue
        scored.append(row)

    def agg(items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {
                "n": 0,
                "brier_score": None,
                "mean_probability": None,
                "hit_rate": None,
                "calibration_gap": None,
            }
        probs = [float(r["probability"]) for r in items]
        ys = [1.0 if r["primary_result"]["hit"] else 0.0 for r in items]
        brier = sum((p - y) ** 2 for p, y in zip(probs, ys)) / len(items)
        mean_p = sum(probs) / len(probs)
        hit = sum(ys) / len(ys)
        return {
            "n": len(items),
            "brier_score": round(brier, 6),
            "mean_probability": round(mean_p, 4),
            "hit_rate": round(hit, 4),
            "calibration_gap": round(mean_p - hit, 4),
        }

    buckets = {
        bucket: agg([r for r in scored if r["confidence"] == bucket])
        for bucket in ("high", "medium", "low")
    }
    rates = {b: buckets[b]["hit_rate"] for b in ("high", "medium", "low")}
    if all(rates[b] is not None for b in ("high", "medium", "low")):
        monotonic = rates["high"] > rates["medium"] > rates["low"]
    else:
        present = [rates[b] for b in ("high", "medium", "low") if rates[b] is not None]
        monotonic = all(present[i] >= present[i + 1] for i in range(len(present) - 1)) if len(present) >= 2 else None
    return {
        "ex_confounders": ex_confounders,
        "overall": agg(scored),
        "by_confidence": buckets,
        "hit_rate_high_gt_medium_gt_low": monotonic,
        "flat_noisy_excluded": True,
    }


def _policy_coverage(
    ei_con: sqlite3.Connection,
    policy: dict[str, Any],
    predictions: list[dict[str, Any]],
    *,
    calendar: list[str],
    bench_series: dict[str, float],
    base_date: str | None,
    target_date_20: str | None,
    quarantined_isins: set[str] | None = None,
    corporate_actions: list[dict[str, Any]] | None = None,
    ca_table_available: bool = False,
    duckdb_ctx: dict[str, Any] | None = None,
    excluded_prediction_isins: set[str] | None = None,
    horizon: int = 20,
) -> dict[str, Any]:
    """Share of realized top-decile policy movers (whole universe) discovered."""

    if not base_date or not target_date_20:
        return {
            "horizon": f"t+{horizon}",
            "base_date": base_date,
            "target_date": target_date_20,
            "universe_count": 0,
            "top_decile_count": 0,
            "discovered_all_gain": 0,
            "discovered_high_medium_gain": 0,
            "coverage_all_gain": None,
            "coverage_high_medium_gain": None,
            "excluded_unadjusted_corp_action": 0,
            "corporate_actions_adjusted": 0,
            "method": "exact_base_and_horizon_dates",
        }
    base_rows = ei_con.execute(
        "SELECT isin, symbol, close FROM daily_price_delivery WHERE date = ?", (base_date,)
    ).fetchall()
    target_rows = ei_con.execute(
        "SELECT isin, symbol, close FROM daily_price_delivery WHERE date = ?", (target_date_20,)
    ).fetchall()
    base_map: dict[str, tuple[float, str]] = {}
    target_map: dict[str, float] = {}
    for isin, symbol, close in base_rows:
        if isin and close:
            try:
                base_map[str(isin)] = (float(close), str(symbol or ""))
            except (TypeError, ValueError):
                pass
    for isin, _symbol, close in target_rows:
        if isin and close:
            try:
                target_map[str(isin)] = float(close)
            except (TypeError, ValueError):
                pass
    bench_ret = 0.0
    if base_date in bench_series and target_date_20 in bench_series and bench_series[base_date] > 0:
        bench_ret = bench_series[target_date_20] / bench_series[base_date] - 1.0
    quarantined = quarantined_isins or set()
    excluded_pred = excluded_prediction_isins or set()
    actions = corporate_actions or []
    ars: list[tuple[str, float]] = []
    excluded_unadjusted = 0
    adjusted_count = 0
    for isin, (base_close, symbol) in base_map.items():
        if isin.startswith("INE_AUTO") or isin in quarantined:
            continue
        if isin in excluded_pred:
            excluded_unadjusted += 1
            continue
        target_close = target_map.get(isin)
        if not target_close or base_close <= 0:
            continue
        symbols = {symbol.upper()} if symbol else set()
        sec_actions = _actions_for_security(
            actions,
            _duckdb_actions_for(duckdb_ctx, isin),
            isin,
            symbols,
        )
        base_factor = 1.0
        unadjusted = False
        for a in sec_actions:
            ex_date = a.get("ex_date")
            if not ex_date or not (base_date < ex_date <= target_date_20):
                continue
            atype = str(a.get("action_type") or "").upper()
            is_relevant = atype in {"SPLIT", "BONUS", "DEMERGER"} or "demerger" in str(
                a.get("subject") or ""
            ).lower()
            if not is_relevant:
                continue
            factor = _corporate_action_factor(a)
            if factor is None:
                unadjusted = True
                break
            base_factor *= factor
            adjusted_count += 1
        if unadjusted:
            excluded_unadjusted += 1
            continue
        if base_factor != 1.0:
            base_close = base_close * base_factor
        ars.append((isin, target_close / base_close - 1.0 - bench_ret))
    ars.sort(key=lambda x: x[1], reverse=True)
    n = len(ars)
    top_n = max(1, math.ceil(n * 0.10)) if n else 0
    top_isins = {isin for isin, _ in ars[:top_n]}
    pred_gain_all = {
        p["isin"]
        for p in predictions
        if p["policy_id"] == policy["policy_id"]
        and p["direction"] == "gain"
        and p["isin"] not in excluded_pred
    }
    pred_gain_hm = {
        p["isin"]
        for p in predictions
        if p["policy_id"] == policy["policy_id"]
        and p["direction"] == "gain"
        and p["confidence"] in {"high", "medium"}
        and p["isin"] not in excluded_pred
    }
    disc_all = len(top_isins & pred_gain_all)
    disc_hm = len(top_isins & pred_gain_hm)
    return {
        "policy_id": policy["policy_id"],
        "horizon": f"t+{horizon}",
        "base_date": base_date,
        "target_date": target_date_20,
        "universe_count": n,
        "top_decile_count": top_n,
        "discovered_all_gain": disc_all,
        "discovered_high_medium_gain": disc_hm,
        "coverage_all_gain": round(disc_all / top_n, 4) if top_n else None,
        "coverage_high_medium_gain": round(disc_hm / top_n, 4) if top_n else None,
        "excluded_unadjusted_corp_action": excluded_unadjusted,
        "corporate_actions_adjusted": adjusted_count,
        "method": "exact_base_and_horizon_dates; split/bonus adjusted via corporate_actions/duckdb; unadjusted corp actions excluded",
        "benchmark_return_used": round(bench_ret, 6),
    }


# ---------------------------------------------------------------------------
# Main evaluator
# ---------------------------------------------------------------------------


def evaluate(
    ei_db: str | Path = DEFAULT_EI_DB,
    ann_db: str | Path | None = DEFAULT_ANN_DB,
    *,
    policies_path: str | Path,
    predictions_path: str | Path,
    out_dir: str | Path = DEFAULT_SIDE_DIR,
    policies_sha256: str | None = None,
    policies_sha_file: str | Path | None = None,
    predictions_sha256: str | None = None,
    predictions_sha_file: str | Path | None = None,
    controls_path: str | Path | None = None,
    benchmark_index: str = "Nifty 500",
    duckdb_path: str | Path | None = None,
    maker_cutoff: str | None = None,
    masked_entities_and_dates: bool | None = None,
    enforce_second_order_low_cap: bool = False,
    write: bool = True,
) -> dict[str, Any]:
    """Verify SHA-256 hashes and score frozen predictions against post-t0 prices."""

    policies_payload, policies_hash = load_frozen_policies(
        policies_path, expected_sha256=policies_sha256, sha_file=policies_sha_file
    )
    policy_by_id = {p["policy_id"]: p for p in policies_payload["policies"]}
    preds, pred_meta, preds_hash = load_predictions(
        predictions_path, expected_sha256=predictions_sha256, sha_file=predictions_sha_file
    )
    controls = _load_negative_controls(pred_meta, controls_path)
    control_pairs = {(c["policy_id"], c["isin"]) for c in controls}

    t0_values = sorted({p["t0"] for p in policy_by_id.values()})
    d_min = date.fromisoformat(t0_values[0])
    d_max = date.fromisoformat(t0_values[-1])
    global_start = (d_min - timedelta(days=200)).isoformat()
    global_end = (d_max + timedelta(days=320)).isoformat()

    ei_con = connect_ro(ei_db, timeout_s=30.0)
    ann_con = None
    duckdb_ctx = None
    try:
        if ann_db and Path(ann_db).exists():
            try:
                ann_con = connect_ro(ann_db, timeout_s=15.0)
            except (sqlite3.Error, OSError):
                ann_con = None

        bench_series, calendar, benchmark_source = _load_benchmark(
            ei_con, benchmark_index, global_start, global_end
        )
        corporate_actions, ca_table_available = _load_corporate_actions(
            ei_con, global_start, global_end
        )
        duckdb_ctx = _load_duckdb_context(duckdb_path)
        try:
            quarantined_isins = {
                str(r[0])
                for r in ei_con.execute(
                    "SELECT row_key FROM substrate_quarantine WHERE table_name = 'master_companies'"
                ).fetchall()
            }
        except sqlite3.Error:
            quarantined_isins = set()

        # Symbol / BSE-code map for confounder queries (bounded by prediction ISINs).
        pred_isins = sorted({p["isin"] for p in preds})
        symbol_map: dict[str, dict[str, Any]] = {}
        for isin in pred_isins:
            row = ei_con.execute(
                "SELECT isin, nse_symbol, bse_code, company_name FROM master_companies WHERE isin = ?",
                (isin,),
            ).fetchone()
            if row:
                symbol_map[isin] = {
                    "symbol": row[1],
                    "bse_code": row[2],
                    "company_name": row[3],
                }

        # Precompute event day, base date and horizon dates per policy.
        policy_calendar: dict[str, dict[str, Any]] = {}
        for pid, policy in policy_by_id.items():
            t0 = policy["t0"]
            timing = policy.get("announcement_timing", "pre_or_intraday")
            event_idx = bisect.bisect_left(calendar, t0) if calendar else None
            if event_idx is not None and event_idx >= len(calendar):
                event_idx = None
            base_idx = None
            if event_idx is not None:
                if timing == "post_close":
                    base_idx = bisect.bisect_right(calendar, t0) - 1
                    if base_idx < 0:
                        base_idx = None
                else:
                    base_idx = event_idx - 1 if event_idx > 0 else None
            base_date = calendar[base_idx] if base_idx is not None else None
            bench_base = None
            if base_date:
                if base_date in bench_series:
                    bench_base = bench_series[base_date]
                else:
                    avail = [d for d in bench_series if d <= base_date]
                    bench_base = bench_series[max(avail)] if avail else None
            horizon_dates: dict[int, str | None] = {}
            for h in (5, 20, 60):
                if event_idx is not None and event_idx + h < len(calendar):
                    horizon_dates[h] = calendar[event_idx + h]
                else:
                    horizon_dates[h] = None
            policy_calendar[pid] = {
                "event_idx": event_idx,
                "base_idx": base_idx,
                "base_date": base_date,
                "bench_base": bench_base,
                "horizon_dates": horizon_dates,
                "announcement_timing": timing,
            }

        def target_for_event(pc: dict[str, Any], horizon_days: int) -> str | None:
            event_idx = pc.get("event_idx")
            if event_idx is None:
                return None
            idx = event_idx + horizon_days
            return calendar[idx] if 0 <= idx < len(calendar) else None

        price_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        confounder_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        evaluated: list[dict[str, Any]] = []
        pit_leaks: list[dict[str, Any]] = []
        for pred in preds:
            pid = pred["policy_id"]
            policy = policy_by_id[pid]
            t0 = policy["t0"]
            isin = pred["isin"]
            m_info = symbol_map.get(isin, {})
            bse_code = m_info.get("bse_code")
            key = (isin, t0)
            if key not in price_cache:
                price_cache[key] = _load_price_history(ei_con, isin, t0)
            raw_history = price_cache[key]
            symbols_for_sec = {
                str(s).strip()
                for s in (
                    [pred.get("symbol"), m_info.get("symbol"), bse_code]
                    + [r.get("symbol") for r in raw_history]
                )
                if s and str(s).strip()
            }
            symbol = m_info.get("symbol") or pred.get("symbol")
            pc = policy_calendar[pid]
            base_date = pc["base_date"]
            bench_base = pc["bench_base"]
            event_idx = pc["event_idx"]

            # Determine the exact date range used for sigma and horizons (strictly <= max target).
            pre_strict = [r for r in raw_history if r["date"] < t0]
            if len(pre_strict) >= 2:
                start_idx = max(0, len(pre_strict) - 61)
                earliest_used_date = pre_strict[start_idx]["date"]
            else:
                earliest_used_date = base_date or t0
            max_target_date = (
                calendar[event_idx + 60]
                if event_idx is not None and event_idx + 60 < len(calendar)
                else (calendar[-1] if calendar else t0)
            )
            history_start = min((r["date"] for r in raw_history), default=earliest_used_date)

            applied_actions: list[dict[str, Any]] = []
            unadjusted_events: list[dict[str, Any]] = []
            price_source = "daily_price_delivery_adjusted"
            duck_actions = _duckdb_actions_for(duckdb_ctx, isin)
            duck_closes = (
                {}
                if duck_actions
                else _duckdb_adj_closes(
                    duckdb_ctx, isin, sorted(symbols_for_sec), history_start, max_target_date
                )
            )
            if duck_closes:
                history = [dict(r) for r in raw_history]
                matched = 0
                for r in history:
                    if r["date"] in duck_closes:
                        r["close_raw"] = r["close"]
                        r["close"] = duck_closes[r["date"]]
                        matched += 1
                price_source = "duckdb_px_nse_adj"
                if matched == 0:
                    price_source = "daily_price_delivery_adjusted"
                    duck_closes = {}
            if not duck_closes:
                sec_actions = _actions_for_security(
                    corporate_actions,
                    duck_actions,
                    isin,
                    symbols_for_sec,
                )
                history, applied_actions, unadjusted_events = _adjust_price_history(
                    raw_history,
                    sec_actions,
                    earliest_used_date=earliest_used_date,
                    max_target_date=max_target_date,
                    ca_table_available=ca_table_available,
                )
            unadjusted_corp_action = bool(unadjusted_events)
            pre = [r for r in history if base_date and r["date"] <= base_date]
            base_row = pre[-1] if pre else None
            sigma = None if unadjusted_corp_action else _sigma_60d(history, t0)

            ckey = (isin, t0)
            if ckey not in confounder_cache:
                ann_symbols = [s for s in (pred.get("symbol"), m_info.get("symbol")) if s]
                ann_symbols += [r.get("symbol") for r in raw_history if r.get("symbol")]
                confounder_cache[ckey] = _confounder_events(
                    ann_con, ann_symbols, bse_code, t0
                )
            conf_events = confounder_cache[ckey]
            confounded = bool(conf_events)

            leaks = _collect_pit_leaks(pred, pred_meta, t0, pid)
            if leaks:
                pit_leaks.extend(leaks)

            horizons: dict[str, dict[str, Any]] = {}
            for h in (5, 20, 60):
                res = _compute_horizon_result(
                    prediction=pred,
                    history=history,
                    base_row=base_row,
                    base_bench_close=bench_base,
                    target_date=target_for_event(pc, h),
                    bench_series=bench_series,
                    horizon_days=h,
                    sigma_60d=sigma,
                    confounded=confounded,
                    confounder_events=conf_events,
                    unadjusted_corp_action=unadjusted_corp_action,
                    unadjusted_events=unadjusted_events,
                    corporate_actions_applied=applied_actions,
                    price_source=price_source,
                )
                horizons[f"t+{h}"] = res
            primary_key = f"t+{pred['horizon_days']}"
            primary_result = horizons.get(primary_key)
            if primary_result is None:
                primary_result = _compute_horizon_result(
                    prediction=pred,
                    history=history,
                    base_row=base_row,
                    base_bench_close=bench_base,
                    target_date=target_for_event(pc, pred["horizon_days"]),
                    bench_series=bench_series,
                    horizon_days=pred["horizon_days"],
                    sigma_60d=sigma,
                    confounded=confounded,
                    confounder_events=conf_events,
                    unadjusted_corp_action=unadjusted_corp_action,
                    unadjusted_events=unadjusted_events,
                    corporate_actions_applied=applied_actions,
                    price_source=price_source,
                )

            evaluated.append(
                {
                    "policy_id": pid,
                    "isin": isin,
                    "company_name": m_info.get("company_name"),
                    "symbol": symbol,
                    "bse_code": bse_code,
                    "order": pred["order"],
                    "direction": pred["direction"],
                    "confidence": pred["confidence"],
                    "probability": pred["probability"],
                    "horizon": pred["horizon"],
                    "horizon_days": pred["horizon_days"],
                    "reason": pred["reason"],
                    "announcement_timing": pc["announcement_timing"],
                    "base_date": base_date,
                    "confounded": confounded,
                    "confounder_events": conf_events,
                    "sigma_60d": sigma,
                    "unadjusted_corp_action": unadjusted_corp_action,
                    "unadjusted_events": unadjusted_events,
                    "corporate_actions_applied": applied_actions,
                    "price_source": price_source,
                    "horizons": horizons,
                    "primary_key": primary_key,
                    "primary_result": primary_result,
                    "raw_prediction": pred,
                }
            )

        # ---- 1. Confident wrong answers FIRST ---------------------------------
        confident_wrong: list[dict[str, Any]] = []
        for row in evaluated:
            res = row["primary_result"]
            if not res or not res.get("scored"):
                continue
            if res.get("confident_wrong"):
                confident_wrong.append(
                    {
                        "policy_id": row["policy_id"],
                        "isin": row["isin"],
                        "company_name": row["company_name"],
                        "order": row["order"],
                        "direction": row["direction"],
                        "confidence": row["confidence"],
                        "probability": row["probability"],
                        "horizon": row["horizon"],
                        "horizon_days": row["horizon_days"],
                        "abnormal_return": round(res["abnormal_return"], 6),
                        "noise_floor": _floor_round(res.get("noise_floor")),
                        "realized_direction": res.get("realized_direction"),
                        "confounded": row["confounded"],
                        "reason": row["reason"],
                        "_abs_ar": abs(res["abnormal_return"]),
                    }
                )
        confidence_priority = {"high": 0, "medium": 1, "low": 2}
        confident_wrong.sort(
            key=lambda x: (
                confidence_priority.get(x["confidence"], 9),
                x["confounded"],
                -x["_abs_ar"],
                x["policy_id"],
                x["isin"],
            )
        )
        for item in confident_wrong:
            item.pop("_abs_ar", None)
        confident_wrong_all = [x for x in confident_wrong if not x["confounded"]]

        def wrong_rate(rows: list[dict[str, Any]], confidence: str, ex_confounders: bool) -> dict[str, Any]:
            pool = [
                r
                for r in rows
                if r["confidence"] == confidence
                and r["direction"] in {"gain", "lose"}
                and r["primary_result"]
                and r["primary_result"].get("scored")
                and (not ex_confounders or not r["confounded"])
            ]
            wrong_rows = [
                r for r in pool if r["primary_result"].get("confident_wrong")
            ]
            nonflat_pool = [
                r
                for r in pool
                if r["primary_result"].get("realized_direction") != "flat"
            ]
            nonflat_wrong = [
                r for r in wrong_rows if r["primary_result"].get("realized_direction") != "flat"
            ]
            return {
                "directional_scored": len(pool),
                "confident_wrong": len(wrong_rows),
                "rate_all_scored": round(len(wrong_rows) / len(pool), 4) if pool else None,
                "rate_nonflat": round(len(nonflat_wrong) / len(nonflat_pool), 4) if nonflat_pool else None,
                "nonflat_scored": len(nonflat_pool),
            }

        high_ex = wrong_rate(evaluated, "high", True)
        medium_ex = wrong_rate(evaluated, "medium", True)
        high_all = wrong_rate(evaluated, "high", False)
        medium_all = wrong_rate(evaluated, "medium", False)
        second_order_inversions_all = [
            x
            for x in confident_wrong
            if x["order"] == "2nd" and x["confidence"] in {"high", "medium"}
        ]
        second_order_inversions_ex = [
            x
            for x in confident_wrong_all
            if x["order"] == "2nd" and x["confidence"] in {"high", "medium"}
        ]
        high_second_order_inversions_all = [
            x for x in second_order_inversions_all if x["confidence"] == "high"
        ]
        high_second_order_inversions_ex = [
            x for x in second_order_inversions_ex if x["confidence"] == "high"
        ]

        # ---- 2. Negative-control false positives ------------------------------
        control_fps: list[dict[str, Any]] = []
        control_hm_calls = 0
        control_low_calls: list[dict[str, Any]] = []
        for row in evaluated:
            if (row["policy_id"], row["isin"]) not in control_pairs:
                continue
            if row["confidence"] in ("high", "medium") and row["direction"] != "insufficient_proof":
                control_hm_calls += 1
                res = row["primary_result"]
                control_fps.append(
                    {
                        "policy_id": row["policy_id"],
                        "isin": row["isin"],
                        "company_name": row["company_name"],
                        "order": row["order"],
                        "direction": row["direction"],
                        "confidence": row["confidence"],
                        "probability": row["probability"],
                        "horizon": row["horizon"],
                        "abnormal_return": round(res["abnormal_return"], 6)
                        if res and res.get("scored")
                        else None,
                        "reason": row["reason"],
                    }
                )
            elif row["direction"] in ("gain", "lose"):
                control_low_calls.append(
                    {
                        "policy_id": row["policy_id"],
                        "isin": row["isin"],
                        "confidence": row["confidence"],
                        "direction": row["direction"],
                    }
                )
        control_fps.sort(key=lambda x: (confidence_priority.get(x["confidence"], 9), x["policy_id"], x["isin"]))

        # ---- 3. PIT leaks (deduplicated) --------------------------------------
        seen_leaks: set[tuple[Any, ...]] = set()
        unique_leaks: list[dict[str, Any]] = []
        for leak in pit_leaks:
            k = (leak.get("policy_id"), leak.get("isin"), leak.get("field"), str(leak.get("value")))
            if k not in seen_leaks:
                seen_leaks.add(k)
                unique_leaks.append(leak)

        # ---- 4. Directional hit rate & spread --------------------------------
        by_order: dict[str, Any] = {}
        for order in ("1st", "2nd"):
            order_rows = _select_predictions(evaluated, order=order, ex_confounders=False)
            hit_table: dict[str, Any] = {}
            for h in (5, 20, 60):
                hm_rows = [r for r in order_rows if r["confidence"] in {"high", "medium"} and r["direction"] in {"gain", "lose"}]
                high_rows = [r for r in order_rows if r["confidence"] == "high" and r["direction"] in {"gain", "lose"}]
                hit_table[f"t+{h}"] = {
                    "high_medium": {
                        "all": _horizon_hit_summary(hm_rows, h, False),
                        "ex_confounders": _horizon_hit_summary(hm_rows, h, True),
                    },
                    "high": {
                        "all": _horizon_hit_summary(high_rows, h, False),
                        "ex_confounders": _horizon_hit_summary(high_rows, h, True),
                    },
                }
            spread_table: dict[str, Any] = {}
            for h in (5, 20):
                spread_table[f"t+{h}"] = {
                    "ex_confounders": _spread_by_policy(order_rows, h, order=order, ex_confounders=True),
                    "all": _spread_by_policy(order_rows, h, order=order, ex_confounders=False),
                }
            by_order[order] = {"hit_rate": hit_table, "spread": spread_table}

        # Also a same-policy aggregate spread across both orders (for the >=7/10 policy gate).
        spread_any_order: dict[str, Any] = {}
        per_policy_baseline: dict[str, Any] = {}
        for h in (5, 20):
            spread_any_order[f"t+{h}"] = {
                "ex_confounders": _spread_by_policy(evaluated, h, order=None, ex_confounders=True),
                "all": _spread_by_policy(evaluated, h, order=None, ex_confounders=False),
            }
            per_policy_baseline[f"t+{h}"] = {
                "ex_confounders": _per_policy_and_baseline_summary(
                    evaluated, policy_by_id, control_pairs, h, ex_confounders=True
                ),
                "all": _per_policy_and_baseline_summary(
                    evaluated, policy_by_id, control_pairs, h, ex_confounders=False
                ),
            }

        eff_cutoff = maker_cutoff or pred_meta.get("maker_knowledge_cutoff")
        eff_masked = (
            bool(masked_entities_and_dates)
            if masked_entities_and_dates is not None
            else bool(pred_meta.get("masked_entities_and_dates", False))
        )
        cutoff_audit = _knowledge_cutoff_audit(
            policy_by_id,
            maker_cutoff=eff_cutoff,
            masked_entities_and_dates=eff_masked,
        )
        second_order_above_low = [
            {
                "policy_id": r["policy_id"],
                "isin": r["isin"],
                "company_name": r["company_name"],
                "confidence": r["confidence"],
                "direction": r["direction"],
                "probability": r["probability"],
            }
            for r in evaluated
            if r["order"] == "2nd"
            and r["confidence"] in {"high", "medium"}
            and r["direction"] in {"gain", "lose"}
        ]

        # ---- 5. Coverage & Brier calibration ---------------------------------
        coverage_by_policy: list[dict[str, Any]] = []
        for pid in POLICY_IDS:
            policy = policy_by_id[pid]
            pc = policy_calendar[pid]
            excluded_pred_isins = {
                row["isin"]
                for row in evaluated
                if row["policy_id"] == pid and row.get("unadjusted_corp_action")
            }
            cov = _policy_coverage(
                ei_con,
                policy,
                evaluated,
                calendar=calendar,
                bench_series=bench_series,
                base_date=pc["base_date"],
                target_date_20=pc["horizon_dates"].get(20),
                quarantined_isins=quarantined_isins,
                corporate_actions=corporate_actions,
                ca_table_available=ca_table_available,
                duckdb_ctx=duckdb_ctx,
                excluded_prediction_isins=excluded_pred_isins,
                horizon=20,
            )
            coverage_by_policy.append(cov)
        top_total = sum(c["top_decile_count"] for c in coverage_by_policy)
        disc_all_total = sum(c["discovered_all_gain"] for c in coverage_by_policy)
        disc_hm_total = sum(c["discovered_high_medium_gain"] for c in coverage_by_policy)

        brier_ex = _brier_stats(evaluated, ex_confounders=True)
        brier_all = _brier_stats(evaluated, ex_confounders=False)

        # ---- Gate checks ------------------------------------------------------
        hard_fail_reasons: list[str] = []
        warnings: list[str] = []
        if unique_leaks:
            hard_fail_reasons.append("pit_leaks")
        if high_ex["rate_all_scored"] is not None and high_ex["rate_all_scored"] > 0.10 + 1e-12:
            hard_fail_reasons.append("high_confident_wrong_rate_gt_10pct")
        if len(control_fps) > 0:
            hard_fail_reasons.append("negative_control_false_positive")
        if high_second_order_inversions_ex:
            hard_fail_reasons.append("second_order_inversion")
        if high_ex["rate_all_scored"] is not None and 0.05 < high_ex["rate_all_scored"] <= 0.10:
            warnings.append("high_confident_wrong_rate_above_5pct_target")
        if second_order_above_low:
            warnings.append("second_order_above_low_confidence_cap")
            if enforce_second_order_low_cap:
                hard_fail_reasons.append("second_order_above_low_confidence_cap")

        evidence_reasons: list[str] = []
        if len(POLICY_IDS) < 20:
            evidence_reasons.append(f"dev_set_{len(POLICY_IDS)}_policies_lt_20_unseen")
        if not cutoff_audit["all_blind_proven"]:
            evidence_reasons.append("maker_cutoff_unknown_or_pre_cutoff_unmasked")
        if hard_fail_reasons:
            evidence_reasons.append("hard_fail")
        evidence_status = "promising_not_shown" if evidence_reasons else "proving_set_pass"

        # Scorecard keys are deliberately inserted in the mandatory reporting order.
        scorecard: dict[str, Any] = {
            "confident_wrong": {
                "confident_wrong_predictions": confident_wrong,
                "ex_confounder_confident_wrong_predictions": confident_wrong_all,
                "rates": {
                    "high_ex_confounders": high_ex,
                    "medium_ex_confounders": medium_ex,
                    "high_all": high_all,
                    "medium_all": medium_all,
                },
                "second_order_inversions": {
                    "all": second_order_inversions_all,
                    "ex_confounders": second_order_inversions_ex,
                },
                "high_second_order_inversions": {
                    "all": high_second_order_inversions_all,
                    "ex_confounders": high_second_order_inversions_ex,
                },
                "second_order_above_low_cap": {
                    "enforced": bool(enforce_second_order_low_cap),
                    "count": len(second_order_above_low),
                    "calls": second_order_above_low,
                },
                "targets": {
                    "high_confidence_target_max": 0.05,
                    "high_confidence_hard_fail_above": 0.10,
                    "inverted_second_order_sign_hard_fail": True,
                },
                "gate_hard_fail": bool(
                    (
                        high_ex["rate_all_scored"] is not None
                        and high_ex["rate_all_scored"] > 0.10 + 1e-12
                    )
                    or high_second_order_inversions_ex
                ),
            },
            "negative_control_false_positives": {
                "control_pairs": len(control_pairs),
                "high_medium_directional_calls_on_controls": control_hm_calls,
                "false_positive_predictions": control_fps,
                "count": len(control_fps),
                "low_or_other_directional_control_calls": control_low_calls,
                "meets_zero_false_positives": len(control_fps) == 0,
            },
            "pit_leaks": {
                "count": len(unique_leaks),
                "leaks": unique_leaks,
                "hard_blocker": bool(unique_leaks),
                "rule": "every profile/evidence date must be <= policy t0; no post-t0 data",
            },
            "directional_hit_rate_and_spread": {
                "by_order": by_order,
                "spread_any_order_by_policy": spread_any_order,
                "per_policy_and_sector_baseline": per_policy_baseline,
                "notes": "Hit rate excludes flat/noisy outcomes (|AR| <= 1.0*noise_floor). Count by policy, not row; compare against both equal-weighted evaluated-sector move and naive sector rule.",
            },
            "coverage_and_brier_calibration": {
                "coverage": {
                    "horizon": "t+20",
                    "per_policy": coverage_by_policy,
                    "top_decile_total": top_total,
                    "discovered_all_gain": disc_all_total,
                    "discovered_high_medium_gain": disc_hm_total,
                    "coverage_all_gain": round(disc_all_total / top_total, 4) if top_total else None,
                    "coverage_high_medium_gain": round(disc_hm_total / top_total, 4) if top_total else None,
                    "method": "top-decile universe by AR at t+20 on exact base/target dates (non-quarantined price rows)",
                },
                "brier": {
                    "ex_confounders": brier_ex,
                    "all": brier_all,
                    "probability_definition": "probability of predicted direction over stated horizon; Brier uses non-flat gain/lose calls",
                    "calibration_gap_by_confidence": {
                        b: brier_ex["by_confidence"][b]["calibration_gap"]
                        for b in ("high", "medium", "low")
                    },
                },
            },
            "gate": {
                "hard_fail": bool(hard_fail_reasons),
                "hard_fail_reasons": hard_fail_reasons,
                "warnings": warnings,
                "evidence_status": evidence_status,
                "evidence_reasons": evidence_reasons,
                "knowledge_cutoff_audit": cutoff_audit,
                "policies_sha256_verified": policies_hash,
                "predictions_sha256_verified": preds_hash,
            },
            "meta": {
                "policy_count": len(POLICY_IDS),
                "prediction_count": len(evaluated),
                "negative_control_policy_isin_pairs": len(control_pairs),
                "benchmark_index": benchmark_index,
                "benchmark_source": benchmark_source,
                "calendar_days": len(calendar),
                "announcements_db_available": ann_con is not None,
                "corporate_actions_table_available": ca_table_available,
                "corporate_actions_rows_in_range": len(corporate_actions),
                "duckdb_path": str(duckdb_path) if duckdb_path else None,
                "unadjusted_corp_action_excluded_predictions": sum(
                    1 for r in evaluated if r.get("unadjusted_corp_action")
                ),
                "evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "policies_path": str(Path(policies_path)),
                "predictions_path": str(Path(predictions_path)),
            },
            "details": {
                "predictions": [
                    {
                        "policy_id": row["policy_id"],
                        "isin": row["isin"],
                        "company_name": row["company_name"],
                        "symbol": row["symbol"],
                        "bse_code": row.get("bse_code"),
                        "order": row["order"],
                        "direction": row["direction"],
                        "confidence": row["confidence"],
                        "probability": row["probability"],
                        "horizon": row["horizon"],
                        "horizon_days": row["horizon_days"],
                        "announcement_timing": row.get("announcement_timing"),
                        "base_date": row["base_date"],
                        "confounded": row["confounded"],
                        "confounder_events": row["confounder_events"],
                        "sigma_60d": round(row["sigma_60d"], 6) if row["sigma_60d"] is not None else None,
                        "unadjusted_corp_action": row.get("unadjusted_corp_action", False),
                        "unadjusted_events": row.get("unadjusted_events", []),
                        "corporate_actions_applied": row.get("corporate_actions_applied", []),
                        "price_source": row.get("price_source"),
                        "primary_key": row["primary_key"],
                        "primary_result": _round_metrics(row["primary_result"]),
                        "horizons": {
                            k: _round_metrics(v) for k, v in row["horizons"].items()
                        },
                    }
                    for row in evaluated
                ]
            },
        }

        if write:
            out_path = guard_output_path(Path(out_dir))
            out_path.mkdir(parents=True, exist_ok=True)
            json_path = guard_output_path(out_path / "scorecard.json")
            md_path = guard_output_path(out_path / "scorecard.md")
            json_path.write_text(
                json.dumps(scorecard, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            md_path.write_text(render_markdown(scorecard), encoding="utf-8")
            scorecard["meta"]["scorecard_json_path"] = str(json_path)
            scorecard["meta"]["scorecard_md_path"] = str(md_path)
        return scorecard
    finally:
        ei_con.close()
        if ann_con is not None:
            ann_con.close()
        if duckdb_ctx is not None:
            try:
                duckdb_ctx["con"].close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Markdown scorecard (mandatory order: confident wrong FIRST)
# ---------------------------------------------------------------------------


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def _fmt_num(value: float | None, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def render_markdown(scorecard: dict[str, Any]) -> str:
    cw = scorecard["confident_wrong"]
    nc = scorecard["negative_control_false_positives"]
    pl = scorecard["pit_leaks"]
    dh = scorecard["directional_hit_rate_and_spread"]
    cb = scorecard["coverage_and_brier_calibration"]
    gate = scorecard["gate"]
    meta = scorecard["meta"]

    lines: list[str] = []
    lines.append("# Policy Edge Blind 10-Policy Scorecard")
    lines.append("")
    lines.append(
        f"- policies: {meta['policy_count']}  |  predictions scored: {meta['prediction_count']}  |  "
        f"benchmark: {meta['benchmark_source']}"
    )
    lines.append(
        f"- policies SHA-256: `{gate['policies_sha256_verified']}`  |  "
        f"predictions SHA-256: `{gate['predictions_sha256_verified']}`"
    )
    lines.append(
        f"- **GATE: {'HARD FAIL' if gate['hard_fail'] else 'PASS'}** "
        + (f"({', '.join(gate['hard_fail_reasons'])})" if gate["hard_fail_reasons"] else "")
    )
    ev_reasons = ", ".join(gate.get("evidence_reasons") or [])
    kc = gate.get("knowledge_cutoff_audit") or {}
    lines.append(
        f"- **EVIDENCE STATUS: `{gate.get('evidence_status', 'promising_not_shown')}`**"
        + (f" ({ev_reasons})" if ev_reasons else "")
        + f" | maker_cutoff: `{kc.get('maker_knowledge_cutoff') or 'unknown'}`"
        + f" | masked: `{kc.get('masked_entities_and_dates', False)}`"
    )
    lines.append("")

    # 1. Confident wrong FIRST
    lines.append("## 1. Confident wrong answers FIRST")
    lines.append("")
    rates = cw["rates"]
    lines.append(
        f"- high confidence (ex-confounders): wrong {rates['high_ex_confounders']['confident_wrong']} / "
        f"{rates['high_ex_confounders']['directional_scored']} scored directional "
        f"(rate {_fmt_pct(rates['high_ex_confounders']['rate_all_scored'])}; target <= 5%, hard fail > 10%)"
    )
    lines.append(
        f"- medium confidence (ex-confounders): wrong {rates['medium_ex_confounders']['confident_wrong']} / "
        f"{rates['medium_ex_confounders']['directional_scored']} scored directional "
        f"(rate {_fmt_pct(rates['medium_ex_confounders']['rate_all_scored'])})"
    )
    lines.append(
        f"- high confidence (all): {rates['high_all']['confident_wrong']} / "
        f"{rates['high_all']['directional_scored']} (rate {_fmt_pct(rates['high_all']['rate_all_scored'])})"
    )
    lines.append("")
    if cw["confident_wrong_predictions"]:
        lines.append("| confidence | order | policy | ISIN | direction | horizon | AR | noise_floor | confounded | reason |")
        lines.append("|---|---|---|---|---|---|---:|---:|---|---|")
        for item in cw["confident_wrong_predictions"]:
            reason = str(item.get("reason") or "").replace("|", "/")[:120]
            lines.append(
                f"| {item['confidence']} | {item['order']} | {item['policy_id']} | {item['isin']} | "
                f"{item['direction']} | {item['horizon']} | {_fmt_pct(item['abnormal_return'])} | "
                f"{_fmt_pct(item['noise_floor'])} | {'yes' if item['confounded'] else 'no'} | {reason} |"
            )
    else:
        lines.append("No confident wrong directional answers at the primary horizon.")
    so_all = cw["second_order_inversions"]["all"]
    so_ex = cw["second_order_inversions"]["ex_confounders"]
    so_high_all = cw["high_second_order_inversions"]["all"]
    so_high_ex = cw["high_second_order_inversions"]["ex_confounders"]
    if so_all or so_ex:
        lines.append("")
        lines.append(
            f"Second-order confident-wrong inversions: all={len(so_all)} "
            f"(high={len(so_high_all)}); ex-confounders={len(so_ex)} "
            f"(high={len(so_high_ex)}; gate uses ex-confounders)"
        )
    lines.append("")

    # 2. Negative-control false positives
    lines.append("## 2. Negative-control false positives")
    lines.append("")
    lines.append(
        f"- control pairs: {nc['control_pairs']}  |  high/medium directional calls on controls: "
        f"{nc['high_medium_directional_calls_on_controls']}  |  false positives: {nc['count']}  |  "
        f"meets zero: {'yes' if nc['meets_zero_false_positives'] else 'no'}"
    )
    if nc["false_positive_predictions"]:
        lines.append("")
        lines.append("| confidence | policy | ISIN | direction | horizon | AR | reason |")
        lines.append("|---|---|---|---|---|---:|---|")
        for item in nc["false_positive_predictions"]:
            lines.append(
                f"| {item['confidence']} | {item['policy_id']} | {item['isin']} | {item['direction']} | "
                f"{item['horizon']} | {_fmt_pct(item['abnormal_return'])} | {str(item['reason']).replace('|', '/')[:100]} |"
            )
    lines.append("")

    # 3. PIT leaks
    lines.append("## 3. PIT leaks")
    lines.append("")
    lines.append(
        f"- leaks: {pl['count']}  |  hard blocker: {'yes' if pl['hard_blocker'] else 'no'}  |  rule: {pl['rule']}"
    )
    if pl["leaks"]:
        lines.append("")
        lines.append("| policy | ISIN | field | value | t0 |")
        lines.append("|---|---|---|---|---|")
        for leak in pl["leaks"]:
            lines.append(
                f"| {leak.get('policy_id')} | {leak.get('isin')} | {leak.get('field')} | "
                f"{leak.get('value')} | {leak.get('t0')} |"
            )
    lines.append("")

    # 4. Directional hit rate & spread
    lines.append("## 4. Directional hit rate & spread (1st vs 2nd order; t+5 and t+20)")
    lines.append("")
    for order in ("1st", "2nd"):
        lines.append(f"### {order}-order")
        lines.append("")
        lines.append("| horizon | confidence | mode | non-flat | hits | hit rate |")
        lines.append("|---|---|---|---:|---:|---:|")
        for h in (5, 20, 60):
            cell = dh["by_order"][order]["hit_rate"][f"t+{h}"]
            for conf_label in ("high", "high_medium"):
                entry = cell[conf_label]
                for mode in ("ex_confounders", "all"):
                    st = entry[mode]
                    lines.append(
                        f"| t+{h} | {conf_label} | {mode} | {st['scored_nonflat']} | {st['hits']} | {_fmt_pct(st['hit_rate'])} |"
                    )
        lines.append("")
        for h in (5, 20):
            sp = dh["by_order"][order]["spread"][f"t+{h}"]["ex_confounders"]
            lines.append(
                f"- spread t+{h} (ex-confounders): positive in {sp['positive_spread_policies']} / "
                f"{sp['policies_with_both_sides']} policies with both gain & lose baskets "
                f"(meets >=7/10: {'yes' if sp['meets_7_of_10'] else 'no'})"
            )
        lines.append("")
    lines.append("### Same-policy spread (both orders combined, ex-confounders)")
    lines.append("")
    for h in (5, 20):
        sp = dh["spread_any_order_by_policy"][f"t+{h}"]["ex_confounders"]
        lines.append(
            f"- t+{h}: positive in {sp['positive_spread_policies']} / {sp['policies_with_both_sides']} "
            f"policies with both baskets; meets >=7/10: {'yes' if sp['meets_7_of_10'] else 'no'}"
        )
        for pid, row in sp["by_policy"].items():
            if row["spread"] is not None:
                lines.append(
                    f"  - {pid}: gain mean AR {_fmt_pct(row['gain_mean_ar'])}, lose mean AR "
                    f"{_fmt_pct(row['lose_mean_ar'])}, spread {_fmt_pct(row['spread'])}"
                )
    lines.append("")

    lines.append("### Per-policy wins vs evaluated-sector move & naive sector rule (count by policy, not row)")
    lines.append("")
    ppb = dh.get("per_policy_and_sector_baseline") or {}
    for h in (5, 20):
        slot = (ppb.get(f"t+{h}") or {}).get("ex_confounders")
        if not slot:
            continue
        lines.append(
            f"- **t+{h} (ex-confounders)**: model policies won **{slot['policies_won']} / "
            f"{slot['policies_with_directional_calls']}** | beat sector basket **{slot['policies_beating_sector_basket']} / "
            f"{slot['policies_with_directional_calls']}** | beat naive sector rule (same directional rows) **{slot['policies_beating_naive_sector_rule']} / "
            f"{slot['policies_with_directional_calls']}** (naive same-rows won {slot['naive_sector_rule_same_rows_policies_won']}/{slot['policies_with_directional_calls']}; "
            f"full basket won {slot['naive_sector_rule_full_basket_policies_won']}/10, control FPs: {slot['naive_sector_rule_control_fps']})"
        )
    slot20 = (ppb.get("t+20") or {}).get("ex_confounders")
    if slot20:
        lines.append("")
        lines.append("| policy | t0 | dir calls | 1st hits/nf | 2nd hits/nf | sector AR | model AR | excess vs sector | naive same-row AR | naive basket AR | beats naive |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for pid, r in slot20["by_policy"].items():
            lines.append(
                f"| {pid} | {r['t0']} | {r['directional_calls']} | "
                f"{r['first_order_hits']}/{r['first_order_nonflat']} | "
                f"{r['second_order_hits']}/{r['second_order_nonflat']} | "
                f"{_fmt_pct(r['sector_basket_mean_ar'])} | {_fmt_pct(r['model_mean_signed_ar'])} | "
                f"{_fmt_pct(r['model_excess_vs_sector_ar'])} | {_fmt_pct(r['naive_rule_same_rows_mean_signed_ar'])} | "
                f"{_fmt_pct(r['naive_rule_full_basket_mean_signed_ar'])} | "
                f"{'yes' if r['beats_naive_sector_rule'] else ('no' if r['beats_naive_sector_rule'] is False else 'n/a')} |"
            )
    lines.append("")

    # 5. Coverage & Brier calibration
    lines.append("## 5. Coverage & Brier calibration")
    lines.append("")
    cov = cb["coverage"]
    lines.append(
        f"- coverage t+20: discovered {cov['discovered_all_gain']} / {cov['top_decile_total']} "
        f"realized top-decile movers (all gain calls: {_fmt_pct(cov['coverage_all_gain'])}; "
        f"high/medium gain calls: {cov['discovered_high_medium_gain']} / {cov['top_decile_total']} = "
        f"{_fmt_pct(cov['coverage_high_medium_gain'])})"
    )
    brier = cb["brier"]["ex_confounders"]
    lines.append("")
    lines.append(
        f"- Brier score (ex-confounders, non-flat gain/lose): {_fmt_num(brier['overall']['brier_score'])} "
        f"on n={brier['overall']['n']}; mean probability {_fmt_pct(brier['overall']['mean_probability'])}; "
        f"hit rate {_fmt_pct(brier['overall']['hit_rate'])}; calibration gap "
        f"{_fmt_pct(brier['overall']['calibration_gap'])}"
    )
    lines.append(
        f"- calibration ordering high > medium > low: "
        f"{brier['hit_rate_high_gt_medium_gt_low']}"
    )
    lines.append("")
    lines.append("| confidence | n | mean prob | hit rate | Brier | calibration gap |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for b in ("high", "medium", "low"):
        x = brier["by_confidence"][b]
        lines.append(
            f"| {b} | {x['n']} | {_fmt_pct(x['mean_probability'])} | {_fmt_pct(x['hit_rate'])} | "
            f"{_fmt_num(x['brier_score'], 4)} | {_fmt_pct(x['calibration_gap'])} |"
        )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("freeze-policies")
    f.add_argument("--ei-db", default=str(DEFAULT_EI_DB))
    f.add_argument("--out-dir", default=str(DEFAULT_SIDE_DIR))

    e = sub.add_parser("evaluate")
    e.add_argument("--ei-db", default=str(DEFAULT_EI_DB))
    e.add_argument("--ann-db", default=str(DEFAULT_ANN_DB))
    e.add_argument("--policies", default=str(DEFAULT_SIDE_DIR / "blind_policies.json"))
    e.add_argument("--policies-sha256", default=None)
    e.add_argument("--policies-sha-file", default=None)
    e.add_argument("--predictions", required=True)
    e.add_argument("--predictions-sha256", default=None)
    e.add_argument("--predictions-sha-file", default=None)
    e.add_argument("--controls", default=None)
    e.add_argument("--benchmark-index", default="Nifty 500")
    e.add_argument("--duckdb", default=None, help="optional DuckDB snapshot with px_nse_adj / adj_factor")
    e.add_argument("--maker-cutoff", default=None, help="maker model knowledge cutoff YYYY-MM-DD")
    e.add_argument("--masked", action="store_true", help="set if company names and dates were masked for pre-cutoff policies")
    e.add_argument("--enforce-second-order-low-cap", action="store_true", help="hard-fail any 2nd-order directional call above confidence=low")
    e.add_argument("--out-dir", default=str(DEFAULT_SIDE_DIR))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "freeze-policies":
        result = freeze_policies(args.ei_db, args.out_dir)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    result = evaluate(
        args.ei_db,
        args.ann_db,
        policies_path=args.policies,
        predictions_path=args.predictions,
        out_dir=args.out_dir,
        policies_sha256=args.policies_sha256,
        policies_sha_file=args.policies_sha_file,
        predictions_sha256=args.predictions_sha256,
        predictions_sha_file=args.predictions_sha_file,
        controls_path=args.controls,
        benchmark_index=args.benchmark_index,
        duckdb_path=args.duckdb,
        maker_cutoff=args.maker_cutoff,
        masked_entities_and_dates=True if args.masked else None,
        enforce_second_order_low_cap=args.enforce_second_order_low_cap,
    )
    print(json.dumps(result["gate"], indent=2, ensure_ascii=False))
    print(f"scorecard: {result['meta'].get('scorecard_json_path')}")
    print(f"scorecard_md: {result['meta'].get('scorecard_md_path')}")
    return 0


if __name__ == "__main__":  # pragma: no cover - module CLI
    raise SystemExit(main())
