# qPublic / Schneider family: gate type and whether a pass returns data (task t_d27f2fab)

Dry run. No board writes, no crontab, no push. Run from the repo root; browser work ran on VM1 over SSH.

## Answer

- **It is not a Turnstile gate.** The qpublic.schneidercorp.com pages return Cloudflare's interstitial (`cType: 'precursor_interstitial'`, HTTP 403 `cf-mitigated: challenge`, title "Just a moment...") to plain HTTP, with no Turnstile sitekey in the page. A stealth browser (Scrapling `StealthyFetcher`, solve_cloudflare on) clears it on the VM with no CAPTCHA to solve. **2Captcha was not used. Cost: $0.** Florence, Orangeburg, Newberry, Lancaster and Colleton all loaded real Search pages (HTTP 200, no challenge left) on the VM.
- **After the gate, data does come back, for some counties.** 20-row sample (6 per county, 1 for Orangeburg after its breaker tripped; 19 results saved): **8 of 19 returned a verified market value (42%)**. Each filled card was parsed from the parcel page and checked to contain the row's street number.

| County | Rows tried | Market value filled | Other outcomes |
|---|---|---|---|
| Lancaster | 6 | 3 | 3 ambiguous (several parcels match the address) |
| Colleton | 6 | 3 | 3 no match |
| Newberry | 6 | 2 | 2 no match, 2 ambiguous |
| Orangeburg | 1 | 0 | **"Access Restricted": search results need a county login.** The gate here is not Cloudflare. Skipped by a circuit breaker. |

  Sample is small; treat 42% as a rough guide (range roughly 20 to 65%).
- Orangeburg's 4,833 rows are not reachable by this route. Florence's 3,874 are already covered free by `assessor_cards/florence_sc.py` (county CGI, no Cloudflare), so the inventory's "Florence + Colleton 7,037" is really Colleton 3,281 plus rows Florence's own source already handles.

## What I checked first
`docs/reports/2026-12-21_captcha_walled_inventory.md` (rank 8: "Turnstile not established"), `docs/DONE_LEDGER.md` (no prior qPublic run; 2026-11/12 dead-end entries for Edgefield, Allendale, Lee, Fairfield), `assessor_cards/qpublic_render.py` (existing Scrapling adapter, states the bypass is free), `backfill_florence_assessor_card.py`.

Counts re-measured on the board (SC rows with no market_value/assessed_value): Orangeburg 4,833; Colleton 3,281; Florence 3,874; Newberry 1,823; Lancaster 1,442; Edgefield 840. Inventory's 16,423 = these counts less the double-listed ones.

## Findings that changed the plan
- The existing adapter's global typeahead returns **zero suggestions** on these apps. The **address-search form** on the Search page works; `qpublic_render._resolve_via_search` would fail the same way here.
- Search results sometimes land on a result list (PageTypeID=3) not a card. The script clicks the result whose row text carries the full street string; if none or several, it records `ambiguous` and moves on.
- Edgefield: I did not find a working AppID/PageID in this task (the earlier guess returned a 500). Not tested.

## Backfill (built, dry run only)
`scripts/backfill_qpublic_market_value.py --counties Lancaster,Colleton,Newberry --limit N` (N per county).
- Streams the board (`board_parts.iter_rows`, never loads it whole) and selects SC rows with no market/assessed value and a numeric street address.
- Resumable: every result is appended to `data/qpublic_backfill/results.jsonl` immediately; rows already there are skipped on rerun. Row key = `dedupe_key`, else id, else `county|address` (the first attempt skipped everything because many board rows carry no `dedupe_key`; fixed).
- Writes proposed values only. It never touches the board; applying would be a separate step under `scripts/with_board_lock.sh` via `load_board()`.
- Not yet done: unit tests; retry-on-ambiguous by parcel ID; the Edgefield config.
- Speed: roughly 20 to 60 s per row single-threaded. Reachable rows (Colleton + Newberry + Lancaster = 6,546) at about 42% is roughly 2,700 fills and about 1.5 days of VM time. Expect a rate limit; stop on repeated non-card pages.
- Sample output is saved at `docs/reports/2026-12-21_qpublic_sample_results.jsonl`.

## Caveat
Two earlier runs of the script in this task were flaky or buggy (page race, key bug) and were discarded; the numbers above are from the third, clean run only.
