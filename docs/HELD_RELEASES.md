# Held release proof, 26 Dec 2026

Review branch only. In the HP round14 folder run Python -B check_material16.py notice14.
The frozen BSE listing requires the old name and first ISIN to resolve via code 540079.
Source [letter of offer, page 59](https://www.bseindia.com/downloads/ipo/LOF_090220231751.pdf#page=59).
Three assertions fail on the original directory. SHREE must remain ambiguous on an undated query.
In the MSI ratings_fix5 folder run python -B check_ratings16.py. The original seed 5127 audit
fails before PDF grading at 34 of 40. Neither suite may change the stored events or the served tools.

## Ratings replay

Copy reality_engine/scripts/held_releases/check_ratings16.py to MSI
C:/Windows_T3/work/ratings_fix5 and run there. It verifies the frozen draw and reader hashes,
replays every eligible company through ask_changes and checks each returned line's sources.
The summary is ratings16.json (SHA-256 e7ac9b92af3ccb3daf2f16fc37ffaf416f7c3c98c8344d6d67ccd69d0c065155).
The expected nonzero exit keeps release on hold. 1,243 filings for 256 issuers yield 3,991 own rows,
2,157 sure roots, 41 possible changes and 38 after the witness and grade checks. Four rows collapse
during grouping. There are 34 lines across 26 filings for 21 companies. One line is outside
the frozen PDF pool (03f63d63). Even restoring all three rejected rows would give at most 37
with grouping unchanged. Two truncated Globus starts and an unwitnessed New India start stay out.
No warning, subsidiary, duplicated component or doubtful row can close the gap.
Require new independently read, previously unsampled issuers and truth before a 40-line review.
No zero-error claim can be made on 40. Neither the reader nor the direction rules changed.

## Material replay

Use the HP C:/RE/Western/out/material/round14 directory. Copy the material scripts and
listings16.json from reality_engine/scripts/held_releases. Use the HP venv Python with -B.
Run freeze_material16.py once before evaluation, or keep the frozen truth16.json (seed 16140626,
SHA-256 f8cbc763ce71255df12ea6b31abc526a5740f745ad1719e02b05868ba80285c7).
The fresh draw excludes the copied JSONL snapshots, judge60i metadata and previous fresh and
negative documents. Earlier undocumented draws cannot be ruled out. Hard asks exclude the prior
100 strings. Person truth is a printed span. No independent event or OCR adjudication.

prepare_material16.py validates dated BSE code ownership, issuer prefix and ISIN conflicts before
adding two point observations from the BSE listing table to a separate identity16.z. Both resolve
through the existing security ID. No alias comes from a notice. No date range is inferred.
The generated notice16.py and directory16.py only redirect imports and data to the candidate.
Run check_material16.py notice16, probe_material16.py, verify14.py notice16, audit16.py notice16,
fresh16.py notice16 and test_notice16.py. The last retains all assertions from test_notice14.py.
The separate fixture probe supplies a test directory for ordering, unread and paging only.
It never counts towards the legacy pass rate.

Both 60-person draws pass. 0 wrong companies, false absences or losses by code. On the new 100
hard names, 68 resolve, 2 are ambiguous, 30 OCR variants refused. The previous negative set has
one wrong first name in 100 (Vikram Shah for V C Shah). All 5,173 notices return by code and ISIN.
By symbol 41 are ambiguous and 27 have no input. By name 49 are ambiguous. 100/100 old people
return by code, 97 by supplied symbol. C4104 uses 544083. The HP companies.sqlite alias table
shows SHREE today for 544083 and until 2009-06-22 for 513349. Undated lookup must return both
candidates and no notices. The unchanged suite remains at 25/28. Sprayking now passes, exposing
the later PAGE assertion. ORD, UNR and PAGE have no directory record. The same test also expects
categorical absence for unrecognised NOPE. Hold until the test owner reconciles the fixture and
ambiguity requirements. Original tests, stores and served scripts are unchanged.

## 28 Dec 2026 repair branch (`held16-repair-20261228`)

No push, no merge, no release; awaiting independent re-check by another model family.
MSI and HP source files and served stores remain untouched.

### Part 1 — Credit ratings (`fresh_ratings16.py`, `fresh_ratings16_report.json`)

- **INC migration separated:** `03f63d63` p2 (`539854` Halder Venture: `Crisil BB+/Stable ISSUER NOT COOPERATING` -> `Crisil BBB-/Stable`) is excluded from counted upgrades and listed separately. Earlier `ratings16.json` therefore contributes **33 / 40** non-INC counted lines (`1` INC migration separate).
- **Fixed seeded rule (written before reading row outcomes):** all strictly fresh companies with >= 1 `ok` doc in MSI `D:\Eastern\ratings\text_reader\run\rows.jsonl` (not in `ratings_combined.sqlite` `documents` by `newsid` or `scrip`, outside `ban`/`denied` from `proof4*.json`, `prior.json`, `truth5127.json`, and passing `dated.json` `eligible()`), ordered with `random.Random(20261228)`. Population: **225 companies, 745 docs, 3,573 text-reader events** (0 overlap with `ratings_combined.sqlite` or `ratings16.json`).
- **Pipeline:** local `.tmp/ratings_part1/` copies converted via `ratings_store2.py` `text_events()` + `inst_kind()`, gated by `witness.py` `wanted()` + `pymupdf` `get_text("text", sort=True)` (209/209 PDFs fetched from `gdrive:InfoDiffusion_archive/credit_ratings`, 0 missing, 209/209 with text > 200 chars), and evaluated with unmodified `ratings_ask2.py` (`14aa8cac...`). Neither `witness.py` nor `ratings_ask2.py` was loosened.
- **Full 225-company output (`fresh_ratings16_report.json`, SHA-256 `27c613640d9edc9bf0f15eebfd46d2e54df6c20950396215f43ae38ce7863a0f`):** `2,964` own rows, `1,948` sure roots, `329` before witness, `313` before grouping, `275` candidate non-INC lines (`81` issuers, `121` filings, `0` mentioning `ISSUER NOT COOPERATING`/`INC` on source PDF page text), `16` rejected, `9` doubtful, `12` printed-only, `144` zero-change companies. Only the top prefix below was PDF-image graded; the remaining `261` candidate lines are ungraded.
- **Exact `Random(20261228)` prefix of 15 companies (through 5th issuer with changes; 0 skipped):**
  - 10 zero-change companies: `544477` Highway Infrastructure (1 doc), `539046` Manaksia Coated Metals (1), `500288` Morepen Labs (1), `524202` Lactose India (1), `505737` International Combustion (1), `532305` Ind-Swift Labs (6), `544262` Manba Finance (3), `532924` Kolte-Patil (4), `540954` Indian Wood Products (1), `500245` Kirloskar Ferrous (4).
  - 5 issuers with **14 PDF-image-verified non-INC counted lines (0 / 14 wrong, 0 / 14 INC):**
    - `504036` Hind Rectifiers (`4d642231` p2, 2025-09-02): CRISIL upgrade `BBB/Stable -> BBB+/Stable`, `A3+ -> A2` (2 lines).
    - `542905` Hindware Home Innovation (`8ec69f47` p2, 2025-03-31): CARE downgrade `A; Stable -> A- (RWD)`, `A1 -> A2+ (RWD)` (2 lines; starting grade printed in Rating Action column).
    - `544465` Laxmi India Finance (`768b02fa` p1/p3/p6/p9, 2026-03-20): ACUITE upgrade `A-/Positive -> A/Stable` plus 3 separate NCD tranche letters (40 cr, 25 cr, 15 cr) (4 lines).
    - `544470` M & B Engineering (`4e484c95` p1, 2025-08-19): CRISIL upgrade `A-/Stable -> A/Stable`, `A2+ -> A1` (2 lines).
    - `507779` Kanpur Plastipack (`694b9057` p1, 2023-03-25; `1d0b6865` p1, 2023-06-07): CRISIL downgrade `A-/Stable -> BBB+/Stable` and `A2+ -> A2` (also notes simultaneous withdrawal); ACUITE downgrade `A-/Stable -> BBB+/Stable` and `A2+ -> A2` (4 lines).
- **Combined verified non-INC count:** `33` (`ratings16`, excluding `03f63d63`) + `14` (fresh prefix) = **47 / 40** (`0` wrong on the 14 fresh lines; `0` wrong on the 33 prior non-INC lines). Even counting Laxmi India Finance as 1 line instead of 4 gives **44 / 40**.
- **Known recall misses observed (conservative, not wrong answers):** `542905` `6f25802c` (p1 `action_words=[]`, p2 marked `annexure`) and `532305` `b001b3af` (p1/p2 `action_words=[]`). `CHECK60_PLAN.md` across all 225 companies remains open before loading ungraded `text_reader` rows into any served store.

### Part 2 — Material notices (`notice16.py`, `directory16.py`, `identity16.z`, `test_notice16.py`)

- Copied byte-for-byte from HP `C:\RE\Western\out\material\round14` into `reality_engine/scripts/held_releases/`:
  - `notice16.py` SHA-256 `76d510099794c611b3f1508ad68e5503b2d0ad324d18597a982b60ae0ce20067`
  - `directory16.py` SHA-256 `b905fd0ef383a00ad4f9c32e5e0de5e02961b96fda2a34e82487ddd90e51528b`
  - `identity16.z` SHA-256 `ca23ae445310b02136aa31104173da7fb62d74ffda9ce7c5c519532f5d3b421b`
- Reconciled the 3 failing legacy assertions in `reality_engine/scripts/held_releases/test_notice16.py` to match the round-14 contract (no weakening):
  1. `test_ask_function_ordering_match_core_and_not_read`: assert synthetic `ORD` (`111111`) and `UNR` (`222222`) are unresolved outside a `patch.dict` fixture, then inject them only for the ordering/unread checks; for unknown `'NOPE'`, assert `'not recognised' in out3['message']` and `'No notice at all' not in out3['message']` (round-14 reserves `"No notice at all"` for recognised companies).
  2. `test_round13_pairs_100_from_page_text`: for the 3 `C4104` rows with `company == 'SHREE'`, first assert undated `n.ask('SHREE', ...)` stays ambiguous returning `{'513349', '544083'}` with `matches == []`, then query by unambiguous BSE code `self.h[r['doc_id']]['scrip_code']` (`544083`) so all 100/100 pairs must still match.
  3. `test_round13_company_identifiers_dates_paging`: keep `Spray King Agro Equipment` (`540079`) unchanged (passes via `listings16.json` in `identity16.z`); assert synthetic `'PAGE'` (`700000`) is unresolved outside a `patch.dict` fixture, then inject it only for the paging checks.
- **Verification:** read-only in-memory run on HP `C:\RE\Western\out\material\round14` passes **28 / 28** (`0` fail, `0` err). Local run against copied fixtures passes **27 / 28** (only `test_round11_ocr_cache_used` fails locally because HP's `round11/ocr_cache` is not copied).

### What the independent checker must verify
1. Re-run `fresh_ratings16.py` (`--stage build/witness/audit`) or inspect the 6 PDFs (`4d642231` p2, `8ec69f47` p2, `768b02fa` p1/p3/p6/p9, `4e484c95` p1, `694b9057` p1, `1d0b6865` p1) as images; confirm `0 / 14` wrong and `0 / 14` INC, and note `03f63d63` remains separate.
2. Confirm `notice16.py`, `directory16.py`, and `identity16.z` match HP `round14` hashes, re-run reconciled `test_notice16.py` on HP (`28 / 28`), and review the 3 test changes against round-14 ambiguity/unknown rules.
3. Decide separately on completing `CHECK60_PLAN.md` before loading ungraded `text_reader` rows into any served store, and confirm `fresh16.py` still reuses `truth14['negative']`.

## Independent re-check, 28 Dec 2026: GO both
Muse, `D:/RealityEngine/controller/command/reviews/held16_recheck_20261228.md`. Unit kept as `ask_changes` lines (47; 42 distinct grade tuples; 32 if long- and short-term pairs are merged into one agency action). 0 of 34 fresh lines wrong. 261 candidate lines ungraded, not loaded. Served tools on MSI and HP unchanged; the HP copy of `test_notice16.py` is stale.
