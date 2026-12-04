# Round 3 findings, WALLED batch 1/3 (2026-12-04, Hermes, task t_cfdf4eff)

Scope note: the batch is about 400 rows, but they collapse to a handful of distinct walls. Method: plain curl from the Mac (desktop UA) plus the repo's own scoped runner (scripts/run_scoped_scrapers.py, dry run). No browser was launched locally. Nothing below is claimed live unless a command run this session returned it.

## 1. Union NC multi_year_delinquent_tax (3,185 rows) and atty_tax_verified_confirmed / atty_rod_lien_checked (Union)  -- FIXED, LIVE
- Wall: www.unioncountync.gov is Akamai-blocked (HTTP 403 to plain curl). The existing scraper already gets past it with the repo's curl-cffi Chrome fingerprint tier, not a new technique.
- Found: the scraper returned count=0, outcome=BLOCKED, even though the log showed csv_rows=5720. The wall was not the cause. The county's CSV header drifted to "Primary Source " (trailing space), so the real-estate filter missed every row. This is the silent-success class from CLAUDE.md.
- Fix: _parse_csv in src/foreclosure_scraper/scrapers/counties_nc/union_delinquent_tax.py now strips header keys. Regression test added in tests/test_union_delinquent_tax.py (9 passed).
- Live run after fix: `run_scoped_scrapers.py --slugs counties_nc.union_delinquent_tax --limit 10`: 5720 CSV rows -> 290 real-estate parcels, 141 with multi-year delinquency. Of a 10-row sample, 7 were new to the board and 3 already on it. Sample: parcel 09125043, EVANS, WILLIE P HEIRS, $16,897.57 owed, 5 unpaid years (2021-2025).
- Not applied to the board (dry run). Run with --apply under scripts/with_board_lock.sh when you want it landed.

## 2. Rutherford NC multi_year_delinquent_tax (11,222 rows)  -- ALTERNATIVE SOURCE CONFIRMED LIVE
- Wall on file: rutherfordcountync.gov (captcha marker on the page).
- Alternative: the existing counties_nc.rutherford_tax reader (county xlsx delinquent list). Live this session: outcome OK, 9,328 rows scraped, sample parcel 0633906436, EAST WEST ASSOCIATES LLC, $3,061.92. The 10 sampled rows are already on the board, so this column is already covered without touching the wall.

## 3. McDowell NC multi_year_delinquent_tax / tax_verified (bttaxpayerportal.com, "CAPTCHA")
- Live this session: bttaxpayerportal.com returns 200 but only a 703-byte stub with no captcha marker. I did not probe search. counties_nc.mcdowell_tax_foreclosure ran clean but returned 0 rows (ZERO_RESULT), so no delinquent data was obtained this run. Status: unresolved, no alternative found.

## 4. Polk NC (tax_verified, multi_year_delinquent_tax)
- polknc.gov returns 200 to curl with a captcha marker on the home page. counties_nc.polk_tax needs a real browser (nodriver). It failed locally with "Failed to connect to browser". I did not retry, because the project rule is VM-only browsers, and the VM was not reachable over SSH from this session. Status: not verified this run.

## 5. Tyler Portal NC (portal-nc.tylertech.cloud): ~70 counties of atty_probate_case, atty_heir_candidates, lt_estate_lead, lt_probate_notice
- Live this session: the landing page says "Tyler Technologies has made an update to Portal requiring a CAPTCHA challenge every ten minutes for anonymous, registered, and elevated access users." That is a vendor-wide wall, not a per-county one.
- Alternative checked: ncnotices.com (200, no captcha on the landing page). The repo already has public_notices/nc_heir_notices.py and ncpublicnotices.py for it, and the batch notes say the heir_naming_publication rows have "ncnotices.com bodies CAPTCHA-walled". I did not re-test body pages here. Status: no equivalent free source found for estate case files. Not worked further.

## 6. Courthouse Computer Systems (CCS) register hosts: Wake/Randolph/Harnett/Iredell/Moore/Washington/Stokes/Greene/Alleghany/Tyrrell etc. (liens, atty_rod_lien_checked, divorce_no_subsequent_deed, marriage_license)
- Live this session (plain curl): us4 and us5 .courthousecomputersystems.com return 200 with a 23-byte body ("Thanks for stopping by!") at the root. us6 returns 403. rodrecords.wake.gov returns 404 at the root. rod.moorecountync.gov returns 200 (53 KB, no captcha marker on the landing page).
- Deed search paths on these hosts were not probed, and a root 200 says nothing about searchability. No different free source for ROD liens/deeds was identified. Status: unresolved.
- Free, equivalent, unauthenticated data that does exist: NC OneMap parcels (services.nconemap.gov NC1Map_Parcels FeatureServer/0, live this session, maxRecordCount 5000, fields incl. ownname, legdecfull, saledate, transfdate). Counts this session: Hoke 30,524; Swain 12,669; Bertie 18,788; Polk 18,211. This gives owner, short legal and last transfer date for those counties, but not lien or probate records. The repo already uses it (enrichment_nc_onemap, county_deed_ref).

## 7. Other tax portals in batch (live status this session, plain curl)
- bertie.webtaxpay.com, webtax.averycountync.gov: no response (curl code 000).
- halifaxnctax.com: 403 Cloudflare "Just a moment".
- lincolncountytax.com: 200, reCAPTCHA marker. No alternative found.
- taxpa.edgecombecountync.gov: 200 but a default IIS page. lrcpwa.ncptscloud.com (Burke): 200 JS SPA shell. Neither was probed for data.

## Not worked
The remaining rows (Hoke/Swain/Lenoir heirs, Caldwell/Wilson/Cherokee/Ashe/Chatham tax, Gaston/Rockingham e-Vault, lt_* rows) share the walls above. Nothing was run on them. Not claimed.
