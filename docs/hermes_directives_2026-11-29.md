# Hermes directives: 2026-11-29

Supersedes `hermes_directives_2026-10-15.md` (and the docs before it) for the 28-source wall
list below. HERMES.md stays your standing operating manual (mission, hard rules, tools, the
per-source audit); this file is a current, row-prioritized brief on specifically which of those
28 sources are genuinely your lane (CAPTCHA or login, no free bypass), which already have a
working fix and need nothing more, and which are not solvable by any technical means at all.
Built from six live build/fix/verify passes run earlier today plus today's
`docs/gap_matrix/hermes_handoff.md`. A lot moved in the 44 days since the last directives file:
Lexington, Avenu, Brunswick, and Orangeburg all turned out to be plain code bugs, not walls, and
are now closed. Style carried over from HERMES.md section 1: no em dashes in anything written
back, colons and parentheses instead.

Read Part 1 first so you do not duplicate work that is already done. Part 2 is the actual punch
list, ordered by rows affected, split into real targets for your capability (2A) and sources to
skip outright because no technical fix exists (2B). Part 3 is everything this pass could not pin
down with confidence, with the exact live check to run before you spend real time. The action
list at the end restates the same order as a short checklist.

## Part 1: Already resolved or already bypassed. Nothing left for you here.

### Kofile/GovOS, Lexington SC ROD (item 3)
Two separate paths work right now, no CAPTCHA anywhere on this platform. The credentialed
scraper `src/foreclosure_scraper/scrapers/counties_sc/sc_countyfusion_rod.py` (class
`SCCountyFusionROD`) was already live and was re-run today: 100 real listings off stored
credentials. On top of that, a zero-credential guest path also works server side (`POST
login.action` with `public=true` and empty username and password returns 200 and a working
session) even though Lexington's rendered login page has no visible guest button for it. A real
bug was found and fixed in the shared parser `src/foreclosure_scraper/rod/sc_countyfusion.py`:
Lexington's results grid has a different column layout than the Sumter template this file was
built from, so `recorded`, `book`, and `page` were coming back `None` on every row. Fixed with a
parameterized `parse_result_list()` and a `_LEXINGTON_COLS` mapping. A 180-day guest sweep
returned 342 real adverse instruments live, 100 parsed on page one, correctly dated and paginated.
One thing worth knowing: the same column-layout bug still silently affects the credentialed
`sc_countyfusion_rod.py` scraper the same way (it duplicates the identical column-index logic);
that file was not touched this pass since it was outside the task's scope, so every Lexington row
it has ever produced has had a null book, page, and recorded date, even though logins succeed.

### Avenu Insights, Williamsburg and Kershaw and Newberry SC ROD (item 11)
Never actually a wall. Login already worked; the real bug was a wrong-guessed API shape (`POST
/Public/{county}sc/InstrumentGrid` with Kendo page/skip/take params against an endpoint that does
not exist). Fixed in `src/foreclosure_scraper/scrapers/counties_sc/sc_avenu_rod.py` by copying the
real request pattern from the already-working sibling scraper `cherokee_rod.py`: one GET to
`/Public/{county}sc/InstrumentGrid/Search?SearchCriteria=5&SearchType=S&StartDate=...&EndDate=...`,
which returns the instrument rows (`search.Names`) in the same response, no second round trip.
Also added the platform's real spelling `JUDGEMENT` to `DISTRESS_KINDS` (it only had `JUDGMENT`).
Live verified today: Williamsburg 779 raw rows to 12 distress, Kershaw 2,814 raw rows to 42
distress, Newberry 1,463 raw rows to 5 distress, 59 real distress listings total in the default
90-day window. Open item, not a wall: pagination on a much wider historical pull (the full
roughly 17,344-row backfill across the three counties) is untested.

### Inttek/Brunswick, Brunswick NC liens (smaller-cluster item)
Never a CAPTCHA problem either. The real bug: Brunswick's lien-document search only ever checked
2 of the real site's 53 document types, and every result was hardcoded to
`ListingType.LIS_PENDENS` regardless of what it actually was. The one genuine lien instrument
among the untried types is `UCC1`, now correctly tagged `LIEN_CLAIM`. Fixed in
`src/foreclosure_scraper/scrapers/counties_nc/nc_rod_captcha.py`'s `_fetch_brunswick()` and
`_brunswick_record_to_listing()`. The existing math CAPTCHA solver in `math_captcha.py` was used
as is, not touched. Live verified: SUBSTITUTE TRUSTEE and NOTICE OF FORECLOSURE unchanged, UCC1
newly captured at 22 pages, 8 records on the newest page, all real (example: a utility company
filing a UCC lien against a homeowner). 76 tests pass. Project scope for this source: 9,247 rows.

