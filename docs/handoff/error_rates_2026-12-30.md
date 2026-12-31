# Measured error rates by field, signal and county (burndown R20, R51), 2026-12-30

Replaces the 12/29 report. Board read only, nothing applied. Counts only; per-row detail (with names) is under
`data/error_rates/2026-12-30/` (gitignored). No person has reviewed the mismatches.

**Population:** 60,803 rows (HOT 59, WARM 60,732, call-ready A or B 865; A/B overlap WARM).
**Sample (seed 20261230), 5,278 rows:** every HOT and A/B row; WARM: 500 at random, up to 100 per signal, up to 15 per county.

**Compared against:** NC parcels, the NC OneMap layer (else the county cache); SC, the county parcel cache; tax and code
claims, the verification ledgers plus the board's own county verifiers run live once on 883 checks.
"Wrong / checked" leaves out what could not be checked (blank, county record unreadable, verifier gave no answer).

## Headline rates

| Field | HOT (all 59) | Call-ready A/B (all 865) | WARM (500 random) |
|---|---|---|---|
| Parcel not on county record | 0 / 44 | 66 / 600 (11%) | 17 / 300 (6%) |
| Owner name | 0 / 44 | 2 / 534 (0.4%) | 6 / 283 (2%) |
| Address | 0 / 20 | 6 / 454 (1%) | 4 / 178 (2%) |
| Value off more than 5%, not flagged | 0 / 44 | 25 / 492 (5%) | 11 / 248 (4%) |
| Vacant lot, county shows a $10k+ building | 0 / 22 | **31 / 78 (40%)** | 2 / 59 (3%) |
| Tax claim wrong (live) | 0 / 7 | 4 / 565 (1%) | 1 / 20 |
| Tax balance (live) | 0 / 7 | 20 / 561 (4%) | 2 / 14 |
| Tax years (live) | 0 / 7 | 11 / 561 (2%) | 1 / 19 |

Not checkable matters as much: 15 of 59 HOT rows have no readable county record; 25 of 36 HOT tax claims and
110 of 334 WARM tax claims have no verifier answer; SC values are mostly unreadable. No death is proven on any HOT row
(44 show heirs or estate wording on the county roll, 15 could not be read). Value: a further 32 A/B rows disagree but
are already marked unverified on the row (Buncombe bills).

Per signal: `error_rates_by_signal_2026-12-30.tsv`. Per county: `error_rates_by_county_2026-12-30.tsv` (at most 15 WARM
rows each, so read it as "where to look", not as a rate). Worst: Surry vacant lot 9/15; Duplin parcel 15/15; McDowell
address 8/10; Polk value 11/15, Pamlico 6/15, Clay 6/15.

## Top causes

| # | Cause | Size | Status |
|---|---|---|---|
| 1 | Vacant-lot flag on built parcels. Surry's parcel cache labels all 88,833 parcels "Vacant"; other counties' labels contradict the county building figure | 1,688 rows board-wide (479 WARM), 1,056 in Surry. 2,789 flagged NC parcels are not on the state layer and stay unchecked | **Fixed on `accuracy-batch16`** (code + dry-run plan) |
| 2 | SC heir rows keep the last deed date in `sale_date` (producer already fixed, rows never patched) | 5,748 rows | **Fixed on `accuracy-batch16`** (dry-run plan) |
| 3 | Stored tiers behind today's scorer, excluding heir-estate parcels | 63 WARM rows would be COLD | The normal scoring pass fixes it |
| 4 | Parcel number is not a PIN (Duplin bill numbers such as `01-2637--`), so owner, value and vacancy cannot be checked | 93 of the 120 sampled misses | Not fixed: needs a county cross-reference |
| 5 | Tax balance or years differ from the county today | 38 / 686 balances, 20 / 718 years; mostly New Hanover, Yadkin, Chowan, Perquimans | Not fixed: the next verifier sweep writes them |
| 6 | Heir-estate parcel values differ from the state layer (Polk, Pamlico, Clay) | see county table | Not shown to be wrong: two county sources differ |
| 7 | `defendant` holds a taxpayer or owner name with no court case | 1,335 of 1,552 filled | Unchanged since 12/29 (a labelling error) |

**Not an error:** LiensNC rows with a past `sale_date`: that date is the filing date and the scorer reads it as one
(`distress_score.FILING_DATE_SOURCES`). The column name misleads on screen.

## Needs a decision: heir-estate HOT rows

The 12/24 owner decision keeps heir-estate parcels as they are (WARM), so scoring passes skip them. Including them in a
dry run, today's rules would move **50 of the 59 HOT rows to WARM, 7 to COLD**, and about 3,400 WARM rows to COLD.
Nothing was changed. The question is whether the decision was meant to hold rows at HOT too.

## Rerun

```
python scripts/error_rate_audit.py sample --run DATE
python scripts/error_rate_audit.py county --run DATE   # about 15 minutes
python scripts/error_rate_audit.py verify --run DATE   # about 15 minutes, 2.5 s spacing per host
python scripts/error_rate_audit.py report --run DATE
```
