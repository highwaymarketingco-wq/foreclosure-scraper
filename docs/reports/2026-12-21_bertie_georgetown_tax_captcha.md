# Bertie NC tax and Georgetown SC tax behind CAPTCHA, 2026-12-21 (task t_aa2650f0)

Dry run. No board writes, no crontab, no push. Spend about $0.012 of the $2.00 cap (2Captcha balance 18.52 before).

## What I checked first
- `docs/reports/2026-12-21_captcha_walled_inventory.md` rows 4 and 5 (Bertie: Turnstile, never tried with 2Captcha; Georgetown: reCAPTCHA v2, "wired, test needed").
- `docs/DONE_LEDGER.md`: no tax-bill entry for either county. Bertie only has declined marriage/jail/code-enforcement/vacant rows; Georgetown only declined GIS rows.
- `docs/CAPTCHA_STATUS_2026-12-15.md` (Georgetown "wired, TEST NEEDED"), `sc_tax_walled.py` (Playwright path, never produced rows), `sc_catalis_delinquent_roll.py` (Georgetown GUID e6511ede-... listed, noted as CloudFront-blocked 11/30).

## Bertie NC: WORKS, proven on 25 parcels
- Gate: `secure.webtaxpay.com/challenge.php` has one Turnstile (sitekey 0x4AAAAAACoWm_SuwAyz1JDk, action site_access). 2Captcha `turnstile` token, POST it as `cf-turnstile-response` with `return=index.php?county=bertie&state=NC`, plain curl_cffi, no browser. One solve served 25 lookups in one session.
- After the solve `search.php` (`search[search_by]=mapNo`, term = board parcel_id) returns real bill rows: bill no., tax year, map no., situs, amount due, PAID/UNPAID, back to 2016.
- Result on 25 Bertie board parcels (rows with a numeric parcel_id): **25 of 25 returned real bills** (4 to 15 bills each); 14 had an unpaid bill, all of them tax year 2026 (not yet delinquent until Jan 6 2027), 0 had two or more matured unpaid years. Sample is liensnc and heir-estate rows, so low delinquency is expected; it says nothing about the full population.
- Fill rate on the 40 Bertie rows I pulled from the board: 27 have a parcel_id (68%); 25 of 27 numeric. Two had dashed ids (`6864-33-8868`) that the site does not match. Rows without a parcel_id cannot be looked up by map no. (name search exists but was not tested for matching).
- Cost: 0.0015 per solve measured by balance. 25 lookups in about 1 to 3 solves, so well under $0.01 for the sample. Extrapolation, not measured: 2,283 rows is about 100 solves at worst, under $0.20.
- Traps found: (1) map no. search is a PREFIX match (5813789626 returned 862 bills for 60+ sub-parcels), so results are filtered to exact map no. (2) The string "No matching records returned" sits in the page template even on hits; my first script version read every one of 20 hits as no_match. Fixed: parse rows first, only then call it empty. This is the silent-success failure the repo warns about.
- Field it would fill: `raw.two_year_delinquent`, `raw.multi_year_delinquent_tax`, plus `total_due` / amount owed. Currently 0 of the sampled Bertie rows carry them.

Backfill: `scripts/backfill_bertie_webtaxpay.py`. Selects Bertie NC rows with a numeric parcel_id and no `raw.two_year_delinquent`, streams the board in 8 MB chunks (no json.load), appends to `data/backfill/bertie_webtaxpay_dryrun.jsonl`, skips parcels already in that file (resume verified: second run did only the 5 remaining of 25), re-solves if the session drops, stops at `--max-spend` (default $1). It writes a sidecar only; applying to the board is a separate locked step (`scripts/with_board_lock.sh`, `web_artifact.load_board()`), not done here.

Cheap upside: Haywood, Mitchell, Yancey, Columbus use the same vendor and the same gate; change `county=` and the sitekey if it differs.

## Georgetown SC: BLOCKED before the CAPTCHA, nothing spent
- `https://georgetowncountysctax.com/` returns 200 but is an empty Angular shell (Catalis Avalon). Every data and asset call goes to `d1ebsyxxbc7tep.cloudfront.net` and `avalon.sturgiswebservices.com`. From this machine both return 403 (CloudFront "Request blocked") for the app JS (`resources.min.js`), the CSS, and the POST `/data/<guid>/Records` with the Georgetown GUID, with chrome impersonation, correct Referer/Origin, over IPv4 and IPv6. Pickens' GUID gets the same 403, so it is the egress IP (this Mac's IPv4 is 35.148.176.51, an AWS-looking range), not Georgetown-specific. This matches the 11/30 note in `sc_catalis_delinquent_roll.py`.
- Because the app bundle cannot be fetched, I could not find the reCAPTCHA sitekey or which call needs the token. So I did not submit any solve. The inventory's "reCAPTCHA v2" is unverified from our side.
- Not tried: a US residential proxy (no `.secrets/dataimpulse_proxy.txt` on this machine; it is on the VM) or running from the VM. That is the next step and needs the VM, which this task's "run from the local repo" excluded. If the proxy clears the 403, Georgetown is likely the same JSON API as the other five Catalis counties and could be a straight roll scrape, not a per-row backfill.
- Fill rate and cost: none measured. Not built.

## Result
| | Bertie NC | Georgetown SC |
|---|---|---|
| Gate cleared | yes (Turnstile, 2Captcha, HTTP only) | no, 403 at CDN before any CAPTCHA |
| Real data after solve | 25/25 parcels | n/a |
| Cost | about $0.0015 per solve, about $0.012 total | $0 |
| Backfill | built, dry run, resumable | not built |
