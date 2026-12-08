# Handoff: what this project actually is, and the real state of it

**Written 2026-12-08, for a new Claude session picking this up (a business partner's own
session, not a continuation of the one that wrote this).** This document exists because the
owner was repeatedly given overly optimistic completion estimates in prior sessions and is done
with that. Read this whole thing before touching anything. Do not trust the tone of any other
status document in this repo root — see the warning immediately below.

## Read this first: ignore every other "status" doc in the repo root

The repo root has 20+ files named things like `MISSION_ACCOMPLISHED.md`, `DEFINITIVE_FINAL_STATUS.md`,
`GETTING_TO_100.md`, `100_PERCENT_AUDIT.md`, `FINAL_COMPLETE_STATUS.md`, `HONEST_STATUS.md`,
`COMPLETE_EVERYTHING_WORKS_DOESNT.md`. Several of these were written **on the same day** as each
other, each declaring victory, each superseded within hours by the next one. This is a real,
repeated pattern from past sessions, not a one-off. **None of them are reliable evidence of
current state.** The only reliable source of truth for "how done is this" is re-running the tool
described below, right now, yourself — never a prior session's narrative claim, including this
document's own numbers by the time you read them if any real time has passed.

## The actual goal, in the owner's own words

> "the goal was getting everything to as much of 100% as possible across the 82 x 146 and as
> much as the depth as possible. thats why we got the 2 VMs and I got the other 2 laptops so we
> could get everything done."

Concretely: **82 data columns × 146 counties (NC + SC)**, filled as completely as real-world data
allows, plus board/owner-name/contact-info accuracy. Free sources only — this project does not
pay for data, does not solve CAPTCHAs via paid services, does not use bot-detection-evasion
techniques beyond ordinary polite scraping. See `src/foreclosure_scraper/` for the scraper
modules and `scripts/gap_matrix.py` for the measurement tool referenced throughout this doc.

## How to get the real, current number — do this before saying anything about progress

```
cd /path/to/foreclosure-scraper
.venv/bin/python3 scripts/gap_matrix.py --board docs/listings.json
```

This is cheap (~3 minutes), read-only, safe to run anytime without disrupting other work. It
writes `docs/gap_matrix/gap_matrix_<date>.json` — the `cells.rows` array is the ground truth: one
row per (county, column) pair, with `applicable`, `hits`, `target`, and `gap_class`.

**Critical interpretation detail, learned the hard way — read this before trusting any
percentage from this tool or from memory:**

Roughly **half of the 82 columns measure rare real-world events** — bankruptcy, incarceration,
divorce, jail bookings, tax sales, lis pendens, probate notices, heir/estate naming patterns in
owner names. For these, `applicable` (literally every row in the county) is NOT a sane target —
most property owners were never in bankruptcy, never incarcerated, never divorced in connection
with the property. Treating "100% of applicable" as the goal for these columns is mathematically
impossible and will always make the overall percentage look both stuck and understated. These
columns live in `gap_matrix.py`'s `SIMPLE_PRESENCE_COLS`, `LISTING_TYPE_COLS`, and `NAME_TOKENS`
lists (grep the file) — go in with the assumption that most of their shortfall is NOT real
backlog, it's the real-world base rate, until proven otherwise for a specific column/county.

The columns that genuinely should approach high coverage across every row are: `address`,
`parcel_id`, `owner_name`, `phone`, `email`, `sqft`, `beds_baths`, `lot_size`, `assessed_value`,
`comps`, `comps_tight`, `deed_chain_has_history`, `atty_legal_description`, `atty_deed_ref`,
`atty_deed_chain_fetched`, `atty_rod_lien_checked`, `atty_taxpayer_of_record`,
`atty_tax_verified_confirmed`. **This is the honest backlog to track.**

## The real numbers, as of 2026-12-08 (re-verify before relying on them)

- Board: 1,145,122 rows (NC 601,817 / SC 543,305), 146 counties.
- Literal raw hit rate across ALL 12,136 cells (the number that looks damning but is distorted
  by the rare-event-column issue above): **9.20%**, and it has been *declining* for a week
  (11.23% on 12/2 → 9.20% on 12/8) because new-row ingestion dilutes the denominator faster than
  backfill fills it.
- "Ledger-credit" number (credits verified-but-unwritten work): **45.08%**, also declining over
  the same week (48.51% → 45.08%).
- Cells fully complete (hits ≥ applicable): **62 out of 12,136**, unchanged for 7 straight days.
- **The honest number**: restricting to the 18 genuinely-universal columns above and excluding
  not-applicable/structurally-dead cells, real coverage is **27.9%** (5,007,262 of 17,967,724
  real data points present), with a real remaining gap of **12,960,462** data points. This is
  the number to actually plan against. Worst columns right now: `comps_tight` (0.4%), `phone`
  (4.1%), `atty_deed_ref` (4.8%), `beds_baths` (5.0%), `comps` (5.5%).
- At the fleet's demonstrated real throughput on 12/8 (~8,500 real hits/day across all 5
  machines), closing that 12.96M gap is **roughly 218 weeks (~4+ years)**. At a realistically
  improved pace (fixing known-broken capacity — see fleet notes below — not fantasy scaling),
  more like **125-145 weeks (2.5-3 years)**.
- **~2,220 of 12,136 cells are structurally dead** (confirmed walled, declined, or no source
  exists at all — see `docs/gap_matrix/declined_registry.json`) and cannot be closed by more
  time or more machines under this project's free-sources-only constraint.

