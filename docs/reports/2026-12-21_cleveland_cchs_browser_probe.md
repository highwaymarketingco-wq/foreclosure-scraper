# Cleveland NC CCHS (us5) lien search: browser probe, 2026-12-21

**Result: works with a browser-minted token. The earlier "session_expired" was not a session-affinity or Cloudflare problem.**

## Root cause
Cleveland's `realestatesearch.asp` now does what the us4 tenants do. Its `ajax()` function POSTs every query with a
`search_token` form field. The page reads that value from `window.parent.searchToken`. The token is set in the
`application.asp?resize=true` page body as `var searchToken = '{...}'`. Without it, `SearchService.asp` answers `400 session_expired`.
The client never sent a token, so every request looked expired. The ASP cookie that changes on every response is a side effect and is not the cause.

`application.asp` answers HTTP **403** with the full page body when fetched from a browser. A plain `curl_cffi` GET of the same URL gets 403
with no token in it (Cloudflare challenge). So a status-code check would read it as a wall. Read the body, not the status.

## Evidence (Mac, patchright Chromium, headed, one tab, no board writes)
- Flow: `/clevelandnc/` -> `application.asp?resize=true` (403, body contains token) -> `realestatesearch.asp`.
- Before the token fix (probe v1, 10 names): GET 405 and POST 400 `session_expired` for 10 of 10, with a browser session. A browser alone does not fix it.
- With `search_token` in the POST body (`scripts/probe_cleveland_cchs_browser.py`, 10 names: HAMRICK, WRAY, PUTNAM, BRIDGES, HUMPHRIES, LEDFORD, MORROW, PHILBECK, BAILEY, GREEN):
  10 of 10 returned HTTP 200 with a real `<SearchResponse>`. Each reported `recordcount` equal to the `maxrecordcount` sent (20). Per-name results are in `docs/reports/2026-12-21_cleveland_cchs_browser_probe.jsonl`.
- `cmd=getall&start=0&offset=5` (with the token) returned real `<GetPageResponse>` rows (grantor, grantee, kind, book/page, date).
- **Replay over plain HTTP works:** token and cookies taken from the browser, then a `curl_cffi` (impersonate=chrome) POST to `SearchService.asp` returned 200 with a real record count (WRAY, 50 requested, 48 docs). A browser is only needed to mint the token.
- The headless browser tool session (cloud IP) is hard-blocked by Cloudflare (1020-style "Sorry, you have been blocked") on every courthousecomputersystems.com URL. The Mac IP is fine. The VM was not tested (SSH timed out from here).

## Caveats
- `recordcount` equals the cap I sent, so these counts are caps and not true totals. A real run needs a count/page loop that checks `recordcount < maxrecordcount`, or it will treat 20 as a count.
- Token lifetime and whether it is bound to the ASP cookie were not measured. The replay used the same cookies; the token was used for ~1 minute.
- Clicking name searches in the actual UI was not done. The probe used the page's own request, not synthetic clicks.
- `rate_limited` is a documented reply in the page JS. I did not hit it at 2s spacing over 10 names.

## What a full Cleveland run needs
1. A token-mint step in `rod/cchs.py` for Cleveland (and Burke, same us5 stack, untested): load `/<root>/`, then `application.asp?resize=true`, regex `var searchToken = '([^']*)'` out of the body regardless of status, keep the cookie jar.
   Needs a real browser (patchright) because plain HTTP gets the Cloudflare 403 challenge page with no token. Run it from the Mac or VM, not the cloud browser.
2. Send every `SearchService.asp` call as POST with `search_token=<tok>` in the body, URL-encoded, through the same cookie jar. The existing `_search_or_post` GET-then-POST fallback needs the token added.
3. Re-mint on `session_expired`. Throttle (>=2s, honour `rate_limited`).
4. Then `backfill_cchs_lien_sweep.py` for Cleveland under `scripts/with_board_lock.sh`. Not done here (no board writes by task design).
5. Check the other us5 tenants (Burke, Caswell, Gates, Dare, Caldwell, Currituck): the ledger says the 13 swept today worked, so they probably do not enforce the token yet.
