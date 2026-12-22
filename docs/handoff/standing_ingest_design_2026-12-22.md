# Standing ingest of the stealth hand-off into the board — design only

Written 2026-12-22. **Design document only — nothing in this file has been run or built.**
Per the operator's instruction: the Mac holds the central board and writes the hand-off
itself, so this design covers an ingest that runs **on the Mac, against its own board**, no
VM and no git pull involved.

## 1. What exists today, and why it isn't enough

- `scripts/run_stealth_sources.py` runs daily via launchd (`com.highway.foreclosure.stealth-handoff.plist`,
  confirmed enabled and running — today's manifest is `generated_at: 2026-12-22T15:28:42Z`).
  It writes `docs/handoff/stealth_leads/manifest.json` + one `.jsonl` shard per non-zero
  source, **overwritten every day** — no accumulation; history lives only in git commits
  (one per day since 2026-11-12).
- Today's manifest: 53 sources attempted, 33 non-zero, **59,175 leads total**, dominated by
  `counties_nc.nc_ecourts_lis_pendens` (26,573), `counties_nc.nc_ecourts_estates` (12,597),
  `counties_nc.nc_ecourts_divorce` (5,355), `counties_sc.sc_public_notices` (3,299),
  `counties_nc.rutherford_wildfire_tax` (3,081) — the rest long-tail down to single digits.
- The only built consumer, `scripts/ingest_stealth_handoff.py`, is a **one-commit, never-
  revisited manual tool** that calls `load_board()` (loads the ENTIRE board into memory —
  the exact anti-pattern `feedback_vm_full_board_load_caused_overload` warns against, now
  worse at 1M+ rows than it was when written) and `write_artifact()` (a full-board rewrite,
  the pre-`board_db.py` files-based path). Nothing schedules it. This is why the hand-off
  has no automatic ingest anywhere, and the most recent evidence of a manual batch landing
  is around 2026-12-16 to 2026-12-18 (most sources' board-freshness clusters there).
- Each shard record is a **pre-formed, flat `Listing` dict** (already has `source`,
  `listing_type`, `raw`, etc.) as the scraper's own `_to_listings()` produced it **on the day
  the shard was written** — it reflects whatever intake rules were live in the code *then*,
  not necessarily today's. Confirmed concretely: today's `national.sc_public_index` shard
  predates this session's Type/Subtype capture fix (B, landed after the 15:28 UTC run that
  produced it), so its rows carry the OLD mapping. A shard is a snapshot, never a live view.

## 2. Board-row vs side-index split

Every source in the hand-off already has a `listing_type` the live scraper assigned it, and
that type is exactly the signal `distress_score`/`enrichment_equity` key off today for any
other source on the board. The split follows from that, not from a separate hand-picked
list: **a shard source becomes board rows when its `listing_type` is one distress_score
already scores or excludes-with-reason (LIS_PENDENS, DISTRESSED, TAX_LIEN, LIEN_CLAIM, REO/
bank_owned, etc.) — i.e. when it is the SAME kind of row the live (non-stealth) version of
that same scraper would write if it ran un-blocked.** That covers the large majority of
today's non-zero sources, since most (`nc_ecourts_*`, `sc_public_*`, `*_tax_lien`, law firm
sites, REO sources) are stealth paths for scrapers that ALSO have an ordinary board-writing
registry entry — the hand-off exists specifically because these particular runs needed a
residential IP, not because the data is a different kind of thing.

A source goes to a **side index instead of the board** when it has no scored meaning as a
single row and exists only to be looked up by address/parcel/case number alongside a real
board row — concretely:
- `national.landandfarm` / `national.landwatch` (650 each) — bare land listings scraped for
  comps/context, not a distress signal of their own; PROPERTY_KIND land listings with no
  foreclosure/lien/REO semantics.
- `national.estate_sales` (34) — an estate-sale calendar, informational, not a lead.
- `newspapers.coastland_times` (9) — public-notice *source text*, useful as backing evidence
  for a lis pendens/foreclosure-sale row already on the board, not a row of its own.
- Any source whose `outcome` is `ZERO_RESULT`/`DORMANT`/`PARTIAL` with 0 rows this run is
  moot either way.

