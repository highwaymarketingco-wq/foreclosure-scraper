"""County-jail booking enrichment — pre-trial / local-hold incarceration signal.

The state-prison match (enrichment_incarceration: NC DAC + SC SCDC) only catches
people already sentenced to state custody. County jail rosters catch the much
larger pool of PRE-TRIAL detainees and local holds — an owner sitting in the
county jail (can't manage the property, family needs liquidity, bond to make) is
a motivated seller the state rosters miss entirely.

We fetch each county's CURRENT in-custody roster once per run (free public
"jail viewer" APIs), index it by (last, first), and match resolved owner names.
Several rosters expose full DOB, which we keep for future disambiguation (we
have no owner DOB, so the match is exact first+last plus a middle-name gate --
see "SAME-COUNTY MIDDLE-NAME GATE" below -- and stays a LOW-confidence STACK
signal, meaningful only combined with other distress).

Two access shapes:

BULK ROSTERS (fetch the whole current in-custody list once/run, index by name):
  * Zuercher portal  — Cherokee SC (dob+charges), Anderson SC (name+charges, no dob)
    and, added 2026-09-20, Laurens SC (charges, DOB blank on the tenant) and
    Oconee SC (dob+charges)
  * CentralSquare P2C jqGrid — Cleveland NC (dob+charges)
  * CentralSquare P2C (modern) — Buncombe NC (name+age+booking date+charge; the
    public roster redacts DOB). This build is the "session/token handshake"
    variant: the SPA at policetocitizen.com sets an XSRF-TOKEN cookie only after
    an app-route GET, which we then echo back as the X-XSRF-TOKEN header on the
    JSON /api/Inmates/<id> search POST. The endpoint caps Take at ~200 and never
    fills TotalCount, so we page in blocks of 200 until a short page. Free,
    compliant (open JSON-XHR + standard anti-forgery echo, no login/CAPTCHA/WAF
    defeat). Verified live 2026-07-01: 542 in custody.
  * Southern Software Citizen Connect — Henderson NC. PHP roster whose "Get
    Current Confinements" button XHRs fetch_current_confinements.php; the
    endpoint needs a PHP session seeded by one GET of the booking-search page
    (?AgencyID=HendersonCoNC) or it answers 500 "Session AgencyID not set".
    20 cards/page, pager posts IDX=<page>. Publishes FULL DOB. Verified live
    2026-07-31: 182 in custody, DOB on 182/182.
  * Tyler New World InmateInquiry — Gaston NC. Plain GET form, so
    ?InCustody=True&Page=<n> yields the whole roster 100 rows at a time with
    FULL DOB, the in-custody flag and the scheduled release date. This replaces
    Gaston's retired newworld.aegis.webportal InmateInquiry.aspx per-name
    search, which now 302s to Shared/Default.aspx and returns nothing. Verified
    live 2026-07-31: 695 in custody, DOB on 695/695.

PER-NAME SEARCH ROSTERS (no "show all"; we search each in-scope owner's last name):
  * Greenville SC — LANSA-for-the-Web WEBEVENT postback
    (app.greenvillecounty.org/cgi-bin/lansaweb, proc JAW_00 / func JAW00EX).
    GET the framed entry to get the session-scoped WEBEVENT action token + ~36
    hidden fields; POST them back with ASC_NML (last), ASC_NMF (first) and
    ASTDRENTST=SEARCH (what the page's Search link sets before HandleEvent). The
    grid is current detainees only: Name (LAST, FIRST MIDDLE) | Book Date | Race
    | Sex | Age | Height | Weight, headed by "Records Found: N". An Incapsula
    script is present but passive — the page and POST both complete with plain
    curl_cffi chrome impersonation (no WAF token solved/defeated). Greenville is
    the largest SC jail population. Verified live 2026-07-01: SMITH -> 28 records.

Adding a BULK county = one ROSTERS entry; a SEARCH county = one SEARCH_ROSTERS
entry, once its vendor endpoint is confirmed.

RESOLVED 2026-11-05 — Spartanburg SC: the legacy PHP roster this note used to
describe (host dead since before 2026-03-08) has been superseded. The
Sheriff's Office quietly migrated onto a new static-HTML gallery at
mugshots.spartanburgsheriff.org/bookings/ (vendor "spartanburg_mugshots"),
now covered below via the shared `_fetch_spartanburg_mugshots` fetcher.

ROSTER SYNC 2026-11-05 — this module's own ROSTERS grew from 19 to 31 entries
to match the national.jail_bookings scraper's 43-county list (the two lists
serve different purposes — this one feeds the cross-county name-match signal,
that one lists inmates as leads in their own right — but every BULK vendor
fetcher is shared verbatim, so a county built there is one import + one
ROSTERS line here). Added: Randolph, Davidson, Cumberland, Pitt NC; Florence
SC; Durham, Lee NC; Darlington SC; Orange NC; Richland, Jasper SC; Spartanburg
SC. `mcso_json` (Mecklenburg) and `catawba_gridview` (Catawba) remain
custom to THIS module (no equivalent in the scraper) and are untouched.

Sets raw['jail_booking'] (detail) + raw['incarceration'] (so distress_score's
existing LEGAL incarceration signal, weight 8, picks it up). Free + compliant.

STANDING RE-QUERY (Dirty Deeds Tier B #36, 2026-09-29). Until this change every
run treated each roster fetch as an independent snapshot: match_rosters skips a
listing the moment raw['jail_booking'] is truthy, so a name was matched at most
ONCE, ever, with no durable memory of when it was first seen and no way to
notice the person later turning up on a DIFFERENT county's roster (the
synthesis's ep 069 fugitive-heir story -- a saved search re-fires on a booking
nowhere near the property). `jail_roster_history.py` is the fix: a small SQLite
sidecar (data/jail_roster_history.db, gitignored like every other sidecar in
this repo) that remembers every (state, county, name) this module has ever
fetched. `_load_roster` diffs each fetch against it and tags every roster record
with `is_new_booking` / `first_detected_at` -- "start the clock at detection"
for the 6-8 week approved-contact-registration mechanic. `match_cross_county`
then uses that sidecar-confirmed newness to flag raw['jail_booking_new'] when a
NEW booking's name matches a listing whose OWN property county is different from
the booking county -- a distinct signal, deliberately never written into
raw['jail_booking'] or raw['incarceration'], so it cannot change an existing
distress_score count or silently re-fire on the same cross-county pairing every
run forever (it only fires the run a name is new to that county).

FACILITY TYPE (Tier B #36's other ask): every source in ROSTERS/SEARCH_ROSTERS
is a county SHERIFF jail booking system (P2C, Zuercher, Citizen Connect, Tyler,
LANSA) -- pre-trial holds and short local sentences, never a state prison or
federal BOP facility. So `facility_type` here is a constant, source-level
inference ("jail"), not a per-record lookup; the state-prison lane
(enrichment_incarceration.py) tags "prison" and the federal lane
(enrichment_bop_federal.py) derives federal_prison / federal_detention /
community_confinement from BOP's own facility-type code. Jails restrict inbound
mail far more than prisons (synthesis: one jail would only accept a deed packet
from a licensed attorney in person) -- this field is what would drive an
outreach-channel decision downstream, though nothing reads it for that yet.

DRY-RUN SIDECAR BUG (fixed 2026-09-29). Reproduced via real before/after run
logs: `scripts/run_pending_signal_enrichers.py --dry-run` found 590 genuine
jail_booking_new cross-county matches; the REAL apply pass ~35 minutes later,
against the same counties, found 0 new matches. Cause: `_load_roster`
unconditionally called `jail_roster_history.diff_and_record(...)`, which
commits every fetch's diff to the sidecar regardless of whether the CALLING
script is a dry run -- so the dry run's own roster fetch got recorded as
"seen," and the real run's fetch of the same rosters 35 minutes later saw
`is_new=False` everywhere. Fix: `enrich_jail_bookings`/`_load_roster` now take
a `dry_run` parameter that reaches `diff_and_record(commit=not dry_run)` --
mirrors `foreclosure_docket_history.observe_case`'s `commit` parameter,
already used for the same "compute but don't commit" purpose. A dry run still
fetches every roster and still computes/reports accurate is_new_booking /
first_detected_at (so its own printed report is correct); it just never
persists that diff, so a real run afterward still sees the same bookings as
new. `scripts/run_pending_signal_enrichers.py` and
`scripts/catchup_failed_enrichers.py` both now pass their own `--dry-run` flag
through to this call.

CROSS-COUNTY NAME-ONLY FANOUT (fixed 2026-10-02). A real backfill run on
2026-10-02 found 12,337 board rows carrying raw['jail_booking_new'] against a
run-log "matched" figure of 639 — a ~19x gap. Root cause, confirmed by reading
`match_cross_county` as originally written (commit 9c16d8ee, 2026-09-29) and
its git history (unchanged since): the SAME-COUNTY tier (`match_rosters`,
confidence "name_only_low") only ever searches ONE county's roster against
THAT county's own leads, so its blast radius is capped by county population.
`match_cross_county` instead takes `_owner_name_index` -- every NC/SC listing
on the WHOLE BOARD keyed by (state, normalized last, normalized first) -- and
flags EVERY listing whose owner shares an exact first+last name with ANYONE
newly booked on ANY covered county's roster, with NO other corroborating
field: no middle name, no DOB, no county adjacency, nothing. This was true
from the moment the tier was introduced (2026-09-29); it is not a regression.
A common name (e.g. "JAMES HARRIS") newly booked in one county can sit on the
board under thousands of unrelated owners statewide, and the whole-board
index turns that one booking into thousands of false "this owner may be
incarcerated" stamps in a single run. The 639-vs-12,337 gap is consistent with
`scripts/run_pending_signal_enrichers.py` printing `jail_bookings`' own
"matched" key (the bounded same-county tier) as the headline number while
`cross_county` (printed in the same line, and again in the before/after delta
for raw key jail_booking_new) carried the real, much larger figure; it is
also consistent with the 2026-09-29-to-2026-10-02 window including the first
real run of this step against a cold (empty or near-empty)
`data/jail_roster_history.db` on the Oracle VM (idle since 2026-09-03, see
project_oracle_vm_revival note) -- `jail_roster_history.diff_and_record` marks
a name "is_new" on its FIRST-EVER INSERT for that (state, county, name) key,
so a sidecar with little or no prior history makes most or all of a county's
CURRENT roster register as "new" in one run, not just genuinely fresh
bookings -- amplifying the already-uncorroborated fanout further. Both
factors are explicitly called out as a follow-up verification, not asserted
as the full explanation: the fix below removes the structural cause (the
missing corroboration requirement) regardless of which amplified it on any
given run.

Fix: this project already has an established convention for exactly this
"common name, thin match" problem --
`name_normalize.party_middle_verdict`/`owner_last_first_middle`, built for
the SC-divorce party match (41% of comparable hits were a different person
with the same first+last name, audit 2026-09-21) and reused by
`enrichment_sc_phone.py`'s voter-phone identity gate, where an "unverified"
(no middle on one side) match is explicitly NOT good enough to dial.
`match_cross_county` never used it. It now does, via `_cross_county_corroborated`:
a cross-county stamp requires the booking's middle name (now captured by
`_split_zuercher_name` / `_split_comma_name`, previously parsed and thrown
away) to POSITIVELY AGREE with the board owner's middle initial --
`party_middle_verdict(...) == "agrees"`, not merely "not a conflict." This is
stricter than the divorce gate on purpose: that gate treats "unverified" as
passable (a county-matched voter phone can still corroborate); this tier has
no analogous second signal, so "unverified" is now rejected outright, the
same fail-closed default `name_normalize`'s own module docstring states as
this codebase's policy ("errs toward committing nothing"). The confidence tag
changes from "name_only_low_cross_county" to "middle_corroborated_cross_county"
so it reads as what it now is, and so no downstream code can confuse it with
the old, uncorroborated tier. `match_rosters`' same-county tier was left as-is
by this fix; it got its own middle-name gate on 2026-10-05 (see "SAME-COUNTY
MIDDLE-NAME GATE" below).

Checked whether any scorer compounds this: as of this fix, raw['jail_booking_new']
is read by nothing outside this module, its own tests, and
`scripts/run_pending_signal_enrichers.py` (which only counts/patches it) --
`distress_score.py` scores raw['jail_booking']/raw['incarceration'] (the
same-county tier) only, confirmed by grepping every reference to
"jail_booking_new" in the repo. So the already-written rows are inert for
scoring today; the risk is a human reading raw['jail_booking_new'] directly
off the board, or a future scorer wiring it in uncorroborated. See
docs/HANDOFF.md / the 2026-10-02 follow-up note for the precise scope of
correcting the rows this already wrote on the Oracle VM's uncommitted board.

STALE-MATCH INVALIDATION (2026-10-03, same bug shape as owner_name/bop_federal/
enrichment_incarceration's own state-prison lane, found during the same sweep):
`match_rosters` and the per-name SEARCH_ROSTERS lane both skip a listing the
moment raw['jail_booking'] is truthy, forever -- a later owner-name refresh
(a sale, an estate closing) never gets reconciled against a name-keyed match
stamped against whoever used to own the parcel. `_clear_stale_matches` (run
first, every call) drops a jail_booking match the current owner no longer
supports, and the shared raw['incarceration'] flag with it ONLY when that
flag's own `source` is a county-jail-roster entry this module itself set --
never an NC-DAC/SC-DOC or BOP match sharing the same key, each of which owns
clearing its own (enrichment_incarceration.py / enrichment_bop_federal.py).
See `_owner_still_supports_match` for the mechanism.

SAME-COUNTY MIDDLE-NAME GATE + RE-EVALUATION (2026-10-05). A full-population
live check of all 322 board rows carrying raw['jail_booking']
(docs/validation_2026-10-02/FINDINGS.md section 5) found (a) 19 of the 147
current matches that had a middle name on both sides were a CONFIRMED
different person (owner "DAWKINS CHRISTOPHER A" vs inmate "Christopher Keith
Dawkins"), and (b) 47 rows still said in_custody for someone no longer on the
roster, one for ~2 years. Both came from `match_rosters` matching exact
last+first with no middle check and then skipping a stamped listing forever.
Now:
  * every new same-county match runs `party_middle_verdict` against the
    roster record's middle name (`_hit_middle_verdict` / `_pick_hit`, which
    also picks the best of several same-name records): 'conflict' is never
    stamped; 'agrees' stamps confidence "middle_corroborated"; 'unverified'
    (no middle on one side) stamps "name_only_low" as before -- the county
    match itself is the second corroborating channel the cross-county tier
    lacks (see _cross_county_corroborated), and FINDINGS.md section 5 asks for
    feeds without a middle to stay unverifiable, not dropped;
  * every existing stamp of THIS module (`_is_own_same_county_stamp` --
    never the national.jail_bookings scraper's inmate-as-lead rows) is
    re-evaluated against each run's roster (`_reevaluate_stamp`): a conflict
    clears it (+ its own incarceration flag under _clear_stale_matches' source
    rule), presence refreshes release_status / last_confirmed_on_roster /
    middle_verdict, and absence marks release_status "released_or_transferred"
    + left_roster_detected_at, which custody_ended() recognises, so the scorer
    drops it while the record stays for history;
  * absence counts ONLY on a roster `jail_roster_history.assess_roster_health`
    calls healthy (non-empty, >= HEALTH_MIN_ROSTER names, and >=
    HEALTH_MIN_RATIO of that county's recent median size; no history = not
    healthy). A failed, empty or truncated fetch never marks anyone released,
    and the per-name SEARCH lane (LANSA page-1 only) never applies absence;
  * every vendor that prints a middle name now hands it through: Zuercher and
    LANSA did already; P2C jqGrid (live 2026-10-05: Cleveland 311/311, Lincoln
    157/157), P2C CentralSquare (Burke 178/182), Citizen Connect and Tyler now
    do too. The validation's "P2C publishes no middle" was its own fetcher not
    reading the field. Side effect, intended: the cross-county tier's strict
    'agrees' requirement can now be met for those vendors as well.

SPELLING DRIFT + LONG STAYS (2026-10-06, HANDOFF item 79). The re-evaluation above made two
mistakes the per-listing verifier (verification/verifiers/jail_booking.py, v2) had just been fixed
for, and both ended an incarceration claim that was still true:
  * it looked the stamp's person up by EXACT first + last name, so a person still on the roster
    whose first name the vendor had respelled by a character or two (Henderson: one inserted
    letter) read as "absent" and was marked released_or_transferred. Now, when nobody has the exact
    name, one record with the same last name, the same booking date, the same date of birth (else
    age) and a first name within the edit distance is the same person (middle-name rule as for an
    exact match; two such records are 'ambiguous_variant', left as they were);
  * it read ANY absence from a healthy roster as a release, but a county roster cannot tell a
    release from a transfer to state prison. After a stay of jail_matching.JAIL_LONG_STAY_DAYS (60)
    or more (booking date to last_confirmed_on_roster) the claim is kept, with roster_absence_reason
    "possible_transfer_to_prison" on the stamp ('long_stay_kept'; a stamp an earlier run had already
    marked ended is restored, 'long_stay_restored'). A stay under 60 days, or with no booking date
    to measure from, is still a release.
Both rules are jail_matching's (a neutral pure module the verifier imports too), so the stamp and
the verifier cannot read the same roster differently. New matches stay exact-name: the variant rule
needs the stamp's own booking date and date of birth, which a new match does not have yet.
"""
from __future__ import annotations

