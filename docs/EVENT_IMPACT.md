# Fact information value and ripple graph (design, 26 Dec 2026; checked: NO-GO for price testing, GO for blind source and exposure work; no prices run)

Owner (26 Dec): "Use Quant Finance methods to put every fact into an observability number which will factor in the probability of finding price", over macro ontology and teleology graphs and their ripple effects on companies.
This lifts the FRAMEWORK §2 "set aside" for building and testing only. The old hand-made seeds stay unused, and nothing enters the book until it beats the baseline.

## Where we are
`policy_events` about 21,800 rows; `ripple_effects` 379 (partly quarantined junk), `macro_events` 30, `graph_causal_edges` 15. No fact has a measured weight. The pooled base rate has not been beaten.

## The number
For a fact type k (event kind, direction, surprise bucket), horizon h (1, 3, 6, 12 months):
- outcome y: the share beats its benchmark over h, counted from the first trade after `known_at`;
- value V(k,h) = out-of-sample log-score gain over the frozen base rate when the fact is used (bits per fact);
- weight w(k,h) = its coefficient in a regularised logistic model on log-odds, shrunk toward 0 for small samples and pooled across related types; fitted jointly, so correlated facts are not counted twice;
- discount for what the price already did before `known_at`, and decay with age (both fitted);
- p = logistic( logit(base) + sum of w * fact ). A fact with V <= 0 gets weight 0.
Only verified facts enter a fit.

## The graph
- Nodes: who acts, the instrument (duty, rate, subsidy, ban, capex), the product or commodity, the sector, the company.
- Teleology = the stated aim of the measure (stored verbatim with source); it predicts follow-on measures and is tested as its own fact type.
- Edge to a company: sign x share of revenue or cost exposed (filed segments, annual report) x pass-through (estimated per sector, shrunk). Second order = product of edges, decayed per step.
- Every edge carries its source and `known_at`. A missing share is unknown, never zero.

## Proof
Walk-forward with purge and embargo of length h; train and test periods apart; 2026 shut. Compare log score and Brier against the pooled rate; correct for the number of types tried. Also report: direction right on the exposed companies, and the same test with edges shuffled (must be worse).

## Limits
About 7 years gives few separate 12-month periods, and a policy hits many shares at once: cluster by date. Rare event kinds will stay at weight 0 and be reported as "not measurable".

## Fixes from the check (`D:/RealityEngine/controller/command/reviews/t267_design.md`; they override the text above)
1. Rebuild what was knowable: `policy_events` has no `known_at` and was extracted from 19 Oct 2026. Audit first public time; date-only = end of day; unverifiable = rejected.
2. Primary outcome: 12-month total return against the FRAMEWORK benchmark; short horizons exploratory.
3. Value = paired out-of-sample log gain over a matched model (sector, size, momentum, volatility, news), not only the pooled rate.
4. Metal duties are a traceability exercise only: 106 matches on 7 dates, 4 Budget packages. First candidate is RBI repo announcements (26 dates) against floating-rate debt; audit surprises and exposure first.
5. Inference by shock, not by company; 2019-20 warm-up, 2021-25 evidence, 2026 shut; simulate the smallest detectable gain before testing.

## Stages (GPT 6.3 Astra medium builds, a non-GPT model checks each)
| Stage | What | Starts |
|---|---|---|
| 0 | Check this design | now |
| 1 | Event record: kind, stated aim, first public time, counts | now |
| 2 | Company exposure graph from filings (metals first) | now |
| 3 | Frozen test plan, then each fact type's value and weight | after 0, 1, 2 are checked |
| 4 | Ripple test (RBI repo announcements against floating-rate debt, if the audit holds) against baselines and shuffled edges | after 3 |
| 5 | Probability with its reasons, as a shadow forecast | only if 4 passes |

Briefs: `D:/RealityEngine/controller/command/briefs/t267/`.

## Stage 1 merged (26 Dec)
Code: `reality_engine/research/event_impact/events.py`, `reality_engine/research/event_impact/__main__.py` (`python -m reality_engine.research.event_impact --check`), tests `reality_engine/tests/test_event_impact_events.py`; counts in `tasks/backtests/STAGE1_EVENTS.md`. 577 events, 204 dates; non-author GO (`reviews/t267_stage1_check5.md`, 0 wrong in 20). All events stay unverified for testing: first public time is not audited.