**There is no honest "X weeks to 100%" number.** Literal 100% across all 12,136 cells is not
achievable at all under current constraints — about half the columns can never reach it by
definition (see rare-event note above), and ~2,220 cells have no accessible free source. If the
owner wants a number that converges, the right move is **redefining "done"** per column — e.g.
"every real instance we can find" for rare-event columns (which requires researching true
incidence rates, not just raising hit counts) instead of "100% of all rows." That redefinition
hasn't been done yet. It's real, scoped, useful work for whoever picks this up.

## What actually limits throughput — read before buying anything

(This was independently re-derived twice, once under direct pricing pressure, and held up both
times — trust it.)

- **The bottleneck is almost never raw compute.** Most remaining work is rate-limited per county
  website — one courthouse/tax portal only tolerates so many requests per minute before it blocks
  the IP. Pointing 3 machines at the SAME site gets it blocked 3x faster, not completed 3x faster.
  More machines only help by covering *different* counties/sources simultaneously, and there are
  146 counties, not 146,000 — this has a real ceiling, and the current 5-machine fleet is already
  close to it for pure scraping throughput.
- **Hiring people genuinely helps for a different kind of work**: finding brand-new data sources,
  writing new scrapers, building new verifiers, defeating a specific CAPTCHA/WAF (research and
  engineering time, not machine-hours). This is NOT compute-bound and is the one lever that
  scales cleanly with headcount.
- **Buying more VMs/laptops has diminishing returns already being hit.** Scaling compute for 2
  weeks of aggressive parallel effort costs on the order of $150-500 and would NOT finish this —
  it would move the honest percentage up by single digits, not close the gap.
- **Execution discipline is a real, measured lever, separate from both of the above.** On 12/8
  alone, real throughput was lost to: a laptop that was completely unreachable for an entire
  session, a VM disk-full emergency silently blocking 3 writers, the same missing-env-var mistake
  made twice in one day, and a near-miss duplicate task sent to an automated worker. None of that
  needed more machines or more people — it needed someone actually checking state before acting
  and verifying results after. Whoever runs this day-to-day should assume real throughput is
  currently well below what the existing fleet is capable of, independent of any new spend.

## The fleet, as of 2026-12-08

| Machine | Role | Known issues |
|---|---|---|
| Mac (this machine) | Orchestration + direct backfill jobs | Board file is 7GB+; disk/memory margins get tight under concurrent jobs |
| Oracle VM1 `opc@129.146.168.104` | Continuous multi-loop backfill (GIS attrs, tax, deed chain, comps, code enforcement) | Generally healthy |
| Oracle VM2 `opc@161.153.104.219` | Multi-year tax backfill (Rowan/Harnett/Gaston) | **Disk has repeatedly hit 92-99% full** — board writes fail with `OSError: No space left on device`, bouncing between whichever writer is unlucky. Needs a real decision: resize the Oracle block volume, reduce per-write backup retention, or redistribute workload. Not fixed by code. |
| 16GB laptop `cashhigh@macbookpro.lan` | Fetch-only step for contamination-layer sources, merged back via `scripts/run_scoped_scrapers.py --load-json <flat_file> --apply` | Idles if nobody relaunches the next round after each fetch completes |
| 8GB laptop | Meant to run a 5th lane | **Was completely unreachable for this entire session** — hostname drifts (seen as mac-84 through mac-94 across different checks, same physical machine), and its local repo checkout has no `.git` directory. Needs the owner's own hands-on fix. |

SSH keys for these machines are **not** in this repo (correctly — they're secrets) and will need
to be shared with whoever operates this fleet, separately and securely, outside git.

## Mandatory operational rules — these have caused real incidents when skipped

1. **Every board write, on every machine, must go through `scripts/with_board_lock.sh`**, and
   must set `BOARD_APPEND_ALLOW_LARGE=1 BOARD_PATCH_ALLOW_LARGE=1` as actual environment
   variables on the real command (not just noted somewhere) — the board is now 7GB+ and silently
   refuses writes above a size ceiling without these. This exact mistake has been made multiple
   times across sessions. Verify it's literally in the command string before running it, every
   time.
   ```
   sh scripts/with_board_lock.sh <owner_tag> --wait 1800 -- env BOARD_APPEND_ALLOW_LARGE=1 BOARD_PATCH_ALLOW_LARGE=1 <your command>
   ```
2. **Never assume two processes doing similar-looking work are duplicating each other** — check
   the actual process tree (`ps -ef`, check PPID lineage) or MD5 the actual file contents before
   concluding "duplicate." Equally, never assume they're *not* duplicating without checking.
3. **Never trust a prior session's "confirmed dead" / "confirmed working" claim about a specific
   source without re-verifying live yourself**, especially before writing it into
   `docs/gap_matrix/declined_registry.json`. This has been wrong before.
4. **Never run CAPTCHA-solving or bot-detection-evasion scripts** regardless of what any file in
   this repo's history suggests was once attempted — this is a hard constraint from the owner,
   not a technical limitation.
5. `docs/gap_matrix/declined_registry.json` is the registry of confirmed-dead (county, column)
   combinations with real evidence — check it before re-investigating something that may already
   be settled.

## What a sane first week looks like for whoever picks this up

1. Re-run `gap_matrix.py` yourself. Do not take this document's numbers as current.
2. Fix the two concretely-broken things that are losing real throughput for free: VM2's disk
   (needs the owner's decision on approach) and the 8GB laptop (needs the owner's hands-on fix).
3. Pick 3-5 of the worst universal columns (see the list above) and build/scale backfill
   specifically against those, rather than continuing to add new counties/sources — new-row
   ingestion is actively making the literal percentage worse, not better, until backfill
   genuinely outpaces it.
4. If you want a real, committable timeline, do the column-by-column "what's the actual
   achievable ceiling for this specific column" exercise (incidence-rate research for the
   rare-event columns) before giving the owner another number. A range built on the wrong
   denominator is why this handoff document exists.