import asyncio
import html
import re
import traceback
from datetime import date, datetime, timezone
from typing import Optional

import structlog

from . import jail_matching, jail_roster_history

from .models import Listing
from .enrichment_incarceration import DAC_SOURCE, SCDC_SOURCE, _name_parts, _owner_of
from .enrichment_bop_federal import BOP_SOURCE
from .name_normalize import party_middle_verdict
from .signal_freshness import to_date
# The Citizen Connect / Tyler fetchers are shared verbatim with the standalone
# jail-bookings scraper rather than duplicated here.
from .scrapers.national.jail_bookings import (
    _fetch_citizen_connect,
    _fetch_tyler_detail,
    _fetch_tyler_inmate_inquiry,
    _fetch_york_webforms,
    _fetch_randolph_webforms,
    _fetch_davidson_dhtmlx,
    _fetch_cumberland_webforms,
    _fetch_pitt_webforms,
    _fetch_sheriffapp_ocv,
    _fetch_durham_webforms,
    _fetch_dcn_export,
    _fetch_darlington_dcn,
    _fetch_orange_pdf_viewer,
    _fetch_richland_kendo,
    _fetch_jasper_arcgis,
    _fetch_spartanburg_mugshots,
    _fetch_horry,
    _fetch_johnston,
    _fetch_aiken,
    _fetch_carteret,
    _fetch_georgetown,
    _fetch_jailtracker,
    _fetch_beaufort_mugshots,
    _fetch_newberry_pdf_bulletin,
    _fetch_caldwell_pdf,
    _fetch_revize_inmates,
)

log = structlog.get_logger()

