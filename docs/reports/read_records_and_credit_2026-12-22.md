# Credit that rests on proof of a read, 2026-12-22

## Decision for the owner: the Greenville unpaid-tax rows (06:30 UTC)

220,842 board rows (22% of the board) came from one county layer that listed parcels which had
not yet paid a bill. Nothing has been changed or removed. Counts are exact, from the central
board.

| | Rows |
|---|---|
| All rows from the layer | 220,842 |
| 2026-cycle bill only (account number starts 2026; not due until January 15, 2027) | 220,016 |
| 2025-cycle account (a prior year still owing) | 770 |
| No account number recorded | 56 |
| Any prior-year amount (2025 account, or a tax-history signal on the row) | 778 |
| Another signal on the same row | 43,963 |
| Only descriptors besides the tax claim (trust, et al, life estate) | 5,143 |
| Tax claim and nothing else | 171,736 |
| **2026 bill only, no prior year, no other signal** | **176,202** |

What the 43,963 "other signals" are: a deed-chain flag on 37,744, a state-prison name match on
5,852, a federal-prison name match on 2,045, a divorce match on 1,823, an estate or heirs name on
5. None is a foreclosure, lis pendens, code case or probate filing; those arrive as rows of
their own from other sources and are not touched by this decision. The prison and divorce
matches are name matches and have not been checked here.

A random 400 verified live on the county's site: 0 confirmed delinquent (95% range 0 to 0.9%),
349 refuted, 38 stale, 13 undecided.

| Line | Board rows | Property rows filled |
|---|---|---|
| Headline (board of 06:18) | 1,009,099 | 74.43% |
| Including jail monitoring credit started 2026-12-22 | 1,009,099 | 75.15% |
| **Excluding the Greenville unpaid-tax rows** | **788,257** | **70.25%** (70.59% with jail monitoring) |

The figure drops without them because these rows are well filled (the layer carries value,
size, bedrooms and deed reference), so they lift the average.

Greenwood has the same problem (40,756 rows, section "The same failure elsewhere" below).
Together the two are 261,598 rows, 26% of the board.

Choices: (1) remove or retype the 2026-only rows now; (2) keep them hidden from lead counts
until January 16 and re-check then, when an unpaid 2026 bill is truly late; (3) leave as is.
Verification of both counties is held until January 16 either way.

---

Scope: the four items from the "work happening but not counted" assignment. All times UTC.
Nothing was reclassified by hand. Where a number moved because a class stopped applying, it is
called out.

## Property-row figure

| Board time | What changed | Property rows filled |
|---|---|---|
| 02:44 | starting point | 73.57% (34,044,318 of 46,275,995 cells) |
| 03:50 | item 2: assessed_value answered negatives | 73.69% |
| 04:55 | items 1 and 2 | 74.47% (34,502,787 of 46,328,891 cells) |

The last step is almost all one column, jail_booking_new, and it carries a caveat (see item 1).
If that column's new credit is set aside, the figure is 73.75%.

The committed matrix carries no closing rate this time. A rate measured across a change in the
crediting rules would count the rule change as work. The last like-for-like rate (321,942 cells
a day) stands until there is a second run under these rules.

## 1. Credit gaps

### How credit by county now works

A lane that reads a whole source for a county writes a **read record** when it finishes a pass:
county, source, time, how many board rows it compared, how many rows the source held, and what
kind of proof it is (`src/foreclosure_scraper/read_records.py`, files in `docs/read_records/`).
The gap matrix credits a county from a record only

- for the columns a county read can settle (the three tax-roll columns, jail_booking,
  jail_booking_new),
- inside the record's period (the jail lane's records last 7 days, and never count before the
  read),
- when the proof is one of three kinds: `lane_pass` (the lane wrote it at the end of its own
  pass), `log` or `roll_file` (written later, citing the file). A lane existing is not proof and
  a record that says so is refused.

A bad line credits nothing and is reported. Tests: `tests/test_read_records.py` (25).

### Tax columns: no county credited

multi_year_delinquent_tax, tax_aging_surfaced, two_year_delinquent: **0 cells credited, 0
counties.** I looked for proof that any county's whole delinquent roll was read after 10/16 and
found none:

- Spartanburg (46,186 rows) and Lexington (32,395): their only roll source is the qPayBill
  listing, which the screen ledger deliberately excludes because it is a capped, page-by-page
  listing that drops rows. A row missing from it is not shown to be paid. The stored qPayBill
  roll files in `logs/` are from September.
- No log, run-health file or stored roll file shows a complete county roll read after 10/16.
  The family jobs that would read them are not running. `docs/source_history.json` stops at
  10/16.
- The tax work since 10/16 is parcel-by-parcel and is already credited row by row.

