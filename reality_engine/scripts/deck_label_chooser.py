"""Label the figures of investor presentations on the CPU, without a language model.

`deck_local_read` finds every printed figure and the text around it. For each figure this module scores the nearby pieces of
text and picks what is measured, the period and the unit. The scores come from small gradient-boosted trees and a word model,
learned from decks that the V6 prompt had read. Every label carries its certainty, so weak ones can be sent to a stronger reader.

    python -m reality_engine.scripts.deck_label_chooser read MODEL.pkl OUT_DIR deck.pdf [more.pdf ...]
    python -m reality_engine.scripts.deck_label_chooser train MODEL.pkl ROWS.json

ROWS.json is a list of {"pdf", "company", "rows": [[page, value, metric, unit, period], ...]}.
Measurements and limits: docs/DECK_BULK_PLAN.md
"""

from __future__ import annotations

import collections
import json
import pickle
import re
import sys
import time
from pathlib import Path

import numpy as np
import pymupdf

import reality_engine.scripts.deck_local_read as L

SURE = 0.7  # a label at or above this certainty is trusted; measured in docs/DECK_BULK_PLAN.md
SAME = {"segment_revenue": "revenue", "segment_profit": "ebit", "production": "volume"}


def nv(v):
    """Digits and points of a printed value."""
    return re.sub(r"[^\d.]", "", str(v or "")).strip(".")


def first_period(t):
    """Standard form of the first period in a label; a 31 March date is the fiscal year."""
    p = next((q for q in (L.std_period(z) for z in re.split(r"\s+vs\.?\s+", str(t or ""))) if q), None)
    m = re.fullmatch(r"20(\d\d)-03(-31)?", p or "")
    return f"FY{m[1]}" if m else p


def ms(t):
    s = L.std_metric(t or "")
    return SAME.get(s := s.replace("_growth", "").replace("_share", ""), s) if s else None


STOP = set("the of and in for to a an on at by with from as is are was per its our company total rs inr cr crore crores mn million lakh lakhs".split())
tok = lambda t: {re.sub(r"(ies|es|s)$", "", w) for w in re.findall(r"[a-z&]{2,}", L.PERIOD.sub(" ", (t or "")).lower())} - STOP
UN = [
    ("%", r"%|per ?cent"),
    ("bps", r"bps"),
    ("x", r"^x$|\btimes\b"),
    ("cr", r"\bcrs?\b|crore"),
    ("lakh", r"lakh|lacs"),
    ("mn", r"\bmn|million"),
    ("bn", r"\bbn|billion"),
    ("days", r"days?"),
    ("years", r"years?"),
    ("mt", r"mmt|mtpa|tpa|tmt|\bmt\b|tonnes|kt"),
    ("mw", r"\bmw\b|\bgw\b"),
    ("hours", r"\bhours?|\bhrs"),
    ("nos", r"\bnos?\b|number|units"),
    ("inr", r"₹|rs|inr"),
]
UX = re.compile(
    L.UNIT.pattern + r"|(?:₹|Rs\.?|INR)?\s?(?:in )?\b(?:Crs?|Lacs?|Lakhs?|Mn|Bn|MT|hours|million|crores?)\b\.?|(?<=\()\s?(?:₹|INR|Rs\.?|x)\s?(?=\))|per share",
    re.I,
)
PURE = re.compile(
    r"\s*(?:NA|N\.A\.?|-)\s*|[\s(₹)\-–,.:*]*(?:(?:Rs|INR|USD|in|Crs?|Crores?|Lacs?|Lakhs?|Mn|Bn|MT|MTPA|MW|Nos?|days|million|billion|bps|x|YoY|QoQ|years?)[\s().,₹%*]*)+",
    re.I,
)


def nu(t):
    t = (t or "").lower().strip()
    return next((n for n, r in UN if re.search(r, t)), None)


