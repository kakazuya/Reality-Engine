"""slide_rows: the experiment's test_expand.py cases, then the faults of review 4 (25 Dec) and the paddle and merge parts."""
import re

import pytest

from reality_engine.scripts import slide_rows as R
from reality_engine.scripts.slide_rows import expand

def e(t): return expand(t, 1)
def one(t): r,b=e(t); r=[x for x in r if "(in brackets)" not in x.get("3","")]; assert len(r)==1 and not b,(r,b); return r[0]
H="# S ; unit=Mn ; currency=USD\n"


def test_units_estimates_and_shifted_lines():
    r=one(H+"| | FY26 |\n| Revenue [Cr] | 80 |"); assert r["5"]=="Cr" and "6" not in r
    r=one("# S ; period=FY25\n| | A |\n| Rev | Rs. 2,461 crore |"); assert r["6"]=="Rs" and r["5"]=="crore"
    r=one("# S ; unit=Cr ; currency=Rs\n| | FY26 |\n| USD | $50 |"); assert r["6"]=="$"
    r=one("# S ; currency=Rs\n| | FY26 |\n| Stores | 50 |"); assert r["6"]=="Rs"
    r=one(H+"| | FY26 |\n| Rev | 50 |"); assert (r["5"],r["6"],r["7"])==("Mn","USD","FY26")
    r=one(H+"| | FY26 |\n| Rev [Cr] * | 50 |"); assert r["5"]=="Cr" and r["3"]=="Rev *"
    for s,w in {"est 120":"120","EST 50":"50","est. 45":"45","Est 20":"20","~est 18":"~18","-est 10":"-10","(est 10)":"(10)"}.items():
        r=one(H+f"| | FY26 |\n| Rev | {s} |"); assert (r["12"],r["4"])==("estimate",w),(s,r)
    r=one(H+"| | FY26 |\n| Type | Establishment 5 |"); assert r["12"]=="printed"
    r,b=e(H+"| | FY26 |\n| A | 1 | 2 |\n| B |\n| C | 8"); assert not r and len(b)==3
    r,b=e("# US ; unit=Mn ; currency=USD\nIndia ; unit=Cr ; currency=Rs\n| | FY26 |\n| Rev | 500 |"); assert len(b)==1 and len(r)==1 and "5" not in r[0] and "6" not in r[0] and r[0]["7"]=="FY26"
    r,b=e("# T\n| | FY25 |\n| a | 1 |\n- Note\n| | FY26 |\n| a | 2 |"); assert [x.get("7") for x in r if x["3"]!="text"]==["FY25","FY26"]
    r=one("# T\n| | 31-Mar-26 Consolidated |\n| a | 1 |"); assert (r["7"],r["8"])==("31-Mar-26","Consolidated"),r
    r=one("# T ; period=FY25\n| | Change |\n| Rev | 10.5% |"); assert "7" not in r and "10" not in r and r["11"]=="Change" and r["3"]=="Rev Change"
    for s,u in {"10 lacs":"lacs","2.5x*":"x","2.5x FY26":"x","30 mm":"mm"}.items():
        r=one("# T ; unit=Cr ; currency=Rs\n| | FY26 |\n"+f"| a | {s} |"); assert r["5"]==u and "6" not in r,(s,r)
    r=one("# T\n| | FY26 |\n"+r"| a \| b | 50 |"); assert r["3"]=="a | b"
    r,b=e("# T\n| | Revenue | YoY growth |\n| FY26 | 5 | 6% |"); assert [x["7"] for x in r]==["FY26"]*2
    r,b=e("# T\n| | FY25 |\n| a | 1 |\n- Note\n| b | 2 |\n| c | 3 |"); assert len(r)==2 and len(b)==2,(r,b)
    r=one("# T\n| | 2024 |\n| a | 1 |"); assert r["7"]=="2024"
    C="# S ; unit=Cr ; currency=Rs\n| | FY26 |\n"
    def g(c,h=C,l="Rev"): r=one(h+f"| {l} | {c} |"); return r.get("5",""),r.get("6",""),r["12"]
    for c,w in {"100 crore":("crore","Rs"),"$50":("","$"),"Rs 100":("","Rs"),"576 (14.2%)":("Cr","Rs"),"14.2%":("%",""),"500 MT":("MT",""),
      "1,200 nos":("nos",""),"(2.5x)":("x",""),"100 x 50":("",""),"12.5 lakh crore":("lakh crore","Rs"),"500 Cr [USD]":("Cr","USD"),"Rs1000":("","Rs"),
      "83.5 INR/USD":("INR/USD",""),"(1,20,000)":("Cr","Rs"),"-":("Cr","Rs"),"150*":("Cr","Rs"),"110 bps":("bps","")}.items(): assert g(c)==(*w,"printed"),(c,g(c))
    assert g("100",l="Rev [cr]")==("cr","Rs","printed")
    assert g("50 crore","# T\n| | FY26 [INR] |\n")==("crore","INR","printed")
    for c in ("est USD 50","est €50","est: 40","estimated 60","est 1998","14.2 [%] (est)"): assert g(c)[2]=="estimate",c
    assert g("Est. 1998")[2]=="printed" and g("unreadable")[2]=="unreadable"
    for l in ("ROCE [%] (1)","ROE [%]²"): assert g("70",l=l)[:2]==("%",""),l
    r=one("# T\n| | 31-Mar-26 Consolidated (₹ Cr) |\n| a | 1 |"); assert (r["5"],r["6"],r["7"],r["8"])==("₹ Cr","₹","31-Mar-26","Consolidated"),r
    r=one("# Revenue (Rs Cr)\n| | FY26 |\n| a | 1 |"); assert (r["5"],r["6"])==("Rs Cr","Rs")
    r=one("# T\n| | FY26 |\n| Non-Consolidated PAT | 1 |"); assert "8" not in r
    for h in ("CY21-24 CAGR","FY25 vs FY24"): r=one(f"# T ; period=FY25\n| | {h} |\n| a | 1% |"); assert "7" not in r and r["11"]==h
    r,b=e("# T ; period=FY25\n| | FY25 | |\n| a | 1 | 2% |"); assert "7" not in r[1]
    r=one("# T ; period=FY25\n| | A |\n| YoY growth | 2% |"); assert "7" not in r and r["11"]=="YoY growth"
    r,b=e("# T\n| | FY25 |\n| a | 1 |\n- Note\n| Rev | Rs. 2,461 crore |\n| E | Rs. 696 crore |"); assert len(b)==2 and len(r)==2
    r,b=e("# T ; unit=Mn\nIndia ; UNIT=Cr\n| | FY26 |\n| a | 1 |"); assert len(b)==1 and "5" not in r[0]
    r,b=e("# T\n| | FY26 | FY25 |\n| a | 1 | 2 |\n\n| | Q1 FY27 | Q1 FY26 |\n| a | 3 | 4 |"); assert [x["7"] for x in r]==["FY26","FY25","Q1 FY27","Q1 FY26"] and not b
    r,b=e("# Stores\n| Stores | 50 |"); assert b and not r
    r,b=e("# T\n| | FY26 | FY25 |\n|---|---|---|\n| a | 1 | 2 |\n| -- | -- | -- |"); assert len(r)==4 and not b