# (state, county, vendor, target) — target is the Zuercher subdomain, the P2C
# jqGrid base URL, the "<host>|<listId>" pair whose XHR search is
# /api/Inmates/<listId> (modern CentralSquare P2C), the
# "<AgencyID>|<JMSAgencyID>" pair (Citizen Connect), or the app base URL
# (Tyler New World InmateInquiry).
ROSTERS = [
    ("SC", "Cherokee", "zuercher", "cherokee-so-sc"),
    ("SC", "Anderson", "zuercher", "anderson-so-sc"),
    ("NC", "Cleveland", "p2c_jqgrid", "https://p2c.clevelandcounty.com"),
    ("NC", "Buncombe", "p2c_centralsquare",
     "https://buncombecountyso.policetocitizen.com|23"),
    ("NC", "Henderson", "citizen_connect", "HendersonCoNC|NC0450000"),
    ("NC", "Gaston", "tyler_inmate_inquiry",
     "https://tepsweb.cityofgastonia.com/NewWorld.InmateInquiry/GastonCounty"),
    # Added 2026-08-06. All three ride adapters that already existed — Polk and
    # Transylvania are the same Southern Software tenant as Henderson (only the
    # JMSAgencyID differs), Burke is the same CentralSquare P2C as Buncombe.
    # Verified live through the real adapters that day: Burke 175 in custody,
    # Transylvania 83, Polk 44. The incarceration signal covered 15 leads across
    # all 18 counties before this.
    ("NC", "Polk", "citizen_connect", "PolkCoNC|NC0750000"),
    ("NC", "Transylvania", "citizen_connect", "TransylvaniaCoNC|NC0880000"),
    ("NC", "Burke", "p2c_centralsquare",
     "https://morgantonpdnc.policetocitizen.com|342"),
    # Lincoln runs the SAME CentralSquare jqGrid build as Cleveland — only the
    # host differs. Verified live through the existing adapter: 173 in custody.
    # NB the vendor typos its own agency as 'Lncoln County'; there is also a
    # Lincoln County NEBRASKA P2C, so match on the host, never the agency string.
    ("NC", "Lincoln", "p2c_jqgrid", "http://p2c.lincolnsheriff.org"),
    # Added 2026-09-20 (build queue J-03). Laurens SC is the same Zuercher body the
    # Cherokee and Anderson tenants take; the DOB field is blank on this tenant.
    # Verified live through the existing adapter that day: 181 in custody.
    ("SC", "Laurens", "zuercher", "laurens-911-sc"),
    # Oconee SC (build queue J-04): the sheriff's own inmate-search page links to
    # oconee-so-sc.zuercherportal.com/#/inmates, so it is the same Zuercher body.
    # Verified live through the existing adapter 2026-09-20: 183 in custody, DOB on
    # every row. No state-prison-only gap left for Oconee once this rides.
    ("SC", "Oconee", "zuercher", "oconee-so-sc"),
    # Mecklenburg NC (Charlotte, the largest county in either state -- gap_matrix had
    # this as "no source known", 33,195 est_rows_affected, until this build 2026-10-24).
    # Custom ASP.NET MVC JSON roster, see _fetch_mcso_json's own docstring. Verified
    # live: 2,197 in custody, full DOB on every row.
    ("NC", "Mecklenburg", "mcso_json", "https://mecksheriffweb.mecklenburgcountync.gov"),
    # Wake NC (Raleigh, 2nd-largest county in either state -- 6,116 est_rows_affected,
    # "no source known" until this build 2026-10-24). Same modern CentralSquare P2C
    # shape already wired for Buncombe/Burke -- zero new code, just a new roster entry.
    # Verified live: wakeso.policetocitizen.com, listId 384, 1,200 in custody, DOB
    # redacted on this feed (same as Buncombe's), age+arrest_date+charge present.
    ("NC", "Wake", "p2c_centralsquare", "https://wakeso.policetocitizen.com|384"),
    # Guilford NC (Greensboro/High Point, 8,439 est_rows_affected, "no source known"
    # until this build 2026-10-24). Same vendor, zero new code. Verified live:
    # guilfordcountysheriff.policetocitizen.com, listId 61, 1,162 in custody.
    ("NC", "Guilford", "p2c_centralsquare", "https://guilfordcountysheriff.policetocitizen.com|61"),
    # Forsyth NC (Winston-Salem, 7,165 est_rows_affected, "no source known" until this
    # build 2026-10-24). Same vendor, zero new code. Verified live:
    # forsythsheriffnc.policetocitizen.com, listId 359, 944 in custody.
    ("NC", "Forsyth", "p2c_centralsquare", "https://forsythsheriffnc.policetocitizen.com|359"),
    # Catawba NC (5,605 est_rows_affected, "no source known" until this build
    # 2026-10-24). Custom ASP.NET GridView, see _fetch_catawba_gridview's own
    # docstring. Verified live: 199 in custody (816 charge-rows).
    ("NC", "Catawba", "catawba_gridview", "https://injail.catawbacountync.gov/WhosInJail/"),
    # Brunswick NC (6,145 est_rows_affected, "no source known" until this build
    # 2026-10-24). Same Zuercher vendor already wired for Cherokee/Anderson/
    # Laurens/Oconee SC -- zero new code. Verified live:
    # brunswick-so-nc.zuercherportal.com, 281 in custody.
    ("NC", "Brunswick", "zuercher", "brunswick-so-nc"),
    # ROSTER SYNC 2026-11-05 (see module docstring) — ported verbatim from
    # national.jail_bookings.ROSTERS; targets and vendor slugs are that
    # module's, fetchers imported above.
    ("NC", "Randolph", "randolph_webforms",
     "https://legacyweb.randolphcountync.gov/sheriff/confinedinmatesbydate.aspx"),
    ("NC", "Davidson", "davidson_dhtmlx",
     "http://www2.co.davidson.nc.us/DCInmates/handler/inmate_data.ashx"),
    ("NC", "Cumberland", "cumberland_webforms",
     "https://cumberlandsheriffnc.gov:8000/active_inmates/Inmates.aspx"),
    ("NC", "Pitt", "pitt_webforms", "https://apps.pittcountync.gov/apps/detention/detainee/"),
    ("SC", "Florence", "sheriffapp_ocv", "https://www.fcso.org/inmatesearchfeed"),
    ("NC", "Durham", "durham_webforms", "https://www2.dconc.gov/sheriff/ips"),
    ("NC", "Lee", "dcn_export", "https://dcn.leecountync.gov/DCN/Inmates"),
    ("NC", "Richmond", "dcn_export", "http://webapp01.richmondnc.com/dcn/inmates"),
    ("NC", "Halifax", "dcn_export", "https://inmates.halifaxncsheriff.com/dcn/Inmates"),
    ("SC", "Darlington", "darlington_dcn", "http://bookings.darlingtonsheriff.org/dcn"),
    ("NC", "Orange", "orange_pdf_viewer", "https://www.ocsonc.com/detention/current-detainees"),
    ("SC", "Richland", "richland_kendo", "https://jail.richlandcountysc.gov"),
    ("SC", "Jasper", "jasper_arcgis",
     "https://services3.arcgis.com/oJaBluQKw5aLHpzj/arcgis/rest/services/Map2/FeatureServer/4/query"),
    ("SC", "Spartanburg", "spartanburg_mugshots", "https://mugshots.spartanburgsheriff.org/bookings/"),
    # ROSTER SYNC 2026-11-06 -- the 2026-11-05 sync above (19->31) only covered
    # commit 120c0c77 (13:17). It missed 5cb87592 (11:38, same day), a separate
    # parallel build that wired 15 MORE counties into the scraper -- all four
    # vendor types here (zuercher, citizen_connect, p2c_centralsquare,
    # p2c_jqgrid) are already shared fetchers above, so this is purely the
    # missing ROSTERS lines, verbatim from national.jail_bookings.ROSTERS.
    ("SC", "Sumter", "zuercher", "https://portal-sc-sumter-pd.centralsquarecloudgov.com"),
    ("NC", "Duplin", "citizen_connect", "DuplinCoNC|NC0310000"),
    ("NC", "Rowan", "p2c_centralsquare", "https://rowancountync.policetocitizen.com|465"),
    ("NC", "New Hanover", "p2c_jqgrid", "http://p2c.nhcgov.com/p2c"),
    ("SC", "Colleton", "zuercher", "colleton-so-sc"),
    ("NC", "Hoke", "zuercher", "hoke-so-nc"),
    ("SC", "Berkeley", "citizen_connect", "BerkelyCoSC|SC0080000"),
    ("SC", "Lexington", "p2c_centralsquare", "https://lexingtonsheriffsc.policetocitizen.com|576"),
    ("NC", "Harnett", "citizen_connect", "HarnettCoNC|NC0430000"),
    ("NC", "Anson", "citizen_connect", "AnsonCoNC|NC0040000"),
    ("NC", "Pasquotank", "zuercher", "pasquotank-911-nc"),
    # Perquimans NC -- no standalone jail, shares the joint Albemarle District Jail with
    # Pasquotank above (same Zuercher portal, confirmed live 2026-12-02 by inspecting the raw
    # held_for_agency field: "Perquimans County Sheriff's Office" is a real value in this
    # portal's data). Zero new fetcher code, same subdomain Pasquotank already uses.
    ("NC", "Perquimans", "zuercher", "pasquotank-911-nc"),
    # Craven NC -- same joint Albemarle District Jail portal, confirmed live 2026-12-02: the
    # real held_for_agency string is "CRA Craven County" (2 current records). Flagged by jail
    # research round 2 but never actually registered until now. Zero new fetcher code.
    ("NC", "Craven", "zuercher", "pasquotank-911-nc"),
    # Martin NC -- same joint Albemarle District Jail portal, confirmed live 2026-12-03
    # (independently re-verified, not just taken on the research pass's word): clean
    # "Martin County" held_for_agency string, 5 current records, all genuine NC state
    # charges/holds as the primary reason. Wake was flagged by the same pass but rejected --
    # its single record's primary hold is a federal ICE detainer, Wake only secondary, and the
    # label itself ("Wak - Wake County Sheriff") is anomalous -- not real registerable data, no
    # ROSTERS entry added. Zero new fetcher code, same subdomain.
    ("NC", "Martin", "zuercher", "pasquotank-911-nc"),
    # Chowan NC -- same joint Albemarle District Jail portal, confirmed live 2026-12-15: the
    # real held_for_agency string is "Chowan County Sheriff's Office" (26 current records at
    # verification time -- the largest of any county on this portal besides Pasquotank
    # itself). Named in the Perquimans comment above since this portal was first explored, but
    # never actually registered until now. Zero new fetcher code, same subdomain.
    ("NC", "Chowan", "zuercher", "pasquotank-911-nc"),
    # Camden NC -- same joint Albemarle District Jail portal, confirmed live 2026-12-15 (fresh
    # re-check, not reused from the Chowan pull): "Camden County Sheriff's Office", 12 current
    # records. Named since this portal was first explored but never registered until now. Zero
    # new fetcher code.
    ("NC", "Camden", "zuercher", "pasquotank-911-nc"),
    # Gates NC -- same joint Albemarle District Jail portal, confirmed live 2026-12-15 (fresh
    # re-check): "Gates County Sheriff's Office", 2 current records. Zero new fetcher code.
    ("NC", "Gates", "zuercher", "pasquotank-911-nc"),
    # Tyrrell NC -- same joint Albemarle District Jail portal, a genuinely new find (not named
    # in any prior comment), confirmed live 2026-12-15: "Tyrrell County Sheriff's Office", 2
    # current records. Zero new fetcher code.
    ("NC", "Tyrrell", "zuercher", "pasquotank-911-nc"),
    ("NC", "Cabarrus", "p2c_jqgrid", "https://onlineservices.cabarruscounty.us/p2c"),
    ("NC", "Iredell", "p2c_jqgrid", "https://p2c.iredellcountync.gov"),
    ("SC", "Kershaw", "zuercher", "kershaw-so-sc"),
    ("NC", "Alamance", "p2c_jqgrid", "https://apps.alamance-nc.com/p2c"),
    # ROSTER SYNC 2026-11-11 -- 3 counties that `scrapers/national/jail_bookings.ROSTERS`
    # already had (built/landed as standalone inmate-leads on 2026-10-22) but the 2026-11-05/06
    # syncs above missed, so this enricher's OWNER cross-match + cross-county fanout never ran
    # against them. Zero new code -- both vendors are already dispatched above. Re-verified
    # live right now (not trusted from 20-day-old memory): Pickens 349 in custody, Union 104,
    # Rutherford 189.
    ("SC", "Pickens", "zuercher", "pickens-so-sc"),
    ("SC", "Union", "zuercher", "union-so-sc"),
    ("NC", "Rutherford", "citizen_connect", "RutherfordCoNC|NC0810000"),
    # NEW DISCOVERIES 2026-11-11 -- found via a bounded live probe of the same predictable
    # Zuercher `{county}-{so|911}-{state}.zuercherportal.com` subdomain pattern used to find
    # Pickens/Union on 2026-10-22, run against every NC/SC county still "no source known" for
    # this signal. 96 counties x 2 suffix guesses (so/911) = 192 live POSTs, 0.25s apart, against
    # the real /api/portal/inmates/load endpoint -- not guessed from documentation. 3 real hits,
    # all three on the SAME already-wired "zuercher" vendor as every entry above, zero new code:
    ("NC", "Davie", "zuercher", "davie-so-nc"),       # verified live 2026-11-11: 59 in custody
    ("NC", "Nash", "zuercher", "nash-911-nc"),        # verified live 2026-11-11: 287 in custody
    ("NC", "Pender", "zuercher", "pender-so-nc"),     # verified live 2026-11-11: 87 in custody
    # ROSTER SYNC 2026-11-16 (gap_matrix jail_booking/jail_booking_new "no source known" sweep).
    # York SC was the single largest cell in that bucket (jail_booking_new, 80,799
    # est_rows_affected) even though its own fetcher (_fetch_york_webforms) has been live in
    # national.jail_bookings.ROSTERS since 2026-10-22 -- it was simply never imported/wired into
    # THIS module's ROSTERS/dispatch, so York's own property owners never got matched against
    # York's own roster (same-county "jail_booking") and no other county's roster could ever
    # flag a York resident booked elsewhere (cross-county "jail_booking_new"). Zero new fetcher
    # code -- see jail_booking_family_research memory note for the rest of this sweep's results.
    ("SC", "York", "york_webforms",
     "https://inmatesinjail.yorkcountygov.com/detentioncenter/inmatesinjail.aspx"),
    # Stokes NC -- Southern Software Citizen Connect, found the same pass (see
    # national.jail_bookings.ROSTERS' own Stokes entry for the live-verification detail:
    # AgencyID=StokesCoNC, 114 in custody, full DOB). Zero new fetcher code here either --
    # _fetch_citizen_connect is already imported above.
    ("NC", "Stokes", "citizen_connect", "StokesCoNC|"),
    # ROUND 12 SYNC 2026-11-17 -- ported verbatim from national.jail_bookings.ROSTERS' own
    # "ROUND 12 DISCOVERIES" comment (see that module for the full live-verification detail:
    # counts + sample names/charges for each). Zero new fetcher code -- same already-imported
    # _fetch_citizen_connect. Wiring both ROSTERS lists in the same pass this time (round 8's own
    # York fix was needed BECAUSE a prior build only wired one of the two) -- see
    # project_jail_booking_round12_2026-11-16.md for why this matters for jail_booking_new.
    ("NC", "Scotland", "citizen_connect", "ScotlandCoNC|"),
    ("SC", "Dorchester", "citizen_connect", "DorchesterCoSC|"),
    ("NC", "Sampson", "citizen_connect", "SampsonCoNC|"),
    ("NC", "Surry", "citizen_connect", "SurryCoNC|"),
    ("NC", "Edgecombe", "citizen_connect", "EdgecombeCoNC|"),
    ("NC", "Greene", "citizen_connect", "GreeneCoNC|"),
    ("NC", "Yancey", "citizen_connect", "YanceyCoNC|"),
    # ROUND 13 SYNC 2026-11-17 -- ported verbatim from national.jail_bookings.ROSTERS' own
    # "ROUND 13 DISCOVERY" comment (see that module for the full live-verification detail and
    # the Rockingham/Dare "Module is not enabled" finding that stayed untouched, not declined).
    # Zero new fetcher code -- same already-imported _fetch_p2c_centralsquare. Wiring both
    # ROSTERS lists in the same pass per round 12's own precedent.
    ("NC", "Alexander", "p2c_centralsquare",
     "https://alexandercountyso.policetocitizen.com|532"),
    # ROSTER SYNC 2026-12-02 (research workflow wf_e3adde83-c7e, "no source known" sweep) --
    # Horry/Johnston/Aiken fetchers landed in national.jail_bookings.ROSTERS on 2026-12-01 for
    # standalone lead-gen, but never ported to THIS module's ROSTERS, so their own-county
    # owners never got cross-referenced (same-county jail_booking) and no other county's owner
    # could be flagged as newly booked there (jail_booking_new). Zero new fetcher code -- same
    # already-imported fetchers, same pattern as the York/Stokes/Scotland syncs above.
    ("SC", "Horry", "horry_bookings", "https://www.horrycountysc.gov/apps/bookings"),
    ("NC", "Johnston", "johnston_bookings", "https://www.johnstonnc.com/sheriffs_office"),
    ("SC", "Aiken", "aiken_dtn", "https://lookups.aikencountysc.gov/DTNSearch"),
    # NC Moore -- genuinely new county (zero prior registration anywhere, same sweep). Same
    # Southern Software DCN vendor already wired for Lee NC/Darlington SC above
    # (_fetch_dcn_export, already dispatched below) -- confirmed via byte-for-byte
    # control-marker match against the real page (gvInmates ASPxGridView, __VIEWSTATE,
    # gvInmates$footer0$export postback). Verified live twice 2026-12-02 (in-custody count
    # moved 215->216 between two reads minutes apart). One entry here resolves BOTH
    # jail_booking and jail_booking_new, same single-ROSTERS-entry pattern as every other
    # county in this list.
    ("NC", "Moore", "dcn_export", "https://webapps.moorecountync.gov/dcn/inmates"),
    # SC Lancaster -- already in national.jail_bookings.ROSTERS (found 2026-12-01 via
    # lacoso.net/detention's own "Click Here" link) but never ported to THIS module's ROSTERS,
    # same gap as the Horry/Johnston/Aiken sync just above. Zero new fetcher OR dispatch code:
    # tyler_inmate_inquiry is the SAME vendor already wired here for Gaston NC
    # (_fetch_tyler_inmate_inquiry, already imported and already dispatched below), so this is
    # the Moore sub-case -- one ROSTERS tuple, nothing else. _hydrate_tyler_hits' `bases` dict
    # (built generically from every ROSTERS row with this vendor) and bulk_covered/bulk_needed
    # below pick up a second tyler_inmate_inquiry county with no further changes.
    ("SC", "Lancaster", "tyler_inmate_inquiry",
     "https://inmate.lancastercountysc.net/NewWorld.InmateInquiry/SC0290000"),
    # NC Carteret -- already in national.jail_bookings.ROSTERS (built+tested 2026-12-01,
    # unblocked by explicit user authorization to click through the county's "I Agree"
    # disclaimer; see _fetch_carteret's own docstring) but never ported to THIS module's
    # ROSTERS, same gap as the Horry/Johnston/Aiken and Lancaster syncs above. Zero new
    # fetcher code -- same already-imported _fetch_carteret, same 3-piece pattern (import +
    # dispatch branch + this tuple). NOTE: the national-scraper fetcher's own live dry-run has
    # hung twice against the real site (same stuck-single-TCP-connection signature both times;
    # see project memory "carteret-confirmed-hang-twice") -- root cause not yet identified.
    # This wiring is source-only and was verified with mocked/fixture HTTP responses alone,
    # never against the live endpoint; the eventual board run that exercises this entry for
    # real should go through a timeout-guarded dry run first, not a blind full run.
    ("NC", "Carteret", "carteret_dxgrid", "https://inmateinfo.carteretcountync.gov"),
    # SC Chesterfield -- genuinely new county (zero prior registration anywhere, found by
    # jail research round 2, 2026-12-02). Same Southern Software Citizen Connect vendor
    # already wired above for Henderson/Polk/Transylvania/Duplin/Berkeley/Harnett/Anson/
    # Rutherford/Stokes/Scotland/Dorchester/Sampson/Surry/Edgecombe/Greene/Yancey -- zero new
    # fetcher or dispatch code, just this ROSTERS tuple. AgencyID found via jailexchange.com's
    # link to the agency's real vendor-hosted system (NOT the "{County}Co{State}" convention
    # the newer entries use). Live-verified directly (both steps of the real
    # _fetch_citizen_connect flow, not just an HTTP-200 probe): 312 real current inmates,
    # e.g. CHARLES BOYD ALLEN, DOB 01/26/1975, BookingID 10058420. No CAPTCHA, no login wall.
    ("SC", "Chesterfield", "citizen_connect", "ChesterfieldCoDetCtr|"),
    # SC Georgetown -- genuinely new county, no prior registration anywhere (found 2026-12-02).
    # A 2026-12-01 pass wrongly flagged this as reCAPTCHA-gated/unbuildable; corrected the same
    # day its real shape was re-verified live: plain server-rendered HTML, the FULL
    # current-plus-historical roster pre-embedded in one GET, no JS/session/pagination/CAPTCHA
    # (the page's ~48 "captcha" substrings all belong to an unrelated sitewide shopping-cart
    # form handler, confirmed by reading the JS directly). See _fetch_georgetown's own
    # docstring for the full field shape; this fetcher is historical-inclusive by design
    # (release_date populated when present) rather than current-roster-only.
    ("SC", "Georgetown", "georgetown_bookings",
     "https://www.gcsheriff.org/enforcement-division/booking-and-release/"),
    # SC Greenwood -- JailTracker image-CAPTCHA tenant (2Captcha base64); see _fetch_jailtracker.
    ("SC", "Greenwood", "jailtracker", "Greenwood_County_SC"),
    # SC Beaufort -- genuinely new county (zero prior registration anywhere, found by a
    # dedicated jail research pass 2026-12-02; the only "Beaufort" previously in this codebase
    # was Beaufort NC, an unrelated county in national.jail_bookings' own round-15 "no source
    # known" bucket comment). Bespoke county-built DataTables app, no vendor-product match --
    # see _fetch_beaufort_mugshots' own docstring in jail_bookings.py for the full field shape
    # and live-verification detail (225 current in-custody records, full DOB + street address
    # + multi-agency/multi-charge structure on every row). Zero shared-vendor code to reuse --
    # this needed a brand-new import + dispatch branch here, same as Horry/Johnston/Aiken/
    # Carteret/Georgetown above, not the Lancaster/Moore/Chesterfield reused-vendor sub-case.
    ("SC", "Beaufort", "beaufort_mugshots", "https://apps.beaufortcountysc.gov/inmate-inquiry/"),
    # NC Stanly -- jail research round 4 (2026-12-03): same "TheSheriffApp.com" / OCV
    # platform already proven for SC Florence above (vendor "sheriffapp_ocv", already
    # imported) -- zero new fetcher code, just this roster line. Old p2c.stanlycountync.gov
    # CentralSquare P2C tenant is dead (Cloudflare 521); Sheriff migrated to this standalone
    # OCV build. Independently live-verified: 112 in-custody records, 112/112 unique real
    # Inmate IDs, exact match on the research report's own named sample (HAYMAN, DOROTHY
    # ELIZABETH, Inmate ID 10013652). See jail_bookings.py's ROSTERS comment + the widened
    # _parse_sheriffapp_ocv_entry/_sheriffapp_ocv_booking_date_iso (Gender/Booked-Date
    # label fallback) for why this county needed a small shared-parser generalization, not
    # a new vendor; charge stays empty here, a genuine site-side gap.
    ("NC", "Stanly", "sheriffapp_ocv", "https://www.stanlysheriff.us/inmatelist"),
    # SC Newberry -- jail research round 4 (2026-12-03): own interactive inmate
    # search is down; the detention-center page instead links a periodic bulletin
    # PDF, same family as Orange NC's periodic-PDF pattern but a genuinely new
    # vendor (different layout, different staleness cadence -- see
    # _fetch_newberry_pdf_bulletin's own docstring in jail_bookings.py). Zero
    # shared-vendor code to reuse, same "brand-new import + dispatch branch" case
    # as Beaufort above.
    ("SC", "Newberry", "newberry_pdf_bulletin",
     "https://www.newberrycounty.gov/sheriffs-office/newberry-county-detention-center/inmate-search"),
    # NC Caldwell -- jail research round, batch incl. Caldwell/Franklin/Chatham/Dare
    # (2026-12-15): a stable CivicPlus DocumentCenter link on the county's own
    # Detention page serves the SAME "Daily In Custody Report by Facility" report
    # software as Orange NC (same title/banner/footer template code "jincst3"),
    # but with a permanent direct PDF URL -- no live-link handshake needed, unlike
    # Orange's flipbook widget or Newberry's changing "latest bookings" button.
    # Genuinely new vendor (own column x0 bounds; see _fetch_caldwell_pdf's own
    # docstring in jail_bookings.py). Live-verified: 175 records across 16 pages,
    # report_ts 12/14/2026 06:03:43.
    ("NC", "Caldwell", "caldwell_pdf",
     "https://caldwellcountync.org/DocumentCenter/View/1696/List-of-Current-Inmates-PDF"),
    # SC Marion -- jail research round, final batch (2026-12-15). Revize-CMS
    # "Current Inmates and Releases" sub-app, genuinely new vendor. See
    # _fetch_revize_inmates's own docstring in jail_bookings.py for the full
    # live-verification detail (122 current inmates, clean per-id JSON API).
    ("SC", "Marion", "revize_inmates",
     "https://cms.revize.com/revize/apps/marionsc/public"),
]