**Correction.** My last report called Spartanburg and Lexington a credit gap ("the roll was
read, no record exists"). That was wrong. The roll was not read in full, so this is unfinished
work, not uncounted work. The mechanism is ready for the day a lane does read a full roll: it
writes a `lane_pass` record, or a stored roll file is cited as `roll_file`.

### jail_booking (same-county roster match)

The hourly roster lane on VM3 now writes one record per healthy roster after its saves go
through (77 counties in the 04:40 pass). **Cells newly credited: 0.** Every one of those 77
counties was already credited, because the matrix treats a county with at least one match as
read. The records replace that inference with dated proof and will drop the credit if the lane
stops for more than 7 days. The 67 counties still uncredited (97,239 rows) have no roster, or
one that did not come back healthy in that pass.

### jail_booking_new (owner booked in a different county)

This was not a credit gap. The comparison was not running, and its inputs were being used up.

- The column is written only by the cross-county comparison: each roster's *new* bookings are
  compared with every owner on the board. Only the full pipeline ran it.
- The hourly lane records each roster's new bookings in the roster history as it fetches, so the
  next pass no longer sees them as new. It never ran the comparison. Every cross-county match
  since the lane took over the hourly reads was lost.
- Fixed (`scripts/backfill_jail_rosters.py`): after its batches, the lane streams the board
  once, keeps the rows whose owner shares a state, last and first name with a new booking, and
  runs the pipeline's own matcher on them, unchanged (it requires an agreeing middle name).
  Memory stays bounded: only the same-name rows are held.
- First pass with it, 04:40: 27 new booking names on 77 healthy rosters, 688,748 owner rows
  compared in 150 counties, 29 same-name rows, 3 with an agreeing middle name, 3 saved.
- A pass writes a record per county compared only when at least half its rosters were healthy.

Credit, evidence type `lane_pass` for every county:

| | All rows | Property rows |
|---|---|---|
| Counties credited | 91 newly (144 counties hold a record) | |
| Cells credited | 421,378 | 375,185 |
| Largest | Greenville 224,777, Greenwood 41,911, Guilford 16,805, Transylvania 10,052, Charleston 9,846 | |
| Still uncredited | 8,026 rows: 4,353 with no county, McDowell 3,208 and McCormick 465 (their records were refused over a spelling slip, fixed; they come in on the next pass) | |

Two things to weigh before taking this number:

1. **What the credit means.** These owners were compared with the bookings that were new in the
   passes since 04:10 today, and will be on every pass from now on. Bookings that were new
   between 10/16 and today were never compared with other counties' owners and cannot be
   recovered: the rosters no longer mark them as new. The full pipeline's credit has always
   meant the same thing (one run's new bookings), so the standard is the same, but the history
   is thin.
2. **52,715 property cells moved from "not achievable" to filled.** They were classed "no
   source known" or "declined" for jail_booking_new because the county has no readable roster of
   its own (Charleston, Onslow, Orangeburg and others). That class was describing the wrong
   thing: this column compares the county's owners with *other* counties' rosters, which does
   not need the county's own. I did not edit any class; the class stops applying once the cells
   are filled. This is why the achievable total rose.

## 2. assessed_value

A parcel the GIS lane found in the county's layer, where the county's record has no value, is
now a checked negative. **40,976 property cells credited** (remaining 276,746 to 235,770).

Not credited: the 45,109 rows where the lane queried and found no parcel at all. The parent's
85,874 was both groups together. A "no parcel found" can be a parcel-id format miss (the known
trailing-zero matching bug) rather than the county's answer, so it stays uncredited until that
is fixed. Test: `test_assessed_value_answered_negative_is_checked`.

## 3. beds_baths

`scripts/backfill_assessor_card_beds.py`: streams the board, calls the existing card readers
unchanged, saves 100 rows at a time with the board lock held only around each save, stamps
every looked-up row (`raw.assessor_card_check`) so it is not looked up again, writes each save
to the patch export. It lists only readers that are plain HTTP; the browser and
challenge-protected counties cannot be added from the command line. Tests:
`tests/test_backfill_assessor_card_beds.py` (12).

**The pool is 10,738 rows, not 33,000.** My earlier figure counted counties whose reader cannot
give a bedroom count this way: Buncombe (drives a browser), Cherokee (behind a challenge),
Henderson and Laurens (their cards carry no bedroom field).

Sample of 200 on VM3, nothing written: 48 rows got bedrooms and bathrooms (24%), all from four
counties.

| County | Looked up | Bedrooms and bathrooms |
|---|---|---|
| Rutherford | 33 | 22 |
| Cleveland | 34 | 14 |
| Alamance | 32 | 9 |
| Lincoln | 34 | 3 |
| Gaston | 34 (+20 in a second sample) | 0, no card found for any |
| Florence | 33 (+20) | 0, county site did not answer from VM3 or the Mac |

Running on VM3 on the four that yield (`scripts/vm3_assessor_card_beds_loop.sh`, started 04:05).
First run: 800 looked up, card found for 779, bedrooms and bathrooms now present on 270 (34%):
Rutherford 126 of 202, Alamance 76 of 204, Cleveland 42 of 207, Lincoln 26 of 187. About 1,400
rows an hour, so the 10,738 finish in about 7 more hours and should fill about 3,600 rows. A
card with no bedroom count is mostly land or a non-residential building.

## 4. atty_tax_verified_confirmed lane

Measured over the first 68 minutes: 1,600 verdicts, **1,400 rows an hour** (the county site's
pace, one request every 2 seconds).

- The loop alternates Greenville (up to 3,000 rows or 2 hours) and Greenwood (1,000 rows), so
  Greenville gets about 24,800 rows a day while Greenwood is still going.
- Greenwood's 40,756 finish around **December 26**. After that Greenville gets the whole lane,
  about 33,600 a day.
- Greenville's 220,842 (the board count on VM3; 3,397 of them are re-checks done first) finish
  around **December 30**.

Of the first 1,074 Greenville rows checked for the first time: 935 refuted (the county site
shows the tax paid), 78 stale, 61 undecided (no payment date). That is 94% decisive. It is also
87% refuted, on rows that make up about a quarter of the board. These are the first rows in the
sweep's order, not a random sample, so treat the share as an early reading.

## Follow-ups (not done here)

- Gaston card reader: finds no card for the board's parcel ids (0 of 54). The site answers.
- Florence card site: no answer from either machine on 12/22. Recheck before diagnosing.
- assessed_value: the 45,109 "no parcel found" rows wait on the parcel-id matching fix.
- A full delinquent-roll read for Spartanburg and Lexington does not exist yet.

---

# Follow-up, 05:15 UTC

## Property rows, reported as two lines from now on

| Line | Filled |
|---|---|
| **Headline** | **74.20%** (34,343,233 of 46,283,855), board of 05:12 |
| Including jail monitoring credit started 2026-12-22 | 74.93% (34,718,418 of 46,336,570) |

The matrix now computes everything (cells, classes, CSVs, headline) without the cross-county
jail credit and prints that credit as a second line. The second line adds 375,185
jail_booking_new cells, including the 52,715 that the headline counts as not achievable. It
means "these owners are compared with new bookings in other counties from 12/22 on", not
"checked back to October".

The headline was 73.75% at 04:52. The move to 74.20% is not from this work: another session's
lien backfill landed 206,453 cells in the `liens` column in the 05:00 board checkpoint.

## Greenville tax rows: a random sample of 400

Drawn uniformly (fixed seed) from the 220,842 rows of the Greenville unpaid-tax layer, each
verified live against the county's own tax site at the lane's pace, with the queue paused.

| Verdict | Rows | Share | 95% range |
|---|---|---|---|
| Confirmed delinquent | 0 | 0% | 0 to 0.9% |
| Refuted | 349 | 87.3% | 83.6 to 90.2% |
| Stale | 38 | 9.5% | 7.0 to 12.8% |
| Undecided | 13 | 3.3% | 1.9 to 5.5% |

No sampled row has a balance from any year before 2026.

**What these rows are.** 399 of the 400 carry a 2026-cycle account number. South Carolina
county tax bills go out in October and are due January 15. The layer's filter was "tax owed and
no paid date", which between October and mid-January means "has not paid this year's bill yet",
not "delinquent". 325 of the 400 still show the 2026 bill unpaid and not yet due; 75 have paid
since the snapshot.

**The source and its age.** One county ArcGIS layer (`greenville_unpaid_tax_parcels`, on
gcgis.org). All but one sampled row were first seen 2026-12-06, so the snapshot is 16 days old.
The layer was switched off in the code that same day for this reason, and a note of 12/21 in
`arcgis_distress_layers.py` records that the corrected filter (leave out the not-yet-due
cycle) returns 2 rows county-wide. The rows already on the board were left for the owner to
decide. They have not been touched here either.

**What a refuted verdict does to the lead today: nothing.** Verdicts live in the verification
ledger. They reach a row only when the full pipeline attaches them (`apply_verification`) and
re-scores, and that pipeline has not finished since October. On the board now, 58 of the
220,842 rows carry any verdict; 217,422 are graded C and shown as tax liens. When the pipeline
does apply a refuted or stale tax verdict, the tax-lien signal is dropped from the score. The
row is down-scored, not hidden.

**What I changed.** The Greenville half of the verification lane is held until 2027-01-16
(Greenwood continues). A verdict made before the due date says "not delinquent yet" and stops
being true the next day, so 220,000 requests to the county's site now would buy nothing. The
earlier estimate of "Greenville finishes December 30" is withdrawn.

**For the owner.** About 22% of the board (220,842 rows) is a list of Greenville parcels that
had not yet paid a bill that is not yet due. Options: retype or remove them now by the
account-number year, or leave them and re-check after January 15, when whatever is still unpaid
is real. Removing rows needs the owner's word; I have not done it.

## assessed_value: the "no parcel found" group

My label was wrong, and the cause is not the trailing-zero matcher.

- Counted properly (no assessed, market or tax value; GIS marked the row as queried; no
  attribute match recorded): 41,436 property rows.
- Five-zero parcel-id suffix: 162 of the 41,436, and 1 of a random 50. That matcher was already
  widened on 12/09 to 12/16 (any run of trailing zeros, plus a combined variant).
- What the 50 show instead: 28 are marked "no live layer" (the county has no layer wired into
  the attributes lane: Randolph, Davidson, Lee, Duplin, Hoke, Harnett), 16 are marked queried
  with nothing else recorded (Mecklenburg, Clarendon, Orangeburg), 6 were answered from the
  parcel cache, which holds owner and mailing address but no value. 24 of the 50 are land.
- So these rows were never asked for a value. No "miss" is recorded on them, which is why they
  stay uncredited, correctly. The NC ones are in reach of the statewide parcel layer that the
  GIS fill lane on VM3 is already working through.

Nothing was changed or re-run for this item: there was no matcher bug to fix.


---

# The same failure elsewhere (06:30 UTC)

The board's own tax detail already says how many completed late years each row has (the tax
calendar knows each state's due date). A row with zero completed late years is a current bill
that is not late yet. Exact counts, every tax source on the board:

| Source | Rows | Current-cycle bill only |
|---|---|---|
| Greenville unpaid-tax layer | 220,842 | 220,016 by account year (160,928 marked zero late years, 59,734 with no year recorded) |
| **Greenwood delinquent roll (corebtpay)** | 40,756 | **39,862** |
| Mitchell NC tax | 470 | 419 |
| Florence SC delinquent tax | 1,828 | 184 (1,640 more have no year recorded) |
| Greenville tax distress | 1,090 | 82 with a 2026 bill and no late-year count |
| qPayBill roll (19 SC counties) | 39,046 | 32 |
| LiensNC | 57,810 | 52 (57,598 have no year: these are filed liens, not bills) |
| NC county tax (ptscloud) | 29,753 | 16 |

Every other tax source has none: their rows are 2025 or older bills, which were already late
when read (North Carolina bills are late after January 5, South Carolina after January 15).

**Greenwood, random 100 verified live:** 2 confirmed (95% range 0.6 to 7%), 98 stale: 69 not
yet delinquent, 26 paid since the snapshot, 3 no longer found. Same failure as Greenville, on
rows first seen this month. The Greenwood half of the verification lane is now held until
2027-01-16 as well, so that lane is resting. Before the hold it had checked about 2,000
Greenwood rows in sweep order.

A second Greenwood defect, not fixed here: the stored balance repeats the same bill many times
(one sampled row lists one 2026 bill eleven times and sums it), so Greenwood balances are
overstated.

I used the exact counts above instead of a live random 100 for the other sources: the count is
complete where a sample would be an estimate. The one thing it cannot see is a row with no year
recorded (Florence 1,640, Greenville 59,734); Greenville's are settled by the account number,
Florence's are not settled.

# assessed_value for the North Carolina rows never asked (06:50 UTC)

DONE_LEDGER had no entry. The lane for this already exists and was running on VM3: the
statewide parcel-layer fill (`scripts/backfill_gis_fill_boardwide.py`). It was stalled.

- On VM3's board, 26,549 North Carolina rows are in this group; 25,100 are eligible for the
  fill and had never been stamped by it.
- The loop took 1,500 rows a round with a 240-second budget. The rows left are the ones the
  statewide layer does not match on the exact parcel id, so they need the slower second pass
  (12 parcels a request, about 6 seconds each). The budget ran out before that pass, nothing was
  stamped, and the next round took the same 1,500 rows. The last 20 iterations saved nothing;
  the lane had screened 11,027 rows in total before stalling.
- Sample of 200 from the head of the queue, nothing written, with time for the second pass:
  all 200 settled in 425 seconds. 191 are not in the statewide layer, 9 were found by the second
  pass, 1 got a value, 5 a deed reference.
- Fix: the loop on VM3 now takes 150 rows a round with a 420-second budget (one line; the old
  script is saved in `~/bak_1222b/`). That loop was started by another session and its script
  exists only on VM3, so this is a change to someone else's lane: it was producing only load.

Expectation, stated plainly: the head of the queue is mostly parcels the statewide layer does
not hold, so the first hours will stamp "not found" far more often than they fill a value. The
yield on the rest of the 25,100 is not known yet. At about 1,700 rows an hour the group takes
roughly 15 hours.
