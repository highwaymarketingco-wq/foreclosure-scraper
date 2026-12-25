# County coverage gaps: 8 counties with no HOT/WARM (task t_337425b2)

No board writes, no names or addresses. Counts come from read-only per-county queries on board.db (ix_listings_county) and an in-memory re-score (`scripts/county_gap_mailing_dryrun.py`, test `tests/test_county_gap_mailing_dryrun.py`). Dry-run samples are capped (80 to 120 rows per county), so they show the mechanism, not a county total. **No new reader was built.** Every county already has sources; the gap is scoring and one walled owner-mailing layer, not a missing source.

## Why a row becomes WARM (distress_score._tier)
WARM needs stack 2+ (two categories), or score 28+ with equity, or absentee owner + one signal at 20+ with an event. A lone tax or estate signal scores 20 and stays COLD.

## Zero HOT/WARM counties
| County | Rows | Main sources | Cause | Fix path |
|---|---|---|---|---|
| NC Alexander | 541 | eCourts estates 106, judgment liens 71, heir-estate parcels 44 | No delinquent-tax source. Estate/lien signals score 20 each. Dry run: mailing fills all 40 sampled rows, 8 absentee, **0 promoted** (score stays 20, below 28) | Needs an NC delinquent-tax list (see below), or an owner decision on heir-estate + absentee |
| NC Avery | 443 | liens 131, heir-estate 58, lis pendens 34 | Same. Sample: 60 of 80 already have a mailing, 0 promoted | Same |
| NC Lenoir | 1,436 | heir-estate 395, UST 505, eCourts estates 164, lis pendens tax_lien 25 | Scoring gap, partly fixable: mailing fill resolved 78 of 80 sampled, 2 absentee heir-estate rows reach score 28 and become WARM (about 2.5%, roughly 35 rows county-wide if the rate holds) | Run owner-mailing enrichment on Lenoir (the NC OneMap layer works) |
| NC Swain | 407 | heir-estate 150, UST 57, liens 64 | Same shape as Alexander. Dry run timed out before finishing; not measured | Same |
| SC Abbeville | 874 | qpaybill delinquent roll 741 | Source works, 737 rows carry a tax_sale signal (in-execution stage, current-year balances such as $204), all score 20, stack 1. Mailing fill **fails**: the SC statewide parcel host returns a token/auth error (`arcgis.host_walled`), 0 of 120 resolved, so no absentee flag | Needs an owner mailing from an open source; the statewide host is token-walled |
| SC Bamberg | 902 | qpaybill roll 767 | Same score 20 pattern. Mailing enricher finds **0 targets** in the sample because 324 of 767 rows are presumed withdrawn | Rolls are presumed withdrawn (see finding 3) |
| SC Chester | 601 | heir-estate parcel cache 297, UST 181 | Heir-estate rows only, score 20. Mailing fill 0 of 80 (same walled host) | Same as Abbeville |
| SC Hampton | 504 | heir-estate parcel cache 322 | Heir-estate rows, no mailing and no absentee evidence; enricher finds 0 targets after scoring (not explained further) | Same as Bamberg |

NC has no county-level delinquent-tax source for these four; the "2 to 3 completed delinquent years" rule (DPA_LEAD_RULES NC lane) cannot fire without a tax list. SC rows use stages (rules section 1.3): the in-execution stage alone is one signal, so it needs a second corroborating signal or an absentee owner to reach WARM.

## Thin counties (WARM counts from the board)
| County | WARM / rows | Observation |
|---|---|---|
| NC Camden | 103 / 371 | Heir-estate and liens; works |
| NC Yancey | 50 / 462 | Works |
| NC Tyrrell | 181 / 560 | Albemarle Observer tax lists (391 rows) carry it |
| SC Fairfield | 6 / 229 | Overage claims 60, UST 126; no delinquent roll source |
| SC Marion | 1 / 313 | UST 201, legal notices 62; no tax roll |
| SC McCormick | 136 / 540 | Same qpaybill source as Abbeville, but 120 rows are WARM because a third signal (vacant_lot, 10 points) lifts them to 30. Abbeville and Bamberg rows have no vacant_lot stamp |
| SC Saluda | 6 / 565 | qpaybill 423 rows, mostly COLD, same pattern |

## Findings worth acting on
1. **vacant_lot is the lever in McCormick.** The same qpaybill source goes from 0 to 120 WARM there. Running `enrichment_vacant_landuse` over Abbeville, Bamberg and Saluda qpaybill rows is the cheapest route, if the land-use data is open for those counties (not tested).
2. **SC owner mailing is blocked by a token-walled host** (smpesri.scdot.org), so absentee cannot be computed for Abbeville and Chester. Not bypassed: it needs a token, which is outside the open-source rule.
3. **Presumed-withdrawn rolls explain most of Abbeville and Bamberg.** 741 of 741 Abbeville and 324 of 767 Bamberg qpaybill rows are `presumed_withdrawn` (the parcel dropped off the roll, so probably paid), and the enricher skips them (0 targets after scoring). They are COLD correctly; the live re-check is in docs/handoff/withdrawn_recheck.md. Bamberg's other 443 qpaybill rows and Hampton's heir-estate rows have no mailing and are score 20 single signals.
4. **Lenoir**: mailing fill alone lifts a small share to WARM.
5. Owner decision needed: should a lone in-execution SC tax stage or a heir-estate lead plus absentee owner be WARM? Today it is not, by design. Scoring was not changed.

## Not done
- No NC delinquent-tax reader for Alexander, Avery, Lenoir, Swain; I did not probe county tax sites for open lists.
- Swain, Fairfield, Marion, Saluda, Camden, Yancey, Tyrrell: no dry run.

## NC delinquent-tax source check (existing readers)
- **Swain**: tax bills sit on an old ITS 1.0 portal build (bttaxpayerportal, ITSPublicSW). The existing `nc_its_public_tax.py` records it as having no JSON routes (404); not buildable with that reader. Prior ledger: dead end.
- **Alexander, Lenoir**: already listed in `nc_civicplus_tax_sale.py` (county tax-foreclosure notices). These only emit rows when a sale is advertised, so they produce no multi-year delinquent roll. Not a gap in code, a gap in what the county publishes.
- **Avery**: tax office pages and newspaper public notices (averyjournal.com) carry the advertisement of liens; no reader for it was found in `counties_nc/`. Best candidate for a new open reader (follow-up t_eacfe9e3).
