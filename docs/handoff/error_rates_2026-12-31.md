# Error rates on HOT, call-ready A/B and a WARM draw, re-measured 2026-12-31

Method and rerun commands: `error_rates_2026-12-30.md` (same script, seed and draws). Board read only.
Population: HOT 59, WARM 60,385, call-ready A/B 865; 5,278 rows sampled. Counts before today's fixes on this branch.
"Wrong / checked" leaves out what could not be checked. 12/30 figure in brackets.

| Field | HOT (all 59) | Call-ready A/B (all 865) | WARM (500 random) |
|---|---|---|---|
| Parcel number not found on county record | 0 / 56 (0/44) | 94 / 668 (66/600) | 20 / 322 (17/300) |
| Owner name | 0 / 56 | 2 / 574 (2/534) | 5 / 301 |
| Address | 0 / 23 | 6 / 492 (6/454) | 3 / 202 |
| Value over 5% off, not flagged | 10 / 54, all explained below | 25 / 532 (25/492) | 7 / 264 |
| Flagged vacant, county shows a $10k+ building | 0 / 23 | 0 / 55 (31/78) | 1 / 79 |
| Tax claim wrong (live check) | 0 / 4 | 8 / 618 (4/565) | 1 / 22 |
| Tax balance (live) | 0 / 4 | 19 / 610 (20/561) | 1 / 15 |
| Tax years (live) | 0 / 4 | 11 / 610 (11/561) | 1 / 21 |

Not checkable is still large: 25 of 36 HOT stored tax claims have no verifier answer; 291 of 865 A/B owners.
Per signal and county: `error_rates_by_signal_2026-12-31.tsv`, `error_rates_by_county_2026-12-31.tsv`.

## What the differences are

- **HOT values (10): not errors.** All are Buncombe rows corrected from the county's own 2026 bill on 12/29; the local
  parcel cache the audit compares against still holds the older figure.
- **A/B parcel misses (94): a different numbering system, not a wrong parcel.** Duplin 62 (tax account numbers),
  Guilford 23 and Madison 5 (REID numbers), Brunswick 4. The county layer is keyed on the PIN.
- **A/B values (25): real.** 9 Forsyth and 7 Madison rows carry the tax bill's assessed figure as market value.
- **A/B tax (28 rows):** New Hanover 6, Guilford 5, Yadkin 3, others. The stored answer (12/18 to 12/25) differs from
  the county today. Not fixed here: the verifier sweep writes them. Ids: `data/plans/ab_tax_recheck_ids_2026-12-31.json`.
- **Found while tracing Duplin, the biggest wrong field:** rows typed `land` although the county values a building on
  the parcel. The label came from acreage with no building size on hand.

## Fixed on this branch (dry runs only)

| Fix | Rows | Of them HOT/WARM |
|---|---|---|
| Kind `land` with a $10k+ county building: county class names the kind, else `unknown`; bare-land resale, rehab, offer, grade and exit strategies removed | 16,621 | 2,995 |
| Bill value over 25% from the county parcel record: marked unverified (value not replaced), offers and verdict removed | 772 | 179 |

Both hold through later runs: `property_kind_evidence` is now kept on the board (stripped from public files), a later
"land" scrape does not undo it, and `valuation.compute` gives no resale or offer figure without a building size, or an
offer or verdict on an unverified value.

Left alone: rows whose county use class says vacant; addresses starting "0 "; sources that say vacant. About 8,000
HOT/WARM rows are typed `land` from acreage alone with no county record to test them. Heir-estate rows get the kind
fix but are not re-scored (12/24 owner decision). In Madison and Hyde bill and parcel values differ widely; which
basis is right is not settled, so nothing is replaced.

## Apply, from the main repo, after merging

```
python scripts/apply_kind_quality.py --land-with-building --all --ids-out data/plans/land_kind_ids_2026-12-31.json
python scripts/apply_kind_quality.py --land-with-building --all --apply
python scripts/score_board_streaming.py --only-ids data/plans/land_kind_ids_2026-12-31.json --by-id --apply
python scripts/apply_kind_quality.py --bill-values --all --ids-out data/plans/bill_value_ids_2026-12-31.json
python scripts/apply_kind_quality.py --bill-values --all --apply
python scripts/score_board_streaming.py --only-ids data/plans/bill_value_ids_2026-12-31.json --by-id --refresh-equity --apply
```
Run each `--ids-out` line before its `--apply` line. Undo: `apply_kind_quality.py --undo data/undo/kind_quality_<time>.jsonl`;
score: `score_board_streaming.py --restore <file> --apply`.
Rescore dry runs: 13 rows to patch (1 WARM to COLD), then 40 rows (38 equity blocks), no tier moves.
