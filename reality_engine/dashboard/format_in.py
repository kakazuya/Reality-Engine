"""Indian number formatting: lakh/crore grouping and crore labels."""
from __future__ import annotations


def indian_grouping(value: float, decimals: int = 0) -> str:
    """Group digits the Indian way: 12345678 -> '1,23,45,678'."""
    text = f"{value:.{decimals}f}"
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    int_part, dot, frac = text.partition(".")
    if len(int_part) <= 3:
        grouped = int_part
    else:
        head, tail = int_part[:-3], int_part[-3:]
        parts = []
        while head:
            parts.append(head[-2:])
            head = head[:-2]
        grouped = ",".join(reversed(parts)) + "," + tail
    return sign + grouped + (dot + frac if dot else "")


def _rupee_sign(grouped: str, unit: str = "") -> str:
    """Indian order of the minus sign: '-₹2,534.3 cr', never '₹-2,534.3 cr'."""
    if grouped.startswith("-"):
        return f"-₹{grouped[1:]}{unit}"
    return f"₹{grouped}{unit}"


def fmt_crore(crore: float | None, decimals: int = 1) -> str:
    """A value already in Rs crore, e.g. '₹1,234.5 cr' ('-' when missing)."""
    if crore is None:
        return "—"
    return _rupee_sign(indian_grouping(crore, decimals), " cr")


def fmt_inr_crore(rupees: float | None, decimals: int = 1) -> str:
    """Rupees -> Rs crore label, e.g. '₹12.3 cr'."""
    if rupees is None:
        return "—"
    return fmt_crore(rupees / 1e7, decimals)


def fmt_lakh_crore(rupees: float | None) -> str:
    """Rupees shown sensibly: crore above 1 cr, lakh below, else rupees."""
    if rupees is None:
        return "—"
    a = abs(rupees)
    if a >= 1e7:
        return fmt_inr_crore(rupees, 2 if a < 1e9 else 0)
    if a >= 1e5:
        return _rupee_sign(indian_grouping(rupees / 1e5, 1), " lakh")
    return _rupee_sign(indian_grouping(rupees, 0))


def fmt_pct(pct: float | None, decimals: int = 2) -> str:
    """Signed percent with an arrow word, never colour alone."""
    if pct is None:
        return "—"
    arrow = "▲" if pct > 0 else "▼" if pct < 0 else "■"
    return f"{arrow} {pct:+.{decimals}f}%"


def fmt_num(value: float | None, decimals: int = 2) -> str:
    if value is None:
        return "—"
    return indian_grouping(value, decimals)
