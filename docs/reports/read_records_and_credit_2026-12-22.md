# Credit that rests on proof of a read, 2026-12-22

**Rules checked (2026-12-22):** `docs/DPA_LEAD_RULES.md` Parts 1 to 7 and `docs/DPA_OPERATING_PLAYBOOK.md` in full (tax: playbook lines 143, 311, 441; rules 2.1 and Part 3). The gap between those rules and the code is in `docs/reports/dpa_gap_table_2026-12-22.md`. Findings below written before that reading do not cite them.

## Three decisions for the owner (nothing below is applied)

| Decision | Rows affected | Left with no signal at all | Recommended setting |
|---|---|---|---|
| Prison and jail matches need a second agreeing field | 35,341 lose the signal | 5,232 | Adopt. Every one rests on first and last name only; 0 of 14 read by hand were usable, and all 10 read that the rule keeps were real. |
| Divorce must be filed after the owner acquired the property, and recently | 668 lose it with the after-acquisition rule alone; 988 with a 5-year limit added; 1,286 with 3 years; 1,448 with 2 years (of 1,955 scoring now, on the narrowed name rule) | 1 (5 years) to 4 (2 or 3 years) | After acquisition plus 5 years. The scorer already gives a filing within 3 years twice the weight of an older one, so a 5-year limit removes stale events without discarding recent ones. |
| Relabel Greenville and Greenwood current-year tax rows as "bill not yet due" | 259,869 marked; 89,431 Greenville rows go WARM to COLD | 250,954 | Relabel now, re-check after January 16, 2027 and restore the ones still unpaid. Needs the new type added first (five small changes, listed below). |

Already fixed, not a decision: the divorce signal took its date from any case on the row (see
"Divorce date fix" and "Divorce fix, second round" at the end). The divorce row was re-measured
on the narrowed name rule.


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

---

# Prepared while the owner decides (07:20 UTC)

No Greenville or Greenwood row was retyped, removed or re-scored. One data fix was applied
(Greenwood balances, below).

## 1. Ingest guard

`src/foreclosure_scraper/tax_ingest_guard.py`. A tax_lien or tax_sale row from a property-tax
source is withheld at ingest when every unpaid year it names is not late yet. The due dates are
the ones already in `tax_calendar` (one table: North Carolina late from January 6, South
Carolina from the day after January 15, county overrides only with evidence). A row that names
no year is kept and counted, never withheld. The count withheld, by source, is logged.

- It runs in both ways a row reaches the board: the pipeline's filter chain and
  `append_new_rows()`, which every standalone script uses.
- A withheld row comes back by itself: the day after the due date the same source's still-unpaid
  bill is late and the rule no longer matches.
- Tests: `tests/test_tax_ingest_guard.py` (11), plus the 377 existing tests that touch the append
  path, the Greenwood reader and the calendar, all passing.
- Greenville layer: still switched off in code (commented out since 12/06). Greenwood: no
  scheduled job or running process reads it on the Mac or any of the three VMs; if someone runs
  it by hand before January 16 the guard withholds the 2026-only rows.

## 2. Relabel tool, dry run

`scripts/relabel_current_cycle_tax_rows.py`. It has no apply step (`--apply` is refused). The
plan and undo file it wrote (one line per row: key, patch, undo) is local only, in
`data/undo/`, because it holds row contents.

| | Greenville | Greenwood |
|---|---|---|
| Rows from the source | 220,842 | 40,756 |
| Would be marked "current-year bill unpaid" | 220,007 | 39,862 |
| Left alone: a prior year is owing | 779 | 894 |
| Left alone: no year recorded | 56 | 0 |
| Marked rows that keep another signal | 7,551 | 1,333 |

What changes on a marked row:

- **Type:** tax lien to "tax_bill_not_due". That is a new type; adding it to the type list is
  the one code change an apply would need. Not made.
- **Score and tier**, recomputed by the real scorer with and without the tax claim:

