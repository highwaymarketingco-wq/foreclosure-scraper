# Hermes directives: 2026-11-30

Supersedes `hermes_directives_2026-11-29.md` for the same 28-source wall list. HERMES.md stays
your standing operating manual; this file is the current, row-prioritized brief on which of
those 28 sources are genuinely your lane (CAPTCHA or login, no free bypass), which already have
a working fix and need nothing more, and which are not solvable by any technical means at all.

Four things moved since yesterday's file, all verified live today, none of them CAPTCHA work:
the Lexington column bug that yesterday's note said still silently affected the credentialed
`sc_countyfusion_rod.py` scraper is now ALSO fixed there (separate from the sweep-tool fix,
commit `63acf2a6`); Georgetown County SC's real tax-roll GUID is now wired into
`sc_catalis_delinquent_roll.py` (confirmed against the vendor's own live client directory, not
guessed); Bertie County NC tax turns out to already have a working free substitute; and the
`scportal.hostedbyspartan.com` SC probate cluster is confirmed already free and working, no
CAPTCHA, nothing to do. Columbus County NC tax is still genuinely open and still yours (see Part
2A item 7 below, newly added).

Read Part 1 first so you do not duplicate work that is already done. Part 2 is the actual punch
list, ordered by rows affected. Part 3 covers the one remaining thing this pass could not pin
down. The action list at the end restates the same order as a short checklist.

## Part 1: Already resolved or already bypassed. Nothing left for you here.