def test_cases_from_the_first_real_replies():
    Q="# Income ; unit=INR Mn ; currency=INR ; period=FY26\n| Particulars (INR Mn) | Q1FY27 | YoY% | Change |\n"
    r,b=e(Q+"| Revenue | 576.0 | (15.2) | 9.0 |\n| Margin (%) | 26.3 | +776 bps | 2 |\n| EPS (INR) | 7.81 | 25.4 | 3 |\n| +19% YoY | . | . | . |\n| YoY growth | 12 | 5% | . |")
    assert [(x.get("5"),x.get("6")) for x in r]==[("INR Mn","INR"),("%",None),(None,None),("%",None),("bps",None),(None,None),("INR","INR"),("%",None),(None,None),(None,None),("%",None),(None,None)],[(x["4"],x.get("5"),x.get("6")) for x in r]
    assert (r[11]["3"],r[11]["4"],r[11]["13"])==("change","+19% YoY","measure not proven") and "5" not in r[11] and "7" not in r[11] and not b


def test_cases_from_the_judge():
    B="# Beds & Occupancy % ; entity=X\n| | Q1 FY26 |\n"
    assert "5" not in e(B+"| Beds | 3,000 |")[0][0]
    M="# GP / GP margin ; unit=Mn / % ; currency=Rs\n| | FY25 |\n"
    r=e(M+"| GP | 9,370 |\n| GP margin [%] | 66% |")[0]; assert (r[0]["5"],r[0]["6"],r[1]["5"])==("Mn","Rs","%") and "6" not in r[1]
    assert "5" not in e("# A ; unit=Mn / %\n| | FY25 |\n| Thing | 9,370 |")[0][0]            # nothing says which: left open
    C2="# F ; unit=Cr ; currency=Rs\n| | FY26 |\n"
    assert one(C2+"| Ore (LT) | 531.58 |")["5"]=="LT" and "6" not in one(C2+"| Ore (LT) | 531.58 |")
    assert one(C2+"| Realisation (Rs./T) | 4,921 |")["5"]=="Rs./T"
    r=e(C2+"| EBITDA & Margin (%) | 10,737 (34%) |")[0]; assert [(x["4"],x["5"]) for x in r]==[("34%","%"),("10,737","Cr")]
    r,b=e("# R ; unit=million ; currency=Rs\n| Sl. No | Particulars | March 31, 2026 (Unaudited) | March 31, 2026 (Audited) |\n| | Tax | 5 | 18 |"); assert not b and [x["3"] for x in r]==["Tax"]*2 and all("13" in x for x in r)
    r,b=e("# CAGR ; unit=%\n| | 3 YR | 6 YR |\n| 21.7% | 19.7% |"); assert not b and [x["4"] for x in r]==["21.7%","19.7%"]
    r,b=e("# G\n| | Q3'25 |\n| Sales | 12 |"); assert r[0]["7"]=="Q3'25"



# ---------------------------------------------------------------- review 4, part B
C3 = "# Consolidated ; unit=Rs Cr ; currency=Rs\n| | FY26 |\n"


def u(line, head=C3):
    r = one(head + line)
    return r.get("5", ""), r.get("6", "")


def test_a_per_tag_is_the_unit_and_never_takes_the_blocks_crore():
    assert u("| BVPS (Rs per share) | 512.3 |") == ("Rs per share", "Rs")
    assert u("| Realisation [per tonne] | 4,921 |") == ("per tonne", "")        # the tag names no currency: none is guessed
    assert u("| Rent (₹ per sq. ft. per day) | 41 |") == ("₹ per sq. ft. per day", "₹")
    assert u("| DPS (₹/share) | 4 |") == ("₹/share", "₹")
    assert u("| BVPS | 512 |", "# C ; unit=Rs Cr ; currency=Rs\n| | FY26 (Rs per share) |\n")[0] == "Rs per share"
    assert u("| Book value per share | 512.3 |")[0] == ""           # no tag: left open, never crore
    assert u("| EPS | 12.5 |")[0] == ""
    assert u("| Revenue (as per Ind AS) | 500 |") == ("Rs Cr", "Rs")


@pytest.mark.parametrize("head", ["Grw QnQ %", "QnQ", "Q-n-Q", "HoH%", "H-o-H", "Grw"])
def test_a_growth_column_takes_no_period_list_or_block_period(head):
    r = one(f"# T ; period=FY25\n| | {head} |\n| Sales | 4% |")
    assert "7" not in r and r["11"] == head


@pytest.mark.parametrize("cell,unit", [("₹ 400 to 500 Cr", "Cr"), ("₹400-500 Cr", "Cr"), ("Rs 40 and 50 lakh", "lakh"),
                                       ("10% to 12%", "%"), ("100 x 50", "")])
def test_a_range_takes_the_unit_after_its_second_figure(cell, unit):
    assert u(f"| Capex | {cell} |", "# T ; unit=Mn\n| | FY27 |\n")[0] == unit


def test_a_two_unit_block_sees_all_row_labels_of_the_table_first():
    r, b = expand("# Summary ; unit=Rs Cr, % ; currency=Rs\n| | FY26 |\n| Revenue | 500 |\n| EBITDA Margin | 14 |\n| PAT | 40 |", 1)
    assert [(x.get("5", ""), x.get("6", "")) for x in r] == [("Rs Cr", "Rs"), ("%", ""), ("Rs Cr", "Rs")] and not b
    r, b = expand("# S ; unit=Rs Cr, % ; currency=Rs\n| | FY26 |\n| Thing | 9,370 |", 1)
    assert "5" not in r[0] and "6" not in r[0]                       # nothing says which: no unit, so no currency


@pytest.mark.parametrize("period", ["Q1 FY26, Q2 FY26", "Q3 FY26, Q3 FY25, Q2 FY26, 9M FY26", "FY25 and FY26", "31-Mar-26, 31-Mar-25"])
def test_a_list_of_periods_is_never_one_period(period):
    r, b = expand(f"# V ; period={period}\n| | Standalone | Consolidated |\n| PAT | 1 | 2 |", 1)
    assert [x.get("7", "") for x in r] == ["", ""]


@pytest.mark.parametrize("period", ["June 30, 2026", "Nine months ended December 31, 2025", "Q1 FY26", "FY 2025-26"])
def test_one_period_stays(period):
    assert one(f"# V ; period={period}\n| | A |\n| PAT | 1 |")["7"] == period


def test_a_face_value_note_is_not_the_unit():
    assert u("| Paid-up share capital (Face value: Rs 1 per share) | 512 |") == ("Rs Cr", "Rs")
    assert u("| Capital (Rs 10 per share) | 512 |") == ("Rs Cr", "Rs")
    assert u("| Freight (Rs per 100 kg) | 512 |") == ("Rs per 100 kg", "Rs")


# ---------------------------------------------------------------- paddle's blocks and the two readings together
def table(body, head="| Particulars | Q1 FY26 | Q1 FY25 |"):
    return {"label": "table", "content": head + "\n" + body}


SCALE = {"label": "paragraph_title", "content": "Consolidated results (Rs in Crore)"}


def test_a_grid_becomes_the_15_fields():
    html = "<table><tr><td>Particulars</td><td>Q1 FY26</td></tr><tr><td>EBITDA margin (%)</td><td>14.2</td></tr><tr><td>Revenue</td><td>576</td></tr></table>"
    rows = R.paddle_page([SCALE, {"label": "table", "content": html}], 3)
    assert [set(r) <= {str(i) for i in range(1, 16)} | {"_src"} for r in rows] == [True] * 3
    margin, revenue = rows[1], rows[2]
    assert (margin["4"], margin["5"], margin.get("6"), margin["7"]) == ("14.2", "%", None, "Q1 FY26")
    assert (revenue["1"], revenue["3"], revenue["5"], revenue["6"], revenue["7"]) == ("3", "Revenue", "Crore", "Rs", "Q1 FY26")


