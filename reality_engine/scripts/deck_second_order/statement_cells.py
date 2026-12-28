"""Read a table cell back from the slide's text before resolving a composite entity."""
from __future__ import annotations

import re

from reality_engine.scripts import deck_ask_store as st, deck_labels
from reality_engine.scripts.deck_second_order import calculate_tool as calc


def slide_lines(con, row, bounds):
    """Undo deck_store's appended search annotations. Never count those as print."""
    from reality_engine.scripts.deck_store import FIELDS

    key = row["deck_id"], row["page"]
    page = con.execute("SELECT source,text FROM page WHERE deck_id=? AND page=?", key).fetchone()
    if not page or not st.page_source_read(page["source"]):
        return []
    text = st.decode(page["text"])
    notes = con.execute("""
        SELECT * FROM fact WHERE deck_id=? AND page=? AND id BETWEEN ? AND ?
        AND not_a_fact='no figure' AND check_result!='unchecked' ORDER BY id LIMIT 501
        """, (*key, *bounds)).fetchall()
    if len(notes) > 500:
        return []
    tail = "".join("\n" + " ".join(str(f[k]) for k in FIELDS[:10] if f[k]) for f in notes)
    if not text.endswith(tail):
        return []
    return [" ".join(s.casefold().split()) for s in text.removesuffix(tail).splitlines() if s.strip()]


def _number_run(lines):
    values = []
    for s in lines:
        if s.endswith("%") and st._parse_plain_amount(s):
            continue
        if s != "-" and not st._parse_plain_amount(s):
            break
        values.append(s)
    return values


def _period(text):
    if re.fullmatch(r"(?:(?:q[1-4]|h[12]|9m)[ -]?)?fy ?(?:20)?\d\d", text):
        return st.period_spec(text)["label"]
    return None


def _locate(lines, row, basis):
    """Financial tables with periods across the top or mirrored around a row label."""
    metric = " ".join(row["metric"].casefold().split())
    if lines.count(metric) != 1:
        return None
    index = lines.index(metric)
    headers = [(i, t) for i, s in enumerate(lines) if (t := _period(s))]
    periods = [label for _, label in headers]
    target = _period(row["period"].casefold())
    if (target not in periods or len(periods) < 2 or len(set(periods)) != len(periods)
            or headers[-1][0] >= index):
        return None
    pos = periods.index(target)
    right = _number_run(lines[index + 1:])
    if basis in st.norm(row["slide_heading"]).split():
        if len(right) != len(periods):
            return None
        return right[pos], pos + 1, None
    # A central label separates two equal-width panels. Read the complete
    # repeated subheader before deciding which number is the requested basis.
    if len(periods) != 2 or len(right) < 2:
        return None
    left = list(reversed(_number_run(reversed(lines[:index]))))
    labels = []
    for s in lines[headers[-1][0] + 1:index]:
        if st._parse_plain_amount(s) or s == "-":
            break
        labels.extend(s.split())
    # Adjacent rows touch in the text layer: the previous row's right
    # block precedes our left block. Width comes from the repeated headers.
    width = len(labels) // 2
    if (width < 2 or labels[:width] != labels[width:]
            or not width <= len(left) <= 2 * width or not width <= len(right) <= 2 * width):
        return None
    # A shorter neighbouring block is safe only if its opposite block
    # confirms its width (e.g. the last row has one value per period).
    if len(left) not in (width, 2 * width):
        return None
    if len(right) not in (width, 2 * width):
        following = _number_run(lines[index + len(right) + 2:])
        if len(following) != len(right) - width:
            return None
    columns = [i for i, label in enumerate(labels[:width]) if label.rstrip("*") == basis]
    if len(columns) != 1:
        return None
    col = columns[0]
    return (left[-width:], right[:width])[pos][col], col + 1, labels[col]


def _caption(row, deck, catalog, cut):
    """The only removable component is a complete, matching basis field."""
    basis = row["basis_value"]
    name = (row["entity"] or "").strip().casefold()
    if not name:
        return not row["scope_value"] and row["scope_reason"] in (None, "", "company scope not explicit")
    if row["scope_value"] not in (None, "", "company"):
        return False
    settled = row["scope_value"] == "company" and row["scope_status"] == "settled"
    m = re.fullmatch(r"(?:(.+?)\s*[-–—:]\s*)?(standalone|consolidated)\*?", name)
    if m and m[2] != basis:
        return False
    if m and not m[1]:
        return settled
    prefix = st.norm(m[1] if m else name)
    # A short stem cannot supply missing scope. Require the entire catalogue
    # issuer name (apart from the legal suffix) when the row lacks a decision.
    if not settled or not m:
        if prefix not in (st.norm(deck["company_name"]), st.strip_name(deck["company_name"])):
            return False
    issuer = st.norm(deck["company_name"])
    if not prefix or not (issuer == prefix or issuer.startswith(prefix + " ")):
        return False
    hits, n = st.match_company(catalog, prefix, cut, with_total=True)
    return n == 1 and deck["isin"] in hits[0]["entry"]["store_isins"]