# (state, county, vendor, target) for the PER-NAME search vendors — no bulk
# "show all", so we search each in-scope owner's last name at match time.
SEARCH_ROSTERS = [
    ("SC", "Greenville", "lansa",
     "https://app.greenvillecounty.org/cgi-bin/lansaweb?procfun+JAW_00+JAW00EX+GP1+eng"),
]


# The roster index key. Defined in jail_matching, the module the verifier shares, so a name is
# normalised the same way wherever a stamp is compared with a roster.
_norm_key = jail_matching.norm_key


def _split_zuercher_name(name: str) -> Optional[tuple[str, str, str]]:
    """'Adams, Bruce Edward' -> ('ADAMS', 'BRUCE', 'EDWARD').

    Middle is '' when the roster only carries one given name. Previously
    returned a 2-tuple and threw the middle token away; it is now kept so
    `match_cross_county` can require it as corroboration (see module
    docstring, "CROSS-COUNTY NAME-ONLY FANOUT").
    """
    if not name or "," not in name:
        return None
    last, _, rest = name.partition(",")
    toks = rest.strip().split()
    if not toks or not last.strip():
        return None
    middle = toks[1].strip().upper() if len(toks) > 1 else ""
    return last.strip().upper(), toks[0].strip().upper(), middle


async def _fetch_zuercher(subdomain: str) -> list[dict]:
    from curl_cffi.requests import AsyncSession
    # `subdomain` is normally a bare subdomain on the legacy zuercherportal.com
    # domain. Some tenants (e.g. Sumter SC) are migrated to CentralSquare's
    # newer cloud host ("centralsquarecloudgov.com") under a FULL base URL
    # instead -- accept either, same fix already applied in
    # scrapers/national/jail_bookings.py's own _fetch_zuercher (2026-11-05).
    # Without this, a full-URL subdomain produces a doubled-scheme URL
    # ("https://https://...") that fails DNS resolution outright.
    base = subdomain.rstrip("/") if subdomain.startswith(("http://", "https://")) \
        else f"https://{subdomain}.zuercherportal.com"
    url = f"{base}/api/portal/inmates/load"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    body = {"name": "", "race": "all", "sex": "all", "cell_block": "all",
            "held_for_agency": "any", "in_custody": now,
            "paging": {"count": 2000, "start": 0},
            "sorting": {"sort_by_column_tag": "name", "sort_descending": False}}
    out: list[dict] = []
    try:
        async with AsyncSession(impersonate="chrome", verify=False) as s:
            r = await s.post(url, json=body, timeout=30)
            recs = (r.json() or {}).get("records") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.zuercher_fail", subdomain=subdomain, error=str(exc)[:120])
        return []
    for rec in recs:
        parts = _split_zuercher_name(rec.get("name") or "")
        if not parts:
            continue
        last, first, middle = parts
        charges = rec.get("hold_reasons") or rec.get("charges") or ""
        if isinstance(charges, list):
            charges = "; ".join(str(x) for x in charges)[:300]
        out.append({"last": last, "first": first, "middle": middle, "dob": rec.get("dob"),
                    "arrest_date": rec.get("arrest_date"), "charge": str(charges)[:300]})
    return out


async def _fetch_p2c_jqgrid(base: str) -> list[dict]:
    from curl_cffi.requests import AsyncSession
    out: list[dict] = []
    try:
        async with AsyncSession(impersonate="chrome") as s:
            await s.get(f"{base}/jailinmates.aspx", timeout=20)  # session cookie
            r = await s.post(f"{base}/jqHandler.ashx?op=s",
                             data={"t": "ii", "_search": "false", "rows": "2000",
                                   "page": "1", "sidx": "disp_name", "sord": "asc"},
                             timeout=30)
            rows = (r.json() or {}).get("rows") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.p2c_fail", base=base, error=str(exc)[:120])
        return []
    for rw in rows:
        last = (rw.get("lastname") or "").strip().upper()
        first = (rw.get("firstname") or "").strip().upper()
        if not last or not first:
            continue
        out.append({"last": last, "first": first,
                    # Live 2026-10-05: Cleveland 311/311 and Lincoln 157/157 rows
                    # carry middlename (the 2026-10-02 validation assumed P2C had
                    # none because its fetcher never read the field).
                    "middle": (rw.get("middlename") or "").strip().upper(),
                    "dob": rw.get("dob"),
                    "arrest_date": rw.get("disp_arrest_date"),
                    "charge": (rw.get("chrgdesc") or rw.get("disp_charge") or "")[:300]})
    return out