The design below treats "which list a source is on" as a config table (`BOARD_SOURCES` /
`SIDE_INDEX_SOURCES`, or simply "ingest if listing_type != None and not in an explicit
side-index set"), not hard-coded per-row logic, so the split can be corrected without touching
the ingest mechanics.

**2026-12-22 operator ruling (resolves the `sc_public_notices`/`sc_rod_walled` question below,
§8 as originally written): one rule covers both, and is the general test for ANY source, not
just these two — a hand-off record becomes a board row only if it (a) identifies a property
(a parcel, or a street address with a house number in a known county) AND (b) states a fact of
one of the two lanes (foreclosure or lien/judgment); a record that names only a person or a
case, with no identified property, goes to the side index instead.** Concretely:
`sc_public_notices` rows that are sale or tax notices for an identified property are board
rows (foreclosure lane); the rest (a notice naming only a person/case, no property) are side
index. `sc_rod_walled` gets the same treatment, by what each individual record holds — not a
blanket decision for the whole source, since within one source some records identify a
property and others don't. This generalizes past these two sources: it is the actual per-record
test to run, not a per-source allow-list, so a THIRD ambiguous source found later needs no new
operator call — the same two-part test applies.

## 3. Append mechanism

Two append paths exist on the board today, and this design uses whichever is live when the
script actually runs, picked once per invocation, not hand-toggled per source:

- **`board_db.append_new_rows(new_listings, summary, sig_fn=None)`** — the ordinary, fast
  path (hashes each candidate's signature, checks the `sigs` SQL table). Correct once the
  dupes session's branch (`fix/overlap-county-parcel-1222`, still unmerged as of this writing
  per `full_run_readiness_2026-12-22.md` blocker (a)) lands, because its fix is specifically
  the state-scoped-parcel / county-less-street-name fault this session hit twice today
  (the VRM/Williams 32-skip investigation).
- **Guarded attach-or-add** (`append_new_rows(..., sig_fn=lambda li: set())`) — used THIS
  session for exactly the same reason: skip the known-faulty default signature check, after
  an independent, narrower identity check of our own. For the hand-off, that independent
  check is naturally available because the hand-off source slugs almost always already have
  real board rows: the design does a same-county + house-number-or-parcel match against the
  EXISTING rows of each shard's own source (a bounded query, not a full-board scan, since
  source is an indexed/filterable column) before landing anything, exactly mirroring this
  session's `verify_32_skips.py`/`fix_32_skips.py` logic rather than inventing a new method.

Either way, the mechanism is **never** `load_board()`/`write_artifact()`.

## 4. Re-apply today's intake rules at ingest time

The shard is a snapshot; trusting its `listing_type`/`source`/presence-on-board would let an
older shard resurrect a row the LIVE code now excludes. So before landing anything, each
candidate row is re-run (not re-fetched — these are field-level checks against the structured
dict the shard already has, no HTML, no network) through the same checks the live scraper
applies today:

- **Criminal/minor skip** (SC Public Index): re-check `defendant`/`plaintiff`/`name` for the
  minor-redaction token, and — once a shard post-dates fix (B) — `raw['sc_public_index']['subtype']`
  for the minor-settlement subtype and the criminal/non-CP case-type gate. A pre-(B) shard's
  `national.sc_public_index` rows have no subtype at all; the minor check still runs on
  party name regardless.
- **Subtype → listing_type mapping** (SC Public Index, (B) above): re-derive `listing_type`
  from `raw['sc_public_index']['subtype']` when present, rather than trusting whatever the
  shard's row already carries — the same `charleston_lane()`-based 3-way split (B) added.
- **HUD exclusion, corrected**: an earlier version of this bullet said HUD was "unregistered
  everywhere" — wrong, found later the same day. There are THREE HUD sources, not one
  (`national.hud_homestore`, `national.hud_reac_inspection`, `national.hud_section8_contracts`),
  and 978 rows from them were already on the board (excluding `hud_homestore` from two
  on-demand scripts earlier today did not stop the full engine from scraping any of the
  three — `scrapers/_registry.py:discover()` auto-discovers every file under `scrapers/` with
  no allowlist). The real fix landed in the registry itself, not just here:
  `scrapers/_registry.py` now has `OWNER_EXCLUDED_MODULES` (the three HUD module names, with a
  comment citing `docs/DPA_LEAD_RULES.md` 0.4), and `discover()`/`_iter_modules()` skip them
  and log once — the scraper files stay on disk but are never imported or run. **HUD records
  must never become board rows via this ingest path either**: any shard row whose source
  starts with `national.hud_` is dropped outright and logged with reason `"excluded source
  (HUD, owner-permanent)"`, independent of and in addition to the registry fix — a hand-off
  shard is read from a stored file, not live-discovered, so it needs its own check rather than
  relying on the registry to ever see it. The existing 978 already-landed rows were held
  (`not_a_lead_reason="HUD source, excluded by owner"`, scored out of both lanes) rather than
  deleted; whether to delete them is still the owner's call.
