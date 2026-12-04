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