async def _fetch_p2c_centralsquare(target: str) -> list[dict]:
    """Modern CentralSquare P2C (policetocitizen.com) current-inmate roster.

    Handshake: GET an app route (/en/Inmates) so the SPA hands back an
    XSRF-TOKEN cookie, then echo it as the X-XSRF-TOKEN header on the JSON
    search POST to /api/Inmates/<listId>. The endpoint rejects Take>~200 with
    a 400 and never populates TotalCount, so page in blocks of 200 until a
    short page. DOB is redacted on the public feed; Age + ArrestDate survive.
    Compliant: open JSON-XHR + standard anti-forgery echo, no login/CAPTCHA.

    `target` not carrying a `|listId` used to silently default to "23"
    (Buncombe's own id) -- wrong for any other tenant, and nothing surfaced
    the mistake (the API still returns 200s, just for the wrong agency's
    roster or an empty one). Every tenant's own host-relative
    `/api/Agency/InitialSettings` (no auth, no id required) answers with its
    own AgencyId directly, so auto-discover it instead of guessing when
    `target` doesn't already carry an explicit listId. Same fix already
    proven live in scrapers/national/jail_bookings.py's own copy of this
    function (2026-11-05, Lexington SC build); ported here 2026-11-24.
    """
    from curl_cffi.requests import AsyncSession
    host, _, list_id = target.partition("|")

    async def _discover_list_id(s: "AsyncSession") -> str:
        try:
            r = await s.get(f"{host}/api/Agency/InitialSettings", timeout=20)
            agency_id = (r.json() or {}).get("AgencyId")
            if agency_id:
                return str(agency_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("jail.p2c_cs_discover_fail", host=host, error=str(exc)[:120])
        return "23"  # last-resort fallback: Buncombe's own id, same as pre-fix behavior

    page_size = 200
    out: list[dict] = []
    try:
        # verify=False mirrors the repo's other AsyncSession enrichers
        # (gaston_rod, sc_divorce): it tolerates a TLS-intercepting proxy in the
        # run environment, NOT a cert/WAF defeat on the source itself.
        async with AsyncSession(impersonate="chrome", verify=False) as s:
            if not list_id:
                list_id = await _discover_list_id(s)
            api = f"{host}/api/Inmates/{list_id}"
            # 1) establish the XSRF-TOKEN cookie via an app-route GET
            await s.get(f"{host}/en/Inmates", timeout=25)
            token = s.cookies.get("XSRF-TOKEN")
            if not token:
                log.warning("jail.p2c_cs_no_token", host=host)
                return []
            hdr = {"X-XSRF-TOKEN": token,
                   "Content-Type": "application/json",
                   "Accept": "application/json, text/plain, */*",
                   "Referer": f"{host}/en/Inmates", "Origin": host}
            skip = 0
            while True:
                body = {
                    "FilterOptionsParameters": {
                        "IntersectionSearch": True, "SearchText": "",
                        "Parameters": []},
                    "IncludeCount": True,
                    "PagingOptions": {
                        "SortOptions": [{"Name": "ArrestDate",
                                         "SortDirection": "Descending",
                                         "Sequence": 1}],
                        "Take": page_size, "Skip": skip}}
                r = await s.post(api, headers=hdr, json=body, timeout=60)
                recs = (r.json() or {}).get("Inmates") or []
                if not recs:
                    break
                for rec in recs:
                    last = (rec.get("LastName") or "").strip().upper()
                    first = (rec.get("FirstName") or "").strip().upper()
                    if not last or not first:
                        continue
                    out.append({
                        "last": last, "first": first,
                        # Live 2026-10-05: Burke carried MiddleName on 178/182.
                        "middle": (rec.get("MiddleName") or "").strip().upper(),
                        "dob": rec.get("DateOfBirth"),  # redacted on this feed
                        "age": rec.get("Age"),
                        "arrest_date": rec.get("ArrestDate"),
                        "charge": (rec.get("PrimaryChargeDescription") or "")[:300]})
                if len(recs) < page_size:
                    break
                skip += page_size
                if skip > 5000:  # safety cap; roster is ~540
                    break
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.p2c_cs_fail", host=host, error=str(exc)[:120])
        return []
    return out


async def _fetch_mcso_json(base: str) -> list[dict]:
    """Mecklenburg County Sheriff's Office (MCSO) custom ASP.NET MVC inmate inquiry.

    Found 2026-10-24: the search form at <base>/Inmate posts to a plain JSON GET,
    `<base>/Inmate/_Search?lastName=&firstName=&pid=&jid=&prisType=ALL&activeOnly=true&
    max=<n>&page=<p>` -- a blank name returns the WHOLE active roster, paginated.
    The page carries a Cloudflare challenge-platform script but it is a PASSIVE JS
    check (sets a cookie) -- confirmed live with a bare curl_cffi chrome-impersonation
    GET, no cookie/token pre-fetch needed, HTTP 200 straight away. `max` above ~500
    returns HTTP 500 (server-side cap); 500/page is the proven-safe size for the
    ~2,200-strong active roster (~5 pages). Live-verified 2026-10-24: 2,197 in custody.

    Full name, DOB (human-formatted in DobFormatted, no parsing needed), race/sex,
    PID/JID/arrest number -- no charge/booking-date on this grid (would need a GET
    of DetailsUrl per inmate, not fetched here to keep one run cheap, same tradeoff
    _fetch_tyler_inmate_inquiry makes with detail_limit).
    """
    from curl_cffi.requests import AsyncSession

    out: list[dict] = []
    page_size = 500
    try:
        async with AsyncSession(impersonate="chrome") as s:
            page = 1
            while True:
                r = await s.get(
                    f"{base}/Inmate/_Search",
                    params={"lastName": "", "firstName": "", "pid": "", "jid": "",
                            "prisType": "ALL", "activeOnly": "true",
                            "max": str(page_size), "page": str(page)},
                    timeout=30)
                recs = r.json() or []
                if not recs:
                    break
                for rec in recs:
                    last = (rec.get("LastName") or "").strip().upper()
                    first = (rec.get("FirstName") or "").strip().upper()
                    if not last or not first:
                        continue
                    out.append({
                        "last": last, "first": first,
                        "middle": (rec.get("MiddleName") or "").strip().upper(),
                        "dob": rec.get("DobFormatted"),
                        "pid": rec.get("PID"), "jid": rec.get("JID")})
                total = recs[0].get("TotalRows") if recs else None
                if len(recs) < page_size or (isinstance(total, int) and len(out) >= total):
                    break
                page += 1
                await asyncio.sleep(0.3)  # polite pacing
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.mcso_fail", base=base, error=str(exc)[:120])
        return out
    log.info("jail_scraper.mcso_ok", base=base, count=len(out))
    return out


_CATAWBA_ROW_RE = re.compile(r'<td[^>]*>(.*?)</td>', re.S)


async def _fetch_catawba_gridview(base: str) -> list[dict]:
    """Catawba County NC's "Who's In Jail" -- a classic ASP.NET WebForms GridView
    rendered server-side on a single plain GET, no search/pagination needed (the
    whole current population is already in the HTML). No Cloudflare/WAF seen.

    Grid shape (11 cells/row, live-verified 2026-10-24): Picture | Inmate Name |
    Date Confined | (blank) | Age | Charge | Bond Amount | Court Date |
    Court Docket | WRIT | Agency. One row per CHARGE, not per person -- only the
    row that starts a new inmate carries a non-empty Inmate Name/Date
    Confined/Age; every row after it (same person, next charge) repeats those
    cells blank, so the parser forward-fills from the last-seen name. 816 rows /
    199 unique people in the live sample.
    """
    from curl_cffi.requests import AsyncSession

    out: list[dict] = []
    try:
        async with AsyncSession(impersonate="chrome") as s:
            r = await s.get(base, timeout=30)
            body = r.text or ""
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.catawba_fail", base=base, error=str(exc)[:120])
        return out
    start = body.find('id="MainContent_GridView1"')
    if start < 0:
        log.warning("jail.catawba_no_grid", base=base)
        return out
    table = body[start:body.find("</table>", start)]
    rows = table.split('<tr style="background-color:White;">')[1:]
    people: dict[str, dict] = {}
    last_key: Optional[str] = None
    for row in rows:
        cells = _CATAWBA_ROW_RE.findall(row)
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cells]
        if len(cells) < 11:
            continue
        _pic, name, confined, _blank, age, charge, *_rest = cells[:11]
        if name:
            parts = _split_zuercher_name(name)
            if parts:
                last, first, middle = parts
                last_key = f"{last}|{first}|{middle}"
                people.setdefault(last_key, {"last": last, "first": first, "middle": middle,
                                              "dob": None, "age": age or None,
                                              "arrest_date": confined or None, "charge": charge})
            else:
                last_key = None
        elif last_key and charge and not people[last_key]["charge"]:
            people[last_key]["charge"] = charge  # keep the first charge only, same as other vendors
    out = list(people.values())
    log.info("jail_scraper.catawba_ok", base=base, count=len(out))
    return out


# ---- per-name search vendors -------------------------------------------------

_NAME_RE = re.compile(r'name=["\']([^"\']+)["\']')
_VALUE_RE = re.compile(r'value=["\']([^"\']*)["\']')


def _cell_text(cell_html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell_html or "")).replace(
        "&nbsp;", " ").replace("&quot;", '"').strip()


def _split_comma_name(name: str) -> Optional[tuple[str, str, str]]:
    """'Smith, Christopher Michael' -> ('SMITH', 'CHRISTOPHER', 'MICHAEL').

    Middle is '' when only one given name is present. See
    `_split_zuercher_name`'s docstring for why this is now a 3-tuple.
    """
    if not name or "," not in name:
        return None
    last, _, rest = name.partition(",")
    toks = rest.strip().split()
    if not toks or not last.strip():
        return None
    middle = toks[1].strip().upper() if len(toks) > 1 else ""
    return last.strip().upper(), toks[0].strip().upper(), middle


_GVL_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_GVL_ACTION_RE = re.compile(r'action=["\']([^"\']*WEBEVENT[^"\']*)["\']', re.I)


async def _search_lansa(entry: str, last: str, first: str = "") -> list[dict]:
    """Greenville SC LANSA-for-the-Web WEBEVENT inmate search.

    GET the framed entry -> session-scoped WEBEVENT action token + ~36 hidden
    fields. POST them back with ASC_NML (last name) + ASTDRENTST=SEARCH (what the
    page's Search link sets before HandleEvent). Grid is current detainees only:
    Name | Book Date | Race | Sex | Age | Height | Weight. Compliant: replays the
    page's own postback; the Incapsula script present on the page is passive (no
    token solved/defeated).

    We deliberately search by LAST NAME ONLY and filter first name client-side:
    the page's first-name box (ASC_NMF) is an unreliable exact/normalized match
    that returns 0 rows for names that plainly exist (verified: "SMITH, ALEX
    MATTHEW" is in the roster, yet ASC_NMF="ALEX" yields nothing), so echoing it
    would cause false negatives. The grid returns the alphabetical-by-first-name
    page 1 (~15 rows); LANSA's JS-driven WEBEVENT paging does not replay cleanly
    from a stateless POST, so for a very common surname a match beyond page 1 can
    be missed. That only costs RECALL — every row returned is a real current
    detainee (no false positives) — consistent with this module's LOW-confidence
    stack-signal philosophy. `first` is accepted for signature symmetry, unused.
    """
    from curl_cffi.requests import AsyncSession
    from urllib.parse import urlsplit, urlunsplit
    out: list[dict] = []
    if not last:
        return out
    sp = urlsplit(entry)
    origin = urlunsplit((sp.scheme, sp.netloc, "", "", ""))
    try:
        async with AsyncSession(impersonate="chrome", verify=False) as s:
            r = await s.get(entry, timeout=30,
                            headers={"Referer": origin + "/inmate_search.htm"})
            body = r.text or ""
            am = _GVL_ACTION_RE.search(body)
            if not am:
                log.warning("jail.lansa_no_action", entry=entry)
                return []
            # LANSA renders many inputs (not just type=hidden); pull them all.
            fields: dict = {}
            for im in re.finditer(r"<input[^>]*>", body, re.I):
                tag = im.group(0)
                n = _NAME_RE.search(tag)
                if not n:
                    continue
                v = _VALUE_RE.search(tag)
                fields[n.group(1)] = v.group(1) if v else ""
            fields["ASC_NML"] = last
            fields["ASC_NMF"] = ""              # see docstring: unreliable, skip
            fields["ASTDRENTST"] = "SEARCH"     # what the Search link sets
            action_url = origin + am.group(1)
            pr = await s.post(action_url, data=fields, timeout=45,
                              headers={"Referer": entry,
                                       "Content-Type": "application/x-www-form-urlencoded"})
            rbody = pr.text or ""
    except Exception as exc:  # noqa: BLE001
        log.warning("jail.lansa_fail", entry=entry, error=str(exc)[:120])
        return []
    # Results table only: rows are Name | Book Date | Race | Sex | Age | Ht | Wt.
    # A data row's first cell is "LAST, FIRST ..." and its second a mm/dd/yyyy.
    for rowm in _GVL_ROW_RE.finditer(rbody):
        cells = [_cell_text(c) for c in
                 re.findall(r"<td[^>]*>(.*?)</td>", rowm.group(1), re.S)]
        cells = [c for c in cells if c]
        if len(cells) < 5:
            continue
        parts = _split_comma_name(cells[0])
        if not parts or not re.match(r"\d{1,2}/\d{1,2}/\d{4}$", cells[1]):
            continue
        last_n, first_n, middle_n = parts
        age = cells[4] if len(cells) > 4 and cells[4].isdigit() else None
        out.append({"last": last_n, "first": first_n, "middle": middle_n, "dob": None,
                    "age": age, "arrest_date": cells[1],  # Book Date
                    "race": cells[2] if len(cells) > 2 else "",
                    "sex": cells[3] if len(cells) > 3 else "", "charge": ""})
    return out


async def _search_vendor(vendor: str, target: str, last: str, first: str) -> list[dict]:
    if vendor == "lansa":
        return await _search_lansa(target, last, first)
    return []


class RosterIndex(dict):
    """(last, first) -> the FIRST roster record with that name: exactly the
    plain dict `_load_roster` always returned, so match_cross_county and every
    caller that iterates or .get()s it is unchanged. Adds:

      same_name  (last, first) -> EVERY record with that name, roster order.
                 Two people can share an exact first+last on one roster (seen
                 live 2026-10-02: two Buncombe MICHAEL DAVIS bookings), and the
                 middle-name gate must be able to pick the one whose middle
                 agrees, not whichever the vendor listed first.
      healthy    True only when this fetch passed jail_roster_history's size
                 check -- the ONLY condition under which a name missing from
                 the roster may be read as "left custody". A plain dict (older
                 callers, tests) has no such attribute and counts as unhealthy.
      health     jail_roster_history.assess_roster_health()'s verdict dict.
    """

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.same_name: dict[tuple, list[dict]] = {}
        self.healthy: bool = False
        self.health: dict = {}

    def add(self, rec: dict) -> None:
        key = _norm_key(rec["last"], rec["first"])
        self.setdefault(key, rec)
        self.same_name.setdefault(key, []).append(rec)


_ROSTER_TIMEOUT_S = 120  # see _load_roster_guarded's docstring