def test_no_printed_scale_or_two_of_them_gives_no_unit():
    for heads in ([], [{"label": "text", "content": "(Rs in Cr) and (Rs in Lakhs)"}]):
        r = R.paddle_page([*heads, table("| Revenue | 576 | 480 |")], 1)[-1]
        assert "5" not in r and "6" not in r


def test_gemma_is_asked_for_charts_and_missing_headings_only():
    ok = [SCALE, table("| Revenue | 576 | 480 |")]
    assert R.needs_gemma(ok, 1) == ""
    assert R.needs_gemma([*ok, {"label": "chart", "content": "x"}], 1) == "chart"
    assert R.needs_gemma([table("| Revenue | 576 | 480 |")], 1) == "unit missing"
    assert R.needs_gemma([SCALE, table("| Revenue | 576 | 480 |", "| P | Total | Other |")], 1) == "period missing"
    assert R.needs_gemma([{"label": "table", "content": "no grid 5"}], 1) == "table not gridded"
    assert R.needs_gemma([{"label": "text", "content": "Revenue grew 5%"}], 1) == ""


def agreed(rows):
    return [(r.get("3"), r.get("4"), r.get("7"), r["15"]) for r in rows if r.get("3") != "text"]


def both(paddle_table, gemma):
    return R.combine(R.paddle_page([SCALE, paddle_table], 1), expand("# R ; unit=Crore ; currency=Rs\n" + gemma, 1)[0])


def test_the_same_figure_with_label_period_and_unit_is_one_agreed_row():
    out, dropped = both(table("| Revenue | 576 | 480 |"), "| | Q1 FY26 | Q1 FY25 |\n| Revenue | 576 | 480 |")
    assert agreed(out) == [("Revenue", "576", "Q1 FY26", "read_by=gemma; agreed=yes"),
                           ("Revenue", "480", "Q1 FY25", "read_by=gemma; agreed=yes")] and not dropped


def test_a_different_value_keeps_both_and_says_unsure():
    out, _ = both(table("| Revenue | 576 | 480 |"), "| | Q1 FY26 |\n| Revenue | 578 |")
    assert agreed(out)[:2] == [("Revenue", "576", "Q1 FY26", "read_by=paddle; agreed=no"),
                               ("Revenue", "578", "Q1 FY26", "read_by=gemma; agreed=no")]
    assert all("unsure" in r["13"] for r in out if "agreed=no" in r.get("15", ""))
    assert agreed(out)[2] == ("Revenue", "480", "Q1 FY25", "read_by=paddle; agreed=one reader only")   # gemma has none


def test_a_figure_labelled_two_ways_serves_gemmas_labels_and_keeps_paddles_in_cell_13():
    out, _ = both(table("| Revenue | 576 | 480 |"), "| | Q1 FY25 | Q1 FY26 |\n| Revenue | 576 | 480 |")
    assert agreed(out) == [("Revenue", "576", "Q1 FY25", "read_by=gemma; agreed=no"),
                           ("Revenue", "480", "Q1 FY26", "read_by=gemma; agreed=no")]
    assert "paddle has period 'Q1 FY26'" in out[-2]["13"] and "unsure" in out[-2]["13"]
    out, _ = both(table("| Revenue | 576 |"), "| | Q1 FY26 |\n| Order book | 576 |")
    assert agreed(out) == [("Order book", "576", "Q1 FY26", "read_by=gemma; agreed=no")] and "'Revenue'" in out[-1]["13"]
    chart = {"label": "chart", "content": "| | Q1 FY26 |\n| Volume | 576 |"}
    out, _ = R.combine(R.paddle_page([chart], 1), expand("# R ; unit=MT\n| | Q1 FY26 |\n| Despatches | 576 |", 1)[0])
    assert agreed(out) == [("Despatches", "576", "Q1 FY26", "read_by=gemma; agreed=no")] and "paddle has name 'Volume'" in out[0]["13"]


# ---------------------------------------------------------------- "agreed=yes" is a proof mark (review 25 Dec, faults 1-4)
def row(label="Revenue", value="576", unit="Cr", currency="Rs", period="Q1 FY26", basis="", series="", entity="", state="printed"):
    r = {"1": "1", "3": label, "4": value, "5": unit, "6": currency, "7": period, "8": basis, "9": entity, "10": series, "12": state}
    return {k: v for k, v in r.items() if v}


def verdicts(p, g):
    out, _ = R.combine([{"_src": "table", **p}], [g])
    return [re.search(r"agreed=([a-z ]+)", r["15"])[1] for r in out]


@pytest.mark.parametrize("p,g", [
    ({}, {}),
    ({"label": "Net  Profit", "value": "1,200", "unit": "crore", "currency": "₹", "period": "Q1FY'26"},
     {"label": "net profit", "value": "1200.0", "unit": "Crs", "currency": "INR", "period": "Q1 FY26"}),
    ({"basis": "Standalone", "value": "(50)"}, {"basis": "standalone", "value": "-50"}),
    ({"unit": "%", "currency": "", "value": "14.2%"}, {"unit": "percent", "currency": "", "value": "14.2%"}),
    ({"unit": "bps", "currency": "", "value": "110"}, {"unit": "basis points", "currency": "", "value": "110"}),
    ({"unit": "x", "currency": "", "value": "2.5"}, {"unit": "times", "currency": "", "value": "2.5"}),
    ({"label": "Revenue", "value": "100", "unit": "Rs Cr", "currency": ""},
     {"label": "Revenue", "value": "100", "unit": "Cr", "currency": "INR"}),
])
def test_the_same_claim_is_yes(p, g):
    assert verdicts(row(**p), row(**g)) == ["yes"]


@pytest.mark.parametrize("name,p,g", [
    ("sign INR Cr -500 vs 500", row(value="INR Cr -500"), row(value="INR Cr 500")),
    ("sign Loss word in cell vs pos", row(value="Loss 500"), row(value="500")),
    ("sign 500 (loss) vs 500", row(value="500 (loss)"), row(value="500")),
    ("currency USD/INR vs USD", row(currency="USD/INR"), row(currency="USD")),
    ("currency Rs (not USD) vs Rs", row(currency="Rs (not USD)"), row(currency="Rs")),
    ("unit Rs/USD vs INR/EUR", row(unit="Rs / USD", currency="Rs"), row(unit="INR / EUR", currency="Rs")),
    ("period May 26 vs Maybe 26", row(period="May 26"), row(period="Maybe 26")),
    ("estimate text in paddle cell vs actual", row(value="est 500", state="printed"), row(value="500", state="printed")),
    ("estimate grid_fields paddle vs actual",
     {**R.grid_fields({"3": "Revenue", "4": "est 500", "7": "Q3 FY26"}, "Title", {"unit": "Cr", "currency": "Rs"},
                      ["Revenue"], ["Q3 FY26"]), "1": "1"},
     row(label="Revenue", value="500", unit="Cr", currency="Rs", period="Q3 FY26", state="printed")),
    ("EBITDA to Debt vs Debt to EBITDA", row(label="EBITDA to Debt"), row(label="Debt to EBITDA")),
    ("entity/series swap A/B vs B/A", row(label="Segment A", entity="Segment B"), row(label="Segment B", entity="Segment A")),
    ("Profit - Tax vs Profit Tax", row(label="Profit - Tax"), row(label="Profit Tax")),
    ("India export US import vs US export India import",
     row(label="India export US import"), row(label="US export India import")),
    ("footnote star 500* vs 500", row(value="500*"), row(value="500")),
    ("footnote dagger 500\u2020 vs 500", row(value="500\u2020"), row(value="500")),
    ("approx word vs 500", row(value="approx. 500"), row(value="500")),
    ("500 footnote ^ vs 500", row(value="500^"), row(value="500")),
    # Extra whitelist guard cases
    ("comma/order changed", row(label="Profits, net"), row(label="Net profit")),
    ("currency inside value", row(value="(Rs. 50)"), row(value="(50)")),
    ("tilde approx", row(value="~500"), row(value="500")),
    ("year in brackets", row(value="500 (2025)"), row(value="500")),
    ("projection word in label", row(label="FY27 projection"), row(label="FY27 projection")),
    ("target word in series", row(series="Target"), row(series="Target")),
    ("percent with currency", row(unit="%", currency="Rs", value="14.2%"), row(unit="%", currency="", value="14.2%")),
    ("unknown unit", row(unit="widgets", currency="Rs"), row(unit="widgets", currency="Rs")),
])
def test_recheck_breaking_pairs_and_whitelist_guards_are_never_yes(name, p, g):
    assert "yes" not in verdicts(p, g), name


