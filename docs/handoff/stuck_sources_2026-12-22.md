# Stuck hand-off sources audit, 2026-12-22

Evidence: `docs/handoff/stealth_leads/*.000.jsonl` (all stamped first_seen 2026-12-22), `logs/stealth-handoff.log` (last six runs per source), daily `mac stealth hand-off` commits (one per day 12-18 to 12-22). No board writes were made.

| source | produces daily | last output | rows in latest file | error |
|---|---|---|---|---|
| national.sc_public_index | yes (6 consecutive OK runs; 477, 465, 465 recently) | 2026-12-22 | 465 | none |
| counties_sc.sc_public_index_lis_pendens | yes, but usually PARTIAL (5 of last 6 runs hit the soft timeout; one full run gave 1078) | 2026-12-22 | 221 | soft timeout, rows salvaged |
| law_firms.mcmichael_taylor_gray | yes (6 of 6 OK) | 2026-12-22 | 85 | none. Static count of 85 every run; sale dates in the file are as old as 2026-08, so the Power BI feed itself may be stale. |
| counties_nc.nc_civicplus_tax_sale | yes (last 3 OK, earlier TIMEOUT/PARTIAL) | 2026-12-22 | 52 | none now |
| counties_sc.sc_coastal_rosters | yes (6 of 6 OK) | 2026-12-22 | 40 | none |
| counties_nc.polk_tax | runs daily but is broken (PARTIAL every run) | 2026-12-22 | 1 | `scraper.timeout_partial salvaged=1` |
| counties_sc.sc_county_rosters | yes (6 of 6 OK) | 2026-12-22 | 2 | none |

## Verdict per source on the ingest question
Six of the seven (all but polk_tax) produce into the hand-off every day. For those, the gap the earlier audit saw is the missing ingest into the board, not the scrapers. The hand-off files are committed daily; nothing reads them into the board on a schedule (see `standing_ingest_design_2026-12-22.md`). polk_tax is both: a scraper problem and the same missing ingest.

## polk_tax: the real problem
1. The scraper has two stages: the Kania auction page (cheap) and 54 serial headed-browser surname searches of the county delinquent-tax database, plus detail fetches. The class `timeout_s` was 180 s. The search stage cannot finish in 180 s, so every run (checked 12-21 and 12-22 in the log) ends `timeout_partial salvaged=1`. The county's delinquent-tax rows have likely never reached the hand-off since this timeout applied.
2. The 1 row that does ship is stale. The county auction page still lists "Upcoming Auction Date: November 3rd, 2026" (parcel P65-38, $8,700), a sale that has passed. The row is a past sale, not a live lead. The county has not updated the page.
3. Minor: the surname list had "Jackson" twice.

Change made (working tree only, NOT committed, NOT run): `src/foreclosure_scraper/scrapers/counties_nc/polk_tax.py`, `timeout_s` 180 -> 1800 and the duplicate "Jackson" removed. It compiles. It is unverified: I did not run the headed browser search, so I do not know it yields rows or how long 54 searches take. Verify by running the scraper on the VM under the stealth runner and checking the handoff file. If the Cloudflare block also hits, the 1800 s will not help.

## Sources that do not produce
None of the seven produces nothing. Fixability of the weak ones:
- polk_tax: see above. Fixable (timeout) pending a real run. The auction page staleness is the county's, not fixable.
- sc_public_index_lis_pendens: partial output per run (221 vs 1078 on the one full run). Fixable by raising its timeout or batching by county; not done here.
- mcmichael_taylor_gray: produces, but the content looks frozen at 85 rows with old sale dates. Needs a check of whether the Power BI report is stale. Not done.

## Polk (follow-up, t_8b9d6286)
polk_tax rows are not delinquent leads: the one hand-off row is the Kania auction-page parcel P65-38 for a 2026-11-03 sale that already passed (a stale auction notice), and the county search-stage rows are current-year bills only (tax_year 2026, not late until 2027-01-06; see DONE_LEDGER 2026-12-22 Polk tax_year_status entry), which the DPA rule does not count as a tax lead.
Recommendation: retire polk_tax from the daily hand-off (the 1800 s timeout change is reverted); Polk delinquent coverage stays with `scripts/polk_tax_backfill.py` and the board's own tax-aging fields, and the Kania auction page can be re-checked by hand when the county posts a new date.

## Update (t_8b9d6286): sc_public_index_lis_pendens
Cursor + per-county cache (data/state/sc_public_index_lis_pendens_cache.json): each run refreshes the stalest counties inside its budget and ships all cached counties, so coverage completes across runs. Uses the shared sc_case_subtype mapping (Foreclosure 420 only). Full proof pass: 45 counties, 1,160 rows, 5,515 s (about 92 min, ~100 s/county, session reused). Known gap: Charleston's search never navigates (60 s timeouts); it returned 0 rows, which is a failed search not "no filings". It is now marked unverified and not cached (consistent with the earlier reCAPTCHA wall finding).
