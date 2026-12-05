# SC assessed_value cluster: Orangeburg / Colleton / Newberry / Lancaster / Edgefield (2026-12-04)

## Result

All five counties have a free alternative to the Cloudflare-walled qPublic card: the county
treasurer's qPayBill portal (<sub>.qpaybill.com). Its tax-bill DETAIL page needs no CAPTCHA and
no login, and it carries the county's own valuation block:

    https://<sub>.qpaybill.com/Taxes/TaxesDetailsType4.aspx?receiptNo=<notice no>
    Total Appraisal | Total Assessed | Assessment Ratio | Land Appraisal | Building Appraisal | Map Number

| County | host sub | board rows | candidates (notice no + parcel_id, no assessed_value) |
|---|---|---|---|
| Orangeburg | orangeburgtreasurer | 4,569 | 2,132 |
| Colleton | colleton | 3,204 | 175 |
| Newberry | newberrytreasurer | 1,873 | 442 |
| Lancaster | lancastersctax | 1,551 | 798 |
| Edgefield | edgefieldcountysc | 1,024 | 745 |

The notice/receipt number is already on each row (raw.qpaybill_roll.notice_numbers), so the
fetch is one GET per parcel with no search form. The bill carries no sqft/beds/baths, only
values. It fills assessed_value (Total Assessed) and market_value (Total Appraisal) when empty.

So the earlier "search form does not itemize value" note was right about the search form, and
the bill detail page one click deeper is where the value lives. No CAPTCHA, WAF or login was
touched. Orangeburg/Lancaster/Edgefield ArcGIS layers were not re-checked, per the task.

## Code (commit 1647fd20 + follow-up)

- src/foreclosure_scraper/assessor_cards/qpaybill_sc.py: adapter registered for all five
  (SC, county) keys; AsyncRetrying (3 tries, exponential jitter) on transport/timeout errors.
- Identity guard: a bill is accepted only when its Map Number matches the row's parcel_id
  (alphanumerics only). A mismatch is dropped, never applied.
- enrichment_assessor_card._apply now also fills assessed_value (fill-if-empty).
- Tests: tests/test_qpaybill_sc_card.py, 13 passing, against 5 real captured bills.
- scripts/backfill_qpaybill_sc_assessed_value.py: calls the adapter directly rather than
  enrich_assessor_card(), because that function's gate (needs-sqft, has-structure, grade)
  would skip nearly every row that needs a value. Writes in batches under board_lock, stages
  patches to logs/ so a lost lock wait can be replayed with --replay.

## Bug found by running it live (not by the fixtures)

The first dry run of 25 parcels filled only 4. Cause: the Map Number regex stopped at the
first whitespace, but Lancaster prints "0120 -00-039.00", so every Lancaster bill failed the
identity guard (a correct rejection of a wrong parse, silently dropping real data). Fixed by
capturing up to the next labelled field; regression test added. After the fix a 500-parcel
sample filled 460 (Lancaster 93, Colleton 96, Orangeburg 94, Edgefield 94, Newberry 83).

The remaining ~8% no-value are bills whose page returns the generic "Online Tax Payment Center"
shell (no value block), seen in Orangeburg, Newberry and Edgefield. These are not applied.

## Backfill status

See the Run log below.

## Run log

Round 1 (--max 500, fair share 100 per county): fetched 500, 460 staged, 40 no-value.
First attempt lost all 460 because another writer (fill_gaston_rod_batch) held the board lock for
the whole 300s wait; the script now stages patches to logs/ and `--replay` writes them without a
refetch. Second attempt wrote them: applied 460/460, matched 460, not_found 0,
unsafe_identity_skipped [], total rows after 680,750 (unchanged).

Board after the round (rows with assessed_value / rows with assessor_card.appraisal from a bill):
Orangeburg 333/4,712 (190), Colleton 1,223/4,440 (194), Newberry 309/2,034 (170),
Lancaster 148/1,593 (147), Edgefield 231/1,076 (190).

Remaining: about 3,800 candidates. Re-run
`BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_qpaybill_sc_assessed_value.py --max 500`
(a filled row drops out of the candidate set, so each run advances; no checkpoint needed).
Each 500-parcel round takes about 10 minutes at the 0.5s per-host pacing.