def test_serial_number_column_beside_text_makes_no_figures():
    html = (
        "<table>"
        "<tr><td rowspan='2'>Sl. No</td><td rowspan='2'>Particulars</td><td>Q1 FY26</td><td>Q1 FY25</td></tr>"
        "<tr><td>(Unaudited)</td><td>(Unaudited)</td></tr>"
        "<tr><td rowspan='2'>1</td><td>Income</td><td></td><td></td></tr>"
        "<tr><td>Other income (Refer note 5)</td><td>2,554</td><td>3,921</td></tr>"
        "<tr><td>2</td><td>Profit before tax (1-2)</td><td>19,784</td><td>17,262</td></tr>"
        "<tr><td></td><td>Non-controlling interests</td><td>23</td><td>5</td></tr>"
        "<tr><td>3</td><td>Paid-up capital (Face value: Rs 1 per share)</td><td>296</td><td>296</td></tr>"
        "</table>"
    )
    rows = [r for r in R.paddle_page([SCALE, {"label": "table", "content": html}], 1) if r["_src"] == "table"]
    assert all(r["3"] not in ("1", "2", "3", "") for r in rows)
    assert all("Refer note 5" not in r["4"] and "Face value" not in r["4"] and "(1-2)" not in r["4"] for r in rows)
    assert [(r["3"], r["4"]) for r in rows] == [
        ("Other income (Refer note 5)", "2,554"), ("Other income (Refer note 5)", "3,921"),
        ("Profit before tax (1-2)", "19,784"), ("Profit before tax (1-2)", "17,262"),
        ("Non-controlling interests", "23"), ("Non-controlling interests", "5"),
        ("Paid-up capital (Face value: Rs 1 per share)", "296"), ("Paid-up capital (Face value: Rs 1 per share)", "296"),
    ]
    # A serial-like column beside numeric values (not text) must not be dropped.
    num_html = "<table><tr><td>Quarter</td><td>Q1</td></tr><tr><td>1</td><td>238</td></tr><tr><td>2</td><td>120</td></tr></table>"
    num_rows = [r for r in R.paddle_page([{"label": "chart", "content": num_html}], 1) if r["_src"] == "chart"]
    assert [(r["3"], r["4"]) for r in num_rows] == [("1", "238"), ("2", "120")]


@pytest.mark.parametrize("a,b", [("Total Revenue", "Segment A Revenue"), ("Net Profit", "Net Debt"), ("Gross Profit", "Net Profit"),
                                 ("Gross Margin", "Operating Margin"), ("Total Cost", "Total Revenue"), ("Total Assets", "Current Assets"),
                                 ("YoY growth", "QoQ growth"), ("Excl. Forex", "Incl. Forex"), ("Company A", "Company B"),
                                 ("DPD >90", "DPD <90"), ("Segment 1", "Segment 2"), ("Total Revenue", "Revenue")])
def test_a_label_that_is_not_equal_is_never_yes(a, b):
    assert "yes" not in verdicts(row(label=a), row(label=b))
    assert "yes" not in verdicts(row(series=a), row(series=b))
    assert "yes" not in verdicts(row(entity=a), row(entity=b))


@pytest.mark.parametrize("field,p,g", [
    ("currency", "Rs", "USD"), ("currency", "Rs", ""), ("currency", "", ""), ("basis", "Standalone", ""),
    ("basis", "Standalone", "Consolidated"), ("series", "Standalone", "Consolidated"), ("unit", "lakh crore", "crore"),
    ("unit", "Rs Cr", "Rs Cr per MW"), ("unit", "", ""), ("period", "", ""), ("period", "1Q FY26", "FY26"),
    ("period", "June 1, 2026", "June 30, 2026"), ("state", "estimate", "printed"), ("value", "~576", "576"),
    ("value", "Rs.50", "Rs.60"), ("value", "(INR 50)", "50"), ("value", "(USD 50)", "50"), ("value", "(Rs. 50)", "50"),
    ("value", "Rs -50", "50"), ("label", "", "")])
def test_anything_less_than_both_stating_the_same_is_never_yes(field, p, g):
    assert "yes" not in verdicts(row(**{field: p}), row(**{field: g}))


def test_a_word_for_no_unit_is_not_served_where_the_name_says_what_the_figure_is():
    for label in ("Net Fixed Asset Turnover", "Working Capital Days", "Debt ratio"):
        assert "5" not in one(f"# T ; unit=number\n| | FY22 |\n| {label} | 219 |"), label
    assert one("# T ; unit=number\n| | FY22 |\n| Stores | 219 |")["5"] == "number"
    assert one("# T\n| | FY22 |\n| Stores [nos] | 219 |")["5"] == "nos"


def test_a_book_value_per_share_takes_neither_the_blocks_crore_nor_its_currency():
    assert u("| Book value per share | 512.3 |") == ("", "")


def test_a_change_column_has_no_period_and_does_not_send_the_page_to_gemma():
    head = "| P | Q1 FY26 | Q1 FY25 | YoY% |"
    assert R.needs_gemma([SCALE, table("| Revenue | 576 | 480 | 20% |", head)], 1) == ""
    assert R.needs_gemma([SCALE, table("| Revenue | 576 | 480 |", "| P | Total | Other |")], 1) == "period missing"


@pytest.mark.parametrize("cell,amount,rate", [("10,737 (34%)", "10,737", "34%"), ("1,250 (12.5%)", "1,250", "12.5%")])
def test_an_amount_with_its_rate_in_one_paddle_cell_is_two_figures(cell, amount, rate):
    rows = R.paddle_page([SCALE, table(f"| EBITDA & Margin | {cell} |")], 1)[1:]
    assert [(r["3"], r["4"], r["5"]) for r in rows] == [("EBITDA & Margin (in brackets)", rate, "%"),
                                                        ("EBITDA & Margin", amount, "Crore")]


def test_a_chart_is_served_from_gemma_and_a_paddle_chart_row_is_never_lost_in_silence():
    chart = {"label": "chart", "content": "| | Q1 FY26 | Q1 FY25 |\n| Revenue | 576 | 999 |\n| Extra | 7 | 8 |"}
    g = expand("# R ; unit=Cr ; currency=Rs\n| | Q1 FY26 | Q1 FY25 |\n| Revenue | 576 | 480 |", 1)[0]
    out, dropped = R.combine(R.paddle_page([chart], 1), g)
    assert [(r["4"], r["15"]) for r in out] == [("576", "read_by=gemma; agreed=one reader only"),
                                                ("999", "read_by=paddle; agreed=no"), ("480", "read_by=gemma; agreed=no")]
    assert [r["4"] for r in dropped] == ["7", "8"]


