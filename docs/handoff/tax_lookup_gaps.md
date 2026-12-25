# Live tax lookup gaps, HOT/WARM (task t_96572294, 2026-12-25), counts only

No names, addresses or parcels. No board writes. Open sources only, 2.2 s between requests, no CAPTCHA/login. Rested hosts (Berkeley paystar, Randolph, Rutherford/McDowell Avalon) were not contacted.

## Result: one real gap closed, the rest are walls or already covered

Every county named in the two reports was checked against `verification/verifiers/` and the done ledger first. Almost all of the "unchecked" tax rows are not missing verifiers:

| County (rows) | Status | Why |
|---|---|---|
| Williamsburg (6 page-capped) | **FIXED** | `tax_lien_qpaybill` already covered it, but stopped at the first 25-row grid page and returned `page_capped`. It now follows the grid pager (max 4 pages). Live rerun of the 6 rows: 6 of 6 resolved (2 stale, 4 parcel_record_ended), 0 capped, 12 requests total. |
| Williamsburg (24 owner layer) | not tax | roll owner layer, out of scope here |
| Pickens (6 WARM, 3 HOT) | verifier exists | `tax_lien_pickens` reads the county's published delinquent list. WARM sweep ran it: 4 confirmed, 1 sold at tax sale, 6 "not on current list" (a real answer, not a gap). The HOT report's "no live lookup built" was wrong; the bill portal itself is CloudFront 403 (wall, not touched). |
| Bertie (7) | wall | webtaxpay needs Turnstile (2Captcha); excluded by this task's no-CAPTCHA rule. Existing backfill script is in the ledger. |
| Gates (2) | dead end | ITSPublicGT old 1.0 build, HTTP 500 (ledger 2026-11-17, 2026-12-01). |
| Person (1) | dead end | ITSPublic search returns dead fields (documented in `tax_lien_itspublic`). |
| Surry (2) | covered | `tax_lien_itspublic` ran: 1 confirmed, others parcel_not_found (parcel id shape, not a missing source). |
| Madison, Guilford | covered | `tax_lien_ptscloud`; leftovers are parcel-not-found / no parcel id on the row. |
| Colleton | covered | qpaybill tenant `colleton` already in the roster. |
| Burke, Cleveland, McDowell, Lincoln, Caldwell | wall | Catalis Avalon with Google CAPTCHA (walls_register `avalon_tax`). |
| Ashe | wall | Cloudflare check on qPublic (walls_register `nc_tax_walled`). |
| Berkeley (52), Randolph (8), Rutherford (21+55) | rested | refused earlier; not contacted. |

## What changed
- `src/foreclosure_scraper/verification/verifiers/tax_lien_qpaybill.py`: `next_page`, `page_data`, `MAX_PAGES`; `search()` reads older grid pages when page 1 is full and a pager link exists. Any page failure keeps the old `page_capped` unconfirmed answer (never a false verdict).
- `tests/test_verification_tax_lien_qpaybill.py`: 3 new tests (pager followed and no longer capped; failed page 2 stays capped; pager parser). Verification suite: 2082 passed; the 1 collection error (`test_verification_sweep_speed.py`, import path) is pre-existing.

Net effect on the 200 WARM rows: tax read live 75 to 81. Other qpaybill counties (Spartanburg, Oconee, etc.) benefit from the same paging on long-history parcels.
