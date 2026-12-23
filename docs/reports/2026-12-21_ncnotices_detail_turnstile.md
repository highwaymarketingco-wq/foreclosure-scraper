# ncnotices.com detail pages: Turnstile solved, body still not served (2026-12-21)

Result: detail-page fetch does NOT work. Fill rate from detail pages is 0/20. The gate is no longer the blocker. The server returns no notice body after the gate passes.

## What was tested
- `scripts/ncnotices_detail_probe.py` (new, read-only, no browser): curl_cffi (chrome impersonation) GET of `Details.aspx?ID=<id>`, 2Captcha Cloudflare Turnstile solve (sitekey `0x4AAAAAADs-29tdUBxeI6cO`, via `enrichment_2captcha.solve_turnstile`), then POST of the ASP.NET form with `cf-turnstile-response` and the `btnViewNotice` button.
- Sample: 20 random notices from `docs/handoff/stealth_leads/public_notices.nc_notices_counties.000.jsonl` with no street_address (13 foreclosure, 5 tax_foreclosure, 2 heirs; 17 counties). Raw per-notice results: `docs/reports/ncnotices_detail_probe_2026-12-21.jsonl`.

## Numbers
| step | count |
|---|---|
| GET detail page 200 with viewstate | 20/20 |
| Turnstile token returned by 2Captcha | 20/20 (about 10 s each, about $0.003 each) |
| POST accepted, "You must complete the challenge" error gone | 20/20 |
| Notice body (`lblContentText`) non-empty | **0/20** |
| Address / parcel / sale date recovered from detail | **0/20 / 0/20 / 0/20** |

All 20 responses carry the same server message: "Sorry, there was a problem loading the search results page." The metadata panel (city, county, keywords, authentication number) is also empty.

Baseline for context (existing 929-row handoff file): street_address 68 (7.3%), parcel_id 0, sale_date 0.

## Extra checks (single notice each)
- Starting from a real search session (Search.aspx, "Foreclosures" popular search, SID taken from a result row, Details.aspx?SID=..&ID=..): same error after a passing token.
- `DetailsPrint.aspx` is gated by the same challenge. Without a token it returns no body.
- Without a token the page says "You must complete the challenge", so the token is being read and accepted. The failure comes after it.

## Conclusion and what did not work
- The earlier docstring conclusion (nc_notices_counties.py WALL section: 14/14 browser attempts hit this same error) is confirmed with a second, independent method: 20/20 with HTTP plus a paid-lane 2Captcha token. Browser timing is not the cause.
- Not tried: a real browser with the 2Captcha token injected (no VM access from this worker, the SSH keys here are rejected, and the standing rule is no local browsers). It is unlikely to differ, because a real browser got the same error in the earlier tests, but it is not ruled out.
- The failure looks like a vendor-side defect in the notice-body load. I can't prove that from outside. I did not find any input change that clears it.
- Practical recommendation: leave detail fetch off the critical path. The grid preview remains the only source. Do not spend more 2Captcha credit on this until a browser-based run on a VM shows a different result.

## Not changed
No board writes, no scraper code changes, no crontab changes, no push. The only new file besides this report and the jsonl is `scripts/ncnotices_detail_probe.py`.