@pytest.mark.parametrize("name", ["Value", "Series 1", "1", "up by", "Value (in millions)", "%"])
def test_a_paddle_figure_without_a_name_is_not_a_disagreement_and_is_named_by_gemma_in_the_open(name):
    out, _ = R.combine(R.paddle_page([table(f"| {name} | 870 |", "| P | FY22 |")], 1),
                       expand("# R ; unit=Cr ; currency=Rs\n| | FY22 |\n| Revenue | 870 |", 1)[0])
    assert [(r["3"], r["4"], r["5"], r["6"], r["15"]) for r in out] == [
        ("Revenue", "870", "Cr", "Rs", "read_by=gemma; agreed=one reader only")]
    assert "paddle has name" in out[0]["13"]


def test_a_heading_only_paddle_read_is_kept_and_said_so():
    out, _ = R.combine(R.paddle_page([SCALE, table("| Revenue | 576 |")], 1), expand("# R\n| | FY |\n| Revenue | 576 |", 1)[0])
    assert (out[-1]["5"], out[-1]["7"], out[-1]["15"]) == ("Crore", "Q1 FY26", "read_by=gemma; agreed=one reader only")
    assert "cells 5, 6, 7 from paddle" in out[-1]["13"]


def test_change_badge_bullet_and_pipe_row_become_growth_rows_with_proven_period():
    g_text = (
        "Europe Market\n\n"
        "# Group Revenue Contribution ; unit=Mn ; currency=Rs ; entity=Group Revenue Contribution\n"
        "| | Q1 FY25 | Q4 FY25 | Q1 FY26 |\n"
        "| Revenue | 2,566 | 2,801 | 3,302 |\n"
        "- 29% YoY\n"
        "\n"
        "# Gland ; unit=Mn ; currency=Rs ; entity=Gland\n"
        "| | Q3 FY25 | Q2 FY26 | Q3 FY26 | 9M FY25 | 9M FY26 |\n"
        "| Revenue | 338 | 273 | 288 | 937 | 1,033 |\n"
        "- -15% YoY\n"
        "- 10% YoY\n"
    )
    paddle_blocks = [
        {"label": "paragraph_title", "content": "Europe Market"},
        {"label": "paragraph_title", "content": "Group Revenue Contribution"},
        {"label": "chart", "content": "Quarter | Value | Percentage\nQ1 FY25 | 2566 | \nQ4 FY25 | 2801 | \nQ1 FY26 | 3302 | 29% YoY"},
        {"label": "paragraph_title", "content": "Gland"},
        # Deliberately misaligned Paddle row: -15% next to Q3 FY26 (right), 10% next to 9M FY25 (wrong!)
        {"label": "chart", "content": "Period | Value | YoY\nQ3 FY25 | 338 | \nQ2 FY26 | 273 | \nQ3 FY26 | 288 | -15%\n9M FY25 | 937 | 10%"},
    ]
    g_rows, bad = expand(g_text, 16)
    assert not bad
    out, _ = R.combine(R.paddle_page(paddle_blocks, 16), g_rows, gemma_text=g_text, paddle_blocks=paddle_blocks)
    badges = [r for r in out if r.get("3") == "Revenue growth"]
    by_val = {r["4"]: r for r in badges}
    assert set(by_val) == {"29%", "-15%", "10%"}
    b29 = by_val["29%"]
    assert (b29["2"], b29["5"], b29["7"], b29["9"], b29["11"]) == (
        "Group Revenue Contribution", "%", "Q1 FY26", "Group Revenue Contribution", "YoY"
    )
    assert "agreed=yes" not in b29["15"]
    b_neg = by_val["-15%"]
    assert (b_neg["2"], b_neg["7"], b_neg["11"]) == ("Gland", "Q3 FY26", "YoY")
    b10 = by_val["10%"]
    assert (b10["2"], b10["7"], b10["11"]) == ("Gland", "9M FY26", "YoY")
    assert "9M FY26" in b10["13"]
    assert any(r.get("2") == "slide_title" and r.get("3") == "text" and r.get("4") == "Europe Market" for r in out)


def test_change_badge_pipe_row_and_ambiguous_period_stays_empty():
    g_text = (
        "STRONG FINANCIAL & OPERATING PERFORMANCE\n"
        "# EBITDA & MARGIN ; unit=Mn ; currency=Rs ; entity=EBITDA\n"
        "| | Q1 FY'26 | Q4 FY'26 | Q1 FY'27 |\n"
        "| EBITDA | 1,049 | 1,274 | 1,261 |\n"
        "| EBITDA margin [%] | 26.3% | 27.7% | 26.5% |\n"
        "| +20% YoY | . | . | . |\n"
        "\n"
        "# Unmatched ; unit=Mn\n"
        "| | Q1 FY25 | Q2 FY25 |\n"
        "| Revenue | 100 | 120 |\n"
        "- 15% YoY\n"
        "- 18% YoY\n"
    )
    g_rows, bad = expand(g_text, 2)
    assert not bad
    badges = {r["4"]: r for r in g_rows if r.get("3") != "text" and r.get("5") == "%" and r.get("11") == "YoY"}
    assert badges["+20%"]["3"] == "EBITDA growth" and badges["+20%"]["7"] == "Q1 FY'27"
    assert badges["15%"]["3"] == "Revenue growth" and "7" not in badges["15%"] and "not proven" in badges["15%"]["13"]
    assert badges["18%"]["3"] == "Revenue growth" and "7" not in badges["18%"] and "not proven" in badges["18%"]["13"]


def test_slide_title_skips_junk_and_avoids_duplication_and_does_not_change_proof():
    assert R._is_title_junk("₹ Mn")
    assert R._is_title_junk("All figures are ₹ in mn")
    assert R._is_title_junk("August 05, 2025")
    assert R._is_title_junk("15")
    assert R._is_title_junk("GLAND PHARMA LIMITED")
    assert not R._is_title_junk("Europe Market")
    assert not R._is_title_junk("Consolidated P&L Highlights")
    assert not R._is_title_junk("About Acme Limited")
    paddle_blocks = [
        {"label": "header_image", "content": ""},
        {"label": "paragraph_title", "content": "Europe Market"},
        {"label": "paragraph_title", "content": "Consolidated results (Rs in Crore)"},
        {"label": "table", "content": "| Particulars | Q1 FY26 |\n| Revenue | 576 |"},
    ]
    g_text = "Europe Market\n# Revenue ; unit=Crore ; currency=Rs\n| | Q1 FY26 |\n| Revenue | 576 |"
    out, _ = R.combine(R.paddle_page(paddle_blocks, 1), expand(g_text, 1)[0], gemma_text=g_text, paddle_blocks=paddle_blocks)
    fig = [r for r in out if r.get("3") != "text"]
    assert fig[0]["2"] == "Revenue"
    assert fig[0]["15"] == "read_by=gemma; agreed=yes"
    assert any(r.get("2") == "slide_title" and r.get("3") == "text" and r.get("4") == "Europe Market" for r in out)
    # Same block title as slide title stays block title; slide title stays in its own text row
    g_same = "Europe Market\n# Europe Market ; unit=Crore ; currency=Rs\n| | Q1 FY26 |\n| Revenue | 576 |"
    out2, _ = R.combine(R.paddle_page(paddle_blocks, 1), expand(g_same, 1)[0], gemma_text=g_same, paddle_blocks=paddle_blocks)
    fig2 = [r for r in out2 if r.get("3") != "text"]
    assert fig2[0]["2"] == "Europe Market"