- **list_price / retail sources** (the opening_bid-is-really-a-list-price fix, and the newer
  `board_category="bank_owned"` convention): for a shard source in the known retail/REO set
  (`RETAIL_PRICE_SOURCES`, plus `reo.vrm_va_reo`/`national.fannie_homepath`/`homepath_json`/
  `national.freddie_homesteps`/`national.first_citizens_reo`/`national.usda_properties`),
  move `opening_bid` → `raw['list_price']` and set `board_category` the same way this
  session's apply scripts did, rather than landing the row as the shard wrote it.
- **Board_category/list_price survive append** — only true as of this session's RAW_KEEP fix
  (now on Mac/VM1; VM3 pending once its concurrent edit settles). The ingest design assumes
  that fix is live; if it is not, these two fields will be silently dropped again on append,
  exactly as happened earlier today — the ingest script should assert `"board_category" in
  web_artifact.RAW_KEEP` at startup and refuse to run otherwise, rather than silently losing
  data a second time.

Each rule lives in one small, named function (`_is_excluded(row) -> str | None`,
`_derive_listing_type(row) -> ListingType`, `_derive_list_price(row) -> dict`) so a new rule
is one more function in the list, not a rewrite of the loop.

## 5. Streaming, not a full board load

For each shard file (`.jsonl`, one JSON object per line):
1. Stream-read the shard line by line (never materialize the whole file, let alone the
   whole board) — `59,175` leads across 36 shards today is small enough that this is about
   discipline for next time more than urgency today, but the design should not regress when
   a shard source scales up.
2. For each row: apply horizon/scope filters (mirrors `_active_only`/`_in_scope`, reused as-
   is from `ingest_stealth_handoff.py` — these two are fine, only the board I/O around them
   is wrong), then the intake rules in §4, then the identity check in §3.
3. Batch candidates per source (not per row) into one `append_new_rows`/guarded-attach call
   per source, so the board is touched a bounded number of times (≤ shard count) rather than
   once per row.
4. No step ever calls `load_board()` or holds more than one shard's rows in memory at once.

## 6. Per-run log

One line per source, plus a final summary, written to a log file under `logs/` (not stdout
only, so a launchd-run copy is inspectable later) and printed:

```
national.sc_public_index   : fetched=465  in_scope=312  added=240  attached=8  skipped=64
  skipped: excluded_minor=3, excluded_hud=0, excluded_stale_dup=61
counties_nc.nc_ecourts_lis_pendens : fetched=26573 in_scope=24901 added=24777 attached=90 skipped=34
  skipped: excluded_stale_dup=34
...
TOTAL: fetched=59175 in_scope=... added=... attached=... skipped=...
```

`added` = new board row via the append path; `attached` = matched an existing board row via
the identity check, patched rather than duplicated (e.g. a hand-off row that is the live
scraper's own row, already on the board under a different run); `skipped` always carries a
reason key, never a bare count, mirroring `patch_existing_rows`'s own `unsafe_identity_skipped`
return shape (a real bug this session hit once already from treating a reason-keyed result as
a plain number — this design avoids repeating it by keying every skip bucket by reason from
the start).

## 7. Dry-run mode

`--dry-run`: runs every step above, including the per-source identity check (so the count is
real, not a guess), writes the same log, and returns before any `append_new_rows`/patch call.
This is the mode that should run first against today's shard set once the append-path fix
(blocker (a)) is confirmed merged, to hand over real "how many new rows per source would land"
numbers rather than a built-but-unverified estimate.

## 8. Open questions for the operator, not decided here

- ~~The board-row/side-index split in §2 is a starting classification, not a final one —
  `sc_public_notices` and `sc_rod_walled` in particular need a call.~~ Resolved 2026-12-22,
  see §2's ruling: identifies-a-property AND states-a-lane-fact → board row, else side index,
  applied per record.
- Whether "attached" rows (matched to an existing board row) should ALSO re-apply the list_price/
  board_category rules to the EXISTING row (patch it), or only skip it as a duplicate. This
  session's Message D precedent (the 32-skip investigation) suggests patching is usually the
  right answer when the match is genuine, but that was a one-off verification pass, not a
  standing rule — worth confirming before building this into a recurring job.
- Whether this becomes its own launchd job (parallel to `run_stealth_sources.py`, running
  shortly after it each day) or a manual `--apply` step an operator runs on demand. Nothing
  here assumes either; the dry-run-first design works the same way for both.