def _printed_scale(lines, row):
    # Unit declarations can be parenthesised. Compare the factor for one unit,
    # not the fact amount, since zero amounts would hide a scale disagreement.
    value = st._norm_unit_value(dict(row, amount="1"))
    if not value or value[0] != "INR Cr":
        return None
    declarations = set()
    for line in lines:
        text = line.strip("() ")
        unit = re.fullmatch(r"(?:(.+) )?((?:₹|inr|rs\.?) .+)", text)
        if not unit or not set(st.norm(unit[2]).split()) <= deck_labels._UNIT_WORDS:
            continue
        if unit[1] and not set(unit[1].split()) <= (deck_labels._UNIT_WORDS | {"all", "are", "in"}):
            continue
        actual = st._norm_unit_value(dict(row, amount="1", currency=None, unit=unit[2]))
        if not actual or actual != value:
            return None
        declarations.add(text)
    # Repeated declarations with the same scale can appear in a footer.
    return max(declarations, key=lambda x: (len(x), x), default=None)


def _printed_issuer(lines, company):
    def compact(s):
        return "".join(ch for ch in s.casefold() if ch.isalnum())

    # Side captions can break across lines, one glyph per token. Never
    # accept a prefix of a longer legal name or splice ordinary prose.
    name = compact(company)
    letters = ""
    for line in [*lines, ""]:
        parts = line.rstrip(" \\").split()
        if len(parts) > 1 and all(len(token) == 1 and token.isalpha() for token in parts):
            letters += compact(line)
        else:
            if name and name in (compact(line), letters):
                return True
            letters = ""
    return False


def _same_table(row, heading):
    """The location may repeat the title, line and column, never a new owner."""
    region = st.norm(row["region"])
    title, sep, coordinates = region.partition(" table")
    if not sep or not title or not st.norm(heading).endswith(title):
        return False
    for field in ("metric", "period", "basis_value"):
        token = st.norm(row[field])
        coordinates = (" " + coordinates + " ").replace(" " + token + " ", " ")
    return set(coordinates.split()) <= deck_labels._IGNORED_LAYOUT_WORDS


def prove(lines, row, deck, catalog, cut):
    """Return source coordinates and the still-unexplained qualifiers, or nothing."""
    basis = row["basis_value"]
    heading = " ".join((row["slide_heading"] or "").casefold().split())
    if (basis not in ("standalone", "consolidated") or row["basis_source"] != "row"
            or row["scope_name"] or row["series"] or not _same_table(row, heading)
            or not heading or heading not in lines or calc._unknown_heading_words(heading)
            or not _caption(row, deck, catalog, cut)):
        return None
    if ({"standalone", "consolidated"} & set(st.norm(heading).split())) - {basis}:
        return None
    cell = _locate(lines, row, basis)
    if not cell or cell[0] != (row["amount"] or "").strip():
        return None
    amount, column, panel = cell
    if not panel and not deck_labels._statement_kinds_tokens(st.norm(heading).split()):
        return None
    scale = _printed_scale(lines, row)
    if not scale:
        return None
    if not row["entity"]:
        # A split-letter legal name on a page margin still has to be the
        # entire line. A title, table and page must identify the same statement.
        title = st.norm(heading)
        if (not st.norm(row["region"]).startswith(title + " table")
                or not _printed_issuer(lines, deck["company_name"])):
            return None
    proof = dict(column=column, period=row["period"], basis=basis, amount=amount, scale=scale)
    notes = [part.strip().casefold() for part in (row["qualifiers"] or "").split(";")]
    if panel:
        proof["panel"] = panel
        if basis != "consolidated" or not panel.endswith("*"):
            return None
        footnotes = [line for line in lines if line.startswith("*")]
        if (len(footnotes) != 1 or footnotes[0] not in notes
                or not calc._GROUP_ELIMINATION_RE.fullmatch(footnotes[0][1:].strip())):
            return None
        proof["footnote"] = footnotes[0]
        notes.remove(footnotes[0])
    if scale in notes:
        notes.remove(scale)
    return proof, "; ".join(notes)