def test_combine_keeps_gemma_footnote_with_missing_figure():
    paddle_blocks = [
        {"label": "paragraph_title", "content": "Group Financial Highlights"},
        {"label": "chart", "content": "Period | Value\nFY25 | 25562"},
        {"label": "text", "content": "1. Net Cash refers to cash less borrowings."},
    ]
    g_text = (
        "Group Financial Highlights\n"
        "# Cash ; unit=Mn ; currency=Rs\n"
        "| | FY25 |\n"
        "| Total Cash | 25,562 |\n"
        "- * Excluding non-callable deposits of INR 3,960 million.\n"
        "- 1. Net Cash refers to cash less borrowings.\n"
        "- 9\n"
    )
    out, _ = R.combine(R.paddle_page(paddle_blocks, 10), expand(g_text, 10)[0], gemma_text=g_text, paddle_blocks=paddle_blocks)
    texts = [r["4"] for r in out if r.get("3") == "text"]
    assert any("3,960" in t for t in texts)
    assert "9" not in texts
    assert sum("Net Cash refers" in t for t in texts) == 1


def _run_badge(g_text, paddle_blocks=None):
    rows, bad = expand(g_text, 1)
    assert not bad
    out, _ = R.combine([], rows, gemma_text=g_text, paddle_blocks=paddle_blocks or [])
    return out


def test_badge_measure_requires_single_series_or_figure_proof():
    # Revenue 1200/1000 (+20%) + EBITDA 300/200 (+50%): 50% YoY belongs to EBITDA
    out = _run_badge("# Revenue; unit=₹ cr\n| | Q1 FY26 | Q1 FY25 |\n| Revenue | 1,200 | 1,000 |\n| EBITDA | 300 | 200 |\n- 50% YoY")
    b = [r for r in out if r.get("4") == "50%"]
    assert len(b) == 1 and (b[0]["3"], b[0]["5"], b[0]["7"], b[0]["11"]) == ("EBITDA growth", "%", "Q1 FY26", "YoY")

    # Revenue 1200/1000 + Gross Margin % 40%/38%: 20% YoY proves Revenue, 2% YoY is unproven change
    out = _run_badge("# Revenue; unit=₹ cr\n| | Q1 FY26 | Q1 FY25 |\n| Revenue | 1,200 | 1,000 |\n| Gross Margin % | 40% | 38% |\n- 20% YoY\n- 2% YoY")
    b20 = [r for r in out if r.get("4") == "20%"]
    b2 = [r for r in out if r.get("3") == "change" and r.get("4") == "2% YoY"]
    assert len(b20) == 1 and (b20[0]["3"], b20[0]["7"]) == ("Revenue growth", "Q1 FY26")
    assert len(b2) == 1 and "7" not in b2[0] and b2[0]["13"] == "measure not proven"

    # Segment Revenue: Pharma 600/500 (+20%), Devices 400/380 (+5.3%), optional Total 1000/880 (+13.6%) -> Pharma
    for extra in ("", "| Total | 1,000 | 880 |\n"):
        out = _run_badge(f"# Segment Revenue; unit=₹ cr\n| | Q1 FY26 | Q1 FY25 |\n| Pharma | 600 | 500 |\n| Devices | 400 | 380 |\n{extra}- 20% YoY")
        b = [r for r in out if r.get("4") == "20%"]
        assert len(b) == 1 and (b[0]["3"], b[0]["7"], b[0]["11"]) == ("Pharma growth", "Q1 FY26", "YoY")

    # Revenue Mix (%): neither series matches 12% -> measure='change', verbatim text, never 'Revenue Mix growth'
    out = _run_badge("# Revenue Mix; unit=%\n| | Q1 FY26 | Q1 FY25 |\n| India | 60 | 55 |\n| Export | 40 | 45 |\n- 12% YoY")
    b = [r for r in out if r.get("3") == "change"]
    assert len(b) == 1 and b[0]["4"] == "12% YoY" and "7" not in b[0] and b[0]["13"] == "measure not proven"

    # Volume + Revenue: 11% YoY proves Volume (100/90 = +11.1%)
    out = _run_badge("# Volume (MT)\n| | Q1 FY26 | Q1 FY25 |\n| Revenue (₹ cr) | 500 | 400 |\n| Volume (MT) | 100 | 90 |\n- 11% YoY")
    b = [r for r in out if r.get("4") == "11%"]
    assert len(b) == 1 and (b[0]["3"], b[0]["7"]) == ("Volume growth", "Q1 FY26")

    # Margin bps badge: 200 bps YoY proves EBITDA Margin change (25% - 23% = 200 bps)
    out = _run_badge("# EBITDA Margin; unit=%\n| | Q1 FY26 | Q1 FY25 |\n| EBITDA Margin | 25 | 23 |\n- 200 bps YoY")
    b = [r for r in out if r.get("4") == "200 bps"]
    assert len(b) == 1 and (b[0]["3"], b[0]["5"], b[0]["7"], b[0]["11"]) == ("EBITDA Margin change", "bps", "Q1 FY26", "YoY")

    # Empty block keeps badge as text
    out = _run_badge("# Revenue; unit=₹ cr\n| | Q1 FY26 | Q1 FY25 |\n| Revenue | 1,200 | 1,000 |\n# EBITDA; unit=₹ cr\n- 40% YoY")
    assert any(r.get("3") == "text" and r.get("4") == "40% YoY" for r in out)

    # Preserved printed words stay text verbatim
    kept = ["10% CAGR FY22-25", "10% CAGR", "up 12% YoY", "~10% YoY", "3x YoY",
            "Target 25% YoY", "Guidance: 20% YoY growth", "29% YoY Volume", "29% YoY volume growth", "35% share"]
    out = _run_badge("# Revenue; unit=₹ cr\n| | Q1 FY26 | Q1 FY25 |\n| Revenue | 1,200 | 1,000 |\n" + "\n".join(f"- {k}" for k in kept))
    texts = {r.get("4") for r in out if r.get("3") == "text"}
    assert set(kept) <= texts


def test_badge_period_rejects_misaligned_or_disproved_paddle():
    # No YoY pair and two quarters in block: misaligned Paddle Q4 FY25 must NOT be trusted
    g = "# Revenue ; unit=Mn\n| | Q4 FY25 | Q1 FY26 |\n| Revenue | 100 | 130 |\n- 29% YoY"
    p = [{"label": "paragraph_title", "content": "Revenue"},
         {"label": "chart", "content": "Quarter | Value | YoY\nQ4 FY25 | 100 | 29% YoY\nQ1 FY26 | 130 | "}]
    b = [r for r in _run_badge(g, p) if r.get("3") == "Revenue growth"]
    assert len(b) == 1 and "7" not in b[0] and "not proven" in b[0]["13"]

    # Single period in block (no base period) with Paddle row: period absent from eligible set -> MUST stay empty
    g1 = "# Revenue ; unit=Mn\n| | Q1 FY26 |\n| Revenue | 130 |\n- 29% YoY"
    p1 = [{"label": "paragraph_title", "content": "Revenue"},
          {"label": "chart", "content": "Quarter | Value | YoY\nQ1 FY26 | 130 | 29% YoY"}]
    b1 = [r for r in _run_badge(g1, p1) if r.get("3") == "Revenue growth"]
    assert len(b1) == 1 and "7" not in b1[0] and "not proven" in b1[0]["13"]

    # Block YoY pair contradicts Paddle (120/100 = +20%, badge = 50%) -> empty period
    g2 = "# Revenue ; unit=Mn\n| | FY25 | FY26 |\n| Revenue | 100 | 120 |\n- 50% YoY"
    p2 = [{"label": "paragraph_title", "content": "Revenue"},
          {"label": "chart", "content": "Year | Value | YoY\nFY25 | 100 | \nFY26 | 120 | 50% YoY"}]
    b2 = [r for r in _run_badge(g2, p2) if r.get("3") == "Revenue growth"]
    assert len(b2) == 1 and "7" not in b2[0]

    # combine() must NOT backfill unit/period from Paddle into an unproven badge row
    g3 = "# Gland ; unit=Mn\n| | Q3 FY25 | Q3 FY26 | 9M FY25 | 9M FY26 |\n| Own | 1,444 | 1,550 | 3,786 | 4,340 |\n| Total | 1,669 | 1,876 | 4,810 | 5,044 |\n- 4% YoY"
    p3 = [{"label": "paragraph_title", "content": "Gland"},
          {"label": "chart", "content": "Quarter | Percentage Change\nQ3 FY26 | 4% YoY"}]
    rows3, _ = R.combine(R.paddle_page(p3, 18), expand(g3, 18)[0], gemma_text=g3, paddle_blocks=p3)
    b3 = [r for r in rows3 if r.get("3") == "change" and r.get("4") == "4% YoY"]
    assert len(b3) == 1 and "5" not in b3[0] and "7" not in b3[0] and "measure not proven" in b3[0]["13"]