### Orangeburg SC ROD (smaller-cluster item)
Credentials that were flagged as suspiciously short turned out to be genuinely valid, confirmed
live today. `_login()` against `orangeburgscrod.org` succeeds in 17 seconds through the real
classic ASP form, and the unmodified `OrangeburgSCROD().fetch()` in
`src/foreclosure_scraper/scrapers/counties_sc/orangeburg_scrod.py` returned 106 real listings (78
federal liens, 28 mechanics liens) with the newest recording dated six days before the check. No
code change needed. No CAPTCHA anywhere on this source.

### Courthouse Computer Systems, Randolph and Harnett and Iredell and Craven and Stokes and Greene
### NC plus Jasper SC (item 5)
Already has a live, already-committed, automated reCAPTCHA v2 bypass:
`src/foreclosure_scraper/scrapers/counties_nc/nc_rod_captcha.py`'s 2Captcha and
Whisper-audio-solver integration, wired as the owner's own confirmed intentional call, not
something to redo. About 33.7K rows. Nothing for you here beyond knowing it exists so you do not
rebuild it.

### Darlington SC Cott RecordHub (smaller-cluster item)
Same situation: `src/foreclosure_scraper/scrapers/counties_sc/darlington_recordhub.py` already
has its own live audio-solver wired in. Nothing for you here either.

### Tyler Self-Service, Durham and Wake NC ROD (item 8)
Do not confuse this with item 4 below (Tyler probate), it is a different platform on the same
vendor. There never was a CAPTCHA on Durham or Wake's ROD search, only a plain "I Accept"
disclaimer click-through, confirmed back on 2026-10-15 and shipped in
`src/foreclosure_scraper/rod/nc_tyler.py`'s `parse_selfservice()`. Already working, closed.

## Part 2: What is actually left for you, ordered by rows affected

### 2A. Genuine CAPTCHA or login walls with no free bypass. This is your actual lane.

**1. ncnotices.com, NC heir and quiet-title notices (item 2). About 119,700 rows.**
Mechanism: a Cloudflare Turnstile that usually auto-verifies on its own, so the Turnstile itself
is probably not your real obstacle. The real recurring failure is a separate backend ASP.NET
error on ncnotices.com's own app, which reproduced in 14 of 14 attempts this session even when
the CAPTCHA token was genuinely resolved and valid. That means solving the Turnstile better is
unlikely to be the fix; something on the site's own backend may be broken independent of the
CAPTCHA. Existing code to extend, not rebuild:
`src/foreclosure_scraper/scrapers/public_notices/nc_notices_counties.py`. The ask: one serious,
time-boxed attempt. Confirm the token really does resolve, then look hard at what the backend
error actually says and whether it correlates with anything you control (cookies, referer,
request sequencing) before concluding it cannot be fixed. If it still fails after one real
attempt, report that plainly and move on. This is explicitly not an open-ended task.

**2. Tyler probate, NC eCourts estates (item 4). About 32,699 rows across 52 NC counties right
now** (columns `probate` and `lt_probate_notice`; this is the real current count, not the stale
53K-row, 95-county figure that circulates from an old gap-matrix snapshot).
Mechanism: an AWS WAF puzzle CAPTCHA at `portal-nc.tylertech.cloud`, hard capped at 20 solved
puzzles per run regardless of solve accuracy. Solving every puzzle perfectly still stops the run
after 20. Already built, do not rebuild any of this:
`src/foreclosure_scraper/scrapers/counties_nc/nc_ecourts_estates.py` is the full scraper pipeline,
`src/foreclosure_scraper/tyler_waf_token.py` pre-warms sessions, and
`src/foreclosure_scraper/enrichment_waf_oss.py` is the free Gemini-vision puzzle solver already
wired in. `TARGET_COUNTIES` inside `nc_ecourts_estates.py` is already `sorted(_ALL_NC_COUNTIES)`,
roughly 100 NC counties. The ask: diagnose the cap itself, not the solving, since solving already
works. Find out whether the 20-puzzle ceiling is per session, per IP, per cookie jar, or
something else entirely on AWS's side, and whether a fresh session (new IP, new cookies, a wait
period) raises it or resets it. Do not spend time on puzzle-solve accuracy.

