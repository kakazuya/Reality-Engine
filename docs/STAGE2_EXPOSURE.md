# Stage 2 filing exposure audit, 26 December 2026

**No price test.** A verified exposure means the reported share passed the checks below. It establishes neither repo linkage nor repricing, surprise, pass-through, real-time ingestion or an independently verified event. No outcomes, old seed edges, paid services or model calls used. Review remains with command.

## Results

Revision 5 supersedes the earlier samples. **72 of 100 previously verified borrower disclosures remain.** All 72 are in `verified_sample.csv` for independent regrading. The separate `r4_recheck.csv` records the verdict and excerpt for each of the prior 100, including the refusals. No earlier refusal became verified. All retained shares are unchanged. This is a script audit of familiar filings, with no independent accuracy estimate.

| Newly withheld | Reason | Examples |
|---:|---|---|
| 15 | Gross and net exposures conflict or swaps remain unresolved | NRB 62930 p119 and 62929 p139, Sterlite 82984 pp194/278 and 82982 p271. JK Paper 46884 p138 lacks net proof. Three cases mention interest-rate swaps in nearby currency notes. |
| 1 | Prior page limits the rate split to the last available information | Unitech 91222 pp260-261. The older refusals on p162 and 91223 pp454/553 remain. |
| 5 | Denominator or rate definition is qualified | Security deposits in 80330 p169 and 80331 pp174/224, leases excepted in 95845 p179, benchmark-linked loans treated as fixed in 33395 p203. |
| 6 | Pre-tax sensitivity conflicts with the stated split | 16317 pp113/156, 73740 pp81/115, 73737 p333 and 132297 p91. Two printed zeros have a nonzero sensitivity. |
| 1 | No text on the previous page | 96474 p127. |

**Coverage.** Replayed the frozen 250 debt candidates on 249 distinct pages of 202 PDF files. Re-streamed all 202 originals, checked their hashes and matched cited text after newline normalisation. Of 250 candidates, 74 passed before two repeat disclosures collapsed. Of 176 withheld, 60 lack aggregate proof, 54 lack headings, 13 have conflicting bases, 19 have qualified denominators or rate definitions, 15 have swap or net exposure issues, six have sensitivity conflicts, five have limited coverage, three lack publication corroboration and one lacks readable context. The holding-company limitation in 48289 p165 still fails. The separate standalone disclosure on p115 passes.

- The 72 debt disclosures cover 25 ISINs and 55 issuer-years. There are 42 consolidated and 30 standalone disclosures. FY19 through FY25 counts are 10, 11, 4, 0, 8, 19 and 20. The missing FY22 makes carried observations risky.
- Across all roles, 24 of 5,351 active master ISINs have verified coverage, including 23 with debt. Another 493 have a specific sector only and 4,834 have neither. Generic Other and General Diversified are unknown. Two historically verified ISINs fall outside the current universe. Never filter historical issuers on current membership.
- Frozen candidate draw (seed 26705). Of 60 debt rows, 18 pass, 13 lack headings, 14 lack aggregate evidence, two conflict on basis, six have qualified denominators, three conflict on sensitivity, two have limited coverage and two lack publication corroboration. For ten pages each of producers, users, importers and exporters, 19 have a nearby label and percentage and 21 do not. All 40 stay unverified.
- Of 43 candidate repo dates, the ten changes in 2021-25 have 12 prior verified exposure ISINs on each of six dates, then 19, 19, 19 and 21. This gives 150 issuer-dates before any staleness limit. **Zero fully verified pairs** because every event is unverified.
- 829 records comprise 767 annual report, 45 deck, 15 call and two results records. There are 74 verified and 755 unverified. Both verified producer shares come from the same reconciled filing. The denominator is gross segment revenue including intersegment business. Non-borrower records are unchanged.

Producer candidates for steel, aluminium, copper and zinc number 77, 20, 17 and 4. Cost users number 7, 2, 4 and 1. Only aluminium and copper have verified segment shares. Wider categories include cement, coal, cotton, sugar, rubber, nickel, gas and petroleum. All 19 user, 155 importer and 154 exporter records are unverified. Only two export percentages resolve to one named country (USA). Product labels alone cannot prove that a fabricator benefits from rising input prices. Candidate values are retained in evidence only.

## Contract and limits

`reality_engine/research/event_impact/exposure.py` reads held rows with connect_ro because the audit requires exact source IDs, filing dates, annual bases and dated identity intervals. The source copies are immutable inputs to replay. The unmodified corporate filing hash, ISIN and tier-one publication day must corroborate debt. Use the later timestamp on that day. A date alone means IST end of day. Historical known_at simulates availability. Source ts is the subsequent extraction timestamp. Do not use it as a historical signal. A mapping interval must include filing and event dates. No cross-ISIN or symbol inference. History endpoints are retrospective metadata. Current sector updates cannot be backfilled.

