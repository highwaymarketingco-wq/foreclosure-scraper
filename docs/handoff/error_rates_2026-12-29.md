# Measured error rates by field (burndown R20 and R51), 2026-12-29

Sample: all 73 HOT rows and 200 WARM rows drawn at random (seed 20261229) from 61,100. Board opened read only. Nothing on the board was changed. Counts only here; per-row detail with names is on the Mac under `data/error_rates/` (gitignored).

**What was compared.** NC parcels against the NC OneMap layer, live (Rutherford values also against the county's own layer). SC parcels against the December county parcel cache. Tax claims against the board's own county verifiers, run live once. Phones against the NC voter file on disk. Mismatch lists were read by the agent. A person has not reviewed them.

**Limits.** A newer county record that differs does not prove the board was wrong on the day it read it. It does mean the board is wrong today. SC values were not compared. 61 of 73 HOT tax claims got no live answer (no working verifier or the county refused), so the HOT tax rates rest on 12 rows. Rerun after the 1/17 re-stamp.

## Rates

| Field | HOT wrong / checked | WARM wrong / checked | Not checkable or blank (HOT, WARM) | What "wrong" means |
|---|---|---|---|---|
| Owner name | 2 / 73 (3%) | 3 / 163 (2%) | 0, 37 | County names a different owner. One more HOT row is a name variant and one a county typo; neither counted |
| Address | 9 / 47 (19%) | 1 / 110 (1%) | 26 blank, 71 blank | HOT: a made-up house number (99999) printed as an address. Two more HOT are road only |
| Value | 28 / 57 (49%), 23 of them by more than 25% | 3 / 97 (3%) | 16, 103 | Board value differs from county total by more than 5%. Mostly lower than the county; one HOT row is 17 times higher |
| Tax: claim itself | 1 / 12 | 7 / 96 (7%) | 61 unanswered, 46 unanswered | Paid, not yet delinquent, or no longer listed |
| Tax: balance | 7 / 11 (64%) | 10 / 83 (12%) | | Off by more than 5% and $5 from the county's delinquent total |
| Tax: years late | 0 / 11 | 3 / 89 (3%) | | Count differs from the county's |
| Deceased: not supported | 2 / 73 (3%) | 13 / 50 (26%) | 0, 1 | County roll shows a living-style owner, a new owner, or a life estate (life tenant alive) |
| Deceased: proven | 0 / 73 | 0 / 51 | | No death record on any sampled death row |
| Party names (defendant filled) | 24 / 24 | 43 / 45 | | No case exists. The field holds the taxpayer or owner; on 10 WARM rows it names someone else |
| Heir names parsed | 19 / 67 (28%) garbled | 13 / 56 (23%) | | Two people in one name, "( OF)", C/O lines. Every name labelled "heir" is in fact the person said to have died |
| Phone (voter match) | 12 / 18 | 7 / 12 | 8 permit contacts not counted | The number is now listed in the voter file under a different name. 0 of 30 match on name and street |
| Sale date | none set | 4 / 4 | | All four are past with no status; one is a 2021 deed date |

Other facts for HOT phones: all 26 sit on rows the board itself says belong to a decedent. 8 are building-permit contacts. 4 of the 12 different-name numbers are not marked do-not-dial, and 5 same-name, different-street numbers are not either.

Heir-estate tax balances, second check against the county bill detail already stored on the same rows (Rutherford): 13 of 14 disagree (9 too low, 4 too high).

## Dead-owner share of tax-delinquent rows (rule V3)

Per county: `docs/handoff/dead_owner_share_by_county_2026-12-29.tsv`.

NC 529 of 46,262 (1.1%). SC 256 of 43,528 (0.6%). Of 53 counties with 500 or more tax rows, 47 are under 2%. The course expects half or more on such a list (a Texas figure). Death detection is missing for almost the whole tax list; this is not evidence the owners are alive.

## Top causes and the fix for each

| # | Cause | Size on the board | Fix |
|---|---|---|---|
| 1 | Heir-row tax balance is one bill (often the original levy) while the years come from other evidence. Buncombe balances include the 2026 bill that is not late yet | HOT balance wrong on 7 of 11 checked | Write the verifier's delinquent total and years to `tax_owed` when it answers. Leave the not-late bill out. With no answer, label the figure "one bill". Goes with R1 |
| 2 | Value stamped when the row landed and never refreshed; county values have since changed | 28 of 57 HOT | Dry-run patch of `market_value` from the current parcel cache, then recompute equity. Part of R5 |
| 3 | Voter phones: Soundex matches; "unique in county" counts only voters who have a phone, so a common name looks unique; owner name is rewritten after the match; `raw.gis` holds a different owner on 8 HOT heir rows and on three of them the phone is that stranger's | 1,952 phones on heir rows, 655 not do-not-dial | Do not show any voter phone as the owner's on a decedent row. Require name plus street. Count all voters with the name, not only those with a phone. Drop the Soundex tier. Re-check the match whenever `owner_name` changes. Re-join `raw.gis` by parcel |
| 4 | A life estate is scored as a death | 12,981 rows carry a death signal on life-estate wording (667 HOT or WARM) | Remove `estate_lead` and `probate_deed` when the only wording is a life estate; show "life tenant, presumed living" |
| 5 | `defendant` is used to store the taxpayer or owner name | 67 of 69 sampled filled values | Move to a `taxpayer_name` key. Fill `defendant` only with a case number |
| 6 | Heir-name parser does not split or clean; wrong role label | about 12,400 of 57,482 heir blocks | Split on ";", strip "(HEIRS OF)", "C/O", "%", life-tenant tags; role "decedent" |
| 7 | SC heir-estate reader puts the last deed date in `sale_date` | 5,957 rows with a past date, 5,077 before 2025 | Map it to a last-sale field in `sc_heir_estate_parcel_cache.py`; clear `sale_date` with an undo file |
| 8 | County placeholder house number 99999 kept as a street address | 181 rows (74 HOT or WARM) | Treat as road only at parse time and in a patch |
| 9 | Rutherford, Buncombe and other heir rows have no tax verifier answer (refused or none) | 61 of 73 HOT unanswered | Keep "unverified" on the row; add the open county bill source where one answers. Part of R17 |

Also seen: the Florence verifier returned a latest levy year of 2079 on one row (a year parsed into the wrong century).

## Rerun

```
python scripts/error_rate_audit.py sample
python scripts/error_rate_audit.py live      # about 40 minutes, 2.5 s spacing
python scripts/error_rate_audit.py verify    # about 5 minutes
python scripts/error_rate_report.py
python scripts/dead_owner_share.py
```
