# NC CCHS classic ROD (Orange, Stanly, Surry): probe, 2026-12-22

tested_from: Mac residential IP, 2026-12-22 00:00-00:40 EST. Not tested from the VM. No board writes, no CAPTCHA spend ($0).
10 board owner names per county, per-name results in the `2026-12-22_nc_cchs_classic_probe_*.json` files beside this report.

| County | Result | Cause | What a full run needs |
|---|---|---|---|
| Orange | **Works, 10/10** (counts 1 to 37, getall rows match) | The "challenge page" wall is the reader's own client: `nc_polite._requests_session()` is plain requests/httpx, which Cloudflare 403s ("Attention Required"). The same URLs over `curl_cffi` `impersonate="chrome"` return 200 and real results. No search_token, no CAPTCHA, no browser. | Make the NC cchs_classic reader session a curl_cffi Chrome-impersonating session (same GET flow root -> application.asp -> realestatesearch.asp -> SearchService.asp as today). Pace 2.5s. |
| Surry | **Works, 10/10 as is** (counts 2 to 91) with the existing reader, plain HTTP | none | Nothing. It was never walled. Run as is. |
| Stanly | **Reader is stale; works with a browser-minted token, 9/10** | Stanly left the self-hosted 72.15.246.186 (TCP 80/443/8080 time out; ConnectTimeout in the reader, ping answers). It now lives on `us4.courthousecomputersystems.com/Stanlyncnw/`. `application.asp` is a Cloudflare "Just a moment" 403 to curl_cffi, but the body in a real browser holds `var searchToken`. Posting `search_token` with the classic query returned real counts (JHA holdings 103, MARTIN ROGER A 44, MI Homes 46, 0 for two builders) and getall 200. 1 of 10 returned `400 Bad Request` (EDGEWATER ON LAKE TILLERY, unexplained, likely query quirk of a long name; not diagnosed). | Point Stanly at the us4 URL, then reuse the Cleveland browser-token loop (`scripts/cleveland_cchs_lien_loop.py`, patchright, Mac, one tab, POST with search_token). Same caveats as Cleveland: counts are real here (recordcount differs from cap), token lifetime not measured, `us4` Turnstile has been a hard wall on other tenants (see county_sweeps docstring), so re-mint on 400/`session_expired` and watch for a Turnstile page. |

## Notes
- The reader reports Orange as `walled: challenge page`, and `mark_walled` then skips the county for the run, so a TLS fingerprint block looked like a permanent wall. It is not a wall.
- `search_by_name()` returns only docs and drops the reason; use `ADAPTER.search()` to see `status/reason` when probing.
- The 8,266 eligible rows were not counted again here; per-county split is not in this probe.
- Production code was not changed (task is probe only). Follow-ups: (1) impersonated session for cchs_classic (fixes Orange), Surry then runs through `backfill_rod_generic_boardwide.py`; (2) Stanly URL move plus browser-token loop.
- Probe script for Stanly: `scripts/probe_stanly_cchs_browser.py`.
