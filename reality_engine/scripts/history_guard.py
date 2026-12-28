"""Refuse to replace symbol_isin_history / security_master with a poorer copy (24 Dec 2026).

On a rebuild with the 2019-2025 bhavcopy zips moved to Drive, build_security_master dropped those years. Used by that
builder (before it swaps its new tables in) and by build_truth_snapshot (before it publishes a snapshot).

A history row is (exchange, symbol, isin, first_date, last_date, n_days). Two checks per exchange, both at 1%:
  * per calendar year, symbols covered by the old rows and not by the new ones (net gains do not offset losses);
  * total n_days (observed symbol-days). Needed because a run spans min..max date: a symbol seen in 2018 and 2026
    still "covers" 2019-2025 when every price file in between is missing.
"""
MAX_LOSS = 0.01


def _by_year(rows):
    symbols, days = {}, {}
    for exchange, symbol, _isin, first, last, n_days in rows:
        days[exchange] = days.get(exchange, 0) + (n_days or 0)
        for year in range(int(str(first)[:4]), int(str(last)[:4]) + 1):
            symbols.setdefault((exchange, year), set()).add(symbol)
    return symbols, days


def history_losses(old_rows, new_rows):
    """Reasons to refuse `new_rows` in place of `old_rows`; empty when nothing is lost beyond 1%."""
    (old_sym, old_days), (new_sym, new_days) = _by_year(old_rows), _by_year(new_rows)
    out = []
    for (exchange, year), symbols in sorted(old_sym.items()):
        lost = len(symbols - new_sym.get((exchange, year), set()))
        if lost > MAX_LOSS * len(symbols):
            out.append(f"{exchange} {year}: {lost} of {len(symbols)} symbols lost")
    for exchange, total in sorted(old_days.items()):
        got = new_days.get(exchange, 0)
        if total - got > MAX_LOSS * total:
            out.append(f"{exchange} observed symbol-days: {total} -> {got}")
    return out


def isin_losses(old_isins, new_isins, label="security_master"):
    """The same 1% rule for the set of companies (ISINs) in security_master."""
    old = set(old_isins)
    lost = len(old - set(new_isins))
    return [f"{label}: {lost} of {len(old)} ISINs lost"] if lost > MAX_LOSS * len(old) else []