def test_slide_title_strict_agreement_and_junk_rejection():
    # Disagreement -> no title
    assert R._slide_title(
        [{"label": "paragraph_title", "content": "Store expansion strategy continues"}],
        "- Q3 and 9M FY25 - Business Highlights\n# X",
    ) == ""
    # Gemma-only (no Paddle doc_title) -> no title
    for g in ("- Revenue grew 10% to Rs 500 Cr\n# X", "Creating value. Every day.\n# Revenue",
              "- Thank You\n# X", "- Gland Pharma\n# X", "Highlights:\n# X", "- LTM\n# X"):
        assert R._slide_title([], g) == "", g
    # Paddle doc_title alone (without agreement) -> no title
    assert R._slide_title([{"label": "doc_title", "content": "Consolidated Results"}], "# Revenue") == ""
    # Company short name beside legal-suffix form on the same page -> rejected
    assert R._slide_title(
        [{"label": "doc_title", "content": "LTM"}, {"label": "doc_title", "content": "LTM Limited"}],
        "LTM\n# Revenue",
    ) == ""
    # Period-only with parenthetical, tagline, section number, closing
    for junk in ("Q1 FY27 (Quarter Ended June 30, 2026)", "Section 2", "01", "Thank You", "Highlights:",
                 "Creating value. Every day.", "Revenue grew 10% to Rs 500 Cr",
                 "Mitsu celebrated 35 years of excellence, trust and innovation",
                 "Strategic network expansion.. Target 2000 by exit Dec"):
        assert R._is_title_junk(junk), junk
    # figure_title never counts even when both readers agree
    assert R._slide_title(
        [{"label": "figure_title", "content": "Consolidated Financials"}],
        "- Consolidated Financials\n# P&L",
    ) == ""
    # Both agreeing on a paragraph_title works
    assert R._slide_title(
        [{"label": "paragraph_title", "content": "Consolidated Financials"}],
        "- Consolidated Financials\n# P&L",
    ) == "Consolidated Financials"


def test_deck_labels_ignores_slide_title_prefix():
    from reality_engine.scripts import deck_labels as D
    assert D._kind("Domestic Performance Highlights > Consolidated P&L") is None
    assert D._kind("Production and Sales > Consolidated P&L") is None
    assert D._non_business({"metric": "Revenue", "amount": "10"}, "Signature Global Performance > P&L", "") == ""
    assert D._non_business({"metric": "Revenue", "amount": "10"}, "Page 4 - Results > P&L", "") == ""
    assert D._non_business({"metric": "Revenue", "amount": "10"}, "Header", "") == "not a business quantity"
    parts = D.learn_parts([
        {"region": "Creating Shareholder Value > Business Segments", "heading": "", "metric": "Revenue",
         "entity": "Pharma", "series": "", "page": 1, "company": "Acme Ltd", "symbol": "ACME"},
    ])
    assert parts.get("pharma") == "segment"


# ---------------------------------------------------------------- repair 3 (T-265): no guessing, strict proof
@pytest.mark.parametrize("col", ["Margin", "QoQ", "YoY"])
def test_r3_badge_period_rejects_paddle_period_absent_from_block(col):
    g = "# Revenue ; unit=Mn\n| | Q1 FY26 |\n| Revenue | 100 |\n- 29% YoY"
    p = [{"label": "paragraph_title", "content": "Revenue"},
         {"label": "chart", "content": f"Quarter | Value | {col}\nQ4 FY25 | 100 | 29%\nQ1 FY26 | 130 | "}]
    b = [r for r in _run_badge(g, p) if r.get("3") == "Revenue growth"]
    assert len(b) == 1 and "7" not in b[0], (col, b)


@pytest.mark.parametrize("pk", ["Q3 FY24", "FY24", "Q2 CY26"])
def test_r3_badge_period_rejects_out_of_block_periods(pk):
    g = "# Revenue ; unit=Mn\n| | Q4 FY25 | Q1 FY26 |\n| Revenue | 100 | 130 |\n- 29% YoY"
    p = [{"label": "paragraph_title", "content": "Revenue"},
         {"label": "chart", "content": f"Quarter | Value | YoY\n{pk} | 100 | 29% YoY\nQ1 FY26 | 130 | "}]
    b = [r for r in _run_badge(g, p) if r.get("3") == "Revenue growth"]
    assert len(b) == 1 and "7" not in b[0], (pk, b)


def test_r3_badge_signed_sibling_and_stacked_revenue_total():
    # 92602e43 p18 shape: unsigned 1% matches Q2 (-1.4%) and 6M (+0.9%); signed sibling -1% claims Q2.
    g92 = (
        "Rest of the World\n"
        "# Group Revenue Contribution ; unit=Mn ; currency=Rs ; entity=Group Revenue Contribution\n"
        "| | Q2 FY25 | Q1 FY26 | Q2 FY26 | 6M FY25 | 6M FY26 |\n"
        "| Revenue | 2,663 | 2,978 | 2,590 | 5,512 | 5,568 |\n"
        "# Gland ; unit=Mn ; currency=Rs ; entity=Gland\n"
        "| | Q2 FY25 | Q1 FY26 | Q2 FY26 | 6M FY25 | 6M FY26 |\n"
        "| Own Products | 1,426 | 1,297 | 1,493 | 2,342 | 2,790 |\n"
        "| TT & CMO | 232 | 236 | 142 | 797 | 378 |\n"
        "| Total | 1,658 | 1,533 | 1,635 | 3,139 | 3,168 |\n"
        "- -1% YoY\n- 1% YoY\n"
        "# Cenexi ; unit=Mn ; currency=Rs ; entity=Cenexi\n"
        "| | Q2 FY25 | Q1 FY26 | Q2 FY26 | 6M FY25 | 6M FY26 |\n"
        "| Revenue | 1,005 | 1,445 | 955 | 2,373 | 2,400 |\n"
    )
    out = _run_badge(g92)
    gland = [r for r in out if r.get("9") == "Gland" and r.get("11") == "YoY"]
    assert {(r["3"], r["4"], r.get("7")) for r in gland} == {
        ("Total growth", "-1%", "Q2 FY26"),
        ("Total growth", "1%", "6M FY26"),
    }

    # Explicit measure heading on stacked chart names total as "Revenue growth", not "Total growth"
    gs = "# Revenue ; unit=Mn\n| | Q3 FY25 | Q3 FY26 |\n| Own | 1,444 | 1,550 |\n| Other | 225 | 326 |\n| Total | 1,669 | 1,876 |\n- 12% YoY"
    bs = [r for r in _run_badge(gs) if r.get("4") == "12%"]
    assert len(bs) == 1 and bs[0]["3"] == "Revenue growth" and bs[0]["7"] == "Q3 FY26"

    # 4e7b75d8 p18: 4% over 9M FY26 (4810 -> 5044 = +4.86%).
    # Without Paddle position: period empty and note says position not in saved replies.
    g4e = (
        "# Revenue ; unit=Mn\n"
        "| | Q3 FY25 | Q3 FY26 | 9M FY25 | 9M FY26 |\n"
        "| Own Products | 1,444 | 1,550 | 3,786 | 4,340 |\n"
        "| TT & CMO | 225 | 326 | 1,023 | 704 |\n"
        "| Total | 1,669 | 1,876 | 4,810 | 5,044 |\n"
        "- 12% YoY\n- 4% YoY\n"
    )
    out_nopos = _run_badge(g4e)
    b4 = [r for r in out_nopos if "4%" in r.get("4", "")]
    assert len(b4) == 1 and "7" not in b4[0] and "position" in b4[0]["13"]

    # With valid Paddle YoY column position for 9M FY26: keep printed 4%, note "figures give 4.9%", never arithmetic proof.
    p_pos = [
        {"label": "paragraph_title", "content": "Revenue"},
        {"label": "chart", "content": "Period | Total | YoY Change\nQ3 FY25 | 1669 | \nQ3 FY26 | 1876 | 12% YoY\n9M FY25 | 4810 | \n9M FY26 | 5044 | 4% YoY"},
    ]
    out_pos = _run_badge(g4e, p_pos)
    b4p = [r for r in out_pos if "4%" in r.get("4", "")]
    assert len(b4p) == 1 and b4p[0]["7"] == "9M FY26" and b4p[0]["4"] == "4%"
    assert "figures give" in b4p[0]["13"] and "4.9%" in b4p[0]["13"] and "proved" not in b4p[0]["13"]


