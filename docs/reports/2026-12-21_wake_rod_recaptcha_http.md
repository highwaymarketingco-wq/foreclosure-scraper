# Wake ROD (rodrecords.wake.gov) behind reCAPTCHA v2: working HTTP path, 20-row dry run (2026-12-21)

Result: it works, and no browser selectors are needed. 17 of 20 sampled Wake owner names returned real instruments (instrument number, book/page, doc type, recording date). 16 of 20 are confirmed by the party names in the results. Dry run only, no board access, no board writes.

## What I checked first
- `docs/reports/2026-12-21_captcha_walled_inventory.md` row "Wake ROD: solved in 42 s, then search fields missing (Tyler UI changed)". The 16,857 is the gap-matrix count for Wake `atty_rod_lien_checked` (`docs/gap_matrix/README.md` line 131), i.e. rows with no `raw['rod']`.
- `docs/DONE_LEDGER.md` line 1020 (Wake "wall confirmed, kind A") and `rod/nc_tyler.py` (`WALLED_COUNTIES = ("Wake",)`, "left to a person"). So nothing had ever run Wake through a solver on the lien path.
- `nc_rod_captcha.py` already has a browser flow (`_fetch_wake`, fields `#field_RecordingDateID_DOT_*`, `#searchButton`) and `scripts/debug_wake.py`.

## What was actually wrong
The search fields were not missing in the site; the browser never got past the gate. The page's `onReturnRecaptchaCallback` calls `POST /web/checkHuman` with the token, and only then enables `#submitDisclaimerAccept`. My patchright run solved the token (77 s) but the injected token never enabled the button (button stayed `disabled`, no `data-callback` function found), so the search route kept redirecting to `/user/disclaimer` and the form was never rendered. The "UI changed" reading was a symptom of that. The search form itself is unchanged: ids `field_BothNamesID_DOT_Surname/Name`, `field_RecordingDateID_DOT_*`, `field_selfservice_documentTypes`, `#searchButton` are all present, plus new unused `...Human`, `...Soundex`, `field_UseAdvancedSearch`.

## Working path (pure HTTP, curl_cffi, run on VM1)
1. GET `/web/user/disclaimer` (cookie `JSESSIONID`).
2. 2Captcha reCAPTCHA v2, sitekey `6LemVGAUAAAAAB_iW1wbaE4_s0Z5SoSakm6GI8St`. Solve time 19.5 s and 35.6 s on two runs (the 77 s earlier was the slow tail).
3. POST `/web/checkHuman` with `g-recaptcha-response`, reply `true`.
4. POST `/web/user/disclaimer` (empty body, XHR headers), reply `true`.
5. Then the existing `rod/nc_tyler.py` Self-Service flow works unchanged: GET `/web/search/DOCSEARCH341S2`, POST `/web/searchPost/DOCSEARCH341S2` with `selfservice_fields()`, GET `/web/searchResults/...?page=k`, `parse_selfservice()`.
One solve covered all 20 lookups with no session loss.

## Sample (seeded random, 20 distinct Wake owner names with no `raw['rod']`, first 22K streamed board rows)
Files: `wake_rod_sample_20.json`, results `wake_rod_sample_results_2026-12-21.json`, retry `wake_rod_retry_results_2026-12-21.json`, scripts `scripts/wake_rod_http_probe.py`, `scripts/wake_rod_sample.py`.

| outcome | names |
|---|---|
| Instruments returned, party names match | 16 |
| Instruments returned, party names do NOT match the query (THE WAVERLY APARTMENTS, 21 rows) | 1 |
| Zero instruments (Lennar Carolinas LLC, Craig Ecenrode) | 2 |
| Zero at first pass because the shared `parse_owner()` mangled the name; fixed by searching the cleaned full name as an entity | 4 of the 17 above (Gardens at Wynslow Park Apartments, Flats at 540, Auston Grove Apartments, Kildaire/Tryon LLC) |

Fill rate: 17/20 = 85% any instruments, 16/20 = 80% verified. Pre-fix, with the repo's `parse_owner()` as is, it was 13/20 = 65%. Every returned row had an instrument number. Lookup time 0.4 to 5.8 s each.

## Cost
2Captcha balance 18.76643 to 18.76344 over the 20-name run: $0.0030, one solve. That is about $0.00015 per name and $0.003 per session. For 16,857 rows (estimate, not measured) the solve cost is under $0.05 even at one solve per 100 lookups; the real cost is time: about 3 s per lookup is roughly 14 h serial.

## What did not work or is not settled
- The browser path (patchright, inject token, click Accept) failed as above. Not needed anymore.
- Results are capped by my sample script at 3 pages (75 instruments); `nc_tyler.PAGE_CAP` is 5. 8 of 20 names hit the 75 cap (common names or developers: John Simms, Robinson, Toll, Davidson...). A name-only search for a common name is not evidence of a lien on that parcel; the lien decision needs date/doc-type filtering and name matching, which this probe does not do.
- `parse_owner()` turns "FLATS AT 540" into "AT, FLATS". That affects every county using it. Not changed here.
- THE WAVERLY APARTMENTS returned 21 rows with none containing the query words; treat as a loose match.
- Not done: lien classification, writing `raw['rod']`, wiring Wake into `rod/nc_tyler.py` COUNTIES / `WALLED_COUNTIES`, a larger sample, whether the session survives hundreds of lookups. Those are the next step, and a board write must go through `scripts/with_board_lock.sh` after a dry run, selecting only rows with no `raw['rod']`.

No crontab changes, no push, no full board load (streamed the first 22K rows and stopped), no board writes.
