# BSE announcement event features, point in time (T-277, W3)

Code: `reality_engine/research/announcement_features.py`. Tests:
`reality_engine/tests/test_announcement_features.py` (79 passed).

```bash
PYTHONPATH=. python -m reality_engine.research.announcement_features \
  --snapshot <truth_*.duckdb> [--panel D:/RealityEngine/t260_v5/forward_panel.parquet] \
  [--out-dir D:/RealityEngine/w3/features]
```

One output parquet per snapshot, written once (refuses overwrite without
`--overwrite`), sorted by (`entity_id`, `date`), plus a coverage JSON and a
precision-sample CSV beside it. First run:
`D:/RealityEngine/w3/features/announcement_features_truth_2026-12-08.parquet`
(99,284 rows = every panel (entity, date), 95 signal dates 2019-01-31 to
2026-11-30), `..._coverage.json`, `..._precision_sample.csv` (judgements
filled by reading each headline; see Precision). The snapshot is opened
read-only; no live `reality_engine/data/*.db` store is touched. Tables are
read by name (`bse_ann`, `bse_code_isin`, `isin_entity`; `symbol_isin_history`
was checked during exploration but is not used for mapping — SCRIP_CD windows
are authoritative and symbol-alone resolution is never used), so the same code
re-runs on the W1-rebuilt snapshot. Output rows carry `date` = signal date and
no `known_at` column, so the factor-loop PIT join uses `date` (a 10:00 UTC
`known_at` would miss the same-day midnight signal date in its `merge_asof`;
features are already computed at the 10:00 UTC cutoff — the T-276 pattern).

## What is in bse_ann (exploration, truth_2026-12-08)