async def _load_roster_guarded(state: str, county: str, vendor: str, target: str,
                               dry_run: bool = False):
    """Same contract as `_load_roster`, but bounded: the bulk lane runs every
    county's `_load_roster` concurrently via one `asyncio.gather()`, so a
    single vendor fetch that never returns (no exception, just blocks)
    silently hangs the ENTIRE run forever -- confirmed live 2026-12-09
    (backfill_jail_bookings_owner_match.py rounds 122 and 123 both froze
    right after Aiken SC with the process alive at ~0% CPU for 25-30+
    minutes; individual HTTP calls inside the `_fetch_*` vendors mostly DO
    have their own 20-60s timeouts, but nothing bounds a multi-step flow --
    login + paginate, or an unbounded retry loop -- as a whole). Wrapping
    each call here, not inside `_load_roster` itself, keeps `_load_roster`'s
    own return contract ((state, county), RosterIndex) the single source of
    truth for a successful fetch; a timeout just manufactures the same
    "unhealthy, empty" shape `_load_roster` already produces for a real
    empty-fetch failure (RosterIndex() defaults to healthy=False), so every
    existing downstream consumer (match_rosters, rosters_unhealthy) needs no
    changes at all. No `history_path` passthrough: the bulk-lane call site this
    wraps never passed one either (always the pipeline's own default), and a
    handful of tests monkeypatch `_load_roster` with a stub matching that exact
    narrower signature -- adding the extra kwarg here broke them (TypeError:
    unexpected keyword argument 'history_path'), confirmed live 2026-12-09.
    """
    try:
        return await asyncio.wait_for(
            _load_roster(state, county, vendor, target, dry_run=dry_run),
            timeout=_ROSTER_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("jail.roster_timeout", county=county, vendor=vendor,
                   timeout_s=_ROSTER_TIMEOUT_S)
        return (state, county), RosterIndex()


async def _load_roster(state: str, county: str, vendor: str, target: str,
                       dry_run: bool = False, history_path=None):
    # history_path: the jail_roster_history sidecar to judge health against and record
    # into; None = the pipeline's own (jail_roster_history.DB_PATH). The per-listing
    # verifier (verification/verifiers/jail_booking.py) passes its own file so a sweep
    # never touches the pipeline's booking memory (is_new_booking) or its size baseline.
    if vendor == "zuercher":
        recs = await _fetch_zuercher(target)
    elif vendor == "p2c_centralsquare":
        recs = await _fetch_p2c_centralsquare(target)
    elif vendor == "citizen_connect":
        recs = await _fetch_citizen_connect(target)
    elif vendor == "tyler_inmate_inquiry":
        recs = await _fetch_tyler_inmate_inquiry(target)
    elif vendor == "york_webforms":
        recs = await _fetch_york_webforms(target)
    elif vendor == "mcso_json":
        recs = await _fetch_mcso_json(target)
    elif vendor == "catawba_gridview":
        recs = await _fetch_catawba_gridview(target)
    elif vendor == "randolph_webforms":
        recs = await _fetch_randolph_webforms(target)
    elif vendor == "davidson_dhtmlx":
        recs = await _fetch_davidson_dhtmlx(target)
    elif vendor == "cumberland_webforms":
        recs = await _fetch_cumberland_webforms(target)
    elif vendor == "pitt_webforms":
        recs = await _fetch_pitt_webforms(target)
    elif vendor == "sheriffapp_ocv":
        recs = await _fetch_sheriffapp_ocv(target)
    elif vendor == "durham_webforms":
        recs = await _fetch_durham_webforms(target)
    elif vendor == "dcn_export":
        recs = await _fetch_dcn_export(target)
    elif vendor == "darlington_dcn":
        recs = await _fetch_darlington_dcn(target)
    elif vendor == "orange_pdf_viewer":
        recs = await _fetch_orange_pdf_viewer(target)
    elif vendor == "richland_kendo":
        recs = await _fetch_richland_kendo(target)
    elif vendor == "jasper_arcgis":
        recs = await _fetch_jasper_arcgis(target)
    elif vendor == "spartanburg_mugshots":
        recs = await _fetch_spartanburg_mugshots(target)
    elif vendor == "p2c_jqgrid":
        recs = await _fetch_p2c_jqgrid(target)
    elif vendor == "horry_bookings":
        recs = await _fetch_horry(target)
    elif vendor == "johnston_bookings":
        recs = await _fetch_johnston(target)
    elif vendor == "aiken_dtn":
        recs = await _fetch_aiken(target)
    elif vendor == "carteret_dxgrid":
        recs = await _fetch_carteret(target)
    elif vendor == "georgetown_bookings":
        recs = await _fetch_georgetown(target)
    elif vendor == "jailtracker":
        recs = await _fetch_jailtracker(target)
    elif vendor == "beaufort_mugshots":
        recs = await _fetch_beaufort_mugshots(target)
    elif vendor == "newberry_pdf_bulletin":
        recs = await _fetch_newberry_pdf_bulletin(target)
    elif vendor == "caldwell_pdf":
        recs = await _fetch_caldwell_pdf(target)
    elif vendor == "revize_inmates":
        recs = await _fetch_revize_inmates(target)
    else:
        log.warning("jail.unknown_vendor", county=county, vendor=vendor)
        recs = []
    index = RosterIndex()
    for rec in recs:
        # One normalised middle for every consumer: a placeholder ("NMN") or a
        # suffix in the middle slot becomes "", so neither the same-county gate
        # nor match_cross_county's strict 'agrees' can read it as an initial.
        if "middle" in rec:
            rec["middle"] = _clean_middle(rec.get("middle"))
        index.add(rec)
    health: dict = {"healthy": False, "reason": "empty_fetch", "size": 0, "baseline": None}
    if recs:
        # Diff against the sidecar so every record carries whether THIS is the
        # first time we have ever seen this name on this county's roster, plus
        # when. Guarded to never run on an empty fetch (jail_roster_history's
        # own docstring: an empty `recs` is indistinguishable from a failed
        # fetch, so it must never be read as "the roster emptied out").
        # Best-effort: a sidecar write failure must never block a real match.
        #
        # dry_run -> commit=False: still COMPUTE and report accurate is_new /
        # first_detected_at metadata (so a dry run's own printed counts are
        # correct), but never persist the diff. Fixes the 2026-09-29 bug where
        # `run_pending_signal_enrichers.py --dry-run`'s own roster fetch got
        # diffed-and-recorded as "seen" for real, so a genuine real run
        # shortly after found 0 new matches for names its dry run had already
        # consumed -- 590 real jail_booking_new detections lost in one run.
        #
        # Roster health (2026-10-05): judged against the county's own history
        # BEFORE this fetch is recorded, so it is never compared with itself.
        # match_rosters only applies its "left the roster -> custody ended"
        # rule when this says healthy; any sidecar failure fails closed.
        try:
            con = jail_roster_history.connect(history_path)
            try:
                health = jail_roster_history.assess_roster_health(
                    con, state, county, len(index))
                meta = jail_roster_history.diff_and_record(
                    con, state, county, vendor, recs, commit=not dry_run)
                jail_roster_history.record_fetch(
                    con, state, county, vendor, len(index), commit=not dry_run)
            finally:
                con.close()
            for key, same in index.same_name.items():
                m = meta.get(key)
                if m:
                    for rec in same:
                        rec["is_new_booking"] = m["is_new"]
                        rec["first_detected_at"] = m["first_seen_at"]
        except Exception:  # noqa: BLE001
            health = {"healthy": False, "reason": "history_unavailable",
                      "size": len(index), "baseline": None}
            log.warning("jail_history.persist_failed", county=county, vendor=vendor,
                       traceback=traceback.format_exc())
    index.health = health
    index.healthy = bool(health.get("healthy"))
    log.info("jail.roster", county=county, vendor=vendor, inmates=len(recs),
             roster_healthy=index.healthy, health_reason=health.get("reason"),
             baseline=health.get("baseline"))
    return (state, county), index


def _plain_county(li: Listing) -> str:
    return (li.county or "").replace(" County", "").strip().title()


async def _hydrate_tyler_hits(listings: list[Listing],
                              max_hydrations: int = 100) -> int:
    """Fill in booking date + charges for matched Tyler (Gaston) rows.

    The InmateInquiry grid carries DOB and the in-custody flag but keeps the
    booking date and charge list on each inmate's detail page. Fetching 700 of
    those every run would be rude and slow, so we fetch only the rows that
    actually matched an owner — normally a handful.
    """
    bases = {(s, c): t for s, c, v, t in ROSTERS if v == "tyler_inmate_inquiry"}
    done = 0
    for li in listings:
        if done >= max_hydrations:
            break
        jbk = (li.raw or {}).get("jail_booking") or {}
        detail_id = jbk.get("detail_id")
        base = bases.get((li.state, _plain_county(li)))
        if not detail_id or not base or jbk.get("arrest_date"):
            continue
        detail = await _fetch_tyler_detail(base, detail_id)
        if detail.get("arrest_date"):
            jbk["arrest_date"] = detail["arrest_date"]
        if detail.get("charge"):
            jbk["charge"] = detail["charge"]
        done += 1
        await asyncio.sleep(0.3)  # polite pacing
    if done:
        log.info("jail.tyler_hydrated", count=done)
    return done


def _today_iso(today: Optional[date] = None) -> str:
    return (today or datetime.now(timezone.utc).date()).isoformat()


# Middle-name values that mean "no middle name", not an initial to compare.
# Cleveland's live P2C roster carried 2 such placeholders out of 311 (2026-10-05);
# a generational suffix in the middle slot ("SMITH, JOHN JR") is not a middle either.
_MIDDLE_PLACEHOLDERS = frozenset({"NMN", "NMI", "NONE", "NA", "UNK", "UNKNOWN", "X", "XX",
                                  "JR", "SR", "II", "III", "IV", "V"})
# County GIS tacks co-owner / role words onto the owner string. In the ALL-CAPS
# "LAST FIRST MIDDLE" convention `owner_last_first_middle` reads the third token
# as the middle initial, so "SMITH JOHN ETAL" would carry a bogus middle "E".
_OWNER_NOISE_RE = re.compile(r"\b(?:ET\s*AL|ET\s*UX|ET\s*VIR|TRUSTEE|TTEE)\b\.?", re.I)


def _clean_middle(middle) -> str:
    m = re.sub(r"[^A-Z]", "", str(middle or "").upper())
    return "" if m in _MIDDLE_PLACEHOLDERS else m


def _hit_middle_verdict(owner: Optional[str], hit: dict) -> str:
    """'agrees' | 'conflict' | 'unverified' for one roster record vs the owner,
    via name_normalize.party_middle_verdict (the SC-divorce / voter-phone /
    cross-county convention). The party string is built from the roster's
    NORMALIZED last/first -- the same _norm_key the name match itself used --
    so a hyphen or apostrophe in a surname cannot break the positional check."""
    middle = _clean_middle(hit.get("middle"))
    if not middle:
        return "unverified"
    last, first = _norm_key(hit.get("last") or "", hit.get("first") or "")
    owner_clean = _OWNER_NOISE_RE.sub(" ", str(owner or ""))
    return party_middle_verdict(owner_clean, [f"{first} {middle} {last}"])


def _pick_hit(owner: Optional[str], candidates: list[dict]) -> tuple[Optional[dict], str]:
    """Best-supported roster record among same-name candidates: the first whose
    middle AGREES, else the first that cannot be checked ('unverified'), else
    the first record with verdict 'conflict' (every candidate is a proven
    different person)."""
    if not candidates:
        return None, "unverified"
    verdicts = [(c, _hit_middle_verdict(owner, c)) for c in candidates]
    for want in ("agrees", "unverified"):
        for c, v in verdicts:
            if v == want:
                return c, v
    return candidates[0], "conflict"


def _roster_candidates(idx: dict, key: tuple) -> list[dict]:
    same = getattr(idx, "same_name", None)
    if same and same.get(key):
        return list(same[key])
    hit = idx.get(key)
    return [hit] if hit else []


def _confidence_for(verdict: str) -> str:
    return "middle_corroborated" if verdict == "agrees" else "name_only_low"


def _apply_hit(li: Listing, county: str, first: str, last: str, hit: dict,
               middle_verdict: str = "unverified",
               today: Optional[date] = None) -> None:
    """Attach the jail_booking detail + reuse the LEGAL incarceration signal.

    Never called on a 'conflict' verdict (a proven different person) -- see
    match_rosters. 'agrees' stamps confidence "middle_corroborated";
    'unverified' (no middle on one side, so nothing proves it right OR wrong)
    keeps the historical "name_only_low", same as before this gate existed."""
    confidence = _confidence_for(middle_verdict)
    raw = li.raw if isinstance(li.raw, dict) else {}
    raw["jail_booking"] = {
        "county": county, "state": li.state,
        "matched_name": f"{first} {last}",
        "roster_dob": hit.get("dob"), "roster_age": hit.get("age"),
        "arrest_date": hit.get("arrest_date"),
        "charge": hit.get("charge"),
        "release_status": hit.get("release_status") or "in_custody",
        "scheduled_release": hit.get("scheduled_release"),
        # Vendor row id, kept only so _hydrate_tyler_hits can pull the booking
        # date + charges for this one person.
        "detail_id": hit.get("detail_id"),
        "confidence": confidence,
        "middle_verdict": middle_verdict,
        "last_confirmed_on_roster": _today_iso(today),
        # Every ROSTERS/SEARCH_ROSTERS vendor is a county sheriff jail system —
        # see module docstring "FACILITY TYPE".
        "facility_type": "jail",
        # jail_roster_history.py sidecar metadata: True the run this name was
        # first ever seen on this county's roster; when the sidecar write
        # failed (best-effort — see _load_roster) both are None rather than a
        # guessed value.
        "is_new_booking": hit.get("is_new_booking"),
        "first_detected_at": hit.get("first_detected_at"),
    }
    raw.setdefault("incarceration", {
        "state": li.state, "source": f"{county} County jail roster",
        "matched_name": f"{first} {last}", "confidence": confidence})
    li.raw = raw


def _owner_still_supports_match(li: Listing) -> bool:
    """Same staleness check as enrichment_bop_federal._owner_still_supports_match
    and enrichment_incarceration._owner_still_supports_match (2026-10-03 sweep,
    same bug shape), for THIS module's own raw['jail_booking'] match: a county-
    jail hit, once stamped, was never revisited even after the owner on record
    changed -- both `match_rosters` and the per-name SEARCH_ROSTERS lane skip a
    listing the moment raw['jail_booking'] is truthy, forever, so a later
    owner-name refresh (a sale, an estate closing, a parcel_cache correction)
    never gets reconciled against a name-keyed match stamped against whoever
    used to own the parcel.

    Returns True ("leave it alone") when there is no jail_booking tag, or
    nothing to check it against; False only when the CURRENT owner no longer
    supports the matched_name this module stamped."""
    match = li.raw.get("jail_booking") if isinstance(li.raw, dict) else None
    if not isinstance(match, dict):
        return True
    queried = str(match.get("matched_name") or "").strip().upper()
    if not queried:
        return True                     # nothing to check against -- don't touch it
    owner = _owner_of(li)
    parts = _name_parts(owner) if owner else None
    if not parts:
        return False                    # current owner isn't even a person anymore
    last, first = parts
    return queried == f"{first} {last}"


def _clear_stale_matches(listings: list[Listing]) -> int:
    """Pre-pass: drop any raw['jail_booking'] match the CURRENT owner no
    longer supports (see _owner_still_supports_match), so match_rosters / the
    per-name search lane below pick the row up again as if never checked.
    Also drops the shared raw['incarceration'] flag, but ONLY when its own
    `source` is a county-jail-roster entry THIS module itself set (the
    "{county} County jail roster" string _apply_hit writes) -- never an
    NC-DAC/SC-DOC match (enrichment_incarceration.py) or a BOP match
    (enrichment_bop_federal.py) sharing the same key; each of those owns
    clearing its own."""
    cleared = 0
    for li in listings:
        if li.state not in ("NC", "SC") or not isinstance(li.raw, dict):
            continue
        if not li.raw.get("jail_booking") or _owner_still_supports_match(li):
            continue
        _drop_jail_match(li)
        cleared += 1
    return cleared


def _drop_jail_match(li: Listing) -> None:
    """Remove this module's raw['jail_booking'] and, under the one source rule
    shared with _clear_stale_matches, the raw['incarceration'] flag it set --
    never an NC-DAC / SC-DOC / BOP entry, each of which owns clearing its own."""
    li.raw.pop("jail_booking", None)
    inc = li.raw.get("incarceration")
    if isinstance(inc, dict) and inc.get("source") not in (DAC_SOURCE, SCDC_SOURCE, BOP_SOURCE):
        li.raw.pop("incarceration", None)


_OWN_CONFIDENCES = ("name_only_low", "middle_corroborated")


def _is_own_same_county_stamp(li, jbk) -> bool:
    """True only for a raw['jail_booking'] that _apply_hit wrote for THIS
    listing's own county. The national.jail_bookings scraper's inmate-as-lead
    rows also carry raw['jail_booking'] (no matched_name, no confidence, vendor
    "jail_bookings_scraper"); those, and any malformed/legacy dict, are never
    re-evaluated here."""
    return (isinstance(jbk, dict)
            and jbk.get("confidence") in _OWN_CONFIDENCES
            and bool(jbk.get("matched_name"))
            and jbk.get("vendor") != "jail_bookings_scraper"
            and jbk.get("county") == _plain_county(li)
            and (jbk.get("state") or li.state) == li.state)


# What custody_ended() (signal_freshness.py) recognises: any release_status that
# starts with "released". "released_or_transferred" is the honest reading of a
# name gone from a county roster after a SHORT stay: it may be a release or a bond-out
# (after a long stay it may equally be a move to state prison, and then the claim is kept:
# see _keep_after_long_stay).
LEFT_ROSTER_STATUS = "released_or_transferred"

# The stamp keys that record "gone from a healthy roster after a long stay, the claim kept". They
# are removed again when the person is back on the roster. roster_absence_detected_at and
# roster_absence_stay_days are written once (the first run that saw the absence), so a later run
# does not move them.
_ABSENCE_KEYS = ("roster_absence_reason", "roster_absence_detected_at", "roster_absence_stay_days")
# The stamp keys that record "matched on the roster under a respelled first name" (counts and
# basis only, never the roster's spelling).
_VARIANT_KEYS = ("name_variant", "name_variant_edit_distance", "name_variant_basis")


def _long_stay_days(jbk: dict, d: date) -> Optional[int]:
    """The stay in days when an absence on `d` follows a stay of JAIL_LONG_STAY_DAYS or more
    (jail_matching.long_stay), else None. The stay runs to the last time the person was seen on
    the roster; a stamp from before that was recorded is bounded by `d`, or, once an earlier run
    marked it ended, by the date it was marked (the person was gone by then), so the stay does
    not keep growing and turn a short stay into a long one."""
    bound = d
    if not jbk.get("last_confirmed_on_roster") and jbk.get("left_roster_detected_at"):
        bound = to_date(jbk["left_roster_detected_at"]) or d
    return jail_matching.long_stay(jbk, bound)


def _keep_after_long_stay(jbk: dict, days: int, d: date) -> str:
    """The person is gone from a healthy roster after a stay of JAIL_LONG_STAY_DAYS or more: a
    county roster cannot tell that from a transfer to state prison, so the incarceration claim is
    NOT ended (jail_matching.long_stay). Records the reason on the stamp; release_status stays what
    the roster last said. A stamp an earlier run had already marked released_or_transferred
    (before this rule existed) is restored to in_custody: its absence was never decisive.
    Returns 'long_stay_restored' for that case, else 'long_stay_kept'. Idempotent."""
    restored = bool(jbk.get("left_roster_detected_at")) or jbk.get("release_status") == LEFT_ROSTER_STATUS
    if restored:
        jbk["release_status"] = "in_custody"
        jbk.pop("left_roster_detected_at", None)
    jbk["roster_absence_reason"] = jail_matching.POSSIBLE_TRANSFER
    jbk.setdefault("roster_absence_detected_at", d.isoformat())
    jbk.setdefault("roster_absence_stay_days", days)
    return "long_stay_restored" if restored else "long_stay_kept"


def _reevaluate_stamp(li: Listing, idx: dict, parts: tuple[str, str],
                      roster_complete: bool, today: Optional[date] = None) -> str:
    """Re-check an existing same-county stamp against today's roster.

    The name lookup is the exact (last, first) key first; when nobody on the roster has that exact
    name, one record that is the SAME person under a respelled first name (jail_matching.
    spelling_variants: same last name, booking date and date of birth / age, a first name within
    the edit distance) stands in for it, the middle-name rule applying as for an exact match; two
    such records are ambiguous.

    Returns one of:
      'conflict_cleared'  the name is on today's roster but every same-name
                          record's middle name contradicts the owner's -- a
                          proven different person; stamp dropped (+ its own
                          incarceration flag under _drop_jail_match's rule).
      'confirmed'         on today's roster (under the stamp's spelling or a
                          respelled one); release_status/dates refreshed,
                          middle_verdict + confidence re-stamped, and any
                          earlier "left roster" or long-stay absence marking
                          undone (re-booked, or an earlier run's partial fetch --
                          this self-heals).
      'left_roster'       absent from a roster `roster_complete` vouches for after
                          a stay under JAIL_LONG_STAY_DAYS (or with no booking date);
                          marked ended so custody_ended() is True. The record
                          stays for history.
      'already_ended'     absent again; already marked on an earlier run.
      'long_stay_kept'    absent from such a roster after a stay of
                          JAIL_LONG_STAY_DAYS or more: possibly a transfer to state
                          prison, so the claim is NOT ended; roster_absence_* keys
                          record why (see _keep_after_long_stay).
      'long_stay_restored' the same, for a stamp an earlier run had marked ended:
                          restored to in_custody.
      'absent_unchecked'  absent, but the roster is not known to be complete
                          (failed / implausibly small / per-name search) --
                          left exactly as it was.
      'ambiguous_variant' absent under the exact name and two or more records could
                          be the same person respelled -- left exactly as it was.
    """
    jbk = li.raw["jail_booking"]
    owner = _owner_of(li)
    d = today or datetime.now(timezone.utc).date()
    candidates = _roster_candidates(idx, _norm_key(*parts))
    variant = None
    if not candidates:
        found = jail_matching.spelling_variants(idx, jbk, parts)
        if len(found) > 1:
            return "ambiguous_variant"
        if found:
            variant = found[0]
            candidates = [jail_matching.variant_candidate(variant, parts)]
    hit, verdict = _pick_hit(owner, candidates)
    if hit is not None:
        if verdict == "conflict":
            _drop_jail_match(li)
            return "conflict_cleared"
        jbk["release_status"] = hit.get("release_status") or "in_custody"
        jbk["scheduled_release"] = hit.get("scheduled_release")
        for board_key, hit_key in (("arrest_date", "arrest_date"), ("charge", "charge"),
                                   ("roster_dob", "dob"), ("roster_age", "age"),
                                   ("detail_id", "detail_id")):
            if hit.get(hit_key):
                jbk[board_key] = hit[hit_key]
        jbk["middle_verdict"] = verdict
        jbk["confidence"] = _confidence_for(verdict)
        jbk["last_confirmed_on_roster"] = _today_iso(today)
        jbk.pop("left_roster_detected_at", None)
        for key in _ABSENCE_KEYS + _VARIANT_KEYS:
            jbk.pop(key, None)
        if variant is not None:
            jbk.update(name_variant=True, name_variant_edit_distance=variant["distance"],
                       name_variant_basis=variant["basis"])
        inc = li.raw.get("incarceration")
        if isinstance(inc, dict) and inc.get("source") == f"{jbk.get('county')} County jail roster":
            inc["confidence"] = jbk["confidence"]
        return "confirmed"
    if not roster_complete:
        return "absent_unchecked"
    days = _long_stay_days(jbk, d)
    if days is not None:
        return _keep_after_long_stay(jbk, days, d)
    if jbk.get("left_roster_detected_at"):
        jbk["release_status"] = LEFT_ROSTER_STATUS
        return "already_ended"
    jbk["release_status"] = LEFT_ROSTER_STATUS
    jbk["left_roster_detected_at"] = _today_iso(today)
    return "left_roster"


_REEVAL_STAT = {"conflict_cleared": "reeval_conflict_cleared",
                "confirmed": "reeval_confirmed",
                "left_roster": "reeval_left_roster",
                "already_ended": "reeval_already_ended",
                "long_stay_kept": "reeval_long_stay_kept",
                "long_stay_restored": "reeval_long_stay_restored",
                "absent_unchecked": "reeval_absent_roster_unhealthy",
                "ambiguous_variant": "reeval_ambiguous_name_variant"}


def match_rosters(listings: list[Listing], rosters: dict,
                  today: Optional[date] = None,
                  stats: Optional[dict] = None) -> list[Listing]:
    """Match every listing in a loaded county against that county's bulk roster.

    rosters maps (state, county) -> {(last, first): record} (a RosterIndex, as
    _load_roster builds it; a plain dict still works and counts as an
    UNHEALTHY roster). Returns the listings NEWLY flagged this call. Shared by
    enrich_jail_bookings and scripts/backfill_jail_rosters.py so the standalone
    run cannot drift from the pipeline's rule:

      * exact last+first, person-owned, one booking per lead -- as before;
      * MIDDLE-NAME GATE (2026-10-05): a same-name record whose middle name
        contradicts the owner's middle initial is a proven different person
        and is never stamped ('agrees' -> confidence "middle_corroborated",
        'unverified' -> "name_only_low", as before);
      * RE-EVALUATION: a listing already carrying this module's own same-county
        stamp is re-checked against today's roster instead of being skipped
        forever (see _reevaluate_stamp). "Left the roster" is applied ONLY
        when the roster is non-empty and `healthy` per jail_roster_history, and
        never after a stay of JAIL_LONG_STAY_DAYS or more (possible transfer to
        state prison: the claim is kept); a first name respelled by the vendor
        is the same person (jail_matching).

    `stats` (optional) is incremented in place: middle_conflict_rejected,
    middle_corroborated and the reeval_* outcome counters."""
    stats = stats if stats is not None else {}
    matched: list[Listing] = []
    screened_counties: set[tuple[str, str]] = set()

    def _stamp_screen(li: Listing, county: str) -> None:
        # 2026-10-16 (gap-sweep wave 3): a healthy roster fetch that matches nobody wrote
        # nothing at all, so gap_matrix.py's county-scope "ran" check (pos>0 or chk>0 on
        # ANY row in the county) could never flip -- Transylvania/Polk NC fetched a clean,
        # healthy roster every day for 2+ months with zero rows ever credited as checked.
        # One per-county sentinel is enough (the scope is county-wide, not per-row); written
        # to a SEPARATE key, never raw['jail_booking'] itself -- _gate_jail treats ANY
        # non-empty jail_booking dict without a release marker as a currently-active
        # booking, so a {"result": "no_match"} wrapper there would wrongly read as a hit.
        key = (li.state, county)
        if key in screened_counties:
            return
        screened_counties.add(key)
        raw0 = li.raw if isinstance(li.raw, dict) else {}
        raw0["jail_booking_screen"] = {
            "county": county, "state": li.state, "result": "no_match",
            "checked_at": _today_iso(today),
        }
        li.raw = raw0

    for li in listings:
        county = _plain_county(li)
        idx = rosters.get((li.state, county))
        if not idx:
            continue                         # no roster, or a failed/empty fetch
        jbk = (li.raw or {}).get("jail_booking")
        parts = _name_parts(_owner_of(li) or "")
        if jbk:
            # Only our own stamp, and only while the current owner still is the
            # person it names (_clear_stale_matches owns the owner-changed case).
            if parts and _is_own_same_county_stamp(li, jbk) and _owner_still_supports_match(li):
                outcome = _reevaluate_stamp(li, idx, parts,
                                            roster_complete=bool(getattr(idx, "healthy", False)),
                                            today=today)
                key = _REEVAL_STAT[outcome]
                stats[key] = stats.get(key, 0) + 1
            continue
        if not parts:
            continue
        hit, verdict = _pick_hit(_owner_of(li), _roster_candidates(idx, _norm_key(*parts)))
        if hit is None:
            if getattr(idx, "healthy", False):
                _stamp_screen(li, county)
            continue
        if verdict == "conflict":
            stats["middle_conflict_rejected"] = stats.get("middle_conflict_rejected", 0) + 1
            continue
        if verdict == "agrees":
            stats["middle_corroborated"] = stats.get("middle_corroborated", 0) + 1
        _apply_hit(li, county, parts[1], parts[0], hit, middle_verdict=verdict, today=today)
        matched.append(li)
    return matched


def _owner_name_index(listings: list[Listing]) -> dict[tuple, list[Listing]]:
    """(state, norm_last, norm_first) -> every NC/SC listing with that resolved
    owner, regardless of the listing's own county. Built once per run so
    match_cross_county can look a roster name up against the WHOLE board
    instead of just its own county's leads."""
    idx: dict[tuple, list[Listing]] = {}
    for li in listings:
        if li.state not in ("NC", "SC"):
            continue
        parts = _name_parts(_owner_of(li) or "")
        if not parts:
            continue
        idx.setdefault((li.state, *_norm_key(*parts)), []).append(li)
    return idx


def _cross_county_corroborated(owner: Optional[str], hit: dict) -> bool:
    """True only when the booking's middle name POSITIVELY AGREES with the
    board owner's middle initial — this tier's one corroborating signal.

    Reuses `name_normalize.party_middle_verdict`, this project's existing
    convention for the "common name, thin match" problem (built for the
    SC-divorce party match; also the voter-phone identity gate in
    enrichment_sc_phone.py). `match_cross_county` searches the WHOLE board
    for an exact first+last match with no county bound at all, so it is the
    single highest-fanout tier in this module — see module docstring,
    "CROSS-COUNTY NAME-ONLY FANOUT" — and unlike the divorce/voter-phone
    gates, it has no second corroborating channel (no county match possible
    by construction) if middle name fails, so "unverified" (no middle on one
    side, e.g. a roster row printed without one) is REJECTED here, not passed
    through the way those other gates allow.
    """
    middle = (hit.get("middle") or "").strip()
    if not middle:
        return False
    party = f"{hit.get('first', '')} {middle} {hit.get('last', '')}"
    return party_middle_verdict(owner, [party]) == "agrees"


def match_cross_county(listings: list[Listing], rosters: dict) -> list[Listing]:
    """Flag a listing whose owner turns up on a covered county's roster that is
    NOT the listing's own property county — the ep 069 "fugitive heir" case
    from the Tier B #36 synthesis: a saved search re-fires on a booking nowhere
    near the property.

    Scoped to bookings jail_roster_history says are brand-new to that county
    this run (hit["is_new_booking"]), so a name that happens to sit on two
    counties' rosters permanently does not re-flag on every single run forever
    — it fires once, the run that pairing first appears, exactly the "standing
    re-query" the synthesis asks for.

    REQUIRES middle-name corroboration (`_cross_county_corroborated`) on top
    of the exact first+last match — fixed 2026-10-02 after a bare name-only
    whole-board match fanned one common booked name out to thousands of
    unrelated listings (see module docstring). A candidate pair that fails
    corroboration is counted but never written to the board.

    Writes a SEPARATE key, raw['jail_booking_new'], never raw['jail_booking'] or
    raw['incarceration'] — this must not change an existing same-county match or
    silently inflate distress_score's LEGAL incarceration count; it is a new,
    distinctly-actionable signal on top of what already existed.
    """
    owner_idx = _owner_name_index(listings)
    flagged: list[Listing] = []
    rejected_unverified = 0
    for (state, county), idx in rosters.items():
        for (last, first), hit in idx.items():
            if not hit.get("is_new_booking"):
                continue
            for li in owner_idx.get((state, last, first), ()):
                if _plain_county(li) == county:
                    continue                                  # same-county lane's job
                if (li.raw or {}).get("jail_booking_new"):
                    continue                                  # already flagged this run
                if not _cross_county_corroborated(_owner_of(li), hit):
                    rejected_unverified += 1
                    continue                                  # no/conflicting middle name
                raw = li.raw if isinstance(li.raw, dict) else {}
                raw["jail_booking_new"] = {
                    "county": county, "state": state,
                    "home_county": _plain_county(li),
                    "matched_name": f"{first} {last}",
                    "arrest_date": hit.get("arrest_date"),
                    "charge": hit.get("charge"),
                    "facility_type": "jail",
                    "cross_county": True,
                    "first_detected_at": hit.get("first_detected_at"),
                    # Renamed 2026-10-02 from "name_only_low_cross_county": a
                    # match now requires an agreeing middle name, so the old
                    # tag would misrepresent it as the uncorroborated tier it
                    # no longer is, and would let downstream code conflate
                    # pre-fix and post-fix rows written under the same string.
                    "confidence": "middle_corroborated_cross_county",
                    "middle_verdict": "agrees",
                }
                li.raw = raw
                flagged.append(li)
    if rejected_unverified:
        log.info("jail.cross_county_rejected_unverified", count=rejected_unverified)
    return flagged


async def enrich_jail_bookings(listings: list[Listing],
                               max_searches_per_county: int = 200,
                               dry_run: bool = False,
                               today: Optional[date] = None) -> dict:
    """Match resolved owner names against covered county jail rosters.

    Two lanes: BULK rosters (fetched once/run + indexed) and PER-NAME SEARCH
    rosters (Greenville), where we run one last-name lookup per in-scope
    owner (paced, capped per county).

    `dry_run` threads through to `_load_roster` -> `jail_roster_history.
    diff_and_record(commit=not dry_run)`: the bulk lane still fetches every
    covered roster and still computes/reports accurate is_new_booking /
    first_detected_at metadata on the listings it matches (so a caller's
    dry-run report is correct), but nothing is persisted to the sidecar. The
    per-name SEARCH_ROSTERS lane never touches jail_roster_history at all, so
    it needs no dry_run handling.

    Starts with a read-only-looking but mutating pre-pass (_clear_stale_matches)
    that drops any jail_booking match the CURRENT owner no longer supports, so
    a sale/estate-closing/parcel_cache correction since the match was stamped
    doesn't leave someone else's county-jail record sitting on the lead
    forever -- see _owner_still_supports_match for the real examples that
    found this.

    Both lanes apply the same-county middle-name gate and re-evaluate this
    module's existing stamps (see match_rosters). The per-name SEARCH lane
    re-checks already-stamped owners inside the same per-county search cap
    (stamped names are searched first): presence re-runs the middle-name
    verdict (a conflict clears the stamp) and refreshes the record, but
    ABSENCE from a search result is never read as "left custody" -- LANSA
    returns only page 1 for a surname, a failed search returns [], and
    neither can be told apart from a release.
    """
    stale_cleared = _clear_stale_matches(listings)

    bulk_covered = {(s, c) for s, c, _, _ in ROSTERS}
    search_covered = {(s, c): (v, t) for s, c, v, t in SEARCH_ROSTERS}
    covered = bulk_covered | set(search_covered)

    _county = _plain_county

    if not any((li.state, _county(li)) in covered for li in listings):
        log.info("jail.no_targets", stale_cleared=stale_cleared)
        return {"matched": 0, "stale_cleared": stale_cleared}

    counts = {"matched": 0, "stale_cleared": stale_cleared}

    # ---- lane 1: bulk rosters (fetch each once, index by name) ----
    bulk_needed = [(s, c, v, t) for s, c, v, t in ROSTERS
                   if any((li.state, _county(li)) == (s, c) for li in listings)]
    rosters = dict(await asyncio.gather(
        *[_load_roster_guarded(s, c, v, t, dry_run=dry_run)
          for s, c, v, t in bulk_needed])) if bulk_needed else {}
    gate_stats: dict = {}
    counts["matched"] += len(match_rosters(listings, rosters, today=today, stats=gate_stats))
    counts["rosters_unhealthy"] = sorted(
        c for (_s, c), idx in rosters.items() if not getattr(idx, "healthy", False))

    # Tyler grids omit booking date + charges; pull them for matched rows only.
    counts["hydrated"] = await _hydrate_tyler_hits(listings)

    # Cross-county re-identification: this run's rosters against every NC/SC
    # listing on the board, not just leads in that roster's own county.
    counts["cross_county"] = len(match_cross_county(listings, rosters))

    # ---- lane 2: per-name search rosters (one lookup per in-scope owner) ----
    for (state, county), (vendor, target) in search_covered.items():
        # De-dupe owner names so we hit the vendor once per distinct surname
        # pair. Owners already carrying this module's own stamp are re-checked
        # (searched first, so the cap can never starve them); any other
        # existing jail_booking is left alone, as before.
        by_name: dict[tuple, list[Listing]] = {}
        restamp_keys: set[tuple] = set()
        for li in listings:
            if (li.state, _county(li)) != (state, county):
                continue
            parts = _name_parts(_owner_of(li) or "")
            if not parts:
                continue
            jbk = (li.raw or {}).get("jail_booking")
            if jbk:
                if not (_is_own_same_county_stamp(li, jbk) and _owner_still_supports_match(li)):
                    continue
                restamp_keys.add(_norm_key(*parts))
            by_name.setdefault(_norm_key(*parts), []).append(li)
        if not by_name:
            continue
        ordered = sorted(by_name.items(), key=lambda kv: kv[0] not in restamp_keys)
        searched = 0
        for _key, lis in ordered:
            if searched >= max_searches_per_county:
                break
            parts = _name_parts(_owner_of(lis[0]) or "")
            if not parts:
                continue
            last, first = parts
            recs = await _search_vendor(vendor, target, last, first)
            searched += 1
            index = RosterIndex()          # healthy stays False: see docstring
            for rec in recs:
                index.add(rec)
            candidates = _roster_candidates(index, _norm_key(last, first))
            for li in lis:
                if (li.raw or {}).get("jail_booking"):
                    outcome = _reevaluate_stamp(li, index, parts, roster_complete=False,
                                                today=today)
                    k = _REEVAL_STAT[outcome]
                    gate_stats[k] = gate_stats.get(k, 0) + 1
                    continue
                hit, verdict = _pick_hit(_owner_of(li), candidates)
                if hit is None:
                    continue
                if verdict == "conflict":
                    gate_stats["middle_conflict_rejected"] = (
                        gate_stats.get("middle_conflict_rejected", 0) + 1)
                    continue
                if verdict == "agrees":
                    gate_stats["middle_corroborated"] = gate_stats.get("middle_corroborated", 0) + 1
                _apply_hit(li, county, first, last, hit, middle_verdict=verdict, today=today)
                counts["matched"] += 1
            await asyncio.sleep(0.4)  # polite pacing
        log.info("jail.search_roster", county=county, vendor=vendor, searched=searched)

    counts.update(gate_stats)
    if gate_stats.get("middle_conflict_rejected") or gate_stats.get("reeval_conflict_cleared"):
        # Counts only: roster names never go to the log (see backfill script's privacy note).
        log.info("jail.middle_conflict",
                 rejected_new=gate_stats.get("middle_conflict_rejected", 0),
                 cleared_existing=gate_stats.get("reeval_conflict_cleared", 0))
    log.info("jail.done", matched=counts["matched"], **{k: v for k, v in gate_stats.items()})
    return counts
