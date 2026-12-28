"""One NSE corporate-action record to the stored columns. Pure: no database, network or
package import, so the daily run can use it inside an open write transaction."""

from datetime import datetime
from typing import Any

SOURCE_NSE_OFFICIAL = "nse_official"

# Normalization map: keyword (lower) -> action_type. Order matters (first match wins).
ACTION_RULES: tuple[tuple[str, str], ...] = (
    ("bonus", "BONUS"),
    ("split", "SPLIT"),
    ("right", "RIGHTS"),
    ("buy back", "BUYBACK"),
    ("buyback", "BUYBACK"),
    ("demerger", "DEMERGER"),  # before "merger", which it contains
    ("de-merger", "DEMERGER"),
    ("de merger", "DEMERGER"),
    ("spin off", "DEMERGER"),
    ("merger", "MERGER"),
    ("amalgamation", "MERGER"),
    ("interest", "INTEREST"),
    ("agm", "AGM"),
    ("dividend", "DIVIDEND"),
    ("distribution", "DIVIDEND"),
    ("payout", "DIVIDEND"),
)


def action_type(subject: str) -> str:
    low = (subject or "").lower()
    return next((kind for word, kind in ACTION_RULES if word in low), "OTHER")


def parse_date(value: Any) -> str | None:
    """NSE dates look like '30-Apr-2026' or '-' / null. Return ISO or None."""
    if not value or value in ("-", "00-00-0000", "0000-00-00"):
        return None
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return None


def to_float(value: Any) -> float | None:
    if value is None or value == "-":
        return None
    try:
        return float(str(value).replace(",", ""))
    except Exception:
        return None


def normalize(rec: dict[str, Any]) -> dict[str, Any]:
    subject = (rec.get("subject") or "").strip()
    return {
        "isin": rec.get("isin"),
        "symbol": rec.get("symbol"),
        "company_name": rec.get("comp"),
        "subject": subject,
        "action_type": action_type(subject),
        "ex_date": parse_date(rec.get("exDate")),
        "rec_date": parse_date(rec.get("recDate")),
        "bc_start_date": parse_date(rec.get("bcStartDate")),
        "bc_end_date": parse_date(rec.get("bcEndDate")),
        "nd_start_date": parse_date(rec.get("ndStartDate")),
        "nd_end_date": parse_date(rec.get("ndEndDate")),
        "broadcast_date": parse_date(rec.get("caBroadcastDate")),
        "face_value": to_float(rec.get("faceVal")),
        "series": rec.get("series"),
        "industry": rec.get("ind"),
        "source": SOURCE_NSE_OFFICIAL,
    }