def mentions(pos, own, t):
    """Pieces of the figure's own text box: words before and after the figure up to the next figure or stop."""
    a, b = t[: pos[0]], t[pos[1] :]
    a = re.split(r"[;•|]|\d[\d,.]*%?|\.\s", a)[-1].strip(" ,:()–-")
    b = re.split(r"[;•|]|(?<!\w)[₹~]?\d[\d,.]*%?|\.\s", b)[0].strip(" ,:()–-")
    return [("before", " ".join(a.split()[-9:])), ("after", " ".join(b.split()[:9]))]


def page_rows(page, boxes, allb=()):
    H, W = page.rect.height, page.rect.width
    items = L.items_of(page, boxes)
    out = []
    rects = [
        tuple(d["rect"])
        for d in page.get_drawings()
        if d.get("fill") and 0.002 * W * H < d["rect"].width * d["rect"].height < 0.55 * W * H and d["rect"].height > 14
    ]
    inr = lambda b, r: r[0] - 3 <= b[0] and b[2] <= r[2] + 8 and r[1] - 3 <= b[1] and b[3] <= r[3] + 4
    lab = [b for b in boxes if re.search(r"[A-Za-z]|₹|%", b["text"]) or L.PERIOD.search(b["text"])]
    figb = [b for b in boxes if L.is_figure_only(b["text"]) and not L.PERIOD.fullmatch(b["text"])]
    enc = {id(b): [i for i, r in enumerate(rects) if inr(b["bbox"], r)] for b in boxes}
    used = collections.Counter()
    bybox = {tuple(round(q, 1) for q in b["bbox"]): b for b in boxes}
    al = {id(o): sum(abs(o["bbox"][0] - z["bbox"][0]) < 3 for z in lab) for o in lab}
    fl = {id(o): sum(abs((o["bbox"][1] + o["bbox"][3]) / 2 - (z["bbox"][1] + z["bbox"][3]) / 2) < 0.6 * z["size"] for z in figb) for o in lab}
    for it in items:
        if it["kind"] != "num":
            continue
        b = bybox.get(tuple(it["bbox"]))
        if not b:
            continue
        t = b["text"]
        k = (id(b), it["v"])
        st = -1
        for _ in range(used[k] + 1):
            st = t.find(it["v"], st + 1)
        used[k] += 1
        pos = (st, st + len(it["v"]))
        x0, y0, x1, y1 = b["bbox"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        S = max(b["size"], 4)
        fo = L.is_figure_only(t)
        line = [o for o in figb if o is not b and abs((o["bbox"][1] + o["bbox"][3]) / 2 - cy) < 0.6 * S]
        colm = [o for o in figb if o is not b and min(o["bbox"][2], x1) - max(o["bbox"][0], x0) > 0]
        c = []
        for o in lab:
            if o is b:
                continue
            q = o["bbox"]
            ox, oy = (q[0] + q[2]) / 2, (q[1] + q[3]) / 2
            ho = (min(q[2], x1) - max(q[0], x0)) / max(1, min(q[2] - q[0], x1 - x0))
            vo = (min(q[3], y1) - max(q[1], y0)) / max(1, min(q[3] - q[1], y1 - y0))
            gx = max(q[0] - x1, x0 - q[2], 0)
            gy = max(q[1] - y1, y0 - q[3], 0)
            c.append((gx / W + 1.3 * gy / H, o, ho, vo, gx, gy, ox, oy))
        near = sorted(c, key=lambda z: z[0])[:26]
        ids = {id(z[1]) for z in near}
        near += [
            z
            for z in c
            if id(z[1]) not in ids
            and ((z[3] > 0.3 and z[4] < 0.6 * W) or (z[2] > 0.3 and z[1]["bbox"][1] < y0) or (z[1]["bbox"][1] < 0.16 * H and z[1]["size"] > 1.2 * S))
        ][:18]
        ids = {id(z[1]) for z in near}
        L0 = sorted(
            (z for z in c if z[3] > 0.3 and z[1]["bbox"][2] <= x0 + 3 and re.search("[A-Za-z]{3}", z[1]["text"]) and not PURE.fullmatch(z[1]["text"])),
            key=lambda z: z[1]["bbox"][0],
        )
        near += [z for z in L0[:3] if id(z[1]) not in ids]  # row names stay on offer however wide the table is
        left = sorted((z for z in near if z[3] > 0.3 and z[1]["bbox"][2] <= x0 + 3), key=lambda z: z[4])
        right = sorted((z for z in near if z[3] > 0.3 and z[1]["bbox"][0] >= x1 - 3), key=lambda z: z[4])
        up = sorted((z for z in near if z[2] > 0.3 and z[1]["bbox"][3] <= y0 + 3), key=lambda z: z[5])
        dn = sorted((z for z in near if z[2] > 0.3 and z[1]["bbox"][1] >= y1 - 3), key=lambda z: z[5])
        rk = {}
        for n, g in enumerate((left, right, up, dn)):
            for i, z in enumerate(g):
                rk.setdefault(id(z[1]), [9, 9, 9, 9])[n] = i
        pgu = [
            o
            for o in allb
            if o is not b
            and id(o) not in {id(z[1]) for z in near}
            and len(o["text"]) < 130
            and (L.SCALE.search(o["text"]) or re.search(r"(?:in|₹|rs\.?|inr)\s*(?:crs?|lakhs?|lacs|mn|million|crores?)\b", o["text"], re.I))
        ][:4]
        base = [
            fo,
            "%" in it["v"] or t[pos[1] : pos[1] + 2].strip().startswith("%"),
            "." in it["v"],
            bool(re.search(r"₹|Rs|INR|\$", it["v"])),
            len(re.sub(r"\D", "", it["v"])),
            len(t.split()),
            len(line),
            len(colm),
            cx / W,
            cy / H,
            S / H,
            len(near),
            len(rects),
        ]
        P = []
        for z in near:
            d, o, ho, vo, gx, gy, ox, oy = z
            q = o["bbox"]
            r = rk.get(id(o), [9] * 4)
            common = set(enc[id(b)]) & set(enc[id(o)])
            btw = sum(1 for f in line if min(q[2], x0) < (f["bbox"][0] + f["bbox"][2]) / 2 < max(q[0], x1)) if vo > 0.3 else -1
            btc = sum(1 for f in colm if min(q[3], y0) < (f["bbox"][1] + f["bbox"][3]) / 2 < max(q[1], y1)) if ho > 0.3 else -1
            sc = [o["text"] == it.get(k2) for k2 in ("row", "col", "sect", "panel", "below", "title", "series", "near")]
            P.append(
                (
                    o["text"],
                    [
                        1,
                        0,
                        0,
                        (ox - cx) / W,
                        (oy - cy) / H,
                        (q[0] - x0) / W,
                        (q[2] - x1) / W,
                        gx / S,
                        gy / S,
                        ho,
                        vo,
                        *r,
                        len(common),
                        len(enc[id(b)]),
                        o["size"] / S,
                        o["size"] / H,
                        q[1] / H,
                        o["color"] == b["color"],
                        btw,
                        btc,
                        *sc,
                        al[id(o)],
                        fl[id(o)],
                    ],
                )
            )
        for o in pgu:
            q = o["bbox"]
            P.append(
                (
                    ("U!", o["text"]),
                    [4, 0, 0, 0, ((q[1] + q[3]) / 2 - cy) / H, 0, 0, 0, 0, 0, 0]
                    + [9] * 4
                    + [0, len(enc[id(b)]), o["size"] / S, o["size"] / H, q[1] / H, 0, -1, -1]
                    + [0] * 10,
                )
            )
        for n, (w, s) in enumerate(mentions(pos, b, t)):
            if s:
                P.append((s, [0, n == 0, n == 1] + [0] * 8 + [9] * 4 + [0, len(enc[id(b)]), 1, S / H, y0 / H, 1, -1, -1] + [0] * 10))
        out.append((it, base, P, t, pos))
    return out


def tf(s):
    w = s.split()
    return [
        len(w),
        len(s),
        bool(L.std_metric(s)),
        bool(L.PERIOD.search(s)),
        bool(L.PERIOD.fullmatch(s)),
        bool(L.SCALE.search(s)),
        bool(L.UNIT.search(s)),
        s.endswith(":"),
        bool(re.search(r"\d", s)),
        s.isupper(),
        "(" in s,
        s[:1].islower(),
        bool(re.match(r"[•➢▪✓❑\-–*]", s)),
    ]


def expand(figs):
    """One row per (figure, candidate) for each of M, P, U."""
    R = {"M": [], "P": [], "U": []}
    A = {"M": [], "P": [], "U": []}
    for i, (it, base, P, t, pos) in enumerate(figs):
        for s, g in P:
            only = isinstance(s, tuple)
            s = s[1] if only else s
            f = base + g + tf(s)
            if not only and re.search("[A-Za-z]{2}", s) and not PURE.fullmatch(s) and not L.PERIOD.fullmatch(s):
                R["M"].append(f)
                A["M"].append((i, s))
            ps = [] if only else list(L.PERIOD.finditer(s))
            for j, m in enumerate(ps[:4]):
                R["P"].append(f + [j, len(ps), L.std_period(m.group()) is not None, m.group() == (it.get("period_hint") or "")])
                A["P"].append((i, m.group()))
            us = list(UX.finditer(s))
            for j, m in enumerate(us[:3]):
                R["U"].append(f + [j, len(us), m.start() / max(1, len(s)), UN and [u for u, _ in UN].index(nu(m.group())) if nu(m.group()) else -1])
                A["U"].append((i, m.group()))
        for j, m in enumerate(list(L.PERIOD.finditer(t))[:4]):  # periods and units printed in the figure's own box
            R["P"].append(
                base
                + [2, m.start() < pos[0], abs(m.start() - pos[0])]
                + [0] * 30
                + tf(t)
                + [j, 1, L.std_period(m.group()) is not None, m.group() == (it.get("period_hint") or "")]
            )
            A["P"].append((i, m.group()))
        u = UX.search(it["v"]) or UX.match(t[pos[1] :].lstrip())
        if u:
            R["U"].append(base + [2, 1, 0] + [0] * 30 + tf(t) + [0, 1, 0, [q for q, _ in UN].index(nu(u.group())) if nu(u.group()) else -1])
            A["U"].append((i, u.group()))
    return R, A


def deck(pdf):
    doc = pymupdf.open(pdf)
    bx = [L.boxes_of(p) for p in doc]
    seen = collections.Counter(t for b in bx for t in {o["text"] for o in b})
    return [(n, page_rows(p, [o for o in b if seen[o["text"]] < max(3, 0.4 * len(bx)) or o["size"] > 14], b)) for n, (p, b) in enumerate(zip(doc, bx), 1)]


def f1(a, b):
    """Word overlap of two metric names, 1 when both are the same known measure."""
    if ms(a) and ms(a) == ms(b) and len(a) < 60 and L.GROWTH.search(a or "") is None:
        return 1
    a, b = tok(a), tok(b)
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0


def words_of(texts):
    from scipy.sparse import hstack
    from sklearn.feature_extraction.text import HashingVectorizer

    t = [L.PERIOD.sub(" FYX ", q)[:160] for q in texts]
    chars = HashingVectorizer(analyzer="char_wb", ngram_range=(3, 5), n_features=2**19, alternate_sign=False)
    return hstack([chars.transform(t), HashingVectorizer(ngram_range=(1, 2), n_features=2**18, alternate_sign=False).transform(t)]).tocsr()


def label(model, figs):
    """Best metric, period and unit of every figure of one page, each with its certainty."""
    if not figs:
        return []
    R, A = expand(figs)
    best = {}
    for q in "MPU":
        if not R[q]:
            continue
        x = np.array(R[q], dtype=np.float32)
        if q == "M":
            x = np.c_[x, model["words"].decision_function(words_of([s for _, s in A[q]]))]
        for (i, s), p in zip(A[q], model[q].predict_proba(x)[:, 1]):
            if p > best.get((q, i), (0, ""))[0]:
                best[q, i] = (float(p), s)
    out = []
    for i, f in enumerate(figs):
        m, pe, u = (best.get((q, i), (0.0, "")) for q in "MPU")
        out.append(
            {
                "v": f[0]["v"],
                "metric": m[1],
                "per": pe[1] if pe[0] > 0.25 else "",
                "unit": u[1] if u[0] > 0.3 else "",
                "sure_metric": round(m[0], 2),
                "sure_per": round(pe[0], 2),
                "sure_unit": round(u[0], 2),
                "sure": m[0] >= SURE,
                "bbox": f[0]["bbox"],
                "note": f[0]["box"],
            }
        )
    return out


def train(sources, iters=150):
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import SGDClassifier

    X, Y, S, G = ({q: [] for q in "MPU"} for _ in range(4))
    for g, src in enumerate(sources):
        rows = collections.defaultdict(list)
        for p, v, met, unit, per in src["rows"]:
            rows[p].append((nv(v), met, unit, per))
        for p, figs in deck(src["pdf"]):
            cv, cr = collections.Counter(z[0] for z in rows[p]), collections.Counter(nv(f[0]["v"]) for f in figs)
            keep = [
                (f, next(z for z in rows[p] if z[0] == nv(f[0]["v"]))) for f in figs if len(nv(f[0]["v"])) > 1 and cv[nv(f[0]["v"])] == 1 == cr[nv(f[0]["v"])]
            ]
            R, A = expand([f for f, _ in keep])
            for q in "MPU":
                for x, (i, s) in zip(R[q], A[q]):
                    want = keep[i][1]
                    y = (
                        f1(s, want[1]) >= 0.5
                        if q == "M"
                        else first_period(s) == first_period(want[3]) is not None
                        if q == "P"
                        else nu(s) == nu(want[2]) is not None
                    )
                    X[q].append(x), Y[q].append(int(y)), S[q].append(s), G[q].append(g)
    fit = lambda x, y: SGDClassifier(loss="log_loss", alpha=2e-6, max_iter=8, class_weight="balanced", random_state=0).fit(x, y)
    W, y, g = words_of(S["M"]), np.array(Y["M"]), np.array(G["M"]) % 4
    fold = np.zeros(len(y))
    for k in range(4):  # the word score of a deck never comes from that deck
        if (g == k).any() and len(set(y[g != k])) == 2:
            fold[g == k] = fit(W[g != k], y[g != k]).decision_function(W[g == k])
    model = {"words": fit(W, y)}
    for q in "MPU":
        x = np.array(X[q], dtype=np.float32)
        model[q] = HistGradientBoostingClassifier(
            max_iter=iters, learning_rate=0.08, max_leaf_nodes=63, min_samples_leaf=40, l2_regularization=1, random_state=0
        ).fit(np.c_[x, fold] if q == "M" else x, Y[q])
    return model


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    if sys.argv[1] == "train":
        model = train(json.load(open(sys.argv[3], encoding="utf-8")))
        with open(sys.argv[2], "wb") as f:
            pickle.dump(model, f)
        return
    with open(sys.argv[2], "rb") as f:
        model = pickle.load(f)  # our own file; never load one from elsewhere
    out, t, n = Path(sys.argv[3]), time.time(), 0
    out.mkdir(parents=True, exist_ok=True)
    for pdf in sys.argv[4:]:
        pages = deck(pdf)
        n += len(pages)
        rows = [{"p": p, **r} for p, figs in pages for r in label(model, figs)]
        (out / f"{Path(pdf).stem}.json").write_text(json.dumps({"pages": len(pages), "rows": rows}, ensure_ascii=False), encoding="utf-8")
    print(f"{n} pages in {time.time() - t:.1f} s")


if __name__ == "__main__":
    main()