| | Rows |
|---|---|
| Greenville: WARM to COLD | 89,432 |
| Greenville: COLD stays COLD (score falls by the tax claim's 20 points) | 130,394 |
| Greenville: WARM stays WARM | 181 |
| Greenwood: COLD stays COLD, score unchanged | 39,862 |

  The scorer already gives the Greenwood rows no tax credit, because their own tax detail says
  zero late years. Greenville's rows carry no such detail, which is why they still score as tax
  liens. Signals lost: tax_lien and recorded_debt on 219,090 rows. Signals that remain: a prison
  name match on 7,176 and a divorce match on 1,843.
- **Grade:** unchanged. The A to F grade rates the deal (value, location, risk), not the tax
  claim.
- **Dashboard:** the dashboard API has no score or tier cut-off, so a marked row stays visible.
  What changes is the type it is filed under and its tier.

One caution: the tier stored on 259,805 of these rows differs from what today's scorer computes
for the same row before any relabel. The stored tiers come from an older scoring run, so part
of any visible change would come from re-scoring alone.

Ten rows, before and after (parcel id, tier, score, signals):

| County | Parcel | Before | After |
|---|---|---|---|
| Greenville | 0505010201004 | COLD 20: recorded_debt, tax_lien | COLD 0: none |
| Greenwood | 6856121724000 | COLD 8: incarceration | COLD 8: incarceration |
| Greenwood | 6885869289000 | COLD 0: none | COLD 0: none |
| Greenwood | 6847814309000 | COLD 8: incarceration | COLD 8: incarceration |
| Greenwood | 6845830938000 | COLD 0: none | COLD 0: none |
| Greenwood | 6856152683000 | COLD 8: incarceration | COLD 8: incarceration |
| Greenwood | 8912000 | COLD 0: none | COLD 0: none |
| Greenwood | 6829321486000 | COLD 8: incarceration | COLD 8: incarceration |
| Greenwood | 6865405734000 | COLD 0: none | COLD 0: none |
| Greenwood | 6846855847000 | COLD 8: incarceration | COLD 8: incarceration |

All ten would change type; the first is the typical Greenville case. The examples lean to
Greenwood because of how the tool picks them; the counts above are the full picture.

**Second mode (`--mode promote`), for after 2027-01-16.** It reads the plan and the tax
verification ledger and sorts marked rows: confirmed still unpaid by a check made on or after
the due date (restore to tax lien), checked after the due date and not confirmed (stay marked,
or remove), or not yet checked. Run today it reports 256,969 with no verdict and 2,900 whose
verdict predates the due date, so nothing would be restored yet, as expected.

## 3. Greenwood balance defect: fixed and applied

- **Cause:** the reader searches the county portal by name prefix and the same bill comes back
  under several prefixes. The parcel's total summed every copy.
- **Reader fix:** `distinct_bills()` keeps one of each (account, year, amount, status), with a
  test.
- **Extent:** 39,856 of the 40,756 Greenwood rows repeated a bill (236,253 bills listed, 41,844
  distinct). Balances were overstated by $470,606,125.98 in total; one row showed $857,817 for a
  $77,983 bill.
- **Applied** to the central board through the routed patch path
  (`scripts/fix_greenwood_corebtpay_balance.py --apply`): 39,856 rows corrected. A second dry
  run finds none left. Only the bill list and the amounts that equalled the old total were
  changed; an undo file with the old blocks is in `data/undo/` (local).
- The VM boards (VM1, VM3) still hold the old balances. The same script corrects them when run
  there; I have not run it on the VMs.

## 4. The name matches on the Greenville rows, checked by hand

First, the labels the system itself puts on them (all Greenville layer rows):

| Match | Rows | How it was made |
|---|---|---|
| State prison | 5,852 | every one labelled "name only, low": first and last name, nothing else |
| Federal prison, shown as in custody | 2,045 | every one "name only, low" |
| Federal prison, released | 13,736 | every one "name only, low" (not counted as a signal) |
| Divorce case found | 23,593 | 7,614 middle name agrees, 7,249 middle name conflicts, 8,730 cannot tell |

Twenty-one rows read one by one (7 federal, 7 state prison, 7 divorce with a case and no
conflict). No names are given here.

- **Federal (7):** all first-and-last-name only. All seven people were released, between 1998
  and 2021, from facilities in Sacramento, Chicago, New York, Phoenix, Long Beach, Philadelphia
  and West Virginia. Nothing ties any of them to the Greenville owner. Usable: 0 of 7.
- **State prison (7):** two were the federal match again. The other five are one-result
  searches on common names with no middle name, age or address compared. One owner is a
  revocable trust; one has owned the parcel since 1970. Corroborated: 0 of 7.
- **Divorce (7):** the middle name agrees on 5, so those are probably the right person, and 2
  cannot be told apart (one owner name matches three different people's cases). As a reason to
  sell now, none holds up: the filings are from 1996 to 2017, and on 4 of the 7 the divorce was
  filed before the owner bought the property.

Reading: the prison matches on these rows should not keep a row on the board as a lead. They
are what a first-and-last-name search returns on 220,000 ordinary homeowners. The divorce
matches often find the right person but an old event; a date rule (filed within the last two
or three years, and after the owner acquired the property) would remove most of them. I have
not changed how either is scored.

---

# Follow-up: VM balances, name-only matches board-wide, relabel examples

## Greenwood balances on VM1 and VM3

Same script, copied by scp with the fixed reader, dry run first on each machine. Each dry run
matched the central board exactly (39,856 rows to correct, $470,606,125.98 overstated). Applied
through the routed patch path on both: 39,856 rows corrected on VM3 and 39,856 on VM1, the board
the live dashboard reads. Each VM keeps its own undo file in `data/undo/`.

## Name-only prison and jail matches, whole board

`scripts/name_match_rule_dry_run.py` (read only; it changes no row and no scoring code).

How the scorer treats them today: a state or federal prison match adds 8 points for as long as
the block is on the row, whatever its confidence label. A county-jail match counts while the
booking is in custody. A federal match shown as released does not score.

| Match resting on first and last name only | Rows | Of those, no other signal |
|---|---|---|
| State prison (NC 16,963 and SC 11,485 blocks; scoring today) | 27,809 | 4,126 |
| Federal prison, in custody (scoring today) | 7,358 | 1,011 |
| County jail, name only (scoring today) | 131 | 64 |
| Federal, released (not scoring today) | 64,460 | 6,091 |

For comparison, matches with a second agreeing field: county jail with middle name agreeing
495; prison matches where a jail booking on the same row agrees on middle name 100; rows that
are themselves jail booking records 395. No state or federal prison match on the board has a
second field of its own.

**Proposed rule P1 (dry run):** a prison or jail match scores only with a second agreeing
field of its own. A row whose prison match is name-only keeps the signal only while a jail
booking that agrees on middle name, or the row's own booking record, is still in custody.

| Under P1 | Rows |
|---|---|
| Lose the prison/jail signal | 35,341 |
| of those, left with no signal at all | 5,232 |
| Keep it | 947 |

What could not be counted: the second fields you listed other than middle name. The state and
federal blocks store no age, birth year or county of conviction, the state blocks store no
release date, and rows hold no owner birth year to compare with. Counting those variants
needs the prison lookups re-run with those fields kept. So today the only usable second field
is the middle name, and no prison match has it.

**Released cut-off (federal only, where a release date exists):** of 64,460 released matches,
42,092 were released more than 10 years ago, 5,637 between 5 and 10, and 16,731 within 5
years; 21,784 were released before the present owner acquired the property. None of these
score today, so a cut-off changes what is displayed, not the score.

## Divorce, whole board

33,424 rows carry a divorce case (stored label: middle name agrees 10,405, conflicts 8,774,
cannot tell 14,245). 2,370 score today, 10 of them with no other signal; the rest are already
screened out by the middle-name rule or by the 7-year window.

A defect found while counting: the scorer asks whether any case on the row agrees on middle
name, then takes the newest filing date of any case on the row. An owner with a common name
can have a dozen other people's cases attached, so someone else's recent divorce can supply
the date.

| Rule (each adds to the one above) | Keep | Lose |
|---|---|---|
| Today | 2,370 | |
| D0: date taken from the agreeing case only (7-year window as now) | 2,000 | 370 |
| D1: and filed after the owner acquired the property | 1,113 (plus 241 with no acquisition date, kept) | 1,016 |
| D2: and within 5 years | 990 | 1,380 |
| D2: and within 3 years | 687 | 1,683 |
| D2: and within 2 years | 520 | 1,850 |

## Twenty rows that would keep a signal, read by hand

**Prison and jail (10 kept under P1):**

- 6 are county-jail matches where first, middle and last name all agree, the arrest was
  between August and December 2026, the booking is still in custody and the jail is in the
  property's own county. Sound: 6 of 6.
- 3 are rows that are themselves jail booking records. Custody is real by construction. They
  name no property owner, so they are not property leads on their own.
- 1 is a name-only state prison match on a row whose jail booking agrees on middle name. The
  jail booking is real; the prison claim on top of it is still uncorroborated.

All 10 rest on a real jail booking. None depends on the name-only prison match.

**Divorce (10 kept under D0, D1 and a 3-year window):**

- 9 are the right person on the evidence: the full middle name agrees on 5, both co-owners
  are the two parties to the case on 3, and an initial agrees on an uncommon surname on 1.
  All 9 were filed in 2024 to 2026 and after the owner acquired the property. One of the 9 has
  a "Jr" on the owner and none on the case, so it could be father and son.
- 1 looks wrong: a very common name where the middle initial agrees with three different
  people's cases.

Reading: P1 removes what the earlier hand check found to be noise (0 of 14 usable) and what it
keeps holds up. The divorce rules keep mostly real, recent events. The remaining weak spot is
initial-only agreement on a common name; requiring the full middle name, or both co-owners as
parties, when a row's cases name more than one person would close it. I have not changed any
scoring code: these are proposals with counts.

## Relabel tool: even examples, and what the new type needs

The example picker now shows five rows from each county. Counts are unchanged apart from
movement on the live board since the first run (Greenville WARM to COLD 89,431).

| County | Parcel | Before | After |
|---|---|---|---|
| Greenville | 0505010201004 | COLD 20: recorded_debt, tax_lien | COLD 0: none |
| Greenville | 0521010103201 | WARM 28: recorded_debt, tax_lien | COLD 8: none |
| Greenville | 0568020100507 | COLD 20: recorded_debt, tax_lien | COLD 0: none |
| Greenville | 0580020100401 | WARM 28: recorded_debt, tax_lien | COLD 8: none |
| Greenville | 0573010100510 | WARM 28: recorded_debt, tax_lien | COLD 8: none |
| Greenwood | 6867519299000 | COLD 0: none | COLD 0: none |
| Greenwood | 6855178503000 | COLD 0: none | COLD 0: none |
| Greenwood | 6879882078000 | COLD 0: none | COLD 0: none |
| Greenwood | 6844684680000 | COLD 0: none | COLD 0: none |
| Greenwood | 6856121724000 | COLD 8: incarceration | COLD 8: incarceration |

All ten would change type from tax lien to "tax_bill_not_due". Greenville rows are grade C and
Greenwood rows grade D, before and after.

What the "tax_bill_not_due" type needs so it does not appear under tax liens (none of it done):

1. **Type list** (`models.ListingType`): a new member. This must ship to every machine before
   any row is retyped, because every reader that validates rows would reject an unknown type.
2. **Dashboard filter** (`docs/index.html`, the type drop-down): its own option, "Tax bill not
   yet due". The filter is an exact match in both the dashboard and the API, so a retyped row
   drops out of "Tax lien" by itself; without the new option it would be reachable only under
   "All types".
3. **Scoring** (`distress_score`, and the dashboard's own signal table): the new type must not
   be listed as a signal. A row's type is itself scored, and tax lien counts as a financial
   signal.
4. **January re-check** (the tax verifiers' row test and the ingest guard's type list): both
   must still accept the marked rows, or the check that the promote mode depends on would skip
   them.
5. **Display**: a colour for the type pill; the label is derived from the value.

The row's identity key does not include the type, so a retype can go through the normal patch
path. Still no apply step in the tool.

---

# Divorce date fix (applied to the scorer)

**Bug:** the divorce signal checked whether any case on the row agreed on middle name, then
used the newest filing date of any case on the row, including other people's.

**Fix** (`distress_score._divorce_signal`, `name_normalize.caption_case_agrees`):

- The date now comes only from a case that is the owner's own.
- When a row's cases name more than one person with the owner's first and last name, a
  matching initial is no longer enough. The case counts only if the owner's full middle name
  equals the party's, or both sides of the case are named in the owner string (the two
  co-owners divorcing each other).

Tests: `tests/test_divorce_signal_own_case_date.py` (5). The first one fails under the old
behaviour (checked).

| Central board | Rows |
|---|---|
| Scored a divorce before | 2,392 |
| Score a divorce after | 1,795 |
| Lost: another person's case supplied the date | 372 |
| Lost: several people on the row and only an initial agreed | 225 |
| Gained | 0 |
| Lost and now have no signal at all | 4 |

The second group is larger than the single case that prompted it. Some of those 225 are
probably the right person (an initial agreeing on a case that names the same surname as the
owner), so that rule trades a few real matches for removing the wrong ones.

Two limits:

- This changes what the scorer computes. The tier and signals already stored on those 597
  rows stay as they are until the rows are next re-scored; the full pipeline that does that
  has not run since October.
- The South Carolina divorce enricher makes the same any-case check when it stamps a row. I
  have not changed it.

# Coverage lanes (VM3)

| Lane | Since | Result |
|---|---|---|
| Statewide parcel-layer fill (NC) | restart at 06:40 UTC, 9 passes | 4,050 rows screened and saved: 2,538 deed references, 1,764 legal descriptions, 68 assessed values, 3 acreages |
| Assessor-card bedrooms (Rutherford) | start, 8 runs | 6,400 cards looked up, 3,241 rows gained bedrooms and bathrooms, 7,635 rows saved in all; 3,535 targets left |
| Jail rosters with cross-county comparison | 6 passes | 138 new booking names compared against 688,748 owner rows; 7 rows saved from them; 2 to 8 rows updated per ordinary pass; read records held for 223 counties |

---

# Divorce fix, second round: rule narrowed, stored scores corrected, enricher fixed

## The several-people rule, read by hand

The first version refused an initial-only match whenever a row's cases named more than one
person with the owner's first and last name. Rows it removed, read one by one:

- First draw, 12 rows: 2 clearly the right person (one a clerk's two spellings of the same
  middle name against the same spouse; one where the co-owner is the other party in an
  earlier case), 5 probably right (one candidate with the owner's initial among unrelated
  others), 3 could not be told, 2 wrong.
- More than a quarter were right, so the rule was narrowed.

**Narrowed rule** (`name_normalize.caption_case_agrees`):

1. The case must agree on the middle initial, as before.
2. Where owner and party both carry a whole middle name, the names must be equal ("Keith" is
   not "Kyle").
3. Only people who fit the owner's middle name count as rivals. If two or more different
   people fit, the case counts only when the whole middle name is equal or both co-owners are
   the two parties. Two same-name parties facing the same spouse are one person.

Second draw, 20 rows with several same-name people on them, under the narrowed rule:

- 16 kept: 9 clearly the right person (whole middle name equal, or both co-owners are the
  parties) and 7 probably right (the only person on the row with the owner's initial).
- 4 removed: 2 clearly a different person (different whole middle name), 1 where two people
  fit the initial and it cannot be told, 1 probably the right person lost to a spelling
  difference in the middle name.

## Re-measured on the central board

| | Rows |
|---|---|
| Scored a divorce before any fix | 2,410 |
| Score a divorce now | 1,932 |
| Lost: another person's case supplied the date | 375 |
| Lost: the name rule (two or more fit the initial, or whole middle names differ) | 103 |
| Gained | 0 |

(The first round's figures were 2,392 before and 1,795 after; the board gained divorce stamps
in between, and the narrowed rule keeps 137 more rows.)

## Stored scores corrected

`scripts/rescore_divorce_date_fix.py`, dry run first, undo file, routed patch path.

Of the 478 rows that lose the signal, only 69 had a stored score listing the divorce. 408 have
never been scored at all and 1 has a stored score with no divorce in it, so nothing stored on
those came from the bug and they were left alone.

| | Central board | VM1 (dashboard) |
|---|---|---|
| Rows that lose the signal | 478 | 67 |
| Stored score listed the divorce: re-scored | 69 | 64 |
| Tier stays COLD | 28 | 23 |
| Tier stays WARM | 35 | 33 |
| WARM to COLD | 2 | 2 |
| COLD to WARM | 4 | 6 |

Each re-scored row got a fresh score for its whole parcel group from the real scorer. The
COLD to WARM rows moved for reasons other than the divorce: their stored scores were from an
older scoring run and other signals on the row have changed since. Undo files are in
`data/undo/` on each machine.

## Enricher

`enrichment_sc_divorce._apply` now stamps the divorce category only when at least one case is
the owner's own by the same test, and records `own_case_count` on the row. Test added. The
fixed scorer, name helper and enricher were copied to VM1 and VM3 (their copies matched the
Mac's pre-fix files; old copies kept in `~/bak_1222c`). A divorce backfill already running
picks the change up at its next restart; I did not restart any.

---

# Unscored and stale rows, and a scoring pass that does not need the pipeline

## 1. How much of the board has a score (central board, read only)

`scripts/score_coverage_survey.py`. "Fresh score" below is the real scorer run on the row by
itself: exact for a row alone on its parcel (99% of rows), approximate for the rest.

| | Rows |
|---|---|
| Board | 1,009,099 |
| No stored score or tier | 455,128 (45%) |
| Stored score matches a fresh one | 501,916 |
| Stored score, same tier but a different signal list | 33,805 |
| Stored score with the wrong tier | 18,250 |
| Stored score on a row stamped by an enrichment or check since the last full run (October 16) | 421,104 |

A stored score carries no date, so "stale" is measured by comparing with a fresh score. The
wrong-tier rows: 15,449 stored COLD that score WARM now, 2,737 stored WARM that score COLD, 41
that score HOT now (8 from COLD, 33 from WARM), and 23 stored HOT that no longer are.

**Unscored rows, by what a fresh score gives them:**

| | All sources | Leaving out the two held tax sources |
|---|---|---|
| Unscored | 455,128 | 194,422 |
| With at least one scoring signal | 407,176 | 185,855 |
| Would be WARM | 93,084 | 3,465 |
| Would be HOT | 0 | 0 |

The two held sources are the Greenville and Greenwood current-year tax rows (260,706 of the
unscored). 89,616 Greenville rows would score WARM on a bill that is not late yet, which is
the owner's open decision.

Signals on the unscored rows: tax lien 251,436; senior or disabled exemption 107,064;
distressed 18,956; name-only prison or jail match 15,713; estate lead 14,142; life estate
9,381; probate deed 6,385; judgment lien 6,235; vacant lot 4,325; divorce notice 1,913; lien
claim 1,834; probate notice 1,726; divorce 1,537; code enforcement 1,082; lis pendens 996;
foreclosure sale 195; tax sale 138; bank-owned 102.

**By month first seen:**

| First seen | Rows | Unscored | Unscored that would be WARM | Stored tier wrong |
|---|---|---|---|---|
| Before June 2026 | 1,484 | 871 | 1 | 109 |
| June to September | 208,132 | 72 | 3 | 10,068 |
| October | 261,451 | 27,351 | 252 | 7,430 |
| November | 162,040 | 127,432 | 3,101 | 469 |
| December | 375,992 | 299,402 | 89,727 | 174 |

Nearly everything landed since the last full run is unscored; nearly all the wrong tiers are
on rows from before it.

**By source** (84 of 246 sources have unscored rows; the largest):

| Source | Rows | Unscored | Would be WARM | Stored tier wrong |
|---|---|---|---|---|
| Greenville unpaid-tax layer (held) | 220,842 | 220,011 | 89,616 | 35 |
| York homestead | 78,968 | 78,965 | 0 | 0 |
| Greenwood tax roll (held) | 40,756 | 40,695 | 3 | 0 |
| Lexington homestead | 28,453 | 28,099 | 69 | 0 |
| Mecklenburg delinquent tax | 20,786 | 20,786 | 105 | 0 |
| NC metro demolition permits | 13,858 | 13,846 | 27 | 0 |
| SC heir and estate parcels | 17,218 | 11,158 | 162 | 1,612 |
| NC public tax (ITS) | 25,949 | 7,690 | 2,296 | 571 |
| NC eCourts judgment liens | 19,450 | 5,698 | 0 | 0 |
| NC eCourts lis pendens | 21,078 | 5,551 | 0 | 7 |
| qPayBill delinquent roll | 39,046 | 0 | 0 | 5,270 |
| NC ptscloud delinquent tax | 29,753 | 288 | 37 | 2,388 |

## 2. What the dashboard does with an unscored row

- No tier badge.
- In the default sort (live deadline first, then tier, then grade) it ranks with COLD.
- Every option of the Distress filter ("HOT only", "HOT + WARM", "Stacked 2+ signals") drops
  it, because the filter rejects any row with no stored score.

So leads are hidden, but not many good ones outside the held sources: 3,465 unscored rows
would be WARM (2,296 of them from one NC tax source) and none would be HOT. The larger
effect is the stale side: 15,490 rows are shown COLD that would score WARM or HOT today.

## 3. Scoring-only pass: design, sample and estimate

`scripts/score_board_streaming.py` (dry run by default; `--apply` is refused without
`--sample-rows`).

1. One light database query reads id, state, county, parcel, key and street address of every
   row. That is enough to form the scorer's own parcel groups and the board-wide list of
   over-shared parcel keys. The board is never loaded.
2. Parcel groups are taken in batches of about 5,000 rows. Each batch's records are read by
   id, verdicts are attached with the pipeline's own function, and the batch is scored by the
   pipeline's own scorer, so each group gets what a whole-board pass would give it.
3. Rows whose score or verdict list changed are patched by key under the board lock, after
   their old values are appended to an undo file.

**Sample on VM3 (5,000 rows of random parcel groups, applied to VM3's board):**

| | |
|---|---|
| Planning query | 16 seconds for 985,244 rows |
| Read, verdicts and scoring | 8 seconds; about 37,000 rows a minute |
| Writing | 3,699 rows in 16 seconds; about 13,500 rows a minute |
| Peak memory | 2.0 GB |
| Rows changed | 3,816 (score changed on 2,854; verdict list changed on 1,512) |
| Rows a verdict was attached to | 1,534 |
| Left alone: shares a key with rows that get a different result | 117 |
| Second dry run after the apply | 0 rows left to patch |

Tier movement in the sample:

| Stored | Scored now | Rows |
|---|---|---|
| COLD | COLD | 2,267 |
| none | COLD | 1,852 |
| none | WARM | 434 |
| WARM | WARM | 345 |
| COLD | WARM | 53 |
| WARM | COLD | 49 |

The undo file for the sample is on VM3 in `data/undo/`. Nothing beyond the sample was written.

**Whole-board estimate (VM3-class machine):** about 27 minutes to score and about 55 minutes
to write, at 2 GB of memory. Roughly three quarters of rows would change, most of them by
gaining a first score or a verdict list.

**Limits to decide on before a whole-board run:**

- **The held tax rows.** A whole-board pass today would give about 89,600 Greenville
  current-year rows a WARM tier and make them visible under "HOT + WARM". The pass has an
  option to leave sources out; a second sample with both held sources left out gave 24
  unscored rows WARM out of 1,348, against 434 of 2,286 with them in.
- **Rows that share a key.** The patch path writes by key. About 3% of rows (32,750 on VM3,
  mostly rows keyed by a shared web address) share a key with rows on other parcels and are
  left alone when their results differ. Scoring those needs a write by row id, which the
  database layer does not offer yet.
- **Price cuts.** That one signal needs the previous run's snapshot, which this pass does not
  have. It touches only listing-service rows (22 of the 5,000).
- **All-sold parcels.** The scorer removes the score there and a patch cannot delete a field;
  those rows are left alone and counted (none in the sample).
- **No date on a score.** Adding a scored-on date to each stored score would let staleness be
  read directly next time. Not done: it changes the stored format.
- The central board was not sampled, because the Mac is at its memory limit. The estimate
  assumes it runs on a VM-class machine against that machine's board.

---

# Scoring pass on VM3: whole board minus the two held tax sources

Run on VM3's own board with `scripts/score_board_streaming.py`, Greenville layer and Greenwood
left out (261,599 rows with the other rows on their parcels). 723,645 rows scored in 22
minutes and 692,720 written in 10 minutes, at 2.5 GB peak memory. Undo file and the log of
every tier move are in `data/undo/` on VM3.

Each score written now carries one added field, `distress_stack.scored_on` (the day it was
computed). The dashboard and the Python readers pick named fields out of a score and ignore
the rest; a test covers the Python side.

## The hand-check was not clean, and what I did about it

Two classes of row were wrong after the first run. Both are now held by the pass (the stored
score is kept and the row is counted), with tests, and the affected rows on VM3 were put back
from the undo file (1,686 rows).

- **A paid or refuted verdict that expired.** A row checked in October and found paid (or the
  claim found wrong) had its tax signal switched off. Those verdicts last 30 days. Nothing
  re-checked the row, the verdict lapsed, and a fresh score brought the tax signal back:
  1,598 rows, 1,149 of them moved COLD to WARM and 4 to HOT. 602 of the COLD to WARM ones are
  also marked as dropped from their source list. Time passing does not un-pay a bill, so the
  pass now keeps the stored score on these rows; they need a re-check, not a tier.
- **Price cuts.** 88 rows would have lost a price-cut signal the pass cannot compute. Held.

This second class I had flagged as a limit; the first I had not anticipated. It is how the
pipeline's own scorer treats an expired verdict, so a full pipeline run would do the same.

## Tiers before and after (the 723,645 rows scored)

| Tier | Stored before | On the board after |
|---|---|---|
| none (unscored) | 193,456 | 2,051 |
| COLD | 453,159 | 639,038 |
| WARM | 76,905 | 82,377 |
| HOT | 125 | 180 |

Movement as the run computed it (before the 1,686 rows were put back):

| Stored | Scored | Rows |
|---|---|---|
| COLD | COLD | 438,284 |
| none | COLD | 189,977 |
| WARM | WARM | 67,025 |
| COLD | WARM | 14,867 |
| WARM | COLD | 9,819 |
| none | WARM | 3,467 |
| HOT | HOT | 103 |
| WARM | HOT | 61 |
| HOT | COLD | 15 |
| none | HOT | 12 |
| COLD | HOT | 8 |
| HOT | WARM | 7 |

Other counts: verdicts were attached to 301,720 rows; 230,977 scores were confirmed unchanged
and got only the date; 27,739 rows share a key with rows that get a different result and were
left alone; 3,186 more (512 keys) were refused by the patch path as weak keys. A second full
dry run after the restore finds nothing left to write except those.

**Why rows moved COLD to WARM (14,867):** a vacant-lot signal added since October 6,726; same
signals with a confirming verdict or a changed equity test 3,358; recorded debt added 1,172;
a name-only prison match added 1,118 (1,239 counting those with another new signal); tax
signals 1,221 (of which the expired-verdict rows, now put back).

**Why rows moved WARM to COLD (9,819):** 7,295 carry a live paid or refuted verdict that
removed the tax signal; the rest are sale dates that have passed, or the same signals with a
changed equity test.

## Hand-check: 20 rows COLD to WARM

| Judgment | Rows |
|---|---|
| Sound: a confirming verdict raised the score (tax 4, code enforcement 1) | 5 |
| Sound: a real signal added since October (vacant lot 6, recorded debt 3, probate deed 1) | 10 |
| Wrong: expired paid verdict (now held and put back) | 2 |
| Rests on a name-only prison match (the owner's open decision) | 2 |
| Same signals, score 12 to 20, no verdict: follows from the absentee rule, not checked further | 1 |

## Hand-check: 10 rows WARM to COLD

| Judgment | Rows |
|---|---|
| Sound: a live paid verdict removed the tax signal | 7 |
| Sound: the sale date has passed | 1 |
| Same or higher score but COLD: a score of 28 needs the equity test, which these two lis pendens rows no longer pass; not checked further | 2 |

## Every row that newly scores HOT (81 in the run; 77 stand)

Rows 1 to 4 below with a stale or refuted tax verdict are the four expired-verdict rows; they
were put back to COLD. Where they come from: 39 are Rutherford wildfire-area tax rows (tax
lien, vacant lot, often an estate), 18 are SC lien-registry rows, and the rest are single
rows from tax, heir, foreclosure and listing sources. 8 of the 81 list a name-only prison
match among their signals; none lists a divorce.

| # | From | Source | County | Parcel | Score | Signals | Verdicts |
|---|---|---|---|---|---|---|---|
| 1 | COLD | arcgis_distress.spartanburg_city_tax_sale | Spartanburg SC | 7-08-15-019.00 | 30 | distressed_condition, recorded_debt, tax_sale, vacant_lot | tax_lien stale |
| 2 | COLD | buncombe_delinquent_tax | Buncombe NC | 966970693900000 | 36 | distressed_condition, recorded_debt, tax_lien | comps confirmed, elderly_disabled refuted, tax_lien stale |
| 3 | COLD | buncombe_delinquent_tax | Buncombe NC | 969692593900000 | 38 | recorded_debt, tax_lien, vacant_lot | comps confirmed, tax_lien refuted |
| 4 | COLD | buncombe_delinquent_tax | Buncombe NC | 972391705200000 | 42 | tax_lien, vacant_lot | comps confirmed, tax_lien refuted |
| 5 | COLD | rutherford_wildfire_tax | Rutherford NC | 1610932994 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | comps unconfirmed, heir_roll confirmed |
| 6 | COLD | rutherford_wildfire_tax | Rutherford NC | 1620638260 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | comps unconfirmed, heir_roll confirmed |
| 7 | COLD | sc_dew_lien_registry | Horry SC | 35209030350 | 30 | recorded_debt, tax_lien, vacant_lot | none |
| 8 | COLD | zillow_foreclosures | Pickens SC | 4180-00-49-9912 | 27 | recorded_debt, reo | divorce wall |
| 9 | none | rutherford_wildfire_tax | Rutherford NC | 1614206883 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed |
| 10 | none | rutherford_wildfire_tax | Rutherford NC | 1614206371 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed |
| 11 | none | rutherford_wildfire_tax | Rutherford NC | 1614520007 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | heir_roll confirmed |
| 12 | none | rutherford_wildfire_tax | Rutherford NC | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | comps unconfirmed, tax_lien unconfirmed |
| 13 | none | rutherford_wildfire_tax | Rutherford NC | 1646923900 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps confirmed, tax_lien unconfirmed |
| 14 | none | rutherford_wildfire_tax | Rutherford NC | 1549063741 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 15 | none | rutherford_wildfire_tax | Rutherford NC | 1547731240 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 16 | none | rutherford_wildfire_tax | Rutherford NC | 1675357530 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | comps confirmed |
| 17 | none | rutherford_wildfire_tax | Rutherford NC | 1614756944 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed |
| 18 | none | rutherford_wildfire_tax | Rutherford NC | 1614369805 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | comps refuted, heir_roll confirmed |
| 19 | none | rutherford_wildfire_tax | Rutherford NC | 1614722953 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed |
| 20 | none | rutherford_wildfire_tax | Rutherford NC | 1623543186 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed |
| 21 | WARM | state_contamination.nc_ust_incidents | Rutherford NC | 1211693 | 50 | probate_deed, recorded_debt, vacant_lot | comps confirmed |
| 22 | WARM | mcdowell_probate | McDowell NC | 078101499315 | 36 | distressed_condition, estate_lead, probate_deed | none |
| 23 | WARM | nc_county_pdf_delinquent_tax | McDowell NC | 065800349904 | 52 | probate, probate_deed, tax_lien | none |
| 24 | WARM | nc_county_pdf_delinquent_tax | McDowell NC | 065800349904 | 52 | probate, probate_deed, tax_lien | none |
| 25 | WARM | nc_county_pdf_delinquent_tax | McDowell NC | 172300714173 | 48 | probate_deed, tax_lien | none |
| 26 | WARM | nc_heir_estate_parcels | Rutherford NC | 1663233488 | 48 | estate_lead, incarceration, probate_deed, recorded_debt | comps unconfirmed, heir_roll unconfirmed |
| 27 | WARM | nc_heir_estate_parcels | Rutherford NC | 1578655824 | 50 | estate_lead, probate_deed, recorded_debt, vacant_lot | comps stale, heir_roll confirmed |
| 28 | WARM | rutherford_wildfire_tax | Rutherford NC | 0644810264 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps confirmed, tax_lien unconfirmed |
| 29 | WARM | rutherford_wildfire_tax | Rutherford NC | 1612917427 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 30 | WARM | rutherford_wildfire_tax | Rutherford NC | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | comps unconfirmed, tax_lien unconfirmed |
| 31 | WARM | rutherford_wildfire_tax | Rutherford NC | 1576054362 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps stale, tax_lien unconfirmed |
| 32 | WARM | rutherford_wildfire_tax | Rutherford NC | 0663737680 | 38 | distressed, distressed_condition, recorded_debt, tax_lien | comps confirmed, tax_lien unconfirmed |
| 33 | WARM | rutherford_wildfire_tax | Rutherford NC | 1646923900 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps confirmed, tax_lien unconfirmed |
| 34 | WARM | rutherford_wildfire_tax | Rutherford NC | 1656020369 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps stale, tax_lien unconfirmed |
| 35 | WARM | rutherford_wildfire_tax | Rutherford NC | 0663882661 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 36 | WARM | rutherford_wildfire_tax | Rutherford NC | 1518298185 | 66 | distressed, distressed_condition, estate_lead, incarceration, probate_deed, recorded_debt, tax_lien | comps confirmed, jail_booking confirmed, tax_lien unconfirmed |
| 37 | WARM | rutherford_wildfire_tax | Rutherford NC | 1549063741 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 38 | WARM | rutherford_wildfire_tax | Rutherford NC | 1549064633 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 39 | WARM | rutherford_wildfire_tax | Rutherford NC | 1547731240 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed, tax_lien unconfirmed |
| 40 | WARM | rutherford_wildfire_tax | Rutherford NC | 1557301459 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed, tax_lien unconfirmed |
| 41 | WARM | rutherford_wildfire_tax | Rutherford NC | 1610730796 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 42 | WARM | rutherford_wildfire_tax | Rutherford NC | 1630009223 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 43 | WARM | rutherford_wildfire_tax | Rutherford NC | 1610524239 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 44 | WARM | rutherford_wildfire_tax | Rutherford NC | 1610443146 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 45 | WARM | rutherford_wildfire_tax | Rutherford NC | 1620019018 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 46 | WARM | rutherford_wildfire_tax | Rutherford NC | 1620015083 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 47 | WARM | rutherford_wildfire_tax | Rutherford NC | 1610556509 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 48 | WARM | rutherford_wildfire_tax | Rutherford NC | 1611451875 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed, tax_lien unconfirmed |
| 49 | WARM | rutherford_wildfire_tax | Rutherford NC | 0652951237 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 50 | WARM | rutherford_wildfire_tax | Rutherford NC | 1666720143 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | comps confirmed, heir_roll confirmed, tax_lien unconfirmed |
| 51 | WARM | rutherford_wildfire_tax | Rutherford NC | 0652462402 | 66 | estate_lead, incarceration, probate_deed, recorded_debt, tax_lien, vacant_lot | comps unconfirmed, heir_roll confirmed, tax_lien unconfirmed |
| 52 | WARM | rutherford_wildfire_tax | Rutherford NC | 1509971879 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | comps confirmed, heir_roll confirmed, tax_lien unconfirmed |
| 53 | WARM | qpaybill_delinquent_roll | Spartanburg SC | 7-12-15-092.00 | 36 | distressed_condition, recorded_debt, tax_sale | tax_lien confirmed |
| 54 | WARM | qpaybill_delinquent_roll | Spartanburg SC | 2-42-00-034.02 | 38 | recorded_debt, tax_sale, vacant_lot | divorce wall, tax_lien stale |
| 55 | WARM | sc_dew_lien_registry | Horry SC | 38409040003 | 42 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 56 | WARM | sc_dew_lien_registry | Spartanburg SC | 1-17-00-033.15 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 57 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-37-00-019.27 | 42 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 58 | WARM | sc_dew_lien_registry | Spartanburg SC | 2-15-00-007.10 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 59 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-37-11-003.00 | 30 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 60 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-16-00-078.01 | 36 | distressed_condition, recorded_debt, tax_lien | lien_registry_wall wall |
| 61 | WARM | sc_dew_lien_registry | Spartanburg SC | 3-33-03-012.03 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 62 | WARM | sc_dew_lien_registry | Spartanburg SC | 7-11-15-066.00 | 44 | recorded_debt, storm_damage, tax_lien | lien_registry_wall wall |
| 63 | WARM | sc_dew_lien_registry | Spartanburg SC | 2-52-00-001.23 | 28 | distressed_condition, recorded_debt, tax_lien | lien_registry_wall wall |
| 64 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-30-00-088.47 | 30 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 65 | WARM | sc_dew_lien_registry | Spartanburg SC | 2-44-00-630.00 | 36 | distressed_condition, incarceration, recorded_debt, tax_lien | lien_registry_wall wall |
| 66 | WARM | sc_dew_lien_registry | Spartanburg SC | 9-07-00-070.42 | 30 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 67 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-41-00-026.00 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 68 | WARM | sc_dew_lien_registry | Spartanburg SC | 7-10-09-007.00 | 28 | distressed_condition, recorded_debt, tax_lien | lien_registry_wall wall |
| 69 | WARM | sc_dew_lien_registry | Spartanburg SC | 5-20-11-097.00 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 70 | WARM | sc_dew_lien_registry | Spartanburg SC | 7-17-11-035.00 | 36 | distressed_condition, recorded_debt, tax_lien | lien_registry_wall wall |
| 71 | WARM | sc_dew_lien_registry | Spartanburg SC | 1-07-04-050.00 | 38 | recorded_debt, tax_lien, vacant_lot | lien_registry_wall wall |
| 72 | WARM | distressed | Lincoln NC | 3623132332 | 50 | distressed, distressed_condition, estate_lead, probate_deed, recorded_debt | comps confirmed |
| 73 | WARM | distressed | Pickens SC | 4183-00-55-5268 | 34 | distressed, distressed_condition, recorded_debt, tax_lien, tax_lien_chronic | tax_lien unconfirmed |
| 74 | WARM | distressed | Rutherford NC | 0663737680 | 38 | distressed, distressed_condition, recorded_debt, tax_lien | comps confirmed, tax_lien unconfirmed |
| 75 | WARM | foreclosure_dot_com | Anderson SC | 1221001015 | 38 | distressed_condition, foreclosure_sale, recorded_debt | none |
| 76 | WARM | foreclosure_dot_com | Spartanburg SC | 618634063646 | 52 | foreclosure_sale, recorded_debt, vacant_lot | tax_lien unconfirmed |
| 77 | WARM | nc_upset_bids | Rutherford NC | 1612917427 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | comps unconfirmed |
| 78 | WARM | nc_upset_bids | Rutherford NC | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | comps unconfirmed, tax_lien unconfirmed |
| 79 | WARM | usda_properties | Union SC | 027-00-00-008 000 | 35 | recorded_debt, reo | tax_lien unconfirmed |
| 80 | WARM | zillow_foreclosures | Lincoln NC | 3645584839 | 44 | distressed_condition, lis_pendens, recorded_debt | comps stale |
| 81 | WARM | gannett_obituaries | Rutherford NC | 1602145 | 40 | probate_deed, probate_notice, recorded_debt | comps confirmed |

## Holds, the HOT read, VM1 and the Mac (later on 2026-12-22)

| Board | State | Unscored | COLD | WARM | HOT |
|---|---|---|---|---|---|
| VM3 | done, all holds applied | 193,456* → 261,454 | 453,159* → 641,432 | 76,905* → 82,211 | 125 → 147 |
| VM1 (the dashboard's board) | done, all holds in the pass | 439,358 → 262,769 | 473,369 → 646,485 | 77,381 → 80,845 | 125 → 134 |
| Mac (central) | done, all holds in the pass | 455,128 → 262,690 | 476,464 → 662,400 | 77,380 → 83,885 | 128 → 125 |

Whole-board counts. On each board about 260,700 of the unscored rows are the two held tax
sources, left out on purpose. *VM3's "before" figures cover only the 723,645 rows in scope
(from the section above). To compare with its whole-board "after", add the left-out parcels:
about 261,000 unscored rows, 400 COLD and 500 WARM.

The "after" figures are counted from each board. The "before" figures and the move tables
are rebuilt from the undo files, which also list rows whose write was refused, so they can be
off by a few hundred rows (up to 521 on VM1, 1,303 on the Mac).

### The Mac: done in five pieces, and one export failed on disk space

The Mac run was only started with memory at 60% free or more and no export running, and a
watchdog stopped it whenever free memory went under 50%. That happened three times (47%, 49%,
45%); other jobs on the Mac move free memory between 45% and 71%. A `--resume` option (skip
parcels whose rows all carry today's scored-on date) let each restart read only what was left.
It finished at 14:10 UTC: 714,102 rows written.

Held on the Mac: 616 expired paid verdicts (1,264 before the re-checks began to land), 1,126
name-only, 89 price-cut, 60 HOT promotions. Left alone: 26,729 rows sharing a key, 1,303 weak
keys. 16 rows became HOT on 15 Rutherford parcels, 14 of which already had a HOT row; all 15
parcels stand on the stored evidence. 19 rows left HOT.

At 08:35 local the two-hourly export refused to run: its disk guard wants 27.2 GB free and
found 25.0 GB. Free space had been 59 GB ninety minutes earlier and was 37.6 GB half an hour
later, with no large new files on the disk, so most of that swing is not the pass. The pass's
share is the database's write log, which reached 1.6 GB while it wrote; I compressed my undo
files. Free space is 36 GB now. The export loop stops after three failed tries in a row (one
so far; next try 10:35 local), so it is worth a look after that try.

### 1. Expired paid verdicts: re-check queue

Each board holds the same class: VM3 1,606 rows, VM1 1,612, the Mac 1,264. They are
mostly the same parcels: 1,628 distinct ledger keys in all, none from the two held sources.

The keys are in a queue on VM3 (`var/tax_recheck_keys.txt`), worked by the tax verification
loop there, 200 keys a round, through `scripts/verification_recheck.py --keys-file`. A key the
run did not reach gets one more turn; a second miss is listed in `.unanswered`. 36 keys have
no ledger entry under the key the row gives, so they cannot be re-checked this way.

973 keys were re-checked by 13:50 UTC: 835 paid, 114 not owed, 20 no answer, 4 still owed. So
949 of 973 would have been shown as tax leads wrongly had the verdict simply expired.

The re-check tool crashed on its first answered row every time it was used (it handed the
sweep a priority value whose last element was not a tier). Fixed, with a test.

### 2. Third hold: a tier that needs a name-only prison or jail match

The pass scores the parcel again without the name-only match. If the tier is lower without
it, the row keeps its stored score and is counted. VM3: 1,003 rows put back from the undo
file, all WARM back to COLD, none HOT. VM1: 1,126 held in the pass. Mac: 1,126.

### 3. The 81 newly HOT rows on VM3, read one by one

81 rows on 73 parcels. Read from the evidence stored on each row; I did not open county sites.

| Verdict | Rows | Parcels | Where they are now on VM3 |
|---|---|---|---|
| stands | 27 | 26 | all 27 HOT |
| doubtful | 49 | 42 | 33 back to WARM, 2 COLD, 1 unscored, 13 still HOT (see below) |
| wrong | 5 | 5 | 4 COLD, 1 WARM |

All 27 that stand are Rutherford wildfire-area tax rows: tax on the county's list, an estate
confirmed on the tax roll on most, vacant by land use on some. None has a tax verdict from a
check, so "stands" means nothing stored contradicts them, not that the tax is confirmed.

Why the others do not stand (a row can have more than one reason):

| Reason | Rows |
|---|---|
| dropped from its source list (not seen since October) | 39 |
| state lien-registry row joined to the parcel by name, nothing to verify it against | 18 |
| upset-bid window closed | 7 |
| tax owed is under $100 and no check confirms it | 5 |
| tax found paid or not owed by the county check (the "wrong" rows) | 5 |
| name-only prison match among the signals | 3 |
| sale date has passed | 3 |

Duplicates: 7 parcels appear two or three times in the list (15 rows). Nothing deleted.

The 13 doubtful rows still HOT on VM3 share a key with a row that had a different stored
score (on most, the parcel's other row was already HOT before the pass). A write by key
changes both rows, so they cannot be put back separately. This is the write-by-row-id gap in
the follow-up note.

| # | Verdict | Source | County | Parcel | Score | Signals | Reason | Tier on VM3 now |
|---|---|---|---|---|---|---|---|---|
| 1 | wrong | arcgis_distress.spartanburg_city_tax_sale | Spartanburg | 7-08-15-019.00 | 30 | distressed_condition, recorded_debt, tax_sale, vacant_lot | tax found stale by the county check | COLD |
| 2 | wrong | buncombe_delinquent_tax | Buncombe | 966970693900000 | 36 | distressed_condition, recorded_debt, tax_lien | tax found stale by the county check; dropped from its source list (last seen 2026-10-06); sale date 2026-05-06 has passed | COLD |
| 3 | wrong | buncombe_delinquent_tax | Buncombe | 969692593900000 | 38 | recorded_debt, tax_lien, vacant_lot | tax found refuted by the county check | COLD |
| 4 | wrong | buncombe_delinquent_tax | Buncombe | 972391705200000 | 42 | tax_lien, vacant_lot | tax found refuted by the county check | COLD |
| 5 | wrong | qpaybill_delinquent_roll | Spartanburg | 2-42-00-034.02 | 38 | recorded_debt, tax_sale, vacant_lot | tax found stale by the county check; dropped from its source list (last seen 2026-09-13) | WARM |
| 6 | doubtful | distressed | Lincoln | 3623132332 | 50 | distressed, distressed_condition, estate_lead, probate_deed, recorded_debt | dropped from its source list (last seen 2026-10-06) | HOT |
| 7 | doubtful | distressed | Pickens | 4183-00-55-5268 | 34 | distressed, distressed_condition, recorded_debt, tax_lien, tax_lien_chronic | dropped from its source list (last seen 2026-09-22) | WARM |
| 8 | doubtful | foreclosure_dot_com | Anderson | 1221001015 | 38 | distressed_condition, foreclosure_sale, recorded_debt | dropped from its source list (last seen 2026-09-22) | WARM |
| 9 | doubtful | foreclosure_dot_com | Spartanburg | 618634063646 | 52 | foreclosure_sale, recorded_debt, vacant_lot | dropped from its source list (last seen 2026-09-22) | WARM |
| 10 | doubtful | gannett_obituaries | Rutherford | 1602145 | 40 | probate_deed, probate_notice, recorded_debt | dropped from its source list (last seen 2026-10-06) | WARM |
| 11 | doubtful | mcdowell_probate | McDowell | 078101499315 | 36 | distressed_condition, estate_lead, probate_deed | dropped from its source list (last seen 2026-10-06) | WARM |
| 12 | doubtful | nc_county_pdf_delinquent_tax | McDowell | 065800349904 | 52 | probate, probate_deed, tax_lien | dropped from its source list (last seen 2026-09-22); sale date 2026-06-12 has passed (parcel appears more than once in this list) | WARM |
| 13 | doubtful | nc_county_pdf_delinquent_tax | McDowell | 065800349904 | 52 | probate, probate_deed, tax_lien | dropped from its source list (last seen 2026-10-06) (parcel appears more than once in this list) | WARM |
| 14 | doubtful | nc_county_pdf_delinquent_tax | McDowell | 172300714173 | 48 | probate_deed, tax_lien | dropped from its source list (last seen 2026-10-06) | WARM |
| 15 | doubtful | nc_heir_estate_parcels | Rutherford | 1578655824 | 50 | estate_lead, probate_deed, recorded_debt, vacant_lot | dropped from its source list (last seen 2026-08-16) | WARM |
| 16 | doubtful | nc_heir_estate_parcels | Rutherford | 1663233488 | 48 | estate_lead, incarceration, probate_deed, recorded_debt | dropped from its source list (last seen 2026-09-22); name-only prison match among the signals | WARM |
| 17 | doubtful | nc_upset_bids | Rutherford | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | upset-bid window closed (parcel appears more than once in this list) | HOT |
| 18 | doubtful | nc_upset_bids | Rutherford | 1612917427 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | upset-bid window closed (parcel appears more than once in this list) | WARM |
| 19 | doubtful | qpaybill_delinquent_roll | Spartanburg | 7-12-15-092.00 | 36 | distressed_condition, recorded_debt, tax_sale | dropped from its source list (last seen 2026-09-13) | WARM |
| 20 | doubtful | rutherford_wildfire_tax | Rutherford | 0644810264 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | upset-bid window closed | HOT |
| 21 | doubtful | rutherford_wildfire_tax | Rutherford | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | dropped from its source list (last seen 2026-10-06); upset-bid window closed (parcel appears more than once in this list) | HOT |
| 22 | doubtful | rutherford_wildfire_tax | Rutherford | 1529649770 | 48 | probate_deed, recorded_debt, tax_lien, tax_sale | the parcel's other row in this list is doubtful (parcel appears more than once in this list) | HOT |
| 23 | doubtful | rutherford_wildfire_tax | Rutherford | 1547731240 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | dropped from its source list (last seen 2026-10-06); upset-bid window closed; tax owed is $16.26 (parcel appears more than once in this list) | HOT |
| 24 | doubtful | rutherford_wildfire_tax | Rutherford | 1547731240 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | the parcel's other row in this list is doubtful (parcel appears more than once in this list) | HOT |
| 25 | doubtful | rutherford_wildfire_tax | Rutherford | 1549063741 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | dropped from its source list (last seen 2026-10-06) (parcel appears more than once in this list) | HOT |
| 26 | doubtful | rutherford_wildfire_tax | Rutherford | 1549063741 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | the parcel's other row in this list is doubtful (parcel appears more than once in this list) | HOT |
| 27 | doubtful | rutherford_wildfire_tax | Rutherford | 1612917427 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | upset-bid window closed (parcel appears more than once in this list) | WARM |
| 28 | doubtful | rutherford_wildfire_tax | Rutherford | 1620015083 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | tax owed is $76.97 | HOT |
| 29 | doubtful | rutherford_wildfire_tax | Rutherford | 1620019018 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | tax owed is $33.23 | HOT |
| 30 | doubtful | rutherford_wildfire_tax | Rutherford | 1646923900 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | dropped from its source list (last seen 2026-10-06); upset-bid window closed; tax owed is $72.36 (parcel appears more than once in this list) | HOT |
| 31 | doubtful | rutherford_wildfire_tax | Rutherford | 1646923900 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | the parcel's other row in this list is doubtful (parcel appears more than once in this list) | HOT |
| 32 | doubtful | rutherford_wildfire_tax | Rutherford | 1675357530 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | name-only prison match among the signals | not scored |
| 33 | doubtful | sc_dew_lien_registry | Spartanburg | 1-07-04-050.00 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 34 | doubtful | sc_dew_lien_registry | Spartanburg | 1-17-00-033.15 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 35 | doubtful | sc_dew_lien_registry | Spartanburg | 2-15-00-007.10 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 36 | doubtful | sc_dew_lien_registry | Spartanburg | 2-44-00-630.00 | 36 | distressed_condition, incarceration, recorded_debt, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified; name-only prison match among the signals | WARM |
| 37 | doubtful | sc_dew_lien_registry | Spartanburg | 2-52-00-001.23 | 28 | distressed_condition, recorded_debt, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 38 | doubtful | sc_dew_lien_registry | Spartanburg | 3-33-03-012.03 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 39 | doubtful | sc_dew_lien_registry | Horry | 35209030350 | 30 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | COLD |
| 40 | doubtful | sc_dew_lien_registry | Horry | 38409040003 | 42 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 41 | doubtful | sc_dew_lien_registry | Spartanburg | 5-16-00-078.01 | 36 | distressed_condition, recorded_debt, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 42 | doubtful | sc_dew_lien_registry | Spartanburg | 5-20-11-097.00 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 43 | doubtful | sc_dew_lien_registry | Spartanburg | 5-30-00-088.47 | 30 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 44 | doubtful | sc_dew_lien_registry | Spartanburg | 5-37-00-019.27 | 42 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 45 | doubtful | sc_dew_lien_registry | Spartanburg | 5-37-11-003.00 | 30 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 46 | doubtful | sc_dew_lien_registry | Spartanburg | 5-41-00-026.00 | 38 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 47 | doubtful | sc_dew_lien_registry | Spartanburg | 7-10-09-007.00 | 28 | distressed_condition, recorded_debt, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified; tax owed is $24.20 | WARM |
| 48 | doubtful | sc_dew_lien_registry | Spartanburg | 7-11-15-066.00 | 44 | recorded_debt, storm_damage, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 49 | doubtful | sc_dew_lien_registry | Spartanburg | 7-17-11-035.00 | 36 | distressed_condition, recorded_debt, tax_lien | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 50 | doubtful | sc_dew_lien_registry | Spartanburg | 9-07-00-070.42 | 30 | recorded_debt, tax_lien, vacant_lot | dropped from its source list (last seen 2026-09-13); state registry lien joined to the parcel by name; cannot be verified | WARM |
| 51 | doubtful | state_contamination.nc_ust_incidents | Rutherford | 1211693 | 50 | probate_deed, recorded_debt, vacant_lot | dropped from its source list (last seen 2026-09-22) | WARM |
| 52 | doubtful | usda_properties | Union | 027-00-00-008 000 | 35 | recorded_debt, reo | dropped from its source list (last seen 2026-09-22) | WARM |
| 53 | doubtful | zillow_foreclosures | Lincoln | 3645584839 | 44 | distressed_condition, lis_pendens, recorded_debt | dropped from its source list (last seen 2026-09-22) | WARM |
| 54 | doubtful | zillow_foreclosures | Pickens | 4180-00-49-9912 | 27 | recorded_debt, reo | sale date 2026-10-01 has passed | COLD |
| 55 | stands | distressed | Rutherford | 0663737680 | 38 | distressed, distressed_condition, recorded_debt, tax_lien | tax on the source list, not confirmed by a check (parcel appears more than once in this list) | HOT |
| 56 | stands | rutherford_wildfire_tax | Rutherford | 0652462402 | 66 | estate_lead, incarceration, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 57 | stands | rutherford_wildfire_tax | Rutherford | 0652951237 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 58 | stands | rutherford_wildfire_tax | Rutherford | 0663737680 | 38 | distressed, distressed_condition, recorded_debt, tax_lien | tax on the source list, not confirmed by a check (parcel appears more than once in this list) | HOT |
| 59 | stands | rutherford_wildfire_tax | Rutherford | 0663882661 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 60 | stands | rutherford_wildfire_tax | Rutherford | 1509971879 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 61 | stands | rutherford_wildfire_tax | Rutherford | 1518298185 | 66 | distressed, distressed_condition, estate_lead, incarceration, probate_deed, recorded_debt, tax_lien | tax on the source list, not confirmed by a check | HOT |
| 62 | stands | rutherford_wildfire_tax | Rutherford | 1549064633 | 46 | incarceration, recorded_debt, tax_lien, tax_sale, vacant_lot | vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 63 | stands | rutherford_wildfire_tax | Rutherford | 1557301459 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 64 | stands | rutherford_wildfire_tax | Rutherford | 1576054362 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 65 | stands | rutherford_wildfire_tax | Rutherford | 1610443146 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 66 | stands | rutherford_wildfire_tax | Rutherford | 1610524239 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 67 | stands | rutherford_wildfire_tax | Rutherford | 1610556509 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 68 | stands | rutherford_wildfire_tax | Rutherford | 1610730796 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 69 | stands | rutherford_wildfire_tax | Rutherford | 1610932994 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 70 | stands | rutherford_wildfire_tax | Rutherford | 1611451875 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 71 | stands | rutherford_wildfire_tax | Rutherford | 1614206371 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 72 | stands | rutherford_wildfire_tax | Rutherford | 1614206883 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 73 | stands | rutherford_wildfire_tax | Rutherford | 1614369805 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 74 | stands | rutherford_wildfire_tax | Rutherford | 1614520007 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 75 | stands | rutherford_wildfire_tax | Rutherford | 1614722953 | 48 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 76 | stands | rutherford_wildfire_tax | Rutherford | 1614756944 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 77 | stands | rutherford_wildfire_tax | Rutherford | 1620638260 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 78 | stands | rutherford_wildfire_tax | Rutherford | 1623543186 | 40 | estate_lead, probate_deed, recorded_debt, tax_lien | estate confirmed on the roll; tax on the source list, not confirmed by a check | HOT |
| 79 | stands | rutherford_wildfire_tax | Rutherford | 1630009223 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 80 | stands | rutherford_wildfire_tax | Rutherford | 1656020369 | 38 | recorded_debt, tax_lien, tax_sale, vacant_lot | vacant by land use; tax on the source list, not confirmed by a check | HOT |
| 81 | stands | rutherford_wildfire_tax | Rutherford | 1666720143 | 58 | estate_lead, probate_deed, recorded_debt, tax_lien, vacant_lot | estate confirmed on the roll; vacant by land use; tax on the source list, not confirmed by a check | HOT |

### 4. A fourth hold, from that read

A row is not newly promoted to HOT when it, or another row on its parcel, has one of the
reasons in the table above. Existing HOT rows are not demoted by it. Tested.

The first version judged each row alone. On VM1 that let 11 rows through: the doubt sat on
the parcel's other row. The hold is per parcel now.

### 5. VM1

Run in two rounds, 11:10 to 11:56 and 12:10 to 12:43 UTC, stopping for the hourly dashboard
publish, which ran normally at 12:07 and 13:10. Disk went from 8.8 GB free to 7.6 GB; the
floor was 6 GB.

| Move | Rows |
|---|---|
| unscored → COLD | 173,156 |
| unscored → WARM | 3,426 |
| unscored → HOT | 7 |
| COLD → WARM | 10,577 |
| WARM → COLD | 10,528 |
| WARM → HOT | 18 |
| COLD → HOT | 2 |
| HOT → COLD | 11 |
| HOT → WARM | 7 |

Held on VM1: 1,612 expired paid verdicts, 1,126 name-only, 89 price-cut, 45 HOT promotions
(37 dropped from source, 4 upset window closed, 2 tax under $100, 1 sale passed, 1 paid).
Left alone: 27,296 rows sharing a key with rows that score differently, 521 weak keys.

The 18 rows that left HOT: 9 lost a foreclosure-sale signal, 3 a tax-sale signal, 1 a
recorded debt, and 5 kept their signals but no longer pass the HOT tests (2 of those have tax
found not owed). I did not read these 18 by hand.

The 27 rows that became HOT are all second rows of 26 Rutherford parcels; on 25 of them the
parcel's other row was already HOT. So VM1 gained about one new HOT parcel, not 27. By
parcel: 15 stand, 11 are doubtful (9 tax under $100, 4 upset window closed, 2 name-only
match). Those 11 rows could not be held, for the same shared-key reason as on VM3, and the
parcel was already showing HOT through its other row.

### 6. What cannot be separated without a write by row id

| Board | Rows with a hold reason that could not be put back or held |
|---|---|
| VM3 | 50 (21 on a parcel already HOT); another 100 were put back because their scored rows shared one stored score |
| VM1 | 11 (all on a parcel already HOT) |
| Mac | none found: on all 15 parcels with a newly HOT row, no row carries a doubt |

### Coverage lanes on VM3 today

| Lane | Count |
|---|---|
| Card bedrooms | finished: every target looked up, nothing left to do since 10:37 UTC |
| Statewide fill | 15,382 rows written in 112 batches |
| Jail | 1,133 row writes in 42 batches; I have not split matches from checked-date stamps |

## Correction, and the HOT lists read in full (2026-12-22, afternoon)

### Two of my doubt reasons were wrong

I had marked rows doubtful or wrong for "upset-bid window closed" and "sale date has passed".
Reading the rows again, neither holds:

- **Upset-bid window closed.** Every such row has `upset_bid.in_window: false` with no deadline
  and no sale date. The upset-bid scraper writes that when the county's table lists the parcel
  with no dates. It means "in tax foreclosure, no sale date published", not "window closed".
- **Sale date has passed.** The three rows are two tax-lien rows, whose date field is a list or
  filing date, and one bank-owned row. None is a pending sale.

The scorer already drops a sale whose date has passed and an upset window that has closed
(`_sale_status`, `_upset_open`), with tests. I removed both reasons from the pass. Rows held
under them were never changed, so nothing needs undoing: 5 on VM1 and 14 on the Mac keep
their stored score and would be promoted by the next run.

The 81 VM3 rows, re-read with the two reasons removed: **31 stand, 45 doubtful, 5 wrong**
(was 27 / 49 / 5). The 5 wrong are all tax found paid or not owed after the verdict expired.

### Every HOT row on VM1 and the Mac

| Board | HOT rows | Parcels | Stand | Doubtful | Wrong |
|---|---|---|---|---|---|
| VM1 | 134 | 108 | 95 parcels (111 rows) | 13 parcels (23 rows) | 0 |
| Mac | 125 | 108 | 101 parcels (116 rows) | 7 parcels (9 rows) | 0 |

- **Doubt reasons, VM1:** tax owed under $100 with no confirming check on 11 rows; a name-only
  prison match among the signals on 3. The rest of the 23 are the other row of those parcels.
- **Difference between the boards:** 124 rows are HOT on both. VM1 has 10 more, all Rutherford
  wildfire-tax second rows (9 on doubtful parcels), which the per-parcel hold kept out on the
  Mac. The Mac has 1 more, a row its source stopped listing.
- **No HOT row carries a tax signal with a paid or not-owed verdict.**
- **What "stands" rests on.** Of the 73 VM1 HOT rows with a tax signal, 12 have a confirming
  check, 36 were checked without an answer and 25 were never checked. 108 of the 134 rows were
  last seen by their source in September or October, when the full pipeline last ran.
- **Where they are:** 76 of the 134 are Rutherford (estate parcels, wildfire-area tax rows,
  tax-foreclosure rows); 12 York tax-sale rows; 12 Buncombe estate parcels.

### Why HOT rows looked wrong, and what was changed

| Class | Cause | Action |
|---|---|---|
| Tax found paid or not owed | The verdict is consulted, but it lasts 30 days. When it runs out the tax signal returns with no re-check. | Fix written as a patch, not applied (below) |
| Source stopped listing the row (39 of the 81) | The pipeline already handles it: a later step downranks such a HOT row to WARM. The scoring-only pass skipped that step, so stored WARM became HOT again. | The pass now applies the same rule. Not a hold any more. |
| Sale date passed, upset window closed | My misreading; the scorer is right. | Reasons removed from the pass |

**The patch** is `docs/reports/patches/expired_tax_verdict_grace_2026-12-22.patch` (scorer's
verdict reader plus tests; applies cleanly). An expired paid or not-owed tax verdict keeps the
tax signal out for 90 more days; other signals and other verdicts expire as before. Three old
tests that pinned the old rule are updated in it; 2,057 related tests pass with it applied.

**Dry run on VM1, nothing written** (corrected pass plus the patch, against stored scores):

| Effect | Rows |
|---|---|
| WARM → COLD: tax signal removed where the paid or not-owed verdict had expired | about 4,800 (4,568 paid, 258 not owed) |
| Expired-verdict holds | 1,612 → 20 (those 20 expired more than 90 days ago) |
| HOT → anything | 0 |
| New HOT | 6 (4 were held under the mistaken upset reason, 2 unscored rows) |
| Fresh HOT downranked to WARM by the pipeline rule | 39, no change to their stored WARM |
| Still held from HOT | 5 (3 tax under $100, 2 name-only match) |

So about 4,800 WARM rows on the dashboard's board carry a tax signal that a county check had
found paid or not owed. They are not new: the stored score already had the signal back.
Another 1,944 COLD → WARM moves in that run are rows sharing a key, unchanged by this work.

The 90 days is my choice. It needs a decision, because a paid parcel can become delinquent
again in a new tax year and would stay out until re-checked or until the 90 days end.

### Rows their source stopped listing: what exists, and a proposal

What exists:

- Each full pipeline run tags a row missing from its source (`pulled_sale`, with a count of
  missed runs) and removes it from the board after 4 missed runs in a row.
- A later step marks it `stale_case` and downranks HOT to WARM. The dashboard shows a
  "dropped off its source roster" badge.
- The scorer does not read the tag. A dropped row keeps its full score below HOT.
- The rule counts runs, not days. The full pipeline has not run since mid-October, so the
  counts are frozen: on VM1 118,600 rows carry the tag (about 100,300 COLD, 18,300 WARM),
  most at 1 to 3 misses since September or October. None can reach 4 while no run happens.
- Backfills and the scoring pass never update "last seen", so a row seen in October looks the
  same whether its source still lists it or not.

Proposal, not applied:

1. Age by date as well as by runs: a tagged row whose first miss is more than 60 days old
   scores COLD and shows the badge, whatever its miss count.
2. Do not remove rows by date; only a real run that fails to find them should remove them.
3. The largest tagged sources are parcel lists (two vacant-land lists, a tax roll, two state
   registries: 80,000 of the rows). For those, "missing" more likely means the list was not
   fetched that run. Confirm per source before the tag is trusted for scoring.

### Disk the pass needs

It writes no temporary files: the planning query has no sort or grouping, and nothing spills
to the temp folder. Measured per whole-board run:

| Item | Size |
|---|---|
| Undo file | 200 to 236 MB |
| Tier-moves and held lists | 13 to 15 MB |
| Database growth | under 0.5 GB (VM1 grew 0.47 GB over the three hours, other writers included) |
| Write log (WAL) at peak | 1.6 GB on the Mac, when a long reader blocks checkpoints; 0.04 GB on VM1 |

So about 2.5 GB at worst for a whole board, and about a third of that for the 262,000 held
rows. The 34 GB swing on the Mac was not the pass: files changed in that window total 16 GB
and 11 GB of that is the database itself, rewritten in place.

### Write by row id

The database session reports `patch_rows_by_id` is live on all three machines. I have not used
it. With the correction above, the rows stuck HOT through a shared key are fewer than the
13 and 11 I reported: the upset reason accounted for several. They should be recounted
before anything is written.

### Later the same day: guard on the VMs, rows put back by id

- **Intake guard on VM1 and VM3.** It was Mac-only. Added the module and a six-line hunk inside
  each VM's own `append_new_rows` (no file overwritten; copies of the old files in
  `~/bak_1222_guard`). Before the patch a current-year tax row was added on both VMs in a
  throwaway folder; after it, the row is withheld and a prior-years row still goes in. VM3: 86
  related tests pass. VM1: 75 pass; 3 fail in `test_board_db_marker.py`, a feature VM1's
  database file does not have, unrelated to this change.
- **Rows stuck HOT through a shared key.** `scripts/score_pass_restore_by_id.py` puts back the
  stored score of a row the pass promoted to HOT on a parcel that carries a hold reason, using
  the new write by row id. Recounted with the corrected reasons: VM1 10 rows (9 back to WARM,
  1 back to unscored), VM3 18 rows. HOT is now 124 on VM1 and 129 on VM3. The Mac had none.

## Not done yet

- The Mac's export loop: one failed try on disk space; check the 10:35 local try.
- Stored HOT rows were not re-read. The same doubts (tiny tax balance, closed upset window)
  sit on rows that were HOT before the pass; the fourth hold only stops new promotions.
- The three owner decisions are unchanged and still dry-run.