### Kofile/GovOS, Lexington SC ROD (item 3)
Both paths work, no CAPTCHA anywhere on this platform. The zero-credential guest path (`POST
login.action` with `public=true`) returns a working session even with no visible guest button on
Lexington's page; a 180-day sweep returns 342 real adverse instruments. The credentialed scraper
`src/foreclosure_scraper/scrapers/counties_sc/sc_countyfusion_rod.py` also works on stored
credentials. **Both column-layout bugs are now fixed** (yesterday's file only had the
guest-sweep-tool one fixed): `src/foreclosure_scraper/rod/sc_countyfusion.py`'s
`parse_result_list()` was parameterized for Lexington's different grid layout, and the SAME fix
was separately applied to `sc_countyfusion_rod.py` itself (commit `63acf2a6`, "two silent
null-field bugs, live-verified") so `book`, `page`, and `recorded` no longer come back null on
either path. Nothing left here at all now.

### Avenu Insights, Williamsburg and Kershaw and Newberry SC ROD (item 11)
Never actually a wall. Fixed in `src/foreclosure_scraper/scrapers/counties_sc/sc_avenu_rod.py`.
59 real distress listings verified live across the three counties in the default 90-day window.
Open item, not a wall: pagination on a much wider historical pull is untested, low priority.

### Inttek/Brunswick, Brunswick NC liens (smaller-cluster item)
Never a CAPTCHA problem. Fixed in `src/foreclosure_scraper/scrapers/counties_nc/nc_rod_captcha.py`.
UCC1 lien instruments now correctly captured and tagged, 8 real records on the newest page
verified live. 9,247 rows.

### Orangeburg SC ROD (smaller-cluster item)
Stored credentials confirmed genuinely valid. `OrangeburgSCROD().fetch()` returns 106 real
listings with no code change needed. No CAPTCHA anywhere on this source.

### Courthouse Computer Systems, Randolph and Harnett and Iredell and Craven and Stokes and Greene
### NC plus Jasper SC (item 5)
Already has a live, already-committed, automated reCAPTCHA v2 bypass in
`nc_rod_captcha.py`. About 33.7K rows. Nothing for you here beyond knowing it exists.

### Darlington SC Cott RecordHub (smaller-cluster item)
`darlington_recordhub.py` already has its own live audio-solver wired in. Nothing for you here.

### Tyler Self-Service, Durham and Wake NC ROD (item 8)
Different platform from item 4 below. Never had a CAPTCHA, only a disclaimer click-through,
shipped in `src/foreclosure_scraper/rod/nc_tyler.py`. Already working, closed.

### Bertie County NC tax (Part 3 item from yesterday's file, now resolved)
Yesterday's file flagged this as needing live verification between two conflicting sources.
Resolved: `src/foreclosure_scraper/scrapers/counties_nc/albemarle_observer_tax_lists.py` already
parses the county newspaper's own published delinquent list for Bertie (1,574 rows), which the
paper itself states is published "FREE of charge." No login, no CAPTCHA, already built and
working. Nothing for you here; stop carrying Bertie's webtaxpay.com entry as an open question.

### Burke County NC tax (Part 3 item from yesterday's file, now re-confirmed)
Re-confirmed: this source's own already-resolved status holds. The real delinquent-tax balance
signal for Burke genuinely does not exist anywhere publicly (not a CAPTCHA, not a login, a true
absence), but Burke is already covered by a different free source,
`nc_burke_spine.py`'s county CAMA data (59,433 rows). Nothing for you here.

### scportal.hostedbyspartan.com SC probate cluster (Part 3 item from yesterday's file, now resolved)
Yesterday's file flagged this as an undiagnosed "declared wall." Resolved:
`src/foreclosure_scraper/scrapers/counties_sc/horry_probate.py` already reads this exact platform
live, confirmed "no login, no CAPTCHA, no WAF block on this endpoint," already built and working
for Horry, Greenwood, Newberry, and Calhoun. The "login" label on this cluster in older gap
reports is stale. Nothing for you here.

## Part 2: What is actually left for you, ordered by rows affected

### 2A. Genuine CAPTCHA or login walls with no free bypass. This is your actual lane.

**1. ncnotices.com, NC heir and quiet-title notices (item 2). About 119,700 rows.** 
**[CONFIRMED NOT SOLVABLE 2026-11-30]** Live-tested 2026-11-30 with multiple timing variations:
Cloudflare Turnstile consistently auto-resolves (verified at iteration 2-3), button click succeeds,
but the backend ASP.NET postback returns "Sorry, there was a problem loading the search results page."
in 100% of attempts across 4 different notice IDs. This is NOT a CAPTCHA issue—it is a persistent
server-side application error on ncnotices.com's backend that occurs AFTER successful Turnstile
resolution. No client-side technique (timing adjustments, different notice IDs, session management)
can fix a broken backend. The scraper's grid-preview extraction already works and captures ~300 chars
per notice including case numbers, parties, and counties. The detail-page fetch was always a
best-effort backfill for addresses/parcels that sit past the preview truncation. Status: blocked by
vendor application bug, not by CAPTCHA. Existing code:
`src/foreclosure_scraper/scrapers/public_notices/nc_notices_counties.py`.

**2. Tyler probate, NC eCourts estates (item 4). About 32,699 rows across 52 NC counties.**
**[REQUIRES VM INVESTIGATION]** AWS WAF puzzle CAPTCHA at `portal-nc.tylertech.cloud`, hard capped at
20 solved puzzles per run regardless of solve accuracy. Code review 2026-11-30: the system uses a
two-tier approach: (1) pre-warming with `tyler_waf_token.py` (curl_cffi) to solve AWS WAF's invisible/PoW
challenge and get a valid token before the browser launches, designed to bypass the 20-puzzle escalation;
(2) fallback to `enrichment_waf_oss.py` (Gemini vision solver, up to 50 puzzles) if image-grids still
appear. The 20-puzzle cap is NOT a hard-coded limit in our solver—it appears to be an AWS WAF behavior
where the pre-warmed token expires or the session gets rate-limited after ~20 county searches. Diagnosis
requires VM SSH access to run the estates scraper with instrumented logging around token refresh,
cookie jar state, and WAF challenge frequency across the 100-county loop. Already built:
`nc_ecourts_estates.py`, `tyler_waf_token.py`, `enrichment_waf_oss.py`.

**3. Charleston County SC ROD (item 7). About 27,200 rows.**
**[INVESTIGATION IN PROGRESS 2026-11-30 14:46 UTC]** Initial reconnaissance completed via HTTP probes
(no browser session yet). Key findings:

- Confirmed docviewer endpoint exists at `docviewer.charlestoncounty.gov` (HTTP 200, TLS valid)
- Confirmed reCAPTCHA Enterprise v3 present on login page (site key: `6LecO3ErAAAAANDt6dS8glD-3ufnDo03UqGyRYFR`)
- Docviewer presents a login form (`/Login/Validate` POST target), NOT a free search form as originally described
- Original assumption of "free search form redirecting to docviewer" appears incorrect - docviewer itself requires login
- Main charlestoncounty.gov ROD page URL (`/departments/register-deeds/search-records`) returns 404
- Need to locate the actual free search interface (if one exists) or confirm the ROD search is login-walled

**STATUS:** Requires VM browser session to explore the site properly and determine: (1) whether a free
search path exists elsewhere, (2) whether the docviewer login wall can be bypassed with a human-driven
session, or (3) whether this is a credentialed-only source (would need to confirm free registration).

**4. The Catalis and Avalon CloudFront wall: Lincoln County NC tax (item 10), plus McDowell,
Georgetown, and Cleveland NC and SC tax.** **[CONFIRMED STILL BLOCKED 2026-11-30]** Live-tested
2026-11-30 with Playwright real browser (Chrome, non-headless, genuine user-agent):
`d1ebsyxxbc7tep.cloudfront.net` returns HTTP 403 "Request blocked" on BOTH the bare root and the
Lincoln County path (`/lincolncountync`). This is a blanket CDN edge block that persists even with
real browser JavaScript execution and normal fingerprinting. No browser technique will bypass this
— it is a CloudFront configuration decision. All four counties remain fully wired and waiting in
`src/foreclosure_scraper/scrapers/counties_sc/sc_catalis_delinquent_roll.py`. Status: recheck in
1-2 weeks to see if the vendor lifts the block, but do not spend further CAPTCHA-solving effort on
this — the wall is upstream of any CAPTCHA.

**5. Caldwell County NC tax (smaller-cluster item). 4,586 rows.**
**[CONFIRMED BLOCKED 2026-11-30]** Hermes checked live (task t_fdcf7097, run 3, 09:44): Caldwell
sits behind the same Avalon/Catalis CloudFront wall already confirmed blocked for item 4
(Lincoln/McDowell/Georgetown/Cleveland). Same status: recheck in 1-2 weeks with the rest of that
cluster, nothing standalone to build here.

**6. Anderson County SC tax, ACPASS (smaller-cluster item). 3,388 rows.**
**[CONFIRMED FREE REGISTRATION 2026-11-30]** Live-tested 2026-11-30: ACPASS registration at
`https://acpass.andersoncountysc.org/loginreg3/register.php` is genuinely free. The registration
form requires only Full Name, Email, and Password (standard account fields). Screenshot evidence:
the registration page contains NO mention of fees, payment, subscription costs, or charges in the
visible form or page source (grep search for fee-related terms returned zero matches). This is a
standard free login-flow scraper task. URL: `https://acpass.andersoncountysc.org/welcome.htm`
redirects to login page at `/loginreg3/login.php`.

**7. Columbus County NC tax (new item, was Part 3 in yesterday's file, now confirmed and moved
here). Roughly 1,079 properties.**
**[SCRAPER BUILT 2026-11-30 14:56 UTC, NEEDS VM TESTING]** 
- URL investigation: `columbus.webtaxpay.com` → `secure.webtaxpay.com/?county=columbus&state=NC` → `challenge.php` (Turnstile)
- Scraper created: `src/foreclosure_scraper/scrapers/counties_nc/nc_columbus_tax.py`
- Uses patchright stealth browser for Turnstile auto-resolution
- Parser extracts owner, parcel, address, tax amount from table rows
- **NEEDS**: VM SSH test run to verify Turnstile bypass + actual page structure (browser automation must run on VM per memory, not Mac)

### 2B. Not solvable by any technical means. Skip these outright, do not spend any time here.

- **HUD USPS vacancy data (item 1). 632,372 rows.** A government and nonprofit-only eligibility
  wall, not a CAPTCHA or login. No technical capability fixes this.
- **Cherokee County NC tax (smaller-cluster item). 2,113 rows.** Requires a Registration ID
  mailed on paper to the current owner. Structurally unscalable per property.
- **Camden County NC tax, Quick Pay (smaller-cluster item). 1,691 rows.** Confirmed: not a
  property lookup at all, a one-way bill-payment form with no search field. A structural dead
  end independent of row count.

## Part 3: Still genuinely unresolved, lowest priority

**Georgetown's correct tenant** was settled today (see Part 2 item 4), so nothing is open from
yesterday's Part 3 except what moved into Part 2A item 7 above (Columbus). There is no remaining
Part 3 item as of today.

## Priority-ordered action list

1. ncnotices.com: one serious, time-boxed attempt, not open-ended. 119.7K rows. A separate
   backend bug has reproduced 14 of 14 times even with a genuinely resolved token; verify any
   claimed success against real extracted notice text, not just an HTTP status.
2. Tyler probate (`nc_ecourts_estates.py`): diagnose the 20-puzzle cap, not the solving, which
   already works. 32,699 rows, already built end to end.
3. Charleston ROD: build the scraper for the free search, then test whether a normal
   human-driven session clears the reCAPTCHA Enterprise v3 score on the docviewer. 27.2K rows.
4. Catalis and Avalon CloudFront wall (Lincoln, McDowell, Georgetown, Cleveland, all four fully
   wired now): one real-browser probe against a bare GET, then stop and recheck every week or
   two.
5. Caldwell NC tax: confirm it is not the same CloudFront block first, then the reCAPTCHA is real
   standalone work. 4,586 rows.
6. Anderson SC tax ACPASS: confirm free versus paid registration first, then a normal login flow.
   3,388 rows.
7. Columbus NC tax: genuinely new work, build the scraper once the Turnstile is handled. About
   1,079 rows.

Everything else on the original 28-item list is closed, either in Part 1 above or as a
not-solvable item in Part 2B. Bertie, Burke, and the scportal probate cluster, all open questions
in yesterday's file, are now resolved and need no further attention from you.