1,982,423 rows, 2020-01-01 to 2026-11-16 (`known_at_utc`); 5,179 distinct
SCRIP_CD. `HEADLINE` is often generic ("As attached", "Please refer enclosed
file": thousands of rows) while `NEWSSUB` carries the subject; the classifier
therefore reads cleaned NEWSSUB + HEADLINE.

CATEGORYNAME (top): Company Update 1,045,437; Board Meeting 212,545; Others
175,170; Insider Trading / SAST 173,174; AGM/EGM 146,869; Result 145,315;
Corp. Action 43,094 (+82xx variants). SUBCATNAME is a legacy coarse list
(General, Financial Results 145,149, Newspaper Publication 142,223, Board
Meeting 128,829, Credit Rating 12,777, Dividend 12,409, Acquisition 10,931,
Award of Order / Receipt of Order 8,245, Resignation of Director 8,315,
Buy back 457); fund raises have no usable SUBCATNAME and live in
NEWSSUB/HEADLINE text.

40 most common subjects (NEWSSUB, Regulation-30 prefix stripped, top of
~200 subjects by count): Newspaper Publication 138,083; Closure of Trading
Window 104,092; Reg. 39(3) loss of certificate 100,394; Reg. 74(5) certificate
96,785; Analyst/Investor Meet intimation 79,958; Press Release / Media Release
45,225; Reg. 29(2) SAST disclosure 42,614; AGM outcome 28,340; Analyst meet
outcome 25,718; Investor Presentation 25,567; Scrutinizer's Report 33,640
(two spellings); NAV declaration (mutual fund) 34,936; Change in Management
23,343; Reg. 24(A) secretarial compliance 22,575; Annual Report 30,068; Change
in Directorate 19,868; Earnings Call Transcript 16,535; Allotment of ESOP/ESPS
13,404; Credit Rating 12,468; Board Meeting Outcome 11,979; Large Corporate
format 9,716; Postal Ballot notice 9,647; AGM voting results 8,669;
Resignation of Director 8,157; **Award_of_Order_Receipt_of_Order
8,201 exact-substring rows** (prefix-stripped rollup 8,029; `SUBCATNAME`
8,245 -- exact counts in Coverage);
Reg. 29(1) SAST 7,806; **Acquisition 7,424**; Reg. 31(1) SAST 7,236;
Allotment 7,227; Appointment of Company Secretary 6,869; Resignation of
Company Secretary 6,612; Board approves Dividend 6,276; Meeting Updates
5,971; Appointment of Statutory Auditor 5,000; BRSR 4,929; Postal Ballot
outcome 4,726; Integrated Filing 4,429. Headline templates worth noting:
"wins orders worth INR … crores", "has received an order worth Rs …",
board-meeting intimations "scheduled on DD/MM/YYYY … to consider … financial
results / fund raising / dividend", quarterly default-disclosure templates,
and SAST boilerplate ("The Exchange has received the disclosure under
Regulation 29…") that must not read as the company acquiring.

## Classifier (announcement_features_v1, rules only)

One primary class per announcement by fixed precedence, on cleaned lowered
NEWSSUB+HEADLINE: adverse_fraud / adverse_default (fraud, wilful defaulter;
payment/loan default, insolvency/CIRP, NPA) > adverse_auditor_resign
(resignation of any auditor) > adverse_kmp_resign (director, company
secretary/compliance officer, CFO, KMP, MD resignations) > adverse_regulatory
(SEBI/BSE/NSE/exchange penalty, fine, show-cause, debar, ED investigation —
narrow; generic "SEBI Regulations" mentions never match) > results_meeting (board
meeting + results consideration) > fundraise > order_win > capex >
acquisition > buyback > dividend > credit_rating > other.

- **Order win**: award/receipt of order (incl. the NEWSSUB subject),
  wins/bags/secures/receives … order(s)/contract(s) (incl. "received large
  orders", "contract win"), work order, letter of intent/award/LOA, orders
  worth, contract awarded/valued, order inflow/booking, signed
  supply/service contract. "In order to" and court/NCLT/tribunal "order
  dated" lines are stripped/excluded; regulatory, judicial and tax orders
  with an authority word near "order" (SEBI, SAT, court, tribunal, Lok
  Adalat, arbitration, adjudication, ED, appellate authority, commissioner,
  bare GST / income-tax / tax-officer forms, customs, central excise — either
  direction) are excluded unless a commercial cue (work/purchase order,
  supply, contract, LOA/letter) is present; amendment agreements without a
  new order are excluded. "Securities Contract Regulations" is a statute
  name, not a contract. Round 4 added a document-level exclusion for
  tax-authority / tribunal tokens that sit beyond the 60-char window in
  real headlines (CGST/SGST/IGST/UGST/UPGST/TNGST/MGST forms and orders,
  `DRC-<n>` notices, commercial-taxes departments, service tax, income-tax
  assessments/`assessment order|year`, ITAT/tribunal orders, arbitration/
  arbitral awards, goods-and-services-tax orders; bare `GST` only with tax
  context nearby, so an "inclusive of GST" order price survives, plus a
  tight 30-char bare-GST/order proximity for "GST order received"). The
  document-level rule yields only to a strong commercial cue (work/purchase
  order, supply contract/order, contract won/awarded/worth, LOA/letter of
  award, bagged/won order wording). Round-4 precision guards in the same
  branch: CESTAT, municipal-tax and excise-and-taxation settlements,
  compounding orders, NCLT and central/state-tax demand-and-penalty orders
  join the document-level tokens; order-book value/position disclosures
  without a new-order cue, litigation-suit and bid-submission updates,
  L1/lowest-bidder declarations and patent grants carried only by the
  Award_of_Order subject are suppressed (strong commercial or win/receipt
  cues rescue); annexure-only/generic headlines ("please find enclosed
  announcement", "as per enclosed file", "announcement under regulation
  30" alone, boilerplate-restating headlines) with no order cue in
  headline or informative subject are suppressed; scheme-of-
  arrangement/amalgamation orders join the document-level tokens, and
  withdrawals of LOI acceptances/orders are suppressed outright.
  Round-5 order guards: the full authority name "Securities and Exchange
  Board of India" joins the proximity authority list; trade-and-taxes
  department orders and "drop proceedings" orders join the document-level
  tokens; penalty-levy/imposed-fine intimations carried only by the
  Award_of_Order subject are suppressed (strong commercial cues rescue);
  non-binding acquisition LOIs ("LOI to acquire", "letter of intent to
  acquire") are suppressed as order wins and fall through to acquisition;
  L1 declarations without the word "bidder" ("declared as L1") are
  suppressed unless the award itself is also announced.
  Round 6 (structural, checker round 5 was 24/30 order_win): an order_win
  now also needs a POSITIVE commercial cue -- a stated value figure
  (Rs/INR/USD or a crore/lakh/million/billion number), an explicit form
  (purchase/work/supply/sales order incl. hyphenated "Work-Order", letter
  of award/acceptance/LOA, LOA/LOI for
  supply/work/EPC/project/development/scheme/capacity/construction/
  maintenance, contract awarded/received/bagged/secured, order
  inflow/book/booking, supply/executing/construction/EPC/services/
  maintenance wording tied to an order/contract, or an MW/MWDC/MWp
  quantity tied to an order), a soft cue (active win verbs
  bags/wins/secures/awards an order on subject-stripped text,
  press-release order announcements, entered/enters/entering-into/signed
  contracts for a named party, receipt of an order/contract/LOI/LOA from
  a named non-authority counterparty, a binding (non-"non-binding") LOI,
  or a new-order phrase), or the Award_of_Order subject together with an
  informative headline (non-enclosure headline carrying order/contract/
  award/receipt/agreement/selection content -- preamble-only,
  "As per letter attached" and bare-enclosure headlines do not qualify).
  Soft cues count generally but do not rescue a regulator order.
  Round 7 shared non-event guard (`_shared_nonevent`, applied to
  order_win, fundraise and capex alike): a row matching any family is
  not an event of that class unless it also carries a fresh-action cue
  (company-voice announcement of a new order/raise/capex, assessed
  outside quoted news references and URL slugs) AND no cancellation
  word. Families: cancellation/withdrawal/termination/annulment/
  revocation (`cancell\w+|withdraw\w*|terminat\w+|annul\w*|revok\w*` --
  these block the rescue outright); penalty order / show cause /
  interim order / demand notice / adjudication; clarification
  on/sought/regarding news, rumour or price movement (`news item`,
  `media report`, `price movement`, `spurt in volume`, rumour-
  verification forms -- these rescue only on a company-voice noun-form
  cue such as "work order received" or "receipt of letter of award",
  never on the quoted news title); shareholding pattern; committee/
  board meeting intimations or cancellations with no outcome (an
  intimation stating a proposal to consider -- fund raising, capex,
  issuance of shares/debentures, a rights/preferential committee
  meeting, a "for raising funds" committee meeting -- is kept); and L1
  declarations ("declared as L1/L-1/li", `emerged as L1`, `lowest
  bidder`), each unit-tested with a real `bse_ann` row. The GST price
  phrases "(with GST)", "(excluding GST)", "incl GST", "plus GST" are
  stripped before the tax-order proximity tests, so order values
  quoted inclusive/exclusive of GST still classify (round-7 lost-wins
  audit); the Competition Commission joins the authority list.
  Round 8 order_win changes: a "Letter of Acceptance (LOA) for ..."
  subject rescues the L1/lowest-bidder guard (da328587, Sadbhav metro
  LOA -- the LOA itself is the award, the lowest-bidder reference is to
  the earlier declaration it follows); a work order/contract/order that
  is "yet to be received" is not a win (7ccf732e, lowest-bidder press
  release -- blocks the fresh-cue rescue outright); and an Award-subject
  headline "Details of order ... is attached" with no other commercial
  cue no longer makes the award cue positive (87b98757 -- a value or
  explicit cue elsewhere in the text still counts). The round-8
  meeting-keep broadening (fundraise bullet below) also applies here.
  Regulator/authority orders (Drug Control, Excise, ROC/RD/MCA, Registrar
  of Companies, RBI/reserve bank, statutory authority, proceedings,
  registered office, director-appointment orders; SEBI/NCLT/court/
  tribunal/GST/tax tokens via the authority/tax-doc guards above) are not
  wins unless a value or explicit commercial cue is present, and Drug
  Control/Excise orders specifically need a stated value figure. The
  document-level tax-token rescue is narrowed (work/purchase/supply
  order, won/worth contract or bagged/bags order only -- a bare LOI or a
  bare Rs penalty figure no longer rescues, which closes a CBIC/customs
  LOI and income-tax demand leaks); the acquisition-LOI proximity window
  widens to 160 chars (a parenthetical counterparty description pushed
  "to acquire" past 80); L1 patterns accept "L-1"; exporter-prize awards
  ("top exporter") under the Award subject are suppressed. All earlier
  exclusions remain as a second guard, and the final return requires the
  positive cue plus no exclusion flag set.
- **Fund raise** by type (instrument beats route): `qip` (QIP, qualified
  institutional placement/buyers), `rights` (rights/right issue), `ncd`
  (non-convertible debentures/NCD issue or allotment), `warrants` (warrant
  issue/allotment/conversion), `preferential` (preferential
  allotment/issue/offer, "allotted on preferential basis"/"on a preferential
  basis"), `fpo`, else `other` (fund raising / raising of funds, incl.
  board-meeting intimations to consider raising). Excluded: ESOP/ESPS and
  scheme allotments, Reg-57 interest/principal certificates and NCD
  interest/principal payment-date intimations, "no outstanding NCD"
  compliance lines, credit-rating actions on existing debentures,
  redemptions, explicit no-raise replies ("not planning to raise funds"), anything
  carrying deviation/utilisation words (incl.
  "statement on deviation or variation of funds", the slash variant
  "utilisation/ deviation", nil-deviation, utilisation certificates),
  monitoring agency reports, large-corporate applicability templates (all
  spellings incl. "Non - Applicability", "Not A Large Corporate"), and
  withdrawn issues. Round 4 widened the compliance exclusions: monitoring-
  agency wording both ways ("report of the monitoring agency",
  "monitoring agency's report/statement", appointment/termination/
  resignation of the agency — an allotment-of-shares reference inside the
  report no longer rescues it); large-corporate confirmations under the
  SEBI DDHS circular 2018/144 (initial/annual disclosure, identified /
  not-being / does-not-fall-under-the-category phrasings) unless a
  concrete raise cue (QIP/rights/preferential/warrants/allotment/issue of
  shares or debentures) is present; and NCD servicing in full — Reg-57
  certificates/intimations in all spellings, interest/premium/coupon
  payment and record-date notices, interest-rate revisions, payment-term
  rescheduling and term modification, refinancing/takeover of existing
  debt, pre-payment (hyphenated too), repayment and redemption. Historical
  "issued on private placement" / "allotment of ..." mentions no longer
  rescue servicing rows; only an allotment announcement voice (partly-paid
  balance-payment allotments, allotment with record dates, allotment of
  NCDs and record date for first interest) rescues the hard servicing
  triggers, and only a fresh-issue cue (allotment/issue of NEW debentures,
  refinance by a new issue) rescues redemption/repayment rows.
  Round-5 fundraise guards: the large-corporate template pattern also
  covers singular "large entity" (Non-Applicability, Annual/Initial
  Disclosure/Confirmation, "not falling under category of large entity"),
  and DDHS-circular templates whose large-entity phrase is elided in the
  truncated headline are excluded when a DDHS/2018/144 reference and a
  template cue appear with no concrete instrument cue; NCD servicing now
  also covers Reg-52(4)/(5), Reg-54, Reg-61(4) and Reg-7(3)
  debenture-trustee/compliance/asset-cover certificates for existing
  NCDs, the May-19-2022 security-cover circular annexure intimations,
  reporting-of-data/information for existing privately placed NCDs,
  coupon-rate change/modification on existing NCDs, and NCD repurchase
  (allotment-voice/fresh-issue rescues as above); outbound investment by
  subscription to a subsidiary/associate/JV rights issue is excluded
  (the company is spending, not raising), while the company's own
  rights-issue rows (subscription-period, basis-of-allotment, letter of
  offer, promoter subscription in its own issue) survive.
  Round 6 fundraise guards: NCD repurchase accepts the hyphenated forms
  "re-purchase/re-purchas..." as well as "repurchase" (a fund-raising
  committee meeting for re-purchase of debentures leaked); the outbound
  subsidiary guard also covers "participating" and "infusion" wording
  and subject-level co-occurrence (a subsidiary/associate/JV token, a
  rights-issue token and an invest/subscribe/participate/infusion token
  anywhere in NEWSSUB+HEADLINE, unless the text states the rights issue
  is of the listed company itself -- "rights issue by the company" is
  NOT an own-issue rescue, it is the subscription wording in the
  Satchmo Foods outbound row); deviation guard also covers
  "derivation" (the Reg-32 mis-spelling), "statement of
  derivation/variation" and non-applicability of such a statement (the
  three checker rows listing past raise routes under a derivation
  heading).
  Round 7 fundraise guards: the Regulation-32 exclusion is now total
  -- hard cues (deviation/derivation/utilisation wording, "fully
  utilised", utilisation-of-proceeds, variation in the objects/terms
  of an existing issue) never announce a new raise, and soft cues
  (the `reg(?:ulation)?\.?\s*32(?!\d)` reference itself, "not raised
  any money/funds" nil returns, statements/declarations of the
  proceeds of a past issue) yield only to a same-text NEW raise in the
  strict sense (issue opening/pricing, a proposal to issue/raise, or
  board approval of the new issue -- a historical "allotment of ..."
  mention inside a deviation statement does not rescue it). The
  round-7 shared non-event guard (above) also applies: cancellations,
  withdrawals, terminations, penalty/demand/adjudication rows,
  clarifications, shareholding patterns and no-outcome meeting
  intimations are not fund raises. Checker round 6 found 47/6,129
  Regulation-32 rows and 8/9,252 deviation-word rows in fundraise;
  both buckets are now 0 (denominators recounted in Coverage).
  Round 8 fundraise changes (checker round 7 recall fix): the meeting
  guard now keeps a board-meeting intimation whose subject names the
  raise -- `board meeting intimation for` within 250 chars of a raise
  term (fund raising, raising of funds, raise funds, rights issue,
  warrants, preferential, QIP, debentures/NCDs, FPO, issue of ...; the
  postponement/cancellation check still runs first), a committee named
  for the raise (fund-raising/rights-issue/preferential-issue/QIP
  committee, debenture ... committee), a `committee meeting for
  raising/issuance/allotment/...` purpose phrase, and a raise term
  within 200 chars of a board/committee meeting (either order);
  `proposals? (for|of) (fund|raising|...)` keeps "proposal of fund
  raising" subjects, and the fundraise fresh-action cue also accepts a
  raise term before the consider/approve verb within 200 chars. Two
  precision guards from the round-7 blind sample: a preferential issue
  "for consideration other than cash" (share swap, f5d0906b) is not a
  cash raise, and settlement of debentures under an approved
  resolution plan (468a47a5) is not a raise. The round-7 Bajaj Finance
  preferential-committee assertion is superseded by the subject rule
  (its subject names the preferential issue) and now expects
  fundraise/preferential.
- **Capex**: capex/capital expenditure approval, capacity
  expansion/addition/augmentation, expansion/doubling of capacity, new/
  setting-up/inaugurated plant/factory/unit/facility, greenfield/brownfield,
  commissioning of plant/capacity/unit/facility, commencement of
  (commercial) production/operations at a plant/facility/unit. Excluded:
  margin/portfolio
  expansion, bare "manufacturing plant" mentions (e.g. a fire at a plant),
  surrender/cancellation of capex projects, and re-commencements/restarts
  of existing facilities (post-lockdown or post-strike resumption without
  a new plant/capacity cue); the commencement patterns require a
  word-boundary `unit` so "Unity Small Finance Bank" is not a plant.
  Round 5: commissioning patterns use `\bcommission…` so
  "decommissioning" never matches, and decommissioning announcements
  (with no separate `\bcommission…` cue) are excluded; Reg-32
  statement-of-deviation/variation submissions are excluded (as in
  fundraise); the set-up/new/commission/inauguration patterns also
  require a word-boundary `unit` ("United Kingdom" is not a unit);
  a bare capex mention that is only a conference name ("India Capex
  Conference", analyst-meet participation) is excluded unless a
  concrete capex cue is present; "Greenfield/Brownfield" inside a
  company name ending in Limited/Private Limited is not a project
  cue unless another capex pattern is present.
  Round 6 capex guards: "resum... operations" (resumption of partial
  operations at an existing plant, no new-plant/new-capacity cue) is not
  capex; commissioning patterns now require commissioning/commissioned,
  so "Assistant Commissioner of State Tax Unit-103" no longer trips the
  commissioning-of-unit pattern; a government initiative to double
  (national) capacity ("Double India's Covid-19 Testing Capacity") is
  not the company's capex without a new-plant/capacity cue; and
  "Greenfield" as an investor firm's name ("meeting with Greenfield
  Advisory") in an analyst/investor-meet intimation is not a project.
  Round 7: "restart... plant" (a restarted existing plant) joins the
  resumption exclusion, and the shared non-event guard above applies
  (clarifications of news items are the dominant capex false positive:
  the quoted news title is stripped before the fresh-capex cue is
  assessed).
- **Acquisition**: acquires/stake acquired, majority stake, merger,
  amalgamation, takeover — SAST boilerplate ("Exchange has received the
  disclosure under Regulation 29…") and scheme "cost of acquisition" lines
  excluded. **Buyback**: buy-back (incl. daily buyback reports).
  **Dividend**: dividend. **Credit rating**: credit/issuer rating
  affirmed/revised/assigned/upgraded/downgraded; ESG-only ratings excluded.
- **Results meeting**: board-meeting context + results consideration.
  The announced meeting date is parsed from the text (DD/MM/YYYY,
  DD-MM-YYYY, "12 February 2020", "February 12, 2020", DD-Mon-YYYY;
  the date nearest a scheduled/held phrase wins).

### Amounts (parse_amount_inr)

First stated amount in NEWSSUB+HEADLINE, in priority order: an amount tied
to worth/valued/aggregate/order-value/capex context with a unit; then an
Rs/INR amount with a crore/lakh/million/billion unit (also `cr`, `crs`,
`cr.`, `lac(s)`, `Mn`); then any `<number> <unit>`; then a bare Rs/INR figure
at or above Rs 1 lakh (Indian comma formatting, spaces after commas, and
decimals handled: "Rs. 1,35,00,000", "Rs 24, 19, 000", "Rs 450.5 crore",
"Rs 1,200 million"). Guards: a number already at or above Rs 1 crore that is
followed by a unit word is taken as rupees as-is, not multiplied again
("Rs 7,50,00,00,000 crores" parses to 7.5e9, not 7.5e16); bare unit-less
figures below Rs 1 lakh are rejected as truncated-unit/face-value artefacts
(before the `Mn` unit existed, 82 of 2,444 order amounts parsed under
Rs 1,000 this way); malformed digit groups ("28,00,0000 crores") are
unparseable, never re-read as a sub-token worth 0; per-share/face-value
figures ("Rs 10 each",
"Rs 5/- per share") are skipped; foreign-currency amounts ($/USD/EUR/GBP in
the 15 characters before the number) are not converted — a dual-stated
"USD 14.01 million i.e. Rs 99.94 crore" parses the rupee figure. Word
numbers and attachment-only amounts do not parse (event still counted,
amount NaN). Parsed amounts above Rs 5 lakh crore (5e12) are flagged
`amount_suspect` and excluded from value features (the event still counts;
counted per class in the coverage JSON). The no-multiply guard means no
amount is suspect in the truth_2026-12-08 run (`amount_suspect_rows: 0`);
before the fixes, 3 fundraise amounts exceeded Rs 1e14 and the worst raw
ratio was 368,937x — now 12.5x. Parsed amounts are stored on
order/fundraise/capex/acquisition/buyback events only.

## Point in time, dedupe, company resolution

- **Cutoff**: `known_at_utc` (earliest source time in the snapshot).
  Counts at signal date D only if `known_at_utc <= D + 10:00 UTC`
  (= 15:30 IST on D); a 16:00 IST announcement is excluded at D and included
  at the next signal date (unit-tested at the boundary; exactly 15:30 IST
  counts the same day). Windows are trailing 3/6 calendar months ending at
  the cutoff, start-exclusive.
- **Dedupe**: by NEWSID, then by (entity, normalised headline, IST day);
  a real published time always beats a fallback row, earliest published
  time wins. NEWSID is unique in this snapshot; 75,882 duplicate rows
  removed by the headline/day/company key.
- **Fallback rows**: `known_at_precision != 'second'` or `known_at_utc`
  NULL — 7 rows, all precision `unknown` with no usable published time,
  flagged in coverage (`fallback_no_published_time`, NEWSIDs listed, year
  bucket `unknown` — no year is derivable from a missing known_at) and
  excluded from features. There is no month-shard time in bse_ann: every
  other row carries a second-precision dissemination time.
- **ISIN resolution**: SCRIP_CD → ISIN via `bse_code_isin` windows ASOF the
  announcement's IST day (greatest first_date on or before it), falling back
  to the scrip's earliest window before all windows, then `isin_entity` to
  entity_id. This mirrors the snapshot builder's own `px_bse` mapping
  (`build_truth_snapshot.py`): the `observed` windows only begin 2024-07-01
  (udiff daily era) and `bse_listing` windows begin 2019-01-01, so strict
  containment would drop 1,223,157 rows in total — 1,049,519 of 1,057,514
  pre-2024 rows (99.2%) plus 173,638 post-2024 rows (checker recomputation;
  the first build did exactly that and was rebuilt). ASOF + earliest
  fallback keeps ISIN changes (splits/face-value changes open new windows,
  e.g. scrip 532626: INE063E01046 → …01053 on 2024-10-16 → …01061 on
  2026-07-21) landing on the ISIN the code denoted that day. Dropped rows
  split as: 20,866 unresolved rows (70 scrips with no window at all, 1.05%
  of volume, 0 of the 2,307 panel companies) plus 28,369 rows resolved to
  an ISIN with no `isin_entity` row (35 ISINs) — 49,235 in total, counted in
  coverage. Symbol is never used.

## Features (per panel entity-month, all strictly known at the cutoff)

Counts/values: `order_win_n_{3,6}m`, `order_value_inr_{3,6}m` (sum of parsed
amounts; unparsed amounts contribute 0 to the sum and are counted in
`order_value_known_n_{3,6}m`), `order_value_to_mcap_{3,6}m`,
`days_since_last_order_win` (calendar days to the last order win at the
cutoff, NaN if none ever). Fund raises: `fundraise_any_{3,6}m`,
`fundraise_{qip,preferential,rights,ncd,warrants}_{3,6}m`,
`fundraise_other_6m`, `fundraise_value_inr_6m`,
`fundraise_value_to_mcap_6m`. Capex: `capex_flag_6m`, `capex_n_6m`.
Extras beyond the brief list (same 6m pattern): `acquisition_flag_6m`,
`buyback_flag_6m`, `dividend_flag_6m`, `credit_rating_flag_6m`.
Results dates: `results_meeting_within_15d` (next announced results board
meeting with meeting_date in [D, D+15 days], announced by the cutoff) and
`days_to_next_results_meeting`. Adverse (6m booleans): `adverse_default_6m`,
`adverse_fraud_6m`, `adverse_auditor_resign_6m`, `adverse_kmp_resign_6m`,
`adverse_regulatory_6m`, `adverse_any_6m`.

Every `*_to_mcap*` ratio also has a `<feature>_clip` companion winsorised to
[-1, 1]; raw columns are kept (`order_value_to_mcap_{3,6}m`,
`fundraise_value_to_mcap_6m` + clips). **Ratios are 0.0 (value/mcap) when
no qualifying event falls in the window and market cap is known, and NaN
(never 0.0) only when panel market cap is missing or non-positive;
counts and flags stay 0/False either way.** Panel market cap is missing on
15.25% of rows (15,146 / 99,284), which is exactly the NaN share of the
ratio columns in this run. Worst raw ratios: `order_value_to_mcap_6m`
12.5x, `fundraise_value_to_mcap_6m` 18.3x (clips cap both at 1.0). The
warnings are in
the coverage JSON (`warnings`) and the parquet metadata
(`announcement_features_warnings` / `warnings`).

## Coverage (truth_2026-12-08 run, classifier v1)

1,982,423 rows loaded; 7 fallback rows excluded; 20,866 unresolved rows
(70 scrips); 28,369 rows resolved to ISINs without an entity (35 ISINs);
1,933,181 events before dedupe → 1,857,299 after (5,073 companies with any
event). Series: 2020-01-01 to 2026-11-16 —
continuous to the bse_ann end; the panel runs to 2026-11-30, so the last
month-end sees events only to 2026-11-16.

| Class | Events | Companies | With parsed amount |
|---|---|---|---|
| order_win | 8,332 | 1,012 | 2,332 |
| fundraise (rights 4,926; warrants 3,502; preferential 3,427; ncd 3,320; other 2,798; qip 864; fpo 39) | 18,876 | 2,079 | 1,110 |
| capex | 2,191 | 823 | 81 |
| acquisition | 29,539 | 3,082 | 323 |
| buyback | 6,339 | 239 | 41 |
| dividend | 33,148 | 2,221 | — |
| credit_rating | 12,975 | 1,855 | — |
| results_meeting | 107,705 | 4,835 | — |
| adverse_default / fraud / auditor_resign / kmp_resign / regulatory | 5,032 / 163 / 2,897 / 23,086 / 1,558 | 386 / 80 / 1,489 / 4,035 / 694 | — |
| other | 1,605,458 | 5,057 | — |

The class counts above sum to 1,857,299 deduped events.

Amount-suspect rows (> Rs 5 lakh crore): 0 in every class this run (the
no-multiply guard stops inflated parses at source; the flag and exclusion
are unit-tested).

By year (order_win / fundraise / capex): 2020: 402 / 1,054 / 106; 2021: 528 /
1,346 / 196; 2022: 602 / 1,631 / 248; 2023: 987 / 2,353 / 291; 2024: 1,438 /
4,145 / 360; 2025: 2,024 / 4,456 / 443; 2026 (to 16 Nov): 2,351 / 3,891 / 547.
Round 8 vs round 7 (deduped): order_win 8,335 → 8,332 (−3: LOA-for rescue
da328587 in, yet-to-be-received 7ccf732e and details-attached 87b98757
and like rows out), fundraise 18,287 → 18,876 (+589: rights +207,
warrants +34, preferential +30, ncd +75, other +234, qip +6, fpo +3 --
raise-naming board/committee meeting intimations restored), capex
2,191 unchanged; acquisition −3, dividend −3, other −580. Vs the
round-6 freeze: order_win 8,388 → 8,332, fundraise 19,113 → 18,876,
capex 2,218 → 2,191 (raw lost vs round 6: fundraise 245 rows -- 239 to
other, 6 to acquisition -- with 0 raw rows gained; order_win 70 lost /
14 gained; capex 27 lost). On raw `bse_ann` rows (before dedupe;
8,576 / 19,895 / 2,271 classified at round 6, 8,520 / 19,650 / 2,244
now), recounting every leak bucket with independent audit patterns over
all 1,982,423 rows (denominators = raw rows whose cleaned lowered
NEWSSUB+HEADLINE matches the audit pattern; numerator = those rows the
current code classifies into the target class; patterns written exactly
as run):

- tax-document tokens `\b[a-z]{1,2}gst\b|commercial tax|service tax|
  drc[-\s]?\d|arbitrat\w+|income tax|customs|central excise|goods and
  services tax|\bnclt\b|\bitat\b|\btribunal\b|\bcestat\b|form gst|
  assessment (order|year)` in order_win 0 (of 7,064); the prefixed
  state-GST subset `\b[a-z]{1,2}gst\b` alone 0 (of 476) -- this exact
  pattern is the reproducible denominator behind the earlier CGST
  bucket (round 6 printed 5,819 under a wider pattern that also
  matched bare `gst` and is superseded here).
- trade-and-taxes/drop-proceedings `trade\s*(?:&|and)\s*taxes|
  drop\s+proceedings` in order_win 0 (of 4); levy of penalty
  `levy\s+of\s+penalt\w+` 0 (of 20); acquisition LOI 160-char proximity
  0 (of 29); Drug-Control/Excise/ROC/RD/MCA/proceeding/registered-
  office proximity (authority word within 60 chars of "order", either
  direction) in order_win 1 (of 514 -- the one row is the Bihar Excise
  digitisation work order with a stated Rs 3.77 crore value, the
  value rescue; no-value Drug/Excise orders are 0).
- Round-7 shared families in order_win: cancellation words
  `\bcancell\w+|\bwithdraw\w*|\bterminat\w+|\bannul\w+|\brevok\w*` 0
  (of 4,164); penalty/show-cause/interim/demand-notice/adjudication
  `penalty\s+orders?\b|show\s+cause|interim\s+order|demand\s+notice|
  adjudicat\w+` 0 (of 1,128); clarification family 3 (of 23,092 -- the
  three are company-voice confirmations of an LOA/work order in the
  announcement's own text, the guard's rescue); L1 declarations 14
  (of 444 -- 13 are the Dilip Buildcon/Sterling "declared/emerged as
  L-1 bidder ... order worth Rs ... crore" house style, where the
  subject and headline affirm the order value and the fresh-action cue
  rescues them, plus 1 round-8 LOA-for row (da328587, Sadbhav metro
  LOA) rescued by the letter-of-acceptance subject rule; the
  lowest-bidder press release whose work order is yet to be received
  (7ccf732e) is now dropped, so it is no longer in the residue; strict
  judging of the blind-180 below treats declaration-only shapes as
  errors, see Precision). Round-8 order buckets: "yet to be received"
  `yet\s+to\s+be\s+(?:receiv\w*|award\w*)` in order_win 0 (of 1);
  "details of order ... attached" `details\s+of\s+orders?\b.{0,120}
  \b(?:attached|enclosed)\b` in order_win 0 (of 11).
  Cancellation-family and penalty-family buckets in fundraise and
  capex are likewise 0 (of 4,164 and 1,128 respectively); clarification
  family in capex 1 (of 23,092 -- a board capital-expenditure approval
  confirmed by the company behind a clarification subject). The four
  surviving clarification rows (3 order_win, 1 capex) are repeats of
  earlier announcements, not new events on their announcement date:
  a clarification to a BSE query about an LOA received 16 Jan 2024, a
  continuation of the 26 Aug 2022 capex-approval announcement, and two
  clarifications restating work-order-receipt intimations (one naming
  Larsen & Toubro as counterparty) -- each kept only because its own
  text restates the noun-form fresh cue.
- Fundraise: large corporate/entity 0 (of 19,786); monitoring agency
  0 (of 4,745); Reg-52(4)/(5)/54/61(4)/7(3) references 0 (of 21,366);
  coupon-rate change/modification 0 (of 30); NCD repurchase incl.
  hyphenated re-purchase (debenture context within 80 chars) 0 (of 15);
  deviation/derivation/variation statement incl. non-applicability
  forms 0 (of 8,878); `reg(?:ulation)?\.?\s*32(?!\d)` 0 (of 6,482);
  `not\s+raised\s+(?:any\s+)?(?:money|funds?)\b` 0 (of 88); `fully
 \s+utili[sz]\w*` 0 (of 15); `utili[sz]ation\s+of\s+(?:issue\s+)?
  proceeds` 0 (of 804); deviation word `\bdeviat\w+` 0 (of 9,092);
  variation word `\bvariation\b` 0 (of 7,928); shareholding pattern
  1 (of 32,834 -- one row encloses the post-allotment pattern of a
  completed preferential allotment, which the informative subject
  carries); outbound subsidiary-rights co-occurrence (subsidiary/
  associate/JV token + rights issue + invest/subscribe/participate/
  infusion anywhere in the text) 0 (of 128); round-8 guards:
  `consideration\s+other\s+than\s+cash` 0 (of 67 -- 58 other, 8
  acquisition, 1 results_meeting); NCD settlement under a resolution
  plan `settlement.{0,200}resolution\s+plan|resolution\s+plan.{0,200}
  settlement` 0 (of 2).
- Capex: decommissioning 0 (of 4); `reg(?:ulation)?\.?\s*32(?!\d)`
  0 (of 6,482); resumption-of-operations 0 (of 628).

Award-subject denominator (for reproducibility): the subject count is
recounted three ways on `truth_2026-12-08.bse_ann` -- `SUBCATNAME =
'Award of Order / Receipt of Order'` 8,245 rows; `lower(NEWSSUB) LIKE
'%award_of_order_receipt_of_order%'` 8,201 rows (DuckDB `LIKE`, where
`_` is a single-character wildcard, so this also matches the 3
space-spelled rows); the exact-space spelling
`lower(NEWSSUB) LIKE '%award of order receipt of order%'` 3 rows. The
round-6 table's 8,029 was the NEWSSUB Reg-30-prefix-stripped top-30
subject rollup (rows whose subject starts with the Award subject after
stripping the "Announcement under Regulation 30 (LODR)-" prefix),
which excludes award subjects embedded after other prefixes; 8,201 is
the LIKE count (exact underscore substring 8,198 + 3 space-spelled).
No cliff or parser break: order/fundraise classification grows with
total filings, capex grows 106 → 547, and every class is present in
every year. Share of month-ends with an order win in the prior 6m
rises 4.1% (2020) → 8.4% (2023) → 13.6% (2026); share with any tracked
event (order/fundraise/capex/adverse) in 6m: 32% → 52%.

## Precision (hand-read sample beside the parquet)

Blind sample (every k-th classified event per class starting half a step
in, 20 each for order_win / fundraise / capex), each row read in full
(NEWSSUB + HEADLINE from `truth_2026-12-08.duckdb`) and judged by the
builder in rounds up to 5; the sample rows are in
`announcement_features_truth_2026-12-08_precision_sample.csv` (regenerated
by the round-8 build; the round-7 judged audit is the fresh 180-row
sample below, which supersedes this table for round 7, and the round-8
audits below supersede it for round 8):

| Class | Correct | False positives (row: reason) |
|---|---|---|
| order_win | 20/20 | — |
| fundraise | 20/20 | — |
| capex | 20/20 | — |

60/60 overall on that blind sample (builder-judged on the full
NEWSSUB + HEADLINE text from the snapshot; ≥95% bar met on the builder
sample).

Round 7 blind audit (builder-judged, seed 2770714, 60 rows per class
drawn from raw `bse_ann` rows still classified order_win / fundraise /
capex, full NEWSSUB+HEADLINE read for every row, strict rule: the
visible text must affirmatively state the event for this company;
bare-enclosure, declaration-only, generic-enclosed and
question/refusal shapes do not count): order_win 56/60, fundraise
59/60, capex 57/60 (172/180). False positives: order_win -- a
Competition Commission order (now authority-listed), an L1-emergence
row whose visible text is a bid-participation intimation, an
"As per covering letter" enclosure-only row under the Award subject,
and an empanelment letter (no order stated); fundraise -- a
newspaper-publication row whose headline is the rights-issue
pre-issue advertisement only; capex -- a restarted methanol plant, a
government cabinet-approval delegation press release, and a
press-release future plan ("to double capacity by October 2021").
Two were fixed after the draw (Competition Commission authority word;
restarted-plant exclusion, both unit-scoped, no sample rows were
cherry-picked out of the draw itself); the rest are the known
enclosure-only long tail. For reference, checker round 6 (seed
20261211, 30 per class) scored order_win 26/30, fundraise 28/30,
capex 28/30 on the round-6 code; this draw is successored and larger.
Round-7 lost-rows audit (raw rows classified order_win / fundraise /
capex at round 6 and not now: 64 / 836 / 26 of 8,576 / 19,895 / 2,271;
order_win also gained 14 rows from the GST price-phrase strip; seed
2770713, 30 drawn per class where available, strict judging): real
events lost 1/30 order_win (an LOI receipt announced under a generic
"Amendment or termination of order(s)" subject -- the termination
caption is boilerplate, the headline is a genuine Rs 72 crore LOI),
1/30 fundraise (a Kings Infra intimation to consider final NCD
allotment and revoke the unsubscribed portion -- a genuine raise step,
dropped by the revocation word), 0/26 capex (the complete lost set:
clarifications of news items, L1-greenfield declarations, two capex
withdrawals, three meeting intimations naming the capex proposal).
Bar ≤3/30 met per class. The order_win draw's other 29 were
cancellations, terminations, penalty/show-cause/interim orders, L1
declarations and clarification replies; the fundraise draw's other 29
were Regulation-32 nil returns, no-outcome meeting intimations and
clarification rows.

Round-8 audits (builder-judged, seed 2770715 -- a new seed, not
20261210/11/12, 2770610/713/714 or 77441903; rows drawn with pandas
`sample(n=30, random_state=2770715)` from the NEWSID-sorted raw frame,
full NEWSSUB+HEADLINE read, subject-title affirmations counting as in
round 6): fundraise recall -- raw rows classified fundraise at round 6
(`8791aee9`, old module run over all 1,982,423 rows) and not now:
245 rows (239 other, 6 acquisition), 0 gained; 30 drawn, real cash
raises lost 2/30 (a board-meeting intimation in connection with debt
securities issuance / bid for proposed NCDs, and a warrants-allotment
intimation whose other leg cancels an equity-share issue -- dropped by
the cancellation word) -- bar ≤3/30 met; the other 28 were
Regulation-32 nil/fully-utilised returns, consideration-other-than-cash
share swaps, postponements/cancellations/withdrawals, clarification
replies and utilisation confirmations. Fundraise precision -- 30 drawn
from the 19,650 raw fundraise rows, correct 29/30 (the one wrong row
carries only the generic Preferential-Issue template subject over a
regulation-preamble headline with no event stated; subject-title-only
rows with an event noun in subject or headline counted correct) --
bar ≥27/30 met. Subject-pattern count (raw NEWSSUB matching
`board meeting intimation for` + a raise term within 120 chars: fund
raising / raising of funds / rights issue / warrants / preferential /
QIP): 2,601 rows -- 2,265 now fundraise, 126 other (postponements,
Reg-32 returns, share swaps, servicing and settlement rows the other
guards drop by design), 206 results_meeting (results precedence),
4 adverse/dividend/acquisition.

Round 6 fresh audit (builder-judged, seed 20261210, 30 rows per class
sampled from raw `bse_ann` rows classified order_win / fundraise / capex,
full NEWSSUB+HEADLINE read for every row): order_win 30/30, fundraise
30/30, capex 30/30 (90/90). Judging rule: a row is correct only if the
visible text affirmatively states the event for this company (subject
category title affirmations such as "Receipt of Order"/"New Order
Received" under the Award_of_Order subject count as affirmations;
preamble-only, truncated-counterparty and bare-enclosure headlines do
not). Intermediate draws of this sample (27/30 order_win, 29/30 capex
before the last fixes) drove the final fixes: Award-subject headlines
now need order content beyond the regulation preamble, "L-1" hyphen
bidder declarations, the 160-char acquisition-LOI window, exporter-prize
awards, the Commissioner-tripping-commissioning capex trap, the
government-initiative doubling guard, and the investor-meet Greenfield
firm-name guard -- each is unit-tested in `test_round6_leak_guards` /
`test_round6_positive_cue_rule`. Lost-wins audit (raw rows that were
order_win before round 6 and are not now: 939 of 9,508 pre-round raw
order_win rows, seed 2770610, 30 drawn): 2/30 were real commercial wins
on visible text (a further-disclosure row citing receipt of an LOA for
an INR 288.18 crore contract, and a subsidiary framework agreement for
design/manufacture/supply/maintenance); the other 28 were regulator/
tax/court/proceeding orders, L1/qualified-bidder declarations, generic
or truncated headlines, licence/land/mining rows, or prize awards. The
932-row net raw drop (939 lost, 7 gained) is therefore overwhelmingly non-wins; the one
known deliberate recall sacrifice is a no-value Excise tender supply
row (Drug/Excise orders now need a stated value figure, per the brief). Round-5 intermediate builder samples scored 55/60 and 57/60 and
drove the round-5 sample guards (declared-as-L1 wording, DDHS templates
with the large-entity phrase elided, the May-19-2022 security-cover
circular, "United"-contains-`unit`, capex-named conferences, BSE fine
notices carried by the Award_of_Order subject, data-reporting for
existing NCDs, and "Greenfield" inside a company name); each rebuild
redraws the deterministic sample. Round 4 intermediate
builder samples scored 55/60, 54/60, 56/60 and 54/60 and drove the
additional guards listed under Classifier below (lowest-bidder synonym,
"as per enclosed file" headlines, boilerplate-only headlines,
amalgamation-approval orders, LOI-acceptance withdrawals); the tally
oscillates because each rebuild redraws the deterministic sample. The
independent checker sample decides acceptance.
Amount notes in the sample (class still correct): a USD-only order value
left NaN by design; a Rs 10,00,000 face value per debenture parsed instead
of any aggregate on an NCD issuance. Earlier rounds: 50/60 drove the
tax-order, amendment, redemption, Reg-57, deviation-statement,
bare-"manufacturing plant" and surrender exclusions and the dual-currency
guard; the independent checker's round (55/60 builder-judged) then drove
the regulatory/judicial/tax-order exclusion (SEBI/SAT/court/Lok Adalat/
arbitration/tribunal/refund), the utilisation-certificate,
monitoring-agency, broadened deviation-statement and withdrawal exclusions,
the preferential-basis / received-orders / contract-win / commencement-of-
production catches, the bare-amount and double-count guards and the
amount_suspect cap. All of those cases are unit tests now. The third check
round then drove: bare tax-authority orders (`GST order received`,
`Income Tax Order received`, state tax officer, appellate authority)
excluded unless a commercial cue (work/purchase order, supply, contract,
LOA) is present; the slash utilisation/deviation variant and all
deviation/utilisation/monitoring words excluded from fundraise; large-
corporate applicability negatives excluded in all spellings (spaced hyphen,
"not a large corporate"); NCD interest/principal payment-date intimations
excluded; the batch path unified onto `classify_announcement` (a keyword
prefilter had dropped LOA/NCD rows in batch only — now one code path,
tested identical on 228 headlines); and malformed digit-group amounts
(`28,00,0000 crores`) parsed as unparseable rather than 0.0 (grouping
validation plus number-boundary lookarounds). Residual known false
positives at freeze: authority orders with the authority word outside the
exclusion list or behind quotes/truncation (RBI compounding, quoted
"large corporate"). Round 4 (checker defects + four builder samples,
all unit-tested in `test_round4_leak_guards`): document-level
CGST-family/commercial-tax/DRC/arbitration exclusion (order bucket
100 → 0 raw); large-corporate DDHS-circular confirmations excluded
unless a concrete raise cue is present (331 → 0); monitoring-agency
wording both ways plus appointment/termination/resignation (11 → 0);
NCD servicing in full with allotment-voice/fresh-issue rescues only
(289 raw candidates → 29 genuine). Precision-sample classes then fixed:
CESTAT and municipal-tax/excise-and-taxation settlements, compounding
orders, NCLT and central/state-tax demand-and-penalty orders,
order-book value disclosures without a new order, litigation-suit and
bid-submission updates and patent grants carried by the
Award_of_Order subject, annexure-only/generic headlines whose only cue
is that boilerplate subject, "not planning to raise funds" replies,
facility re-commencements and strike restarts, the "Unity"-contains-
`unit` word-boundary bug in the commencement patterns, lowest-bidder
declarations, "as per enclosed file" headlines, boilerplate-only
headlines, amalgamation-approval orders, and LOI-acceptance withdrawals.
Round 5 (checker defects, all unit-tested in `test_round5_leak_guards`):
singular `large entity` DDHS templates; Reg-52/54/61(4)/7(3) trustee,
compliance and asset-cover certificates, coupon-rate changes and NCD
repurchases; outbound subsidiary/associate/JV rights-issue subscriptions;
full-name SEBI, trade-and-taxes/drop-proceedings, levy-of-penalty and
acquisition-LOI order guards; decommissioning and Reg-32 deviation capex
guards; plus the round-5 sample guards above. Residual known false
positives at this freeze: none in the final builder sample; the long tail
of headline phrasings (new bid/L1 wordings, generic-headline variants,
authority orders whose authority word sits behind quote/truncation,
outbound investments in nowhere-labelled subsidiaries) remains the place
a fresh checker sample can still find false positives.

## Signal check (signal discovery, not a book result)

Mean per-month Spearman with next 6/12-month excess return (`ret_ex_6m/12m`
from the panel, target only), 2021–2023 (36 months) and 2024–2025 (24/21
months). Non-boolean base features only; `_clip` companions not scored.

| Feature | 2021–23 →6m | 2021–23 →12m | 2024–25 →6m | 2024–25 →12m |
|---|---|---|---|---|
| order_win_n_6m | +0.085 | +0.122 | −0.004 | −0.007 |
| order_win_n_3m | +0.076 | +0.106 | −0.002 | −0.009 |
| order_value_to_mcap_6m | +0.058 | +0.078 | +0.006 | +0.011 |
| order_value_inr_6m | +0.057 | +0.076 | −0.003 | +0.004 |
| days_since_last_order_win | −0.134 | −0.185 | −0.009 | −0.009 |
| fundraise_value_to_mcap_6m | −0.005 | −0.004 | −0.008 | −0.013 |
| capex_n_6m | +0.001 | −0.009 | +0.024 | +0.037 |
| days_to_next_results_meeting | +0.014 | +0.014 | +0.002 | −0.035 |

Honest read: order-win recency carried a real rank signal in 2021–2023
(strongest here; consistent with the T-276 insider pattern) and faded to
near zero in 2024–2025. Fund-raise value shows nothing; capex count is
near-zero then mildly positive. This is signal discovery on
truth_2026-12-08, not a book result, and per the objective it must be
re-run on the rebuilt snapshot before acceptance.

## Verification

`python -m pytest -q reality_engine/tests/test_announcement_features.py`
(79 tests, empty `REALITY_DATA_ROOT`): batch and single classification
identical on 246 headlines incl. LOA/NCD cases; 30 hand-labelled positives (10 each
order/fundraise/capex, incl. fund-raise types); checker-round classifier
cases (regulatory/judicial/tax orders and fundraise compliance reports
excluded; preferential-basis allotments, received large orders, contract
wins and commencement-of-production caught); round-4 leak-guard cases
(CGST-family/DRC/commercial-tax/arbitration orders, large-corporate
confirmations, reversed monitoring-agency wording, NCD servicing — each
excluded, with genuine allotment/issue/work-order controls kept);
round-5 leak-guard cases (singular large-entity and elided DDHS
templates, Reg-52/54/61(4)/7(3) trustee/compliance/asset-cover
certificates, coupon-rate changes, NCD repurchases, outbound
subsidiary rights subscriptions, full-name SEBI / trade-and-taxes /
penalty-levy / acquisition-LOI orders, decommissioning and Reg-32
deviation capex — each excluded, with genuine controls kept);
round-6 cases (all 17 checker-round-5 rows by NEWSID with their real
texts: re-purchase debentures, outbound subsidiary rights
participation/subscription/infusion, derivation/variation
non-applicability statements, resumption-of-operations capex, and the six
wrong order_win rows — each excluded; positive-cue controls: a purchase
order with a Rs value, work-order/LOA-for-supply/construction and
named-customer/MW-quantity rows kept, regulator/Award-preamble/
appointment/exporter-prize rows dropped, a tax-commissioner penalty and a
government-doubling press line not capex, and an excise work order with a
stated Rs value kept);
round-7 cases (all 8 checker-round-6 rows by NEWSID with their real
texts: declared-as-LI, LOA cancellation, penalty order, interim-order/
show-cause, shareholding pattern, committee-meeting cancellation, two
clarifications -- each excluded; one real row per shared-guard family
-- withdrawal, termination, revocation, demand notice, adjudication
order, media-report/price-movement/spurt-in-volume/rumour
clarifications, L1 declaration, no-outcome meeting intimation, Reg-32
nil/full-utilised/proceeds/variation statements, KGST tax order --
each excluded; fresh-action rescues kept: a clarification announcing
a work-order receipt, an L1 declaration with the award itself, a
Reg-32 mention beside a preferential allotment, a meeting intimation
to consider a raising-of-funds proposal; a cancellation word blocks
the rescue);
round-8 cases (all 11 checker-round-7 rows by NEWSID with their real
texts: 352df0d5 raising-of-funds, 39e30bbe fund raising, c3a26517
warrants on preferential basis, e7d9ad56 proposal of fund raising,
09056e74 rights issue, d687ce55 QIP committee -- kept as fundraise;
da328587 LOA-for -- kept as order_win; 7ccf732e yet-to-be-received,
f5d0906b consideration other than cash, 468a47a5 NCD settlement under
resolution plan, 87b98757 details-of-order-attached -- dropped from
their round-7 classes; plus debenture-issue-and-allotment-committee,
FPO offer-price and "to raise funds" meeting shapes kept, and real
postponement/deferral rows 8c07d842/5e446778 still dropped; the
round-7 Bajaj preferential-committee assertion is superseded by the
round-8 subject rule);
amount parsing (crore, lakh/
lacs, million/Mn, billion, cr/crs/cr., commas with spaces, decimals, bare
Indian-format rupees at/above Rs 1 lakh, dual USD/Rs, no-double-multiply,
per-share/face-value and sub-lakh bare rejections); meeting-date parsing
(four formats); a 16:00 IST announcement excluded at that date and included
at the next, 15:30 IST exact included same-day; duplicates by NEWSID and by
headline/day/company counted once; no-event ratios 0.0 with known market
cap and NaN only with missing market cap, counts intact; amount_suspect
excluded from values with the event still counted; `_clip` companions
present, raw kept;
ISIN mapping through scrip-code ISIN changes (532626 windows) and the
pre-window ASOF fallback; fund-raise type flags/windows; results-meeting
15-day proximity; days-since-order and capex flags. Live stores are not
touched; the snapshot is read-only.

## Not verified

- Recall is only partly measured: precision was judged on classified
  positives, and round 6 adds a lost-wins audit for order_win (2/30 strict
  real wins among rows the positive-cue rule dropped, seed 2770610);
  round 7 extends it to all three classes (seed 2770713: order_win
  1/30, fundraise 1/30, capex 0/26 real events lost); round 8 re-audits
  fundraise recall and precision (seed 2770715: 2/30 real raises lost
  of the 245-row lost pool vs round 6, 29/30 precision on raw fundraise
  rows -- see Precision). Order/capex recall beyond the round-7 audit
  and order amounts stated only in PDF attachments (the majority)
  remain unmeasured; `order_value_*` sums rest on the 28% of order wins
  with a text amount (2,332 of 8,332).
- The quarterly "disclosures of defaults" template counts as
  adverse_default even when the attached statement is a nil return — the
  announcement text alone cannot separate nil from real defaults.
- Results-meeting dates parse from headline text only; meeting dates stated
  solely in attachments are missed (the 15-day flag then stays false).
- Pre-2024 ISIN resolution rests on the earliest-window fallback: if a
  scrip's ISIN changed before its first observed window (2024-07-01) with no
  `bse_listing` window recording the earlier ISIN, pre-2024 events land on
  the later ISIN's entity. In practice ISIN changes keep the issuer prefix
  (= panel entity_id), so entity-level features are unaffected; the stored
  event ISIN would be wrong for such rows.
- The precision CSV judgements are the builder's own reading (no second
  checker yet); round-5 rows were judged on the full NEWSSUB + HEADLINE
  from the snapshot (some source headlines themselves end in "...."
  truncation, and attachments were not read).
- Annexure-only order headlines (generic enclosed/attached wording with
  no cue outside the Award_of_Order category subject) classify as
  `other` even when the PDF attachment contains a real order — visible
  text only; informative subjects still carry such rows.
- Adverse/regulatory and results-date classes were not hand-judged; only
  order_win, fundraise and capex precision was measured (per the brief).
