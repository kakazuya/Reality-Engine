"""Regression tests for the two company-lookup repairs (T-258, fix 8)."""

import os
import random
import re
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st

# The read-only 350-deck store used by the review (never modified by the tools).
STORE = Path(os.environ.get("DECK_STORE", r"D:/RealityEngine/experiments/deck_tools_20261223/decks.db"))
if not STORE.exists():
    pytest.skip(f"read-only review store not found: {STORE}", allow_module_level=True)


def _catalog():
    con, path = st.connect(STORE)
    try:
        return st.catalog(con, path)
    finally:
        con.close()


def test_exact_symbol_does_not_hide_other_isin_name_words():
    fc = da.find_company("Sanofi", db=STORE)
    assert fc["found"] is True and fc["candidates_total"] == 2
    assert {c["isin"] for c in fc["candidates"]} == {"INE058A01010", "INE0UOS01011"}
    for tool in (
        lambda: da.list_slides("Sanofi", db=STORE),
        lambda: da.search_slides("Sanofi", ["revenue"], db=STORE),
    ):
        got = tool()
        assert got["found"] is False and got.get("ambiguous") is True, got
        assert got["candidates_total"] == 2 and {c["isin"] for c in got["candidates"]} == {
            "INE058A01010",
            "INE0UOS01011",
        }
        assert "slides" not in got and "sha256" not in got and not got.get("hits")
    # an ISIN, or a full exact name only one company has, still opens directly
    for isin, symbol in (("INE058A01010", "SANOFI"), ("INE0UOS01011", "SANOFICONR")):
        got = da.list_slides(isin, db=STORE)
        assert got["found"] is True and got["company"]["symbol"] == symbol, (isin, got)
    for name, symbol in (
        ("Sanofi India Limited", "SANOFI"),
        ("Sanofi Consumer Healthcare India Limited", "SANOFICONR"),
    ):
        fc = da.find_company(name, db=STORE)
        assert fc["found"] is True and fc["candidates_total"] == 1
        assert fc["candidates"][0]["symbol"] == symbol
        ls = da.list_slides(name, db=STORE)
        assert ls["found"] is True and ls["company"]["symbol"] == symbol


def test_misspelling_never_opens_a_company_and_controls():
    for text in ("Pollyplex", "pollyplex"):
        fc = da.find_company(text, db=STORE)
        assert fc["found"] is False and fc["candidates"] == [] and fc["candidates_total"] == 0
        assert fc["did_you_mean"] and fc["did_you_mean"][0]["symbol"] == "POLYPLEX"
        assert "did you mean" in fc["message"] and "presentations" not in fc["did_you_mean"][0]
        ls = da.list_slides(text, db=STORE)
        assert ls["found"] is False and "slides" not in ls and "sha256" not in ls
        assert ls["did_you_mean"][0]["symbol"] == "POLYPLEX"
        ss = da.search_slides(text, ["EBITDA"], db=STORE)
        assert ss["found"] is False and not ss.get("hits") and ss["did_you_mean"][0]["symbol"] == "POLYPLEX"
    # controls
    fc = da.find_company("INFY", db=STORE)
    assert fc["found"] is False and fc["did_you_mean"][0]["symbol"] == "NAUKRI"
    assert da.find_company("Infosys Limited", db=STORE)["found"] is False
    akzo = da.find_company("Akzo Nobel India", db=STORE)
    assert akzo["found"] is True and akzo["candidates"][0]["symbol"] == "JSWDULUX"
    assert akzo["candidates"][0]["matched"] == "former name"
    ward = da.find_company("Wardwizard", db=STORE)
    assert ward["found"] is True and {c["isin"] for c in ward["candidates"]} == {
        "INE761D01021",
        "INE945P01024",
    }
    assert da.list_slides("Wardwizard", db=STORE).get("ambiguous") is True
    apollo = da.find_company("Apollo", db=STORE)
    assert apollo["found"] is True and apollo["candidates_total"] >= 4
    assert da.list_slides("Apollo", db=STORE).get("ambiguous") is True
    for text, want in (("POLYPLEX", "POLYPLEX"), ("Polyplex Corporation Limited", "POLYPLEX")):
        got = da.list_slides(text, db=STORE)
        assert got["found"] is True and got["company"]["symbol"] == want


def test_all_350_companies_exact_symbol_isin_full_name_right_or_honest():
    cat = _catalog()
    entries = sorted(cat["entries"].items())
    assert len(entries) == 350
    for isin, e in entries:
        view = e["view"]
        for field in ("symbol", "isin", "company_name"):
            q = str(view.get(field) or "").strip()
            assert q, (isin, field)
            res = st.resolve_one(cat, q, None)
            assert res and not res.get("near"), (isin, field, q, res)
            if res.get("ambiguous"):
                assert field != "isin", (isin, q, res)
                assert isin in {h["view"]["isin"] for h in res["hits"]}, (isin, field, q, res)
            else:
                assert res["view"]["isin"] == isin, (isin, field, q, res["view"]["isin"])


def _mutate_once(name: str, rng: random.Random):
    runs = [(m.start(), m.end()) for m in re.finditer(r"[A-Za-z]{2,}", name)]
    if not runs:
        return None, None
    for _ in range(100):
        start, end = rng.choice(runs)
        i = rng.randrange(start, end)
        op = rng.choice(("double", "drop", "swap"))
        if op == "double":
            out = name[:i] + name[i] + name[i:]
        elif op == "drop":
            out = name[:i] + name[i + 1 :]
        else:
            cands = []
            if i + 1 < end:
                cands.append(i + 1)
            if i - 1 >= start:
                cands.append(i - 1)
            if not cands:
                continue
            j = rng.choice(cands)
            if name[i] == name[j]:
                continue
            a, b = min(i, j), max(i, j)
            out = name[:a] + name[b] + name[a] + name[b + 1 :]
        if out != name:
            return out, op
    return None, None


def test_all_350_one_letter_mutations_never_open_a_company():
    cat = _catalog()
    entries = sorted(cat["entries"].items())
    rng = random.Random(20271201)
    seen_ops = set()
    for isin, e in entries:
        name = str(e["view"].get("company_name") or "")
        assert name.strip(), isin
        mutated, op = _mutate_once(name, rng)
        assert mutated and mutated != name, (isin, name)
        seen_ops.add(op)
        hits, total = st.match_company(cat, mutated, None, offset=0, limit=0, with_total=True)
        assert hits == [] and total == 0, (isin, name, mutated, [(h["view"]["isin"], h["match"]) for h in hits])
    assert seen_ops == {"double", "drop", "swap"}