@pytest.mark.parametrize("a,z,badge,want_period", [
    (100, 80, "20% YoY", "Q1 FY26"),
    (100, 120, "-20% YoY", None),
    (100, 80, "▲ 20% YoY", None),
    (100, 120, "▼ 20% YoY", None),
    (100, 120, "20% YoY", "Q1 FY26"),
    (100, 80, "↓ 20% YoY", "Q1 FY26"),
])
def test_r3_badge_sign_rules(a, z, badge, want_period):
    g = f"# Revenue ; unit=Mn\n| | Q1 FY25 | Q1 FY26 |\n| Revenue | {a} | {z} |\n- {badge}"
    b = [r for r in _run_badge(g) if r.get("3") != "Revenue"]
    assert len(b) == 1 and b[0].get("7") == want_period
    if want_period:
        assert b[0]["4"] == badge.replace(" YoY", "")


@pytest.mark.parametrize("prefix", [
    "Signature Global Performance",
    "Creating Shareholder Value",
    "Production and Sales",
    "Domestic Performance Highlights",
    "Page 4 - Results",
    "Rest of the World",
])
@pytest.mark.parametrize("block_name", ["", "Consolidated P&L"])
def test_r3_slide_title_never_enters_region_or_business_filter(prefix, block_name):
    from reality_engine.scripts import deck_labels as D
    hdr = f"# {block_name}\n" if block_name else ""
    g = f"{prefix}\n{hdr}| | FY25 | FY26 |\n| Revenue | 100 | 120 |"
    p = [{"label": "doc_title", "content": prefix}]
    out, _ = R.combine(R.paddle_page(p, 1), expand(g, 1)[0], gemma_text=g, paddle_blocks=p)
    figs = [r for r in out if r.get("3") != "text"]
    assert figs and all(r.get("2", "") == block_name for r in figs)
    assert all(prefix not in r.get("2", "") for r in figs)
    for r in figs:
        assert D._kind(r.get("2", "")) is None
        assert D._non_business({"metric": r["3"], "amount": r["4"]}, r.get("2", ""), "") == ""
    title_rows = [r for r in out if r.get("3") == "text" and r.get("4") == prefix]
    assert title_rows and all(r.get("2") == "slide_title" for r in title_rows)


@pytest.mark.parametrize("lab,title,want", [
    ("doc_title", "Aster Labs", ""),
    ("doc_title", "Acme Industries", ""),
    ("doc_title", "Q1 & H1 FY26", ""),
    ("doc_title", "FY 2025-26", ""),
    ("doc_title", "January 2026", ""),
    ("doc_title", "Q2 FY26 vs Q2 FY25", ""),
    ("figure_title", "Revenue by Region", ""),
    ("paragraph_title", "Building Tomorrow Together", ""),
    ("paragraph_title", "Delivering Excellence", ""),
    ("doc_title", "Building Tomorrow Together", "Building Tomorrow Together"),
    ("doc_title", "Delivering Excellence", "Delivering Excellence"),
    ("doc_title", "Consolidated Financials", "Consolidated Financials"),
])
def test_r3_title_evidence_and_junk_rules(lab, title, want):
    b = [{"label": lab, "content": title}, {"label": "chart", "content": "Q1 | 20"}, {"label": "figure_title", "content": "Costs"}]
    assert R._slide_title(b, f"{title}\n# Sales\n# Costs") == want
    # Single reader only never produces a title
    assert R._slide_title(b, "# Sales") == ""
    assert R._slide_title([], f"{title}\n# Sales") == ""
    # Known issuer alias rejected even as doc_title
    assert R._slide_title(
        [{"label": "doc_title", "content": "Gland"}], "Gland\n# Revenue", company_names=("Gland Pharma Limited", "Gland")
    ) == ""


def test_r4_total_takes_a_measure_only_from_a_heading_that_is_exactly_that_measure():
    q = "| | Q1 FY25 | Q1 FY26 |\n"
    body = q + "| A | 60 | 80 |\n| B | 40 | 40 |\n| Total | 100 | 120 |\n- 20% YoY"
    # neighbour charts never name a Total, not even when group = parts adds up by chance (3->4 = 5->7 less 2->3)
    near = f"# Group ; unit=Mn\n{q}| Revenue | 250 | 300 |\n# Domestic ; unit=Mn\n{q}| Revenue | 150 | 180 |\n"
    for title in ("Cost breakdown", "Net borrowings", "Cash profit", "Revenue per employee", "Net debt", "Revenue and EBITDA",
                  "Revenue mix", "Debt to EBITDA", "Revenue from new products", "Sales (volume)"):
        b = [r for r in _run_badge(near + f"# {title} ; unit=Mn\n" + body) if r.get("4") == "20%"]
        assert [r["3"] for r in b if "2" in r and title in r["2"]] in (["Total growth"], []), (title, b)
        assert not [r for r in b if r["3"] not in ("Total growth", "change")], (title, b)
    for title, want in (("Revenue", "Revenue growth"), ("Total Revenue (Rs Mn)", "Revenue growth"), ("EBITDA by segment", "EBITDA growth"),
                        ("Order Book", "Order Book growth")):
        assert [r["3"] for r in _run_badge(f"# {title} ; unit=Mn\n" + body) if r.get("4") == "20%"] == [want], title
    for title, want in (("EBITDA Margin", {"EBITDA Margin change"}), ("EBITDA and PAT Margin", {"Total change", "change"}), ("Margin", {"Total change", "change"})):
        g = f"# {title} ; unit=%\n" + q + "| Total | 10% | 12% |\n- 200 bps YoY"
        got = {r["3"] for r in _run_badge(g) if "200 bps" in r.get("4", "")}
        assert got and got <= want, (title, got)