**3. Charleston County SC ROD (item 7). About 27,200 rows.**
No existing scraper file for this source at all in this repo; this is new work, not an extension
of anything. Mechanism, exact two-step shape: the search form itself at `charlestoncounty.gov` is
free, no login, no CAPTCHA. A valid search POST redirects into
`docviewer.charlestoncounty.gov`, which sits behind reCAPTCHA Enterprise v3: invisible, score
based, no checkbox and no audio fallback to solve. There is nothing on the page to click here.
Do not waste time on the search form itself, it is not the wall. The ask: confirm from a real
browser session with a human present whether the behavioral score clears normally, since v3
scores the whole session's behavior, not a single widget, and a real person browsing naturally
may simply pass where a scripted session cannot. If it still blocks under a genuinely
human-driven session, that is a legitimate result to report, not a sign anything was done wrong,
since there is no interactive fallback left to retry against.

**4. The Catalis and Avalon CloudFront wall: Lincoln County NC tax (item 10), plus McDowell,
Georgetown, and Cleveland NC and SC tax from the smaller-cluster list.** Scale is uncertain but
potentially very large; actionable surface right now is thin, read the ask below before sinking
real time in.
Mechanism: re-probed live today at roughly 21:04 UTC and still fully blocked.
`d1ebsyxxbc7tep.cloudfront.net` returns the identical 919-byte CloudFront block page ("Request
blocked... too much traffic or a configuration error") on every path tried, including a bare root
GET with no county or GUID at all, so this is a blanket CDN edge block, not something tied to how
any one request is shaped. Already wired for when it clears: Lincoln's GUID
(`a45b9ca6-46be-4396-9468-56194741a38e`) and Cleveland's GUID
(`94aeb7e4-5fff-44a7-b769-1915d874aff2`, found today via the vendor's own public client directory
at `sturgisdigital.com/service.asmx/getClients`) are both already in
`src/foreclosure_scraper/scrapers/counties_nc/nc_avalon_tax.py`'s `_COUNTY_SITES`. Georgetown's
correct GUID was also found today, `e6511ede-9ec6-4387-bdde-cfcab782ceb5` (the one in
`docs/extraction_gaps.md`, starting `5852bce5`, is the wrong sub-tenant, the PCI watercraft-payment
system, not the real tax roll), but is not yet wired into
`src/foreclosure_scraper/scrapers/counties_sc/sc_catalis_delinquent_roll.py`. For a sense of
scale: Cleveland's own pre-block snapshot in `docs/enumeration_r4/r4_vendor_propagation.md`
recorded 1,115,654 total bills and 127,037 unpaid bills behind this exact GUID before the CDN
block went up. That is bills, not unique properties, and a stale read from before the block, so
treat it as a scale signal, not a committed row count. The ask: one real-browser attempt with a
human present against a bare root GET first, since a CloudFront challenge sometimes needs real
browser JS execution that a scripted fetch cannot do. If your real browser gets the identical 403,
that is strong evidence this is a traffic or IP-reputation edge block outside anything you can
solve by being present. Report that, do not keep hammering it, and recheck again in a week or two.

**5. Caldwell County NC tax (smaller-cluster item). 4,586 rows.**
No existing scraper file for this county. Mechanism: a thin Avalon and Catalis AngularJS shell,
same vendor family as item 4 above, gated by a real Google reCAPTCHA once the search form renders
client side, a different, page-level wall from the CloudFront edge block in item 4. The ask:
first confirm with a bare GET whether Caldwell's tenant sits behind the same
`d1ebsyxxbc7tep.cloudfront.net` block. If it does, fold it into item 4 and wait on the CDN instead.
If the page loads fine and the search form's own reCAPTCHA is the only thing in the way, that is
real, standalone work for your lane, separate from item 4.

**6. Anderson County SC tax, ACPASS (smaller-cluster item). 3,388 rows.**
Mechanism: `acpass.andersoncountysc.org` returns a 403 behind a real login requirement, confirmed
both in `docs/blocked_sources_forensic.md` (dated 2026-10-08) and again in today's gap matrix.
Before attempting anything: confirm whether ACPASS offers a free account registration or only a
paid subscription. The owner's permission for your lane is specifically about CAPTCHA and login
walls, not about paying for data; HERMES.md's free-only rule still applies to anything that costs
money. If registration is genuinely free, this is a normal login flow, nothing exotic. One more
thing worth flagging: HERMES.md's own section 12 WONT list separately tags this same site as
robots-disallowed. If that reasoning no longer applies the way it did when that list was written,
confirm with the owner before spending real time here either way; this file does not resolve that
on its own.

### 2B. Not solvable by any technical means. Skip these outright, do not spend any time here.

- **HUD USPS vacancy data (item 1). 632,372 rows.** A government and nonprofit-only eligibility
  wall (`src/foreclosure_scraper/enrichment_usps_vacancy.py` is the enricher waiting on it), not a
  CAPTCHA or login at all. No technical capability fixes this.
- **Cherokee County NC tax (smaller-cluster item). 2,113 rows.** Requires a Registration ID that
  is mailed on paper to the current owner's own tax statement before the portal will show
  anything. Structurally unscalable per property. Not a CAPTCHA.
- **Camden County NC tax, Quick Pay (smaller-cluster item). 1,691 rows.** Confirmed live today:
  Quick Pay is a one-way bill-payment form with no parcel or account search field anywhere on it,
  not a lookup mechanism at all. The only "Account Number" field on the page is for entering your
  own bank account to pay with, not a property lookup. A live Google reCAPTCHA v2 (sitekey
  `6Le0KecUAAAAAK4DqEB4AVw20OKeyIHYsqXNr6j5`) sits in front of the final Proceed button, but it is
  moot: there is nothing to retrieve here even if it were solved. A structural dead end
  independent of row count; no existing code in the repo for this vendor at all.

## Part 3: Things this pass genuinely does not know. Verify live before investing real time.

- **Bertie County NC tax, roughly 2,186 properties.** Today's `docs/gap_matrix/hermes_handoff.md`
  tags this CAPTCHA at `bertie.webtaxpay.com` (also carries smaller value-add metrics on the same
  properties: rollback exposure, two-year delinquent, tax aging, tax lien). The older
  `docs/county_systems_registry.json` has Bertie's tax system URL recorded as null, meaning
  nothing was ever found there. These two sources disagree. Confirm live which one is current
  before building anything.
- **Columbus County NC tax, roughly 1,079 properties**, same `webtaxpay.com` platform as Bertie
  (subdomain `secure.webtaxpay.com`), same caution applies. If the mechanism turns out to be real
  and the same shape on both, solving it once likely generalizes to both counties at once.
- **Burke County NC tax, roughly 2,077 properties.** Tagged CAPTCHA in today's gap matrix at
  `lrcpwa.ncptscloud.com`, but that domain is otherwise a known-working, already-scheduled parcel
  tool elsewhere in this engine (address, value, and photo resolution) with no CAPTCHA history.
  This entry may simply be stale or mislabeled rather than a real wall. Check live before assuming
  either way.
- **The `scportal.hostedbyspartan.com` SC probate cluster** (Greenwood 218 rows, Newberry 100,
  Calhoun 6, about 324 total). Today's gap matrix marks these "a declared wall" without naming the
  actual mechanism. Low value regardless of what it turns out to be; worth a look only after
  everything above in Part 2A.

Not this session's lane and not yours either: item 6 (lex-co.com, Lexington probate) and item 9
(SC Secretary of State) were handled directly by the owner earlier in this same conversation. The
non-eligibility-wall sliver of item 1 (HUD USPS) is also the owner's own lane, not a scraping task
at all. Nothing for you on any of these three; they are listed here only so the 28-item list is
fully accounted for.

## Priority-ordered action list

Same order as Part 2 above, rows first with the caveat that tells you how much time to actually
spend:

1. ncnotices.com: one serious, time-boxed attempt, not open-ended. 119.7K rows, but a separate
   backend bug reproduced 14 of 14 times even with a genuinely resolved token.
2. Tyler probate (`nc_ecourts_estates.py`): diagnose the 20-puzzle cap, not the solving, which
   already works. 32,699 rows, already built end to end.
3. Charleston ROD: build the scraper for the free search, then test whether a normal
   human-driven session clears the reCAPTCHA Enterprise v3 score on the docviewer. 27.2K rows, no
   existing code to extend.
4. Catalis and Avalon CloudFront wall (Lincoln, McDowell, Georgetown, Cleveland): one real-browser
   probe against a bare GET, then stop and recheck every week or two. Large potential scale,
   thin actionable surface right now.
5. Caldwell NC tax: confirm it is not the same CloudFront block first, then the reCAPTCHA is real
   standalone work. 4,586 rows.
6. Anderson SC tax ACPASS: confirm free versus paid registration first, then a normal login flow.
   3,388 rows.
7. Bertie, Columbus, and Burke NC tax: verify live which gap-matrix entries are real before
   building anything. Up to roughly 5,342 rows combined if all three turn out real.
8. scportal SC probate cluster: lowest value on this list, pick up last if at all. About 324 rows.

Everything else on the original 28-item list is closed. Part 1 above covers items 3, 5, 8, 11,
and the Brunswick, Orangeburg, and Darlington entries from the smaller-cluster list, all confirmed
working with no further action needed. Part 2B covers item 1's technical share and the Cherokee
and Camden entries from the smaller-cluster list, all confirmed not solvable by any technical
means. Items 6 and 9, and the eligibility-gated share of item 1, are the owner's own lane, not
yours.
