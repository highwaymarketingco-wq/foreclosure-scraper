# CCS register hosts: real search-path probe (2026-12-04)

Task t_b0e0f689. All probes are plain curl/httpx from the Mac, UA Mozilla/5.0. No CAPTCHA solving, no
Turnstile/WAF bypass, no login. No scraper code was built: no county's real search came back open.

## Per county

| County | Host / product | Real search path tried | Result |
|---|---|---|---|
| Harnett | us6.courthousecomputersystems.com/HarnettNC/ (CCS DevExpress "LRSearch") | GET root 200 (132KB real app); POST LRSearch/ExecuteSearch | Root HTML carries "Please complete the CAPTCHA to enter this site" + reCAPTCHA v2 sitekey 6LfblzYq...hbD4Rb. POST ExecuteSearch gets a Cloudflare 403. WALLED (reCAPTCHA + CF). Already registered in rod/ccs_devexpress.py, but only works inside an operator-cleared browser session. |
| Randolph | us5.../RandolphNC2/ | same | Same CAPTCHA gate text + sitekey, same product. WALLED. |
| Stokes | us6.../StokesNC/ | same | Same. WALLED. |
| Greene | greenenc.courthousecomputersystems.com | same | Root 200, reCAPTCHA marker present. WALLED. |
| Iredell | iredellnc.courthousecomputersystems.com | root | 403 Cloudflare "Just a moment...". WALLED (CF challenge). |
| Alleghany | alleghanync.courthousecomputersystems.com (host found from county ROD page; the guessed us4/NC paths 404) | root, POST LRSearch/ExecuteSearch | 403 "Just a moment..." on both. WALLED (CF challenge). |
| Washington | us4.../WashingtonNC/ (static site) and /WashingtonNCNW/ (classic ASP app) | disclaimer.asp -> application.asp?resize=true; realestatesearch.asp | Static site 200 but only fees/rules/marriage-info pages (no index). realestatesearch.asp 200 (316KB). The search needs window.parent.searchToken from application.asp, which is behind a Cloudflare Turnstile challenge (see rod/county_sweeps.py "THIRD NAMED EXCEPTION", 2026-11-13). Not re-attempted. WALLED (Turnstile). |
| Tyrrell | us4.../TyrrellNC/ and /TyrrellNCNW/ | same | Re-probed today: application.asp?resize=true returns 403 "Just a moment...". Same wall as Washington. WALLED (Turnstile). |
| Moore | rod.moorecountync.gov, Harris Recording "Access Web UI" 2023.1.2 (ASP.NET + Infragistics). NOT a CCS host and not the Cott/Aumentum v4 that rod/aumentum.py reads. | Accept disclaimer (postback lnkAccept, works), GET RealEstate/SearchEntry.aspx (200, full form: party/grantor/grantee, doc-type list, date-filed range, index 07/01/1988 to 12/03/2026), Marriage/SearchEntry.aspx (200, form), RealEstate/ListOfGrantors.aspx (200, shows real names) | NO CAPTCHA on the pages. Server header is cloudflare. Disclaimer, form pages, GET of the grantor list all work. Submitting a search is unresolved: the Real Estate form POST (hand-built, Infragistics igtxt clientState fields guessed) returned the same form with no result, or Error.aspx. A postback on the grantor-list name lookup got a Cloudflare 403 (no cf-mitigated header, no challenge page, body is the app's own page shell). I could not tell a WAF block from my malformed ViewState/clientState. UNRESOLVED, not walled, not working. A browser-driven attempt on the VM is the next step (not done here: memory rule says no browsers locally). Candidate real win if it opens. |
| Wake | rodrecords.wake.gov/web (Tyler/Avalon-style) | /web -> /web/user/disclaimer -> search page | reCAPTCHA v2 checkbox, sitekey 6LemVGAU...SI8St, data-callback onReturnRecaptchaCallback. WALLED. Already known (nc_rod_captcha.py). The "rodrecords.wake.gov/" root 404 in the task text is just the wrong path; /web is the app. |

## What I did not do
- No CAPTCHA solves, no Turnstile attempts, no login. Several of these were previously operator-solved
  in a browser session (ccs_devexpress.py docstring); that is not repeatable headless.
- No code, tests or commits: nothing met the "real search works with no wall" bar.

## Follow-up worth doing
1. Moore: run a real browser on the VM (DISPLAY=:99), accept disclaimer, fill RealEstate/SearchEntry party
   field, press Search, see if the results grid renders. If yes, write a reader under
   src/foreclosure_scraper/rod/ for Harris Access Web UI (also covers other Harris NC counties).
2. Harnett/Randolph/Stokes/Greene: stay as operator-cleared-session readers only.

## Moore follow-up

Result: YES. A real JS browser on the VM (Playwright chromium, DISPLAY=:99, 2026-12-04) gets a real results grid from rod.moorecountync.gov. No CAPTCHA, no 403 on the disclaimer (the 2026-10-07 403 in nc_harris.py is no longer reproduced), no WAF barrier met.

Interaction sequence that works:
1. GET https://rod.moorecountync.gov/ ; click "Click here to acknowledge the disclaimer" ; wait ~3s for the postback.
2. goto /RealEstate/SearchEntry.aspx.
3. Click #cphNoMargin_f_txtParty and TYPE with real keystrokes ("SMITH JOHN", 60ms delay), press Tab.
4. Click #cphNoMargin_SearchButtons1_btnSearch ; wait for URL /RealEstate/SearchResults.aspx.
Failure mode found on the way: pg.fill() on the party box leaves Infragistics empty and the page returns "Please enter search criteria." (this is why hand-built POSTs failed too). Keystrokes fix it.
Result: "Showing Records 1 through 25 (258 records found)", 11 pages, same WebDataGrid column keys as Mecklenburg/Carteret. Evidence: docs/handoff/moore_harris_results_2026-12-04.png (entry form shot) and tests/fixtures/moore_harris_results.html (rendered results).
Marriage: Marriage/SearchEntry.aspx via the existing marriage_search("Moore", ...) returned 28 licences for SMITH JOHN (license_no, applied/married dates, groom, bride, status).

Same product: Mecklenburg (meckrod.manatron.com) and Carteret (deeds.carteretcountync.gov) were already on rod/nc_harris.py. Moore is the third; no other NC county in this doc uses it.

Code: no new reader needed. rod/nc_harris.py is already the generic Harris adapter (per-county root, real estate by party/side/date, marriage). Change: Moore added to COUNTIES, WALLED_COUNTIES emptied, Moore added to RENDER_ROD_CONFIG (OFF by default, FORECLOSURE_NC_HARRIS_ROD=1 enables). Not covered: doc-type filter (the adapter filters by party/side/date only).

Live run on the VM through the adapter (search_by_name_status_sync("NC","Moore","SMITH JOHN",10)): 10 RodDocs, e.g.
- 1994-07-22 DEED book 1018 page 404 inst 184133, SMITH JOHN -> ALDRIDGE CATHERINE H
- 1998-12-30 DEED OF TRUST 1460/156 inst 98022821, SMITH JOHN / AKA -> PACESETTER CORPORATION
- 2000-08-08 CANCELLATION 1647/391 inst 2000011511
- 2005-12-27 QUIT CLAIM DEED 2948/535 inst 2005025505, PINEBLUFF TOWN OF -> SMITH JOHN
Marriage rows: 1986-04-26 license 19860302 SMITH JOHN ANDREW / SANZ KAREN EILEEN (status R), plus 4 older.

Tests: tests/test_nc_rod_harris.py 11 passed (new test_moore_rendered_results_fixture_parses on the saved fixture; registry test updated); tests/test_gap_matrix.py 147 passed. tests/test_top80_register_ors.py has 2 failures (Charleston 'disclaimer_click' != 'captcha'); they fail identically with my changes stashed, so pre-existing. The full suite was not run end to end (gap_matrix alone takes ~18 min).