**Proof stays on the cited page.** Verify the PDF SHA-256 before extracting text. Scan up to 90 pages back for the nearest explicit financial statement heading. Record the page and wording. Refuse missing or conflicting headings. A pronoun cannot establish basis. Match the current year in aggregate rows, dated prose, fixed/variable splits or total-loan tables. Separate coupon and share columns and label loan denominators separately. Reject amount disagreements above 0.51 percentage points. A dash is unknown.

**Qualification checks can only withhold.** The original exclusion and trade-credit screen still covers the latest explicit interest-rate risk heading (or page top) through 120 characters beyond the match. The cited-page coverage screen still runs to the next credit, liquidity, currency, foreign exchange or commodity price risk heading, otherwise page end.

1. Store complete previous and following text with the PDF hash in `context-<doc_id>-<page>.jsonl`. Require matching context and readable neighbours where present. Extend a continuing section back to the previous page and forward to the next, bounded by risk headings. Screen partial scope, available-information caveats, exclusions, extra deposits and bespoke rate classifications across the section.
2. Compare the first net exposure amount and any accompanying percentage with the gross row. Fail closed on missing or conflicting net evidence, numeric swap adjustments or explicit post-swap wording. A matching net row can confirm an unchanged gross amount. A printed zero with an explicit statement of no variable debt and no swap contracts can pass. Search all three pages for explicit interest-rate swap references because derivatives can sit under currency risk. This can withhold a policy description even when no hedge was outstanding.
3. Where an aggregate total and an explicit basis-point increase with a pre-tax profit decrease parse, compare the reported impact with `total x share x basis_points / 10000` (share as a fraction). Allow 0.51 percentage points plus half the last printed impact unit. A conflict triggers review. A sensitivity calculation never supplies a missing share or replaces the printed share.

Only the adjacent pages and readable text layer are covered. Heading continuity, inferred years and later metadata need independent review. Amount-only debt and many layouts remain outside the pilot. Cost ratios require the same document, period, unit and basis. Withhold conflicting or overfull allocations. Revisions replace earlier vintages at query time. Never sum bases, denominators or years. All 73 verified allocation groups tested at or below 100%.

Call `event_edges(event, exposures, sectors)` with kind (or instrument), product or commodity, sector, direction up/down and known_at. Supply status separately. Only strictly earlier filings qualify. Repo increases have borrower sign −1. Commodity increases have producer +1 and user/importer −1. Import duty increases cost importers. Export demand increases favour exporters. These are hypotheses. Unsupported directions and sector-only signs remain null. A combined edge needs both statuses verified. Pass-through stays null. No automatic expiry or non-disclosure detection. A later unverified observation suppresses the older verified share for that basis. Freeze a maximum age before any study.

## Replay

Use the outer repository. Outputs live under `D:/RealityEngine/data/t267/exposure_r5/`. On this PC that path is a junction to `C:/Users/user1/RealityEngine/data/t267/exposure_r5/` because D: was below 20% free. Keep the target with the junction. Frozen candidate rows, mappings, cited text and page tops sit beside `edges.jsonl`, `coverage.jsonl`, `sample.csv` and `repo_support.jsonl`. The candidate draw has 100 rows. The separate `verified_sample.csv` draws up to 100 verified debt disclosures after repeat suppression, sorted by fact ID before sampling with seed 26707. Replaying needs no live stores.

```powershell
python -B -m reality_engine.research.event_impact.exposure --repo D:/RealityEngine/data/t267/stage1/repo.csv
python -B -m pytest -q reality_engine/tests/test_event_exposure.py
```

For a fresh collection set EXPOSURE_RUN to a new empty directory name under t267, AR_FACTS_DB to the canonical ar_facts.db path and add --collect. Requires the local Drive indexes, rclone and PyMuPDF. The narrow XML pilot uses symbols only for discovery. Missing manifest entries are skipped. A source not selected here may still be held. Tests in `reality_engine/tests/test_event_exposure.py` cover dates, roles, revisions, reconciliation, refusal and duplicate handling. The frozen-page test replays 18 actual pages when the revision 5 snapshot is installed.


## Independent check, 26 Dec 2026

GO for commit ada7e60ac: all 72 verified rows match their source pages, 0 wrong (D:/RealityEngine/controller/command/reviews/t267_stage2_check5.md). 8 of 10 sampled withheld rows were rightly withheld; 2 were over-cautious. No price data used; exposure alone proves no price effect.
