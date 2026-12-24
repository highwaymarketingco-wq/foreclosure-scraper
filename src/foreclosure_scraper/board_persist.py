"""Cumulative-board persistence for the full pipeline run.

main.run() rebuilds the board from a FRESH scrape (~22k active leads) each run.
write_artifact then REPLACES the published board with only that fresh set, which
has two costs:

  1. COUNT DROP — every persisted lead that wasn't re-scraped this run vanishes.
     That includes the manual ``sc_public_index_export`` lane (~4k leads that can
     NOT be re-scraped) and any source that produced fewer rows this run. The
     fresh set falls below the count-drop guard's 75% floor, the guard fires, and
     run_local.sh skips the publish — the 14h run updates nothing.
  2. RE-ENRICH WASTE — a lead that persists across runs is re-scraped as a fresh
     Listing with NO vision, so the vision pass re-grades it from scratch, burning
     free-tier quota on work already done.

``merge_prior_board`` folds the prior published board into the fresh scrape so the
run is ADDITIVE (same behavior as the scripts/merge_today_sources.py path, but
fresh-wins):

  - matched leads (in BOTH fresh + prior): the FRESH scrape's fields win (new
    sale_date / auction_status / opening_bid), and the prior enrichment
    (vision / images / gis / comps / grade) is carried onto the fresh Listing so
    the idempotent enrichers SKIP them (no re-grade, no re-image).
  - fresh-only leads: pass through untouched, enriched normally downstream.
  - prior-only leads (persisted but NOT re-scraped this run): kept but AGED via
    the SAME ``raw["pulled_sale"]`` consecutive-miss counter the pulled-sales
    enricher already uses. Dropped when terminal (``sold_confirmed`` / court
    sale confirmed / sale past the upset-bid window) OR after N consecutive
    misses (``FULLRUN_PERSIST_MAX_MISSES``, default = pulled-sales retention).

STREAMING, not load_board() + dedupe() (2026-10-04, replacing the ORIGINAL
implementation that called ``load_board(docs_dir)`` then ``dedupe(fresh + prior)``).

THE PROBLEM THAT FORCED THIS. The original implementation paid BOARD_LOAD_MAX_
SOURCE_MB's own worst case (load_board() materializing the WHOLE prior board as
Listing objects) and then ran dedupe() over a DOUBLED ``fresh + prior`` combined
list on top of that -- dedupe()'s bucket dict, zip/locale blocking indexes,
``final`` list and union-find ``parent`` array are all sized to the COMBINED row
count, every one a full-length structure alive simultaneously with the two
full-length row lists (``prior``, ``combined``) that fed it. On the real board
(2,668 MB combined source, ~221K rows) that chain's first link -- load_board() --
now refuses outright via BoardLoadTooLarge before the run gets far enough to find
out whether a bigger host would have survived the rest of it. See
web_artifact.BOARD_PRIOR_MERGE_MAX_SOURCE_MB's comment for the full writeup and
the real measured numbers this rewrite is based on.

HOW THE REWRITE WORKS. The prior board is streamed via ``_iter_board_records()``
(the same incremental-JSON, lazy-detail-merged generator append_new_rows()/
patch_existing_rows() already use) exactly once, matched against a SMALL index
built from ``fresh_deduped`` only (bounded by the fresh scrape's own size, NOT the
board's) using the exact same _append_row_sigs()/_append_dict_sigs() signature
trick append_new_rows() already uses and has its own measured ceiling for (dedupe_
key() equality plus dedupe.py's strong same-property signatures -- see that
function's docstring in web_artifact.py). A prior row is validated into a real
Listing ONLY when it is either part of that small matched set (to fold onto the
matching fresh Listing via Listing.merge()) or survives the aging check into the
kept-prior-only set -- never for a row that gets aged out and dropped, and never
twice for the same row. No ``combined`` list, no doubled ``prior`` list, no
dedupe()'s full-board auxiliary structures exist at any point.

DISCLOSED SCOPE-NARROWING: matching is dedupe_key()/strong-signature equality
only -- the SAME "additive dedupe" fidelity append_new_rows() already accepts,
not dedupe()'s pass-2 fuzzy address scoring (rapidfuzz token_set_ratio >= 92 with
no shared key/signature). A fresh/prior pair that would only have matched via
that fuzzy pass now surfaces as two rows this run (the fresh copy re-enriched
from scratch, the prior copy aging down the same miss counter every other
prior-only lead uses) instead of one carried-enrichment merge -- a quota-cost
regression, not a data-loss or safety one, and self-healing since the unmatched
prior copy still ages out on schedule. Prior-vs-prior matching (two already-
published rows that are duplicates of EACH OTHER, not of anything in the fresh
scrape) is also not attempted here: the published board is itself the output of
a previous run's dedupe() pass, so it should already be internally deduplicated,
and this function's own job has never been to re-discover THAT -- see
merge_duplicate_rows() (web_artifact.py) for the dedicated, separately-measured
tool that targets exactly that (rare, residual) case.

PLACEHOLDER TWINS (2026-10-05). A prior row the house-number guard refuses is no longer aged
straight away when the only disagreement is a "no number" sentinel: Spartanburg/Rutherford write
an unnumbered lot as "0 PATCH DR", Buncombe as "99999 GREEN TREE LN", and the published copy of the
same row later got its real situs from the parcel cache ("499 PATCH DR"). The guard read 0 vs 499
as two houses and the 10/5 run kept ~380 such parcels twice (the pre-rewrite load_board()+dedupe()
path splits the same pairs; replayed on the real rows). Such a prior row now folds into its fresh
row when placeholder_twins.twin_pair_ok() holds (same valid parcel key, a shared source, at most
one real house number, no unit, no resolver-derived parcel), exactly one fresh row carries that
parcel key, and the fresh row plus all its twins agree on one real house number (else they age as
before). The fold is Listing.merge() fresh-first, keeping the prior's numbered situs over the
sentinel. FULLRUN_PERSIST_PLACEHOLDER_TWINS=0 turns it off.

DIFFERENT VALID PARCELS (2026-10-06). A strict match is also refused when the prior row and the
fresh candidate carry two different VALID parcels (_different_valid_parcels(); dedupe()'s own
identity rule), so a shared address signature can no longer fold one parcel's prior row into
another parcel's fresh row. stats['refused_different_parcel'] counts prior rows that were left
unmatched only by this rule. The rule includes dedupe()'s same-source short-id one (two different
parcel ids published by ONE source in one county never match, however short: Rutherford's 6- and
7-digit ids, ptscloud's 6-digit accounts beside 10-digit PINs): a prior row's id that validation
nulled is read back from raw['parcel_id_nulled'] / the source's own raw block (_prior_identity)
and compared with the fresh row's, which is not validated yet at merge time.

CONDOMINIUM UNITS (2026-10-06, condo_units.py). counties_nc.buncombe_elderly used to key every exempt
unit of a building by the building's bare 10-digit pin and now keys a unit by its own pinnum
('9627023924C0102'); a plain parcel's key is unchanged ('<pin>00000' normalizes to the pin). A
published row keyed by the bare pin of a building whose units the fresh scrape lists is therefore
unmatched by dedupe_key, and would be aged beside the new unit rows (measured on the real board: 91
rows, 33 buildings; replayed on them 4,352 fresh rows gave 91 carried folds, 0 aged). Such a row is
folded into the unit that is the same lead (condo_units.match_units: the owner, the unit's situs
breaking a tie, only from a source the fresh row shares) and carries its enrichment; a row with no
such unit ages as any other. stats['folded_prior_keys'] lists [dedupe_key, source] of the rows
folded under another key, which main.run()'s GRANDFATHER snapshot must not restore
(drop_folded_prior). FULLRUN_PERSIST_CONDO_UNITS=0 turns it off. A prior row folded into its own
re-scrape by its restored short parcel id (_restored_parcel_key: Catawba's 5-digit tax accounts,
Guilford and Pitt ptscloud) is listed there too, as [restored_key, source, 'restored']: its own key
is the county roll's URL, so the snapshot copy is matched by the account (_restored_key_of).

WHAT THIS DOES NOT FIX: the return value is still a full ``list[Listing]`` of the
merged board, because main.run() runs it through ~2,400 more lines of enrichment/
filtering before its own write_artifact() call -- peak memory for THAT part is
still proportional to the final kept-row count, the same way load_board()'s
always was. This rewrite removes the EXTRA multiplicative cost stacked on top of
that one, it does not make holding the final merged board's worth of Listing
objects free. BOARD_PRIOR_MERGE_MAX_SOURCE_MB (web_artifact.py) is this
function's own, separately measured ceiling for that remaining cost;
BOARD_PRIOR_MERGE_ALLOW_LARGE=1 overrides it for one supervised run.

Reuses the existing ``dedupe()``'s signature machinery (not a parallel
reimplementation of it -- see _append_row_sigs()/_append_dict_sigs() in
web_artifact.py, which this module imports directly) and the existing
``pulled_sale`` aging field — no parallel mechanism is invented.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Optional

import structlog

from . import block_binding, condo_units, parcel_alias, tax_binding
from .enrichment_pulled_sales import PULLED_RETENTION_WEEKS
from .models import Listing
from .row_keys import share_row
from .web_artifact import (
    BoardLoadDropError,
    _append_dict_sigs,
    _append_row_sigs,
    _board_file_present,
    _iter_board_records,
    _raise_if_board_too_large_to_prior_merge,
    load_board,  # noqa: F401 -- unused here since the 2026-10-04 streaming rewrite
    # (this module no longer calls it), but re-exported: scripts/enrich_bankruptcy.py
    # does `from foreclosure_scraper.board_persist import load_board` and must keep
    # working. Removing this import silently breaks that script's import line.
)
from .dedupe import _house_no_of, different_valid_parcels as _different_valid_parcels_id
from .dedupe import different_source_parcels as _different_source_parcels_id
from .dedupe import identity as _identity
from .dedupe import url_key_conflict
from .dedupe import source_parcel as _source_parcel
from .models import _normalize_parcel
from .placeholder_twins import MAX_GROUP_ROWS, fold, real_house_no, sources_of, twin_pair_ok
from .placeholder_twins import fallback_point_parcel, parcel_key, resolver_parcel
from .validation import _PARCEL_BAD_PATTERNS

log = structlog.get_logger()


# A prior-only lead whose foreclosure sale is this many days past is treated as
# terminal (the auction happened, the NC 10-day upset-bid window has closed) and
# dropped so the board doesn't accumulate dead post-sale rows.
TERMINAL_SALE_GRACE_DAYS = int(
    os.environ.get("FULLRUN_PERSIST_TERMINAL_GRACE_DAYS", "365")
)

# A malformed prior row this function cannot even validate into a Listing (when it
# survives aging, or is part of a matched pair) is DROPPED, same as load_board()'s own
# drop-rate discipline -- counted, logged, and only tolerated up to this fraction of the
# rows actually streamed before merge_prior_board refuses outright (never silently
# publishes a board that quietly lost more than this). Deliberately the SAME default as
# BOARD_LOAD_MAX_DROP_RATE (0.1%): this is the identical failure mode (a row load_board()
# itself would also have dropped), just detected at a different point in a different
# streaming pass.
PRIOR_MERGE_MAX_DROP_RATE = float(
    os.environ.get("BOARD_LOAD_MAX_DROP_RATE", "0.001")
)


#: Sources whose rows are recorded FILINGS fed by an incremental hand-off (only new filings arrive each
#: cycle): a prior row that is absent from a run is not "pulled", so these never age toward the miss limit.
#: 2026-10-14 (date-coverage audit pass2, item #5): added the ROD/NOD pre-foreclosure recording-sweep
#: family -- a Notice of Default / Notice of Sale / Substitution-of-Trustee / Lis Pendens recording
#: carries no case-status field of any kind (the ROD index records what was FILED, never what happened
#: to the case afterward), so the liensnc model ("a recorded filing is history, not a listing that can
#: be 'pulled'") is the only fix shape available -- same reasoning, just held longer rather than tracked
#: true open/closed. Checked via the SAME any-dotted-part match liensnc already relies on (the source
#: string is split on "." and any element matching a frozenset member exempts the row), so each entry
#: below is the scraper's own distinguishing slug component, not a full dotted path. Two of these
#: (nc_rod_logan's "foreclosure_deed" lane, wnc_rod_foreclosure_starts's "trustees_deed" lane) record a
#: COMPLETED sale and are still correctly aged out: _is_terminal_dict() runs unconditionally before this
#: check, and 2026-10-14 also gave both lanes a real sale_date (they had none before -- see those two
#: files' own history) so that unconditional terminal rule still fires on them after
#: TERMINAL_SALE_GRACE_DAYS, exemption or not.
AGE_EXEMPT_SOURCES = frozenset({
    "liensnc",
    "nc_rod_substitute_trustee",
    "wnc_rod_foreclosure_starts",
    "nc_rod_captcha",
    "nc_rod_logan",
    "sc_rod_acclaim",
    "sc_rod_cott",
    "sc_rod_walled",
    "cherokee_rod",      # currently dormant: counties_sc.cherokee_rod.fetch() returns [] (no-op today)
    "nod_discovery",      # see counties_generic/nod_discovery.py's 2026-10-14 fabricated-sale_date fix
    # 2026-10-15 (date-coverage audit pass3): same ROD/NOD reasoning -- each of the below is a
    # RECORDED/FILED permanent fact with no case-status field to branch on, discovered only through a
    # rolling day-window that was never meant to be re-checked for "is this still true" (it isn't,
    # a cash-buyer deed or a recorded lis-pendens notice doesn't un-happen). Confirmed via this same
    # any-dotted-part grep: none of these 7 slug components existed anywhere in this file before.
    "cash_buyer_deeds",        # national.cash_buyer_deeds -- NC ROD cash-buyer deed identification,
                               # LOOKBACK_DAYS=30, same 10-county vendor machinery (aumentum/cchs/cott/
                               # logan) as the already-exempted ROD/NOD family above; sale_date is the
                               # real recorded_date (not fabricated), so the terminal-grace rule still
                               # fires correctly once this source is also exempted.
    "anderson_acpass_deeds",   # counties_sc.anderson_acpass_deeds -- Anderson SC ROD deed sweep,
                               # same recorded-filing shape; already in main.DATELESS_OK_SOURCES.
    "nc_rowan_cott",           # counties_nc.nc_rowan_cott -- Rowan NC deed-index sweep (Cott eSearch);
                               # also newly added to main.DATELESS_OK_SOURCES this same pass (its
                               # Listing() never set sale_date at all, so _active_only() was dropping
                               # every row before this source could even reach the board).
    "horry_probate",           # counties_sc.horry_probate -- Horry SC probate filings, pure 365-day
                               # filed-date cutoff with no open/closed status field read anywhere
                               # despite the scraper's own search API exposing one (see docstring);
                               # an estate stays open far longer than 365 days.
    "nc_heir_notices",         # public_notices.nc_heir_notices -- NC quiet-title/heir-naming court
                               # notices (real case numbers), WINDOW_DAYS=180, no status field exists
                               # to check; already in main.DATELESS_OK_SOURCES.
    "publicnoticesc_estates",  # public_notices.publicnoticesc_estates -- SC statutory estate-opening
                               # (Notice to Creditors) previews, 60-day default window; SC estates stay
                               # open for months (creditor-claim + administration), and the real
                               # disposition page is CAPTCHA-walled so no status-aware hold is possible;
                               # already in main.DATELESS_OK_SOURCES.
    "nc_unclaimed",            # national.nc_unclaimed -- NC unclaimed-property per-surname search;
                               # also newly added to main.DATELESS_OK_SOURCES this same pass (same
                               # never-set-sale_date gap as nc_rowan_cott above). No status field
                               # exists to check (the search only ever returns currently-unclaimed
                               # rows), matching the liensnc model exactly.
    "nc_cchs_deeds",           # counties_nc.nc_cchs_deeds -- same ROD/NOD recorded-deed shape, but
                               # currently dormant the same way cherokee_rod above is: this file's own
                               # 2026-10-13 docstring documents a guessed/404 search URL plus a
                               # genuine Cloudflare wall and backend 524 timeouts across all 6
                               # counties, so it returns 0 rows today regardless of this entry.
                               # Exempted preemptively so the retention gap isn't silently
                               # reintroduced whenever its separate fetch bug gets fixed.
    "gannett_obituaries",      # public_notices.gannett_obituaries -- pre-probate heir leads read
                               # off a rolling obituary page, same shape as nc_heir_notices/
                               # publicnoticesc_estates just above: no status field exists (a
                               # death notice doesn't un-happen, and the underlying probate stays
                               # open for months after the obituary itself rotates off the host's
                               # page). 2026-10-17 gap-sweep wave 6, source-county-refreshed: 81 of
                               # 258 live rows had missed 2+ consecutive runs with no fetch problem
                               # at all -- just this source missing from the list its siblings
                               # were already on.
    "funeral_home_rss",        # public_notices.funeral_home_rss -- same pre-probate-from-obituary
                               # shape as gannett_obituaries directly above, read off funeral homes'
                               # own RSS feeds instead of a Gannett page; 170 of 172 live rows (99%)
                               # had missed 2+ consecutive runs, the most severe single cell in the
                               # same wave6 finding -- an RSS feed rotates obituaries off even faster
                               # than a web page, so this source was closest to actually losing real
                               # leads to the 4-miss drop in PULLED_RETENTION_WEEKS.
})

#: Court lanes searched by a FILED-DATE WINDOW (owner decision 2026-10-09): the window limits how far
#: back each run searches, not how long a known open case stays. A prior row of these sources in these
#: counties is held (no miss counted, no presumed-withdrawn tag) while open_case_hold() says the case is
#: open: not disposed (a foreclosure disposed by judgment stays for the foreclosure_judgment_entered
#: window, CHARLESTON_PI_JUDGMENT_DAYS, the scraper's own rule), not dismissed, withdrawn or satisfied,
#: not a non-lead 'other' lane, and with activity (filed / last docket event / first seen) within
#: OPEN_CASE_MAX_IDLE_DAYS. Anything else ages as before. The 10/7 Charleston pass moved to a 60-day
#: window; without this the 1,549 Charleston rows of the 10/7 hand-off were tagged presumed withdrawn on
#: the next run and dropped after the miss limit (audit 2026-10-09 additions_verify).
OPEN_CASE_SOURCES = frozenset({"national.sc_public_index", "national.sc_public_index.judgment_lien"})
OPEN_CASE_COUNTIES = frozenset({("SC", "charleston")})
OPEN_CASE_MAX_IDLE_DAYS = int(os.environ.get("OPEN_CASE_MAX_IDLE_DAYS", "365"))
_OPEN_CASE_CLOSED_RE = re.compile(r"dismiss|withdr|discontinu|satisf", re.I)


def _case_day(v: Any) -> Optional[datetime]:
    s = str(v or "").strip()
    for fmt, n in (("%m/%d/%Y", 10), ("%Y-%m-%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def open_case_hold(rec: dict, now: datetime) -> bool:
    """Whether a prior-only row is a still-open case of a window-searched court lane (see
    OPEN_CASE_SOURCES). Pure: reads the row dict only."""
    if str(rec.get("source") or "") not in OPEN_CASE_SOURCES:
        return False
    cty = (str(rec.get("state") or "").upper(),
           str(rec.get("county") or "").replace(" County", "").strip().lower())
    if cty not in OPEN_CASE_COUNTIES:
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    spi = raw.get("sc_public_index") if isinstance(raw.get("sc_public_index"), dict) else {}
    if str(spi.get("lane") or "").strip() == "other":
        return False
    if _OPEN_CASE_CLOSED_RE.search(str(spi.get("status") or "")):
        return False
    now = _naive(now) or now
    disposed = _case_day(spi.get("date_disposed"))
    if disposed is not None or str(spi.get("date_disposed") or "").strip():
        if raw.get("foreclosure_judgment_entered") is True and disposed is not None:
            days = int(os.environ.get("CHARLESTON_PI_JUDGMENT_DAYS", "274"))
            return (now - disposed).days <= days
        return False
    seen = [d for d in (_case_day(spi.get("date_filed")), _case_day(raw.get("docket_last_event_date")))
            if d is not None]
    if not seen:           # no case date on the row: how long the board has known it stands in
        first = _case_day(str(rec.get("first_seen") or "")[:10])
        seen = [first] if first is not None else []
    if not seen:
        return True
    return (now - max(seen)).days <= OPEN_CASE_MAX_IDLE_DAYS


#: CourtListener family (owner decision 2026-10-14, date-coverage audit pass2 item #2): a federal
#: bankruptcy/civil/adversary docket is a case this scraper only re-discovers through a 90-day FILED-
#: date window (courtlistener_bankruptcy.LOOKBACK_DAYS and its siblings) -- once a case's filed_date
#: ages past that window it is never re-queried. CourtListener itself reports the court's own
#: date_terminated INLINE on every hit, null while the case stays open: the cleanest ongoing-case
#: signal in this codebase, needing no vocabulary regex the way Charleston's did. A prior row of these
#: three sources is held open (no miss counted) exactly while its own raw block's date_terminated is
#: empty; once the court records a termination date the row is no longer exempt and ages/drops like any
#: other prior-only row -- a Chapter 13 plan that quietly runs 3-5 years with no new filing stays on the
#: board the whole time, but a case the court actually closes still leaves on schedule.
COURTLISTENER_OPEN_SOURCES = frozenset({
    "national.courtlistener_bankruptcy",
    "national.courtlistener_civil",
    "national.courtlistener_adversary",
})
#: Each source's own raw block name -- the three scrapers do NOT share one raw key.
_COURTLISTENER_RAW_KEY = {
    "national.courtlistener_bankruptcy": "courtlistener",
    "national.courtlistener_civil": "courtlistener_civil",
    "national.courtlistener_adversary": "courtlistener_adversary",
}


def courtlistener_open_hold(rec: dict) -> bool:
    """Whether a prior-only CourtListener row (COURTLISTENER_OPEN_SOURCES) is a still-open federal
    case. Pure: reads the row dict only."""
    key = _COURTLISTENER_RAW_KEY.get(str(rec.get("source") or ""))
    if key is None:
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    block = raw.get(key) if isinstance(raw.get(key), dict) else {}
    return not str(block.get("date_terminated") or "").strip()


#: NC eCourts judgment/lien family (pass2 audit item #1): counties_nc.nc_ecourts_lis_pendens (lis
#: pendens / claim-of-lien / tax-lien causes) and its judgment_lien sub-slug (docketed money judgments,
#: NCGS 1-234) only re-discover a hit through a 90-day ORDERED-date window
#: (nc_ecourts_lis_pendens.LOOKBACK_DAYS) -- a lis pendens or judgment lien whose orderedDate ages past
#: that window is never re-queried. _hit_to_listing already reads civilJudgmentStatus to filter dead
#: (Canceled/Satisfied/Dismissed/Vacated/Withdrawn/Expired/Released) hits OUT at emission time, so a
#: published row's own last-known status is the best signal this source has. Held open (no miss
#: counted) while that status isn't one of those closed words and the judgment's orderedDate (or,
#: lacking that, first_seen) is within OPEN_CASE_MAX_IDLE_DAYS.
NC_ECOURTS_OPEN_SOURCES = frozenset({
    "counties_nc.nc_ecourts_lis_pendens",
    "counties_nc.nc_ecourts_lis_pendens.judgment_lien",
    # 2026-10-15 (date-coverage audit pass3): counties_nc.nc_ecourts_divorce is the exact same shape
    # as its sibling above -- same vendor/API, JUDGMENT_LOOKBACK_DAYS=120 on orderedDate, sale_date
    # always None, and it already writes raw['nc_ecourts']['civilJudgmentStatus'] /
    # raw['nc_ecourts']['orderedDate'] (confirmed by reading the file: same raw block name and field
    # names this function already reads) -- it was simply never added to this frozenset when it was
    # built for the lis-pendens sibling.
    "counties_nc.nc_ecourts_divorce",
})
_NC_ECOURTS_CLOSED_RE = re.compile(r"cancel|satisf|dismiss|vacat|withdraw|expir|releas", re.I)


def nc_ecourts_open_hold(rec: dict, now: datetime) -> bool:
    """Whether a prior-only NC eCourts row (NC_ECOURTS_OPEN_SOURCES) is a still-open judgment/lien."""
    if str(rec.get("source") or "") not in NC_ECOURTS_OPEN_SOURCES:
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    block = raw.get("nc_ecourts") if isinstance(raw.get("nc_ecourts"), dict) else {}
    if _NC_ECOURTS_CLOSED_RE.search(str(block.get("civilJudgmentStatus") or "")):
        return False
    now = _naive(now) or now
    filed = _case_day(block.get("orderedDate"))
    if filed is None:
        filed = _case_day(str(rec.get("first_seen") or "")[:10])
    if filed is None:
        return True
    return (now - filed).days <= OPEN_CASE_MAX_IDLE_DAYS


#: SC Upstate Public Index siblings of the protected Charleston reference (pass2 audit items #3/#4):
#: counties_sc.sc_public_index_lis_pendens (CP Foreclosure-420 only, raw key sc_public_index, no
#: disposition_date captured) and counties_sc.sc_public_index (CP + GS sweep of the same 7 counties,
#: raw key 'court', captures disposition_date). Both window-search by filed date (LOOKBACK_DAYS 60 /
#: 45) with no case-number re-check once a row ages out of it, so a case still working through
#: Spartanburg/Anderson/Pickens/Oconee/Cherokee/Union/Laurens Common Pleas silently aged out exactly
#: like the Charleston rows OPEN_CASE_SOURCES was built to stop.
SC_UPSTATE_OPEN_SOURCES = frozenset({
    "counties_sc.sc_public_index_lis_pendens",
    "counties_sc.sc_public_index",
})
SC_UPSTATE_OPEN_COUNTIES = frozenset({
    ("SC", "spartanburg"), ("SC", "anderson"), ("SC", "pickens"), ("SC", "oconee"),
    ("SC", "cherokee"), ("SC", "union"), ("SC", "laurens"),
})
#: (raw block key, filed-date key) per source -- the two files key their raw block and filed date
#: differently. sc_public_index_lis_pendens.py's own raw key used to be 'filed_date' (reversed word
#: order from every other source's 'date_filed'); renamed alongside this fix (2026-10-14).
_SC_UPSTATE_RAW = {
    "counties_sc.sc_public_index_lis_pendens": ("sc_public_index", "date_filed"),
    "counties_sc.sc_public_index": ("court", "filed_date"),
}


def sc_upstate_open_hold(rec: dict, now: datetime) -> bool:
    """Whether a prior-only SC Upstate Public Index row (SC_UPSTATE_OPEN_SOURCES) is a still-open
    case."""
    src = str(rec.get("source") or "")
    spec = _SC_UPSTATE_RAW.get(src)
    if spec is None:
        return False
    cty = (str(rec.get("state") or "").upper(),
           str(rec.get("county") or "").replace(" County", "").strip().lower())
    if cty not in SC_UPSTATE_OPEN_COUNTIES:
        return False
    block_key, filed_key = spec
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    block = raw.get(block_key) if isinstance(raw.get(block_key), dict) else {}
    if _OPEN_CASE_CLOSED_RE.search(str(block.get("status") or "")):
        return False
    if _case_day(block.get("disposition_date")) is not None:
        return False
    now = _naive(now) or now
    filed = _case_day(block.get(filed_key))
    if filed is None:
        filed = _case_day(str(rec.get("first_seen") or "")[:10])
    if filed is None:
        return True
    return (now - filed).days <= OPEN_CASE_MAX_IDLE_DAYS


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    """Drop tzinfo so prior-board (often tz-aware ISO) dates compare against a
    naive utcnow() without raising."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.replace(tzinfo=None)
    return dt


def _parse_iso_dt(v) -> Optional[datetime]:
    """Parse an ISO-8601 datetime STRING straight off a streamed board row dict,
    without validating the whole row into a Listing just to read one field. Mirrors
    ``_naive()``'s tz-stripping so a dict-sourced comparison behaves identically to
    the Listing-sourced one _is_terminal() used to do. Anything that isn't a clean
    ISO string (None, a non-string, a value this can't parse) returns None -- same
    "a row too malformed to key is simply unmatched" tolerance
    _append_dict_sigs()/patch_existing_rows() already apply elsewhere in this
    codebase, rather than raising mid-stream over one bad date field."""
    if not isinstance(v, str) or not v:
        return None
    s = v[:-1] + "+00:00" if v.endswith("Z") else v
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return _naive(dt)


def _is_terminal(li: Listing, now: datetime) -> bool:
    """A prior-only lead that is no longer actionable and should be dropped
    outright (not aged): a confirmed sale, or a sale date past the upset-bid
    window."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    if raw.get("sold_confirmed"):
        return True
    if raw.get("court_sale_status") == "confirmed":
        return True
    dl = _naive(li.upset_bid_deadline)
    if dl is not None and dl < now:
        return True
    sd = _naive(li.sale_date)
    if sd is not None and sd < now - timedelta(days=TERMINAL_SALE_GRACE_DAYS):
        return True
    return False


def _is_terminal_dict(rec: dict, now: datetime) -> bool:
    """Same check as ``_is_terminal()``, read directly off a streamed board row
    dict -- used for the prior-only majority this function never validates into a
    Listing unless it survives this check. Kept as a SEPARATE function (not a
    dict-wrapping shim around _is_terminal()) because Listing.model_construct()
    would not parse these ISO date strings into real datetimes (model_construct
    skips validation by design), so a shim would silently compare strings to a
    datetime and always come out False -- see _parse_iso_dt()'s docstring."""
    raw = rec.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("sold_confirmed"):
        return True
    if raw.get("court_sale_status") == "confirmed":
        return True
    dl = _parse_iso_dt(rec.get("upset_bid_deadline"))
    if dl is not None and dl < now:
        return True
    sd = _parse_iso_dt(rec.get("sale_date"))
    if sd is not None and sd < now - timedelta(days=TERMINAL_SALE_GRACE_DAYS):
        return True
    return False


def _addr_key(v) -> str:
    return "".join(ch for ch in str(v or "").upper() if ch.isalnum())


def keep_mailing_off_address(fresh: Listing, prior: Listing, merged: Listing) -> bool:
    """Undo Listing.merge()'s backfill of the PROPERTY address from a prior row when what it
    backfilled is the owner's MAILING address. True when anything was undone.

    merge() fills every field the fresh row left empty from the prior copy. Sources that used
    to publish the owner's mailing address as the property (counties_nc.transylvania_
    delinquent_tax, counties_nc.buncombe_elderly, the Buncombe unpaid-bill layers before
    2026-09-29; docs/HANDOFF.md item 69) now leave street/city/ZIP empty when the parcel's
    situs is unknown and keep the mailing block in raw['owner_mailing']. Without this, the
    first full run after the fix re-inherited the very mailing address from the prior board,
    because this merge runs before any enricher could resolve the situs.

    Only a field the FRESH row left empty is touched, only when the backfilled value is part
    of the fresh row's own owner-mailing text, and never when the prior street came from the
    county's own situs by parcel id (raw['situs_address_source'] 'parcel_cache:*')."""
    om = fresh.raw.get("owner_mailing") if isinstance(fresh.raw, dict) else None
    mailing = om.get("mailing") if isinstance(om, dict) else (om if isinstance(om, str) else None)
    key = _addr_key(mailing)
    if not key:
        return False
    praw = prior.raw if isinstance(prior.raw, dict) else {}
    if str(praw.get("situs_address_source") or "").startswith("parcel_cache:"):
        return False
    undone = False
    for f in ("street_address", "city", "zip_code"):
        if getattr(fresh, f, None) in (None, "") and getattr(merged, f, None):
            v = _addr_key(getattr(merged, f))
            if len(v) >= 4 and v in key:
                setattr(merged, f, None)
                undone = True
    if undone and isinstance(merged.raw, dict):
        merged.raw["mailing_address_not_inherited"] = True
    return undone


def _provably_different_dict(rec: dict, li: Listing) -> bool:
    """dedupe.py's house-number guard (_provably_different_property), applied
    between a streamed prior-row DICT and a candidate fresh Listing, without
    constructing a Listing for the prior side just to read one field. Same
    narrow rule: a DIFFERENT house number on BOTH sides is a different house,
    essentially always -- see dedupe._provably_different_property's own
    docstring for the real merge bugs this caught (parcel ids shared across two
    different street numbers)."""
    ha = _house_no_of(rec.get("street_address"))
    hb = _house_no_of(li.street_address)
    return bool(ha and hb and ha != hb)


def _different_valid_parcels(rec: dict, li: Listing) -> bool:
    """dedupe()'s parcel rules (dedupe.identity_conflict) between a streamed prior row and a fresh
    candidate: two different VALID parcels (placeholder_twins.parcel_key, not attached by a
    resolver) are two properties, whatever address signature they share; so are two different
    parcel ids published by ONE source in one county, however short (2026-10-06, 3: dedupe.
    different_source_parcels). Without the first a prior row could fold into a DIFFERENT parcel's
    fresh row through an address signature ('115 SOUTHPORT RD' is two parcels, so is '0 SOUTHPORT
    RD' on a board that kept the sentinel), carrying its enrichment onto the wrong lead, and, when
    its own parcel was not re-scraped, vanishing instead of aging. Without the second a prior row
    whose short id validation nulled (Rutherford's 6-digit account, Madison's 6-digit bill) folded
    into the fresh row of ANOTHER short id on the same address: the prior side carried no parcel,
    the fresh side (not yet validated at merge time) carries its own. Only these two rules are
    applied here: the house-number guard above stays as it was (the placeholder-twin fallback below
    depends on it), and an unnumbered prior row may still match its own re-scraped record."""
    return _prior_conflict(_prior_identity(rec), _identity(li))


def _prior_conflict(a, b) -> bool:
    """The parcel half of dedupe.identity_conflict for a prior row's identity `a` and a fresh row's
    `b`: two different valid parcels, or two different parcel ids of one source in one county."""
    return bool(_different_valid_parcels_id(a, b) or _different_source_parcels_id(a, b))


def _prior_identity(rec: dict):
    """dedupe.identity() of a streamed prior row, plus the id its source published that validation
    nulled as too short (raw['parcel_id_nulled'], or the source's own raw block for a row published
    before that field): a published row carries parcel None for it, but the source still gave the
    row that id, and the re-scrape carries it again (_restored_parcel_key's reasoning)."""
    a = _identity(rec)
    pid = _nulled_parcel_id(rec)
    if pid:
        a = a._replace(sp=a.sp | _source_parcel(rec.get("state"), rec.get("county"), pid,
                                                rec.get("raw"), rec.get("source")))
    return a


#: Where a source keeps, in its own raw block, the id it wrote as parcel_id: (block, key). Read
#: only for a published row that predates raw['parcel_id_nulled'] (validation.py, 2026-10-06).
#: Each entry is the scraper's own assignment, checked in its code: parcel_id=ident with
#: county_id=ident (nc_county_pdf_delinquent_tax), parcel_id=parcel with "parcel": parcel
#: (rutherford_tax, nc_ptscloud_delinquent_tax), parcel_id=PARCELID or PIN with "PARCELID"
#: (lincoln_vacant; a PIN is 10 digits and never nulled).
_SOURCE_PARCEL_FIELDS = {
    "counties_nc.nc_county_pdf_delinquent_tax": ("nc_county_pdf_delinquent_tax", "county_id"),
    "counties_nc.rutherford_tax": ("rutherford_tax", "parcel"),
    "counties_nc.nc_ptscloud_delinquent_tax": ("nc_ptscloud_delinquent_tax", "parcel"),
    "counties_nc.lincoln_vacant": ("lincoln_vacant", "PARCELID"),
    # parcel_id=parcel with raw['rutherford_wildfire']['parcel'] (audit 2026-10-09; parcel_alias)
    "counties_nc.rutherford_wildfire_tax": ("rutherford_wildfire", "parcel"),
}


def _nulled_parcel_id(rec: dict) -> str | None:
    """The parcel id a published prior row's SOURCE gave it before validation nulled it as too short
    (raw['parcel_id_nulled'], else the source's own raw block, _SOURCE_PARCEL_FIELDS), stripped; None
    when the row carries a parcel id or none was nulled."""
    if rec.get("parcel_id"):
        return None
    raw = rec.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    pid = None
    nulled = raw.get("parcel_id_nulled")
    if isinstance(nulled, dict) and nulled.get("reason") == "too_short":
        pid = nulled.get("value")
    if not pid:
        spec = _SOURCE_PARCEL_FIELDS.get(rec.get("source") or "")
        blk = raw.get(spec[0]) if spec else None
        if isinstance(blk, dict):
            pid = blk.get(spec[1])
    return str(pid or "").strip() or None


def _restored_parcel_key(rec: dict) -> str | None:
    """The dedupe_key() a published prior row had BEFORE validation nulled its short parcel id,
    i.e. the key this run's re-scrape of it carries (fresh rows are not validated until after
    the merge). None when the row has a parcel id or none was nulled.

    Why (2026-10-06). validation._validate_parcel_id() nulls a parcel id under 7 characters, so
    Catawba's tax-account rows publish with parcel None and dedupe_key 'url:<the county PDF>'
    while the next scrape keys them 'parcel:NC:catawba:65771'. No signature matched, every one
    was aged, and dedupe2 then fused the live row into its own aged copy (3,737 of the 6,414
    wrongly "presumed withdrawn" rows of the 10/5 run). With dedupe()'s identity rule (240b8de9)
    dedupe2 no longer fuses two unnumbered rows on a synthesized address, so the same miss would
    leave the live row AND an aged copy on the board, one more copy every run."""
    pid = _nulled_parcel_id(rec)
    if not pid:
        return None
    norm = _normalize_parcel(pid)
    # Too weak to identify one row: '0', '00', '123' and the like key many rows of a county.
    if len(norm) < 4 or len(set(norm)) == 1 or any(p.match(pid) for p in _PARCEL_BAD_PATTERNS):
        return None
    try:
        sigs = _append_dict_sigs({**rec, "parcel_id": pid})
    except Exception:  # noqa: BLE001 - an unkeyable row simply gets no restored key
        return None
    key = next((s[1] for s in sigs if s[0] == "k"), None)
    return key if isinstance(key, str) and key.startswith("parcel:") else None


def _alias_fold_entry(rec: dict) -> list[str] | None:
    """The drop_folded_prior() entry for a prior row matched under a parcel alias, computed from
    the row AS PUBLISHED: its own dedupe key when it carried a parcel id, else (a nulled short id,
    whose own key is the roll's shared URL) the restored-key entry."""
    src = str(rec.get("source") or "")
    if rec.get("parcel_id"):
        try:
            key = next((s[1] for s in _append_dict_sigs(rec) if s[0] == "k"), None)
        except Exception:  # noqa: BLE001
            key = None
        return [key, src] if key else None
    rk = _restored_parcel_key(rec)
    return [rk, src, "restored"] if rk else None


def _shares_source(rec: dict, li: Listing) -> bool:
    raw = rec.get("raw")
    return bool(sources_of(rec.get("source"), raw) & sources_of(li.source, li.raw))


def _placeholder_twin_index(rec: dict, rec_sigs, fresh_sig_index: dict,
                            fresh_deduped: list[Listing]) -> int | None:
    """The fresh row a prior row is a placeholder twin of (placeholder_twins.py), or None.

    Only reached when the strict match failed, i.e. when the house-number guard refused every
    candidate. Reached through the parcel branch of dedupe_key() only, and only when exactly ONE
    fresh row carries that key: a parcel the fresh scrape itself lists more than once (units of
    one building, a master-tract PIN) never gets the relaxed rule."""
    k = next((s for s in rec_sigs if s[0] == "k" and str(s[1]).startswith("parcel:")), None)
    if k is None:
        return None
    cands = fresh_sig_index.get(k)
    if not cands or len(cands) != 1:
        return None
    i = cands[0]
    return i if twin_pair_ok(rec, fresh_deduped[i]) else None


def _restored_key_of(li: Listing) -> str | None:
    """_restored_parcel_key() of a Listing (a GRANDFATHER snapshot row): the key its short parcel
    id gave it before validation nulled it. None for a row that carries a parcel id."""
    if li.parcel_id:
        return None
    return _restored_parcel_key({
        "parcel_id": None, "source": li.source, "raw": li.raw, "state": li.state,
        "county": li.county, "street_address": li.street_address, "zip_code": li.zip_code,
        "case_number": li.case_number, "source_url": li.source_url,
        "listing_type": li.listing_type})


def drop_folded_prior(rows: list[Listing], stats: dict) -> list[Listing]:
    """`rows` without the prior rows merge_prior_board folded into a row of ANOTHER key
    (stats['folded_prior_keys']). main.run()'s GRANDFATHER snapshot restores every prior row whose
    key the final board lacks; such a row is on the board already, under the fresh row's key, so
    restoring it would publish it a second time. Two shapes of entry:

      [dedupe_key, source]               the prior row's OWN key: the condominium bare-pin rows of
                                         condo_units.py, folded into their unit's row;
      [restored_key, source, 'restored'] a prior row validation stripped of its short parcel id,
                                         folded into its own re-scrape (_restored_parcel_key). Its
                                         own key is the county roll's URL, shared by every row of
                                         that roll (3,659 Catawba tax rows on the 10/5 board), so
                                         the key that names the lead is the account's, rebuilt
                                         from the snapshot row the same way (_restored_key_of)."""
    folded: set[tuple[str, str]] = set()
    restored: set[tuple[str, str]] = set()
    for entry in stats.get("folded_prior_keys") or ():
        (restored if len(entry) > 2 and entry[2] == "restored" else folded).add(
            (str(entry[0]), str(entry[1])))
    if not folded and not restored:
        return rows
    restored_sources = {s for _, s in restored}
    out = []
    for li in rows:
        src = str(li.source or "")
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001 - an unkeyable row is not one of them
            key = None
        if (key, src) in folded:
            continue
        if src in restored_sources and not li.parcel_id:
            rk = _restored_key_of(li)
            if rk and (rk, src) in restored:
                continue
        out.append(li)
    return out


def _keep_fresh_tax(fresh: Listing, merged: Listing, stats: dict) -> None:
    """Listing.merge() lets the PRIOR row's raw leaves win, so a prior copy of ANOTHER parcel's
    county tax block (docs/HANDOFF.md, the 2026-10-08 tax-binding finding: one New Hanover roll
    entry on 1,198 rows) overwrote this run's own scraped block every run. Put the fresh block back
    where the merged one names a different parcel or county (tax_binding.keep_fresh_tax_blocks)."""
    try:
        n = tax_binding.keep_fresh_tax_blocks(fresh, merged)
    except Exception:  # noqa: BLE001 - a merge is never lost to this check
        return
    if n:
        stats["tax_block_fresh_kept"] = stats.get("tax_block_fresh_kept", 0) + n


def _keep_fresh_blocks(fresh: Listing, merged: Listing, stats: dict) -> None:
    """Listing.merge() deep-merges raw with the PRIOR row's leaves winning (models._deep_merge_dict),
    so every block the fresh scrape re-read (a new balance, a new status, a moved upset bid, another
    parcel's record that dedupe had fused onto the prior row) lost to last run's copy, leaf by leaf.
    merge_prior_board runs before any enricher, so every raw key the fresh row carries is its
    scraper's own record: put it back (block_binding.keep_fresh_blocks: the fresh leaves win, the
    prior only fills keys the fresh block lacks, and a prior block of a DIFFERENT record is dropped).
    Enrichment the fresh row does not carry (vision, comps, gis) is still carried from the prior."""
    try:
        res = block_binding.keep_fresh_blocks(fresh, merged)
    except Exception:  # noqa: BLE001 - a merge is never lost to this check
        return
    for k, v in res.items():
        if v:
            stats[k] = stats.get(k, 0) + v


def keep_prior_valid_parcel(fresh: Listing, prior: Listing, merged: Listing) -> Optional[str]:
    """Identifier precedence after `merged = fresh.merge(prior)` (audit 2026-10-09 regressions W3).
    Data fields follow the fresh scrape (Listing.merge, keep_fresh_blocks); the parcel id does not
    when the fresh one is weaker than a VALID parcel (placeholder_twins.parcel_key) the prior copy of
    the same row carries:
      'short'     the fresh id is no valid parcel (a county's short account: validation nulls it, and
                  the row lost its PIN; Lincoln nc_county_pdf county ids on the last run);
      'resolver'  the fresh id was attached by a resolver (raw['parcel_from_geo'] /
                  ['parcel_from_address']: PTS Cloud, Burke storm damage, heir parcels re-resolved).
    The prior parcel wins unless it was itself attached at a geocoder fallback point. The fresh short
    id stays the row's in raw['parcel_id_alias'] {short, long} (as parcel_alias keeps it); a
    displaced resolver parcel is recorded in raw['parcel_id_superseded'] (not read as the row's id).
    76 parcel ids and 11 phones were lost this way on the 2026-10-08 run. Returns the case or None."""
    fp, pp = (fresh.parcel_id or "").strip(), (prior.parcel_id or "").strip()
    if not fp or not pp or _normalize_parcel(fp) == _normalize_parcel(pp):
        return None
    st, cty = merged.state or prior.state, merged.county or prior.county
    if parcel_key(st, cty, pp) is None or fallback_point_parcel(prior.raw):
        return None
    fresh_raw = fresh.raw if isinstance(fresh.raw, dict) else {}
    if parcel_key(st, cty, fp) is None:
        case = "short"
    elif resolver_parcel(fresh_raw) and not resolver_parcel(prior.raw):
        case = "resolver"
    else:
        return None
    if not isinstance(merged.raw, dict):
        merged.raw = {}
    merged.parcel_id = pp
    if case == "short":
        merged.raw.setdefault("parcel_id_alias", {"short": fp, "long": pp})
    else:
        merged.raw["parcel_id_superseded"] = {"value": fp, "by": pp, "reason": "resolver_parcel"}
    return case


def _keep_prior_parcel(fresh: Listing, prior: Listing, merged: Listing, stats: dict) -> None:
    try:
        case = keep_prior_valid_parcel(fresh, prior, merged)
    except Exception:  # noqa: BLE001 - a merge is never lost to this check
        return
    if case:
        k = f"prior_parcel_kept_{case}"
        stats[k] = stats.get(k, 0) + 1


def merge_prior_board(
    fresh_deduped: list[Listing],
    docs_dir: Path | str | None = None,
    now: Optional[datetime] = None,
    max_misses: Optional[int] = None,
    on_batch: Optional[Any] = None,
    batch_size: int = 20000,
    ran_ok_sources: Optional[set[str]] = None,
) -> tuple[list[Listing], dict]:
    """Merge the prior published board into this run's fresh (deduped) scrape.

    ``ran_ok_sources`` (run_coverage.py): when given, a prior-only row is aged only if its
    source is in the set. Every other one is kept exactly as published, so a partial run cannot
    mark the board withdrawn. Terminal rows still drop. None ages every source (old behaviour).

    Returns ``(merged_listings, stats)``. On an empty/missing prior board (the
    first-ever run) the fresh set is returned unchanged. Re-raises on a prior-row
    drop rate over PRIOR_MERGE_MAX_DROP_RATE (BoardLoadDropError) or a board over
    BOARD_PRIOR_MERGE_MAX_SOURCE_MB (BoardLoadTooLarge) -- the caller must treat
    merge_prior_board as a critical phase either way: falling back to fresh-only
    silently drops the vast majority of the board.

    ``on_batch`` (2026-12-16, optional, default None -- every existing caller is
    unaffected): a callable(list[Listing]) invoked with up to ``batch_size`` rows
    at a time, as SOON as each row is known to be safe to hand off -- freeing this
    function's own peak memory from having to hold the bulk of ``kept`` resident
    for the whole call, not just changing how the full result is handed back
    (merge_prior_board_streaming() in this module already did the latter; this is
    the first piece of the former). "Safe" means: this row's dedupe_key() could
    never be touched by the post-alias-dedup fold below, a question answered up
    front (see ``risk_keys``, computed right after the alias table is built, from
    ONLY the alias table's own bounded entries -- not from the board). When
    ``on_batch`` is given, those rows are REMOVED from the returned ``kept``
    (the caller already has them); ``kept`` then holds only the rows that had to
    stay resident (the small risk_keys-flagged subset, the deferred condo/
    placeholder-twin groups, and the final fresh_deduped pass) plus, as always,
    the matched-and-folded fresh rows. The merge logic itself -- what gets kept,
    aged, matched or dropped, and every existing stat -- is completely unchanged
    either way; only where a safe row physically lives differs.
    """
    if now is None:
        now = datetime.utcnow()
    if max_misses is None:
        max_misses = int(
            os.environ.get("FULLRUN_PERSIST_MAX_MISSES", str(PULLED_RETENTION_WEEKS))
        )
    if docs_dir is None:
        docs_dir = Path(__file__).resolve().parent.parent.parent / "docs"
    docs = Path(docs_dir)

    stats: dict = {
        "fresh_count": len(fresh_deduped),
        "prior_count": 0,
        "merged_count": 0,
        "matched": 0,
        "fresh_only": 0,
        "prior_only_kept": 0,
        "prior_only_kept_age_exempt": 0,
        "prior_only_kept_open_case": 0,
        "prior_only_kept_courtlistener_open": 0,
        "prior_only_kept_nc_ecourts_open": 0,
        "prior_only_kept_sc_upstate_open": 0,
        "aged_out_terminal": 0,
        "aged_out_misses": 0,
        "carried_vision": 0,
        "prior_drop_errors": 0,
        "matched_placeholder_twin": 0,
        "placeholder_twin_ambiguous": 0,
        "refused_different_parcel": 0,
        "matched_restored_parcel": 0,
        "matched_parcel_alias": 0,
        "prior_parcel_aliased": 0,
        "matched_condo_unit": 0,
        "condo_unit_unmatched": 0,
        "reappeared_untagged": 0,
        "prior_only_kept_source_not_run": 0,
    }
    # Placeholder twins (placeholder_twins.py): on by default; FULLRUN_PERSIST_PLACEHOLDER_TWINS=0
    # restores the strict-only matching of the 2026-10-04 rewrite.
    twins_on = os.environ.get("FULLRUN_PERSIST_PLACEHOLDER_TWINS", "1") != "0"
    # Condominium units (condo_units.py): on by default; FULLRUN_PERSIST_CONDO_UNITS=0 leaves a
    # published bare-pin row to the ordinary aging.
    condo_on = os.environ.get("FULLRUN_PERSIST_CONDO_UNITS", "1") != "0"

    listings_path = docs / "listings.json"
    if not _board_file_present(listings_path):
        # No published board yet (first-ever run) — nothing to persist.
        stats["merged_count"] = len(fresh_deduped)
        stats["fresh_only"] = len(fresh_deduped)
        return list(fresh_deduped), stats

    # streaming=True when a real on_batch is given: peak memory no longer scales with the
    # board's own size in that shape (see BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB's comment
    # in web_artifact.py), so it is checked against its own, separately-measured ceiling instead
    # of the on_batch=None full-materialization one.
    _raise_if_board_too_large_to_prior_merge(docs, streaming=on_batch is not None)

    # --- SMALL index built from the fresh scrape ONLY (bounded by len(fresh_deduped),
    # never by the board's size) -- the same signature trick append_new_rows() uses to
    # dedupe its own small candidate set against a streamed board, reused here in the
    # other direction (streamed prior rows checked against a small fresh index). ---
    fresh_sig_index: dict[tuple, list[int]] = {}
    for i, li in enumerate(fresh_deduped):
        for sig in _append_row_sigs(li):
            fresh_sig_index.setdefault(sig, []).append(i)
    fresh_matched = [False] * len(fresh_deduped)
    # This run's own carryover replays (carryover.py), before any prior copy is folded in: the
    # only fresh rows whose raw['carryover'] marker is their own.
    fresh_carryover = {i for i, li in enumerate(fresh_deduped)
                       if isinstance(li.raw, dict) and li.raw.get("carryover")}
    # Fresh rows keyed by a condominium unit's own pinnum, by building: ('buncombe', pin) -> indexes.
    fresh_units: dict[tuple, list[int]] = {}
    if condo_on:
        for i, li in enumerate(fresh_deduped):
            uk = condo_units.unit_pin_key(li.state, li.county, li.parcel_id)
            if uk:
                fresh_units.setdefault(uk, []).append(i)
    # prior rows keyed by that building's bare pin, decided after the stream: building -> [(row dict,
    # refused-by-different-parcel flag)]. Bounded by the buildings the fresh scrape lists units of.
    deferred_condo: dict[tuple, list[tuple[dict, bool]]] = {}
    # [restored key, source, 'restored'] of every prior row folded into its own re-scrape by its
    # restored short parcel id: drop_folded_prior() must not restore its snapshot copy either.
    restored_folds: list[list[str]] = []
    # kept[] indices of a prior-only (aged, unmatched) row whose parcel_id was just rewritten by
    # the alias table above: the ONLY rows eligible for the post-alias-dedup pass near the end of
    # this function. Scoped this narrowly on purpose -- a blanket re-scan of every kept row for a
    # shared dedupe_key() parcel branch would also fold two UNRELATED houses that a county's own
    # data bug gave the same raw parcel_id (exactly what the house-number guard in the match loop
    # above exists to keep apart; see test_shared_parcel_different_house_number_does_not_merge).
    # An alias fold carries the same trust the fresh-match alias path already relies on today
    # (matched_parcel_alias) -- parcel_alias.build() only ever maps a short id to a PIN when the
    # mapping is unambiguous -- so this extends that existing trust boundary to the aged case
    # instead of inventing a new, looser one.
    alias_touched_kept_indices: set[int] = set()

    kept: list[Listing] = []
    prior_total = 0
    streamed_for_drop_rate = 0
    drop_errors: list[str] = []
    # fresh index -> prior row dicts that are placeholder twins of it. Decided after the stream
    # (all of a fresh row's twins must be seen before we know they agree on one house number).
    # Bounded by the prior rows the house-number guard refused on a single-row parcel key.
    deferred: dict[int, list[dict]] = {}
    # One str per distinct raw key across all prior rows (row_keys.py): the stream decodes one row
    # at a time, so without this every kept row holds its own copy of every key.
    key_cache: dict = {}

    # risk_keys: the "parcel:" dedupe_key()s the post-alias-dedup fold below could EVER need to
    # see together (populated once the alias table is built, before the main loop; empty, hence
    # a no-op, when on_batch is None). Any row landing on one of these exact keys MUST stay in
    # `kept` for that fold to see; every other row is provably never a participant in it (the
    # fold only fires on a shared "parcel:" key where at least one side came from an alias
    # rewrite, and risk_keys is exactly the set of keys an alias rewrite can ever produce -- see
    # its construction below, right after alias_table/alias_short are finalized), so it is safe
    # to hand straight to on_batch instead of accumulating in `kept`.
    risk_keys: set[str] = set()
    pending: list[Listing] = []
    flushed_count = 0

    def _flush_pending(force: bool = False) -> None:
        nonlocal flushed_count
        if on_batch is None:
            return
        while len(pending) >= batch_size or (force and pending):
            batch, pending[:] = pending[:batch_size], pending[batch_size:]
            if batch:
                on_batch(batch)
                flushed_count += len(batch)

    def _route(li: Listing) -> None:
        """Every _age() append site calls this instead of `kept.append(li)` directly. Identical
        to a plain append when on_batch is None (risk_keys stays empty, so the `in` check below
        is always False and every row goes to `kept` exactly as before this function existed)."""
        if on_batch is not None:
            try:
                key = li.dedupe_key()
            except Exception:  # noqa: BLE001 - an unkeyable row just can't be a fold risk
                key = None
            if not key or key not in risk_keys:
                pending.append(li)
                _flush_pending()
                return
        kept.append(li)

    def _age(rec: dict) -> None:
        """Prior-only (persisted but not re-scraped this run) => AGE, entirely off the raw
        dict -- no Listing constructed for a row that might still get dropped by this check."""
        nonlocal streamed_for_drop_rate
        if _is_terminal_dict(rec, now):
            stats["aged_out_terminal"] += 1
            return
        raw = rec.get("raw")
        raw = raw if isinstance(raw, dict) else {}
        if any(part in AGE_EXEMPT_SOURCES for part in str(rec.get("source") or "").split(".")):
            # A recorded filing is history, not a listing that can be 'pulled': it is fed by an incremental
            # hand-off (only NEW filings arrive), so absence from a run says nothing about it.
            raw.pop("pulled_sale", None)
            rec["raw"] = raw
            if rec.get("auction_status") == "presumed_withdrawn":
                rec["auction_status"] = None
            try:
                li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                return
            # OUTSIDE the try above (2026-12-16): _route() can call the caller's on_batch,
            # whose failure (e.g. a disk-full write) is not this row's fault and must not be
            # miscounted as a drop -- only Listing.model_validate()'s own errors belong here.
            _route(li)
            stats["prior_only_kept"] += 1
            stats["prior_only_kept_age_exempt"] += 1
            return
        # Which open-case hold applies, if any (first match wins; the sources behind each check
        # never overlap, so this is just resolution order, not a priority rule). See each
        # function's own docstring above for the source/county/status-field it reads.
        open_stat = (
            "prior_only_kept_open_case" if open_case_hold(rec, now) else
            "prior_only_kept_courtlistener_open" if courtlistener_open_hold(rec) else
            "prior_only_kept_nc_ecourts_open" if nc_ecourts_open_hold(rec, now) else
            "prior_only_kept_sc_upstate_open" if sc_upstate_open_hold(rec, now) else
            None
        )
        if open_stat is not None:
            # a known open case the run's filed-date window no longer reaches: held, not aged
            raw.pop("pulled_sale", None)
            rec["raw"] = raw
            if rec.get("auction_status") == "presumed_withdrawn":
                rec["auction_status"] = None
            try:
                li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                return
            # OUTSIDE the try above (2026-12-16): _route() can call the caller's on_batch,
            # whose failure (e.g. a disk-full write) is not this row's fault and must not be
            # miscounted as a drop -- only Listing.model_validate()'s own errors belong here.
            _route(li)
            stats["prior_only_kept"] += 1
            stats[open_stat] += 1
            return
        if ran_ok_sources is not None and str(rec.get("source") or "") not in ran_ok_sources:
            # Its source was not re-read in full this run: absence says nothing. Kept as is.
            streamed_for_drop_rate += 1
            try:
                li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                return
            _route(li)
            stats["prior_only_kept"] += 1
            stats["prior_only_kept_source_not_run"] += 1
            return
        prev_pulled = raw.get("pulled_sale") or {}
        consecutive = prev_pulled.get("consecutive_misses", 0) + 1
        if consecutive > max_misses:
            stats["aged_out_misses"] += 1
            return
        raw["pulled_sale"] = {
            "first_missed_at": prev_pulled.get(
                "first_missed_at", now.isoformat() + "Z"
            ),
            "consecutive_misses": consecutive,
            "presumed_withdrawn": True,
            "last_seen_source": rec.get("source"),
            "last_seen_sale_date": rec.get("sale_date"),
        }
        rec["raw"] = raw
        if not rec.get("auction_status"):
            rec["auction_status"] = "presumed_withdrawn"
        streamed_for_drop_rate += 1
        try:
            li = Listing.model_validate(share_row(rec, key_cache))
        except Exception as exc:  # noqa: BLE001 - same drop tolerance as the matched branch
            drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
            stats["prior_drop_errors"] += 1
            return
        # OUTSIDE the try above (2026-12-16): see the matched branch's identical comment.
        _route(li)
        stats["prior_only_kept"] += 1

    # Parcel-id aliases (parcel_alias.py, 2026-10-07): a prior row published under a county's
    # SHORT id is matched under the PIN the fresh scrape now publishes for the same property (or,
    # when the fresh scrape fell back to the short id, a prior PIN row under that short id).
    alias_table = parcel_alias.build(fresh_deduped)
    alias_short = parcel_alias.fresh_short_keys(fresh_deduped)
    # The table above has no memory across runs: it is rebuilt from scratch every time using
    # ONLY this run's fresh scrape, so one bad alias-source run (e.g. nc_lincoln_bulk.enrich()'s
    # own bulk-roll refresh failing, which happens upstream of this function and this run's
    # fresh_deduped already reflects) leaves nothing to re-seed the short-id->PIN mapping with,
    # and the short-id row it publishes that run can never fold into its existing PIN row again
    # -- a permanent duplicate instead of a one-run gap that heals on the next run (2026-10-17
    # gap-sweep wave 6, phones-lincoln-akpar-duplicate: 203 Lincoln delinquent-tax accounts).
    # Seed it from the board ALREADY ON DISK too: any currently-published ALIAS_SOURCES row
    # that already carries the PIN also still carries its own short id in its raw block, so it
    # is exactly the same shape parcel_alias.build() already knows how to read -- just from the
    # published board's dicts instead of this run's fresh Listings.
    try:
        published_alias_rows = (rec for rec in _iter_board_records(docs)
                                 if isinstance(rec, dict)
                                 and str(rec.get("source") or "") in parcel_alias.ALIAS_SOURCES)
        disk_table = parcel_alias.build(published_alias_rows)
        # Never let a disk-seeded entry compete with THIS run's own reverse case (alias_short):
        # when the fresh scrape itself fell back to a short id this run, canonical_prior()'s
        # 'short' branch is the one correct way to fold a prior PIN row back under it (fresh
        # really has no PIN this run); seeding the SAME short key the other direction ('pin')
        # from an unrelated disk row (e.g. the very short-id prior row this run is trying to
        # heal) would alias that prior row AWAY from the fresh row instead of onto it, splitting
        # one account into two kept rows under two different ids (caught live by
        # test_the_next_scrape_folds_the_pin_row_and_keeps_its_phone).
        if alias_short:
            fresh_fallback_keys = {(s, c, sh) for _src, s, c, sh in alias_short}
            disk_table = {k: v for k, v in disk_table.items() if k not in fresh_fallback_keys}
        alias_table = {**disk_table, **alias_table}
    except Exception:  # noqa: BLE001 - the fresh-scrape table above still works without this
        log.warning("merge_prior_board.alias_reseed_failed", exc_info=True)

    if on_batch is not None and (alias_table or alias_short):
        # Every "parcel:" dedupe_key() an alias rewrite could EVER produce, from alias_table's
        # and alias_short's own entries alone (both already fully built, both bounded by the
        # fresh scrape + a filtered disk scan -- never by the board being streamed below). Built
        # with the exact same normalization Listing.dedupe_key()'s parcel branch uses, so a key
        # computed here is byte-for-byte what that branch would produce for a row that ends up
        # carrying this pin/short id -- reusing _normalize_parcel directly rather than
        # reimplementing it is what makes that guarantee hold.
        for (r_state, r_county, _short), pin in alias_table.items():
            p = _normalize_parcel(pin)
            if p:
                risk_keys.add(f"parcel:{r_state}:{r_county}:{p}")
        for _src, r_state, r_county, short in alias_short:
            p = _normalize_parcel(short)
            if p:
                risk_keys.add(f"parcel:{r_state}:{r_county}:{p}")

    for rec in _iter_board_records(docs):
        prior_total += 1
        match_idx: int | None = None
        rec_sigs = ()
        refused_parcel = False
        refused_url_conflict = False
        alias_fold = None
        if isinstance(rec, dict) and (alias_table or alias_short):
            canon, how = parcel_alias.canonical_prior(rec, alias_table, alias_short,
                                                      _nulled_parcel_id(rec))
            if how:
                # Recorded whether or not the row then matches: it is kept, aged or dropped from
                # here on UNDER THE NEW ID, so its old key must never come back through the
                # GRANDFATHER snapshot (that would publish the property twice).
                alias_fold = _alias_fold_entry(rec)
                rec = canon
                if alias_fold:
                    restored_folds.append(alias_fold)
                stats["prior_parcel_aliased"] += 1
        if isinstance(rec, dict) and fresh_sig_index:
            try:
                rec_sigs = _append_dict_sigs(rec)
            except Exception:  # noqa: BLE001
                # _append_dict_sigs() builds an UNVALIDATED Listing.model_construct() of this
                # row's identity fields -- unlike load_board()'s old path, nothing has coerced
                # or rejected a malformed field (e.g. a non-string zip_code) before this point.
                # A row too malformed to key is simply unmatched (the same tolerance
                # patch_existing_rows() already applies around its own light dedupe_key() call),
                # not a reason to crash the whole streaming pass over everything after it.
                rec_sigs = ()
            for sig in rec_sigs:
                cands = fresh_sig_index.get(sig)
                if not cands:
                    continue
                for i in cands:
                    if _provably_different_dict(rec, fresh_deduped[i]):
                        continue
                    # A shared URL key alone (a county roll's URL is every one of its rows' key) is the
                    # same record only when the rows name the same county and owner (dedupe's rule;
                    # audit 2026-10-09 regressions W2). The identity-less row_keys() fallback
                    # ('rk', 'row:<fingerprint>', verification.core._fingerprint) is just as weak --
                    # its fingerprint is NOT keyed by owner_name either (_IDENTITY_FIELDS omits it),
                    # so two rows that share a source/URL but name different owners can ALSO share
                    # that signature alone; without this they bypassed the conflict check entirely
                    # and folded (set iteration over rec_sigs can hit 'rk' before 'k').
                    if (sig[0] in ("k", "rk") and str(sig[1]).startswith(("url:", "row:"))
                            and url_key_conflict(rec, fresh_deduped[i])):
                        # Flagged, not counted here: rec_sigs is a set, so the SAME (rec, i) pair
                        # can be revisited under both its 'k' and 'rk' weak signatures -- counting
                        # on the spot would double-count one refused row. Counted once below,
                        # same pattern as refused_parcel/refused_different_parcel.
                        refused_url_conflict = True
                        continue
                    if _different_valid_parcels(rec, fresh_deduped[i]):
                        refused_parcel = True
                        continue
                    match_idx = i
                    break
                if match_idx is not None:
                    break
            # No signature matched: a prior row validation stripped of its short parcel id still
            # matches its own re-scrape under the key it had before (_restored_parcel_key), from
            # the same source only.
            if match_idx is None:
                rk = _restored_parcel_key(rec)
                same = [i for i in fresh_sig_index.get(("k", rk), ())
                        if _shares_source(rec, fresh_deduped[i])] if rk else []
                # exactly one same-source fresh row under that key, or no match at all
                if (len(same) == 1 and not _provably_different_dict(rec, fresh_deduped[same[0]])
                        and not _different_valid_parcels(rec, fresh_deduped[same[0]])):
                    match_idx = same[0]
                    stats["matched_restored_parcel"] += 1
                    restored_folds.append([rk, str(rec.get("source") or ""), "restored"])
            if match_idx is not None and alias_fold:
                stats["matched_parcel_alias"] += 1

        # A published row keyed by a condominium building's bare pin while the fresh scrape lists
        # that building by its units' own pinnums (condo_units.py): which unit is the same lead is
        # decided after the stream, once all of the building's published rows are known.
        if match_idx is None and fresh_units and isinstance(rec, dict):
            ck = condo_units.bare_pin_key(rec.get("state"), rec.get("county"), rec.get("parcel_id"))
            if ck and any(_shares_source(rec, fresh_deduped[i]) for i in fresh_units.get(ck, ())):
                deferred_condo.setdefault(ck, []).append((rec, refused_parcel))
                continue

        if refused_parcel and match_idx is None:
            stats["refused_different_parcel"] += 1
        if refused_url_conflict and match_idx is None:
            stats["refused_url_key_conflict"] = stats.get("refused_url_key_conflict", 0) + 1
        if match_idx is not None:
            streamed_for_drop_rate += 1
            try:
                prior_li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001 - a malformed matched row is dropped, not fatal
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                continue
            # Fresh FIRST so Listing.merge() keeps the base's (fresh) non-null fields
            # and only backfills from prior where fresh is missing a value — fresh
            # scrape wins, prior enrichment is carried. Folds ALL prior rows that
            # match this same fresh row (a dedupe_key() matching more than one
            # existing row is rare but possible — same tolerance patch_existing_rows()
            # applies), not just the first.
            merged = fresh_deduped[match_idx].merge(prior_li)
            # identifiers first (a prior valid parcel over a fresh short or resolver id), then data
            _keep_prior_parcel(fresh_deduped[match_idx], prior_li, merged, stats)
            if keep_mailing_off_address(fresh_deduped[match_idx], prior_li, merged):
                stats["mailing_address_not_inherited"] = stats.get("mailing_address_not_inherited", 0) + 1
            _keep_fresh_tax(fresh_deduped[match_idx], merged, stats)
            _keep_fresh_blocks(fresh_deduped[match_idx], merged, stats)
            fresh_deduped[match_idx] = merged
            fresh_matched[match_idx] = True
            continue

        if not isinstance(rec, dict):
            continue
        # Strict match refused (by the house-number guard, the only way a shared parcel key
        # fails): a placeholder twin of a single fresh row is deferred, not aged. 2026-10-05:
        # the 10/5 run kept ~380 such parcels twice, '0 PATCH DR' fresh beside '499 PATCH DR'
        # prior; see placeholder_twins.py.
        if twins_on and rec_sigs:
            ti = _placeholder_twin_index(rec, rec_sigs, fresh_sig_index, fresh_deduped)
            if ti is not None:
                deferred.setdefault(ti, []).append(rec)
                continue
        if alias_fold:
            _n_before_age = len(kept)
            _age(rec)
            if len(kept) > _n_before_age:
                alias_touched_kept_indices.add(len(kept) - 1)
        else:
            _age(rec)

    # Condominium units, decided per building now that all of its published rows are known: a row
    # folds into the unit that is the same lead (owner, then the unit's situs); a row with no such
    # unit goes down the ordinary aging path (its owner no longer holds the exemption on a unit of
    # the building), exactly as before. folded_prior_keys lists the dedupe keys the folded rows
    # had: main.run()'s GRANDFATHER snapshot must not restore them as a second copy.
    folded_prior: list[list[str]] = []
    condo_samples: list[tuple] = []
    for ck, entries in deferred_condo.items():
        for rec, refused in entries:
            # this row's own candidates: the building's fresh units from a source it shares
            cands = [i for i in fresh_units[ck] if _shares_source(rec, fresh_deduped[i])]
            (pick,) = condo_units.match_units(
                [condo_units.View(rec.get("owner_name"), rec.get("street_address"))],
                [condo_units.View(fresh_deduped[i].owner_name, fresh_deduped[i].street_address)
                 for i in cands])
            if pick is None:
                stats["condo_unit_unmatched"] += 1
                if refused:
                    stats["refused_different_parcel"] += 1
                _age(rec)
                continue
            ti = cands[pick]
            streamed_for_drop_rate += 1
            try:
                prior_li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001 - same drop tolerance as the matched branch
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                continue
            fresh_li = fresh_deduped[ti]
            merged = fresh_li.merge(prior_li)
            _keep_prior_parcel(fresh_li, prior_li, merged, stats)
            if keep_mailing_off_address(fresh_li, prior_li, merged):
                stats["mailing_address_not_inherited"] = stats.get("mailing_address_not_inherited", 0) + 1
            _keep_fresh_tax(fresh_li, merged, stats)
            _keep_fresh_blocks(fresh_li, merged, stats)
            if len(condo_samples) < 5:
                condo_samples.append((prior_li.parcel_id, fresh_li.parcel_id))
            fresh_deduped[ti] = merged
            fresh_matched[ti] = True
            stats["matched_condo_unit"] += 1
            try:
                pk = prior_li.dedupe_key()
            except Exception:  # noqa: BLE001 - an unkeyable row has nothing to restore under
                pk = None
            if pk:
                folded_prior.append([pk, str(prior_li.source or "")])
    deferred_condo.clear()
    stats["folded_prior_keys"] = folded_prior + restored_folds
    if stats["matched_condo_unit"] or stats["condo_unit_unmatched"]:
        log.info("board_persist.condo_units", folded=stats["matched_condo_unit"],
                 unmatched_aged=stats["condo_unit_unmatched"], sample=condo_samples)

    # Placeholder twins, decided per fresh row now that all of its twins are known: folded only
    # when the fresh row and every twin agree on at most ONE real house number and the group is
    # small. Otherwise each twin goes down the ordinary prior-only aging path, exactly as before.
    twin_samples: list[tuple] = []
    for i, recs in deferred.items():
        hns = {real_house_no(fresh_deduped[i].street_address)}
        hns.update(real_house_no(r.get("street_address")) for r in recs)
        hns.discard("")
        if len(hns) > 1 or 1 + len(recs) > MAX_GROUP_ROWS:
            stats["placeholder_twin_ambiguous"] += len(recs)
            for rec in recs:
                _age(rec)
            continue
        for rec in recs:
            streamed_for_drop_rate += 1
            try:
                prior_li = Listing.model_validate(share_row(rec, key_cache))
            except Exception as exc:  # noqa: BLE001 - same drop tolerance as the matched branch
                drop_errors.append(f"{type(exc).__name__}: {str(exc)[:160]}")
                stats["prior_drop_errors"] += 1
                continue
            if len(twin_samples) < 5:
                twin_samples.append((fresh_deduped[i].source, fresh_deduped[i].parcel_id,
                                     fresh_deduped[i].street_address, prior_li.street_address))
            # fold(): Listing.merge() with fresh first (fresh wins, prior backfills), keeping the
            # prior's numbered situs over the fresh row's no-number sentinel.
            folded = fold(fresh_deduped[i], prior_li)
            _keep_prior_parcel(fresh_deduped[i], prior_li, folded, stats)
            _keep_fresh_tax(fresh_deduped[i], folded, stats)
            _keep_fresh_blocks(fresh_deduped[i], folded, stats)
            fresh_deduped[i] = folded
            fresh_matched[i] = True
            stats["matched_placeholder_twin"] += 1
    deferred.clear()
    if stats["matched_placeholder_twin"] or stats["placeholder_twin_ambiguous"]:
        log.info("board_persist.placeholder_twins",
                 folded=stats["matched_placeholder_twin"],
                 ambiguous_aged=stats["placeholder_twin_ambiguous"], sample=twin_samples)

    if drop_errors:
        rate = stats["prior_drop_errors"] / streamed_for_drop_rate if streamed_for_drop_rate else 0.0
        log.error("board_persist.prior_rows_dropped", dropped=stats["prior_drop_errors"],
                  validated=streamed_for_drop_rate, rate=round(rate, 6), first=drop_errors[:5])
        if rate > PRIOR_MERGE_MAX_DROP_RATE:
            raise BoardLoadDropError(
                f"merge_prior_board dropped {stats['prior_drop_errors']:,} of "
                f"{streamed_for_drop_rate:,} rows it tried to validate ({rate:.3%}), over the "
                f"{PRIOR_MERGE_MAX_DROP_RATE:.3%} limit. Publishing this merge would silently "
                f"lose them. BOARD_LOAD_MAX_DROP_RATE raises the limit."
            )

    # Finalize pass over the (small) fresh set ONCE each, after all of a row's prior
    # matches (if any) are folded in — mirrors the ORIGINAL implementation's
    # post-dedupe loop, which only ever ran this logic after dedupe() had finished
    # merging, never per-intermediate-merge.
    for i, li in enumerate(fresh_deduped):
        if fresh_matched[i]:
            stats["matched"] += 1
            raw = li.raw if isinstance(li.raw, dict) else {}
            if raw.get("vision"):
                stats["carried_vision"] += 1
            # A reappeared lead is active again. Listing.merge() backfilled the prior copy's
            # withdrawn tag onto it: the pulled_sale miss counter, the 'presumed_withdrawn'
            # status (no scraper writes that value, so on a matched row it is always the
            # prior's) and board_quality's raw['stale_case'] (set only for those two reasons;
            # this run's board_quality re-derives it). Until 2026-10-06 stale_case was kept:
            # 7,741 rows the 10/5 run re-scraped still carried it, and the dashboard reads it as
            # "presumed withdrawn" and lead_signals caps intent at 69 on it.
            stats["reappeared_untagged"] += bool(raw.get("pulled_sale") or raw.get("stale_case")
                                                 or li.auction_status == "presumed_withdrawn")
            raw.pop("pulled_sale", None)
            raw.pop("stale_case", None)
            if li.auction_status == "presumed_withdrawn":
                li.auction_status = None
            # raw['carryover'] marks a replay of last run's row for a source that returned zero
            # (carryover.py). A re-scraped row inherits it from its prior copy and is then hinted
            # as a stale link forever (3,647 live rows on 10/5 carried one from 8/14 or 9/22).
            if raw.get("carryover") and i not in fresh_carryover:
                raw.pop("carryover", None)
            li.raw = raw
        else:
            stats["fresh_only"] += 1
        kept.append(li)

    # Final safety net (2026-10-17 gap-sweep wave 6, phones-lincoln-akpar-duplicate follow-up):
    # the match loop above only ever checks a PRIOR row against the FRESH set -- it has no
    # mechanism to notice that re-keying one prior row through the alias table (just above)
    # now makes it the SAME property as another row already streamed into `kept` (typically
    # another prior-only row aged under the earlier-aliased short id, or one aged under its
    # own already-correct PIN from an earlier run). Without this, a permanently-stuck pair
    # (neither side ever re-scraped again) stays two rows forever even once the alias table
    # knows they are one account. Deliberately scoped to ONLY the rows alias_touched_kept_indices
    # recorded above (a row this run's alias table just rewrote): dedupe_key()'s "parcel:" branch
    # is address-blind, and a blanket re-scan of every kept row for a shared one would also fold
    # two UNRELATED houses that a county's own data bug gave the same raw parcel_id -- exactly
    # what the house-number guard in the match loop above exists to keep apart (see
    # test_shared_parcel_different_house_number_does_not_merge). An alias fold carries the same
    # trust the fresh-match alias path already relies on today (matched_parcel_alias) --
    # parcel_alias.build() only maps a short id to a PIN when the mapping is unambiguous -- so
    # this extends that existing, already-shipped trust boundary to the aged case instead of
    # inventing a new, looser one. Ties/conflicts resolve toward the more recently seen copy.
    if alias_touched_kept_indices:
        by_parcel_key: dict[str, int] = {}
        post_alias_folds = 0
        for idx, li in enumerate(kept):
            try:
                key = li.dedupe_key()
            except Exception:  # noqa: BLE001 - a row too malformed to key just can't collide here
                continue
            if not key.startswith("parcel:"):
                continue
            prev_idx = by_parcel_key.setdefault(key, idx)
            if prev_idx == idx:
                continue
            if idx not in alias_touched_kept_indices and prev_idx not in alias_touched_kept_indices:
                continue
            post_alias_folds += 1
            a, b = kept[prev_idx], li
            base, other = (a, b) if a.last_seen >= b.last_seen else (b, a)
            kept[prev_idx] = base.merge(other)
            kept[idx] = None
        if post_alias_folds:
            kept = [li for li in kept if li is not None]
            stats["post_alias_dedup_folds"] = post_alias_folds

    # Anything still in `pending` is, by construction, already confirmed safe (never a
    # risk_keys participant) -- the post-alias-dedup fold just above never touches it. Flushing
    # only now (rather than as each row arrived) would be just as correct; _route() already
    # flushed full batches as they filled, this just empties whatever partial batch is left.
    _flush_pending(force=True)

    stats["prior_count"] = prior_total
    stats["merged_count"] = len(kept) + flushed_count
    log.info("board_persist.done", **{k: v for k, v in stats.items() if k != "folded_prior_keys"})
    return kept, stats


def merge_prior_board_streaming(
    fresh_deduped: list[Listing],
    docs_dir: Path | str | None = None,
    now: Optional[datetime] = None,
    max_misses: Optional[int] = None,
    batch_size: int = 20000,
    ran_ok_sources: Optional[set[str]] = None,
) -> tuple[Iterator[list[Listing]], dict]:
    """Chunked-consumption interface onto :func:`merge_prior_board`: the exact same
    merge, the exact same ``stats``, with the merged rows handed back as an
    iterator of bounded batches instead of one ``kept`` list -- so a caller that
    only needs to stream the merged board through enrichment and a staged write
    never has to hold the WHOLE thing in its own hands at once, even before
    merge_prior_board()'s own internals are rewritten to stream their output.

    WHY A WRAPPER, NOT A REWRITE (yet, 2026-12-16). merge_prior_board() itself is
    completely UNCHANGED by this function and still builds `kept` as one full
    in-memory list before returning -- this wrapper does not reduce THAT peak by
    one byte. What it changes is the CONTRACT handed to the caller: main.py's
    run() can be rewritten to consume `batches` one chunk at a time (running
    each through the per-row enrichment groups/filters and staging it to disk)
    without a corresponding rewrite of merge_prior_board()'s own ~540-line body
    (condo-unit/placeholder-twin deferred resolution, the alias-touched
    post-dedup fold, the drop-rate check) having to land in the same change.
    Splitting the interface change from the internals change lets each be
    tested and landed independently -- this one first, since it carries NONE of
    the internals rewrite's correctness risk: merge_prior_board() itself is not
    touched, so every one of its existing tests still pins its exact behavior.

    Once a future change makes merge_prior_board() itself yield instead of
    return, this function's body is the only thing that needs to change (to
    forward the real generator instead of chunking an already-complete list);
    callers written against this function's (batches, stats) contract do not.

    Returns ``(batches, stats)``. ``stats`` is available immediately --
    merge_prior_board() has already run to completion by the time this
    function returns (see above: nothing is saved on ITS side yet). ``batches``
    is a generator yielding `fresh_deduped + kept`'s rows in groups of at most
    ``batch_size`` (the last group may be smaller); exhausting it lazily frees
    each slice of the already-built `kept` list as the caller finishes with it,
    rather than the caller holding a second full reference to the whole thing.
    """
    merged, stats = merge_prior_board(fresh_deduped, docs_dir, now, max_misses,
                                      ran_ok_sources=ran_ok_sources)

    def _batches() -> Iterator[list[Listing]]:
        while merged:
            batch = merged[:batch_size]
            # del on a slice SHRINKS `merged` in place and drops its own references to
            # these rows -- unlike a plain `merged[:batch_size]` read, which would leave
            # `merged` at full length until the whole generator is exhausted. Once the
            # caller also drops `batch` after it finishes with it, these Listing objects
            # become collectable instead of staying referenced from two places for the
            # rest of the run. This is the one piece of this wrapper that genuinely
            # bounds extra memory instead of just changing how the same fully-built
            # `merged` list is handed over -- merge_prior_board()'s OWN peak while
            # building `merged` is still unchanged; see the docstring above.
            del merged[:batch_size]
            yield batch

    return _batches(), stats


class StagedBatchWriter:
    """Writes ``on_batch``'s chunks to one gzipped JSON array on disk, one batch at a time, so
    a caller that wants every merged row back later (e.g. ``main.py`` right before ``validate()``)
    does not have to keep its own second full-length reference to them alive for however long
    ``merge_prior_board``'s own flushing takes -- the rows live on disk between the two instead
    of in two places in memory at once. Same on-disk shape as ``checkpoint._write_rows_gz``'s
    ``board.json.gz`` (one gzipped JSON array), so :func:`iter_staged_rows` below is a thin
    wrapper over the already-proven ``board_parts.iter_gz_rows`` -- nothing new on the read side.

    Usage::

        w = StagedBatchWriter(path)
        try:
            for batch in chunks:
                w.append(batch)
            w.close()
        except BaseException:
            w.abort()
            raise

    A writer that is never ``close()``'d leaves no file at ``path`` -- the temp file stays
    unpublished (and should be cleaned up via ``abort()``), the same crash-safety shape as
    ``checkpoint.save()``'s temp-file-plus-``os.replace`` pattern.
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, self._tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        os.close(fd)
        self._fh = gzip.open(self._tmp, "wt", encoding="utf-8")
        self._fh.write("[")
        self._wrote_any = False
        self._closed = False

    def append(self, listings: list[Listing]) -> None:
        """Write one batch. A no-op for an empty batch. Raises if called after close()/abort()."""
        if self._closed:
            raise RuntimeError("StagedBatchWriter.append() called after close()/abort()")
        for li in listings:
            if self._wrote_any:
                self._fh.write(", ")
            self._fh.write(json.dumps(li.model_dump(mode="json")))
            self._wrote_any = True

    def close(self) -> None:
        """Finish the array and atomically publish the file at ``self.path``. Idempotent."""
        if self._closed:
            return
        self._closed = True
        try:
            self._fh.write("]")
            self._fh.close()
            os.replace(self._tmp, self.path)
        except BaseException:
            try:
                os.unlink(self._tmp)
            except OSError:
                pass
            raise

    def abort(self) -> None:
        """Discard the staged file without publishing it. Idempotent; safe after close()."""
        if not self._closed:
            self._closed = True
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001 - best-effort close before deleting the temp file
                pass
        try:
            os.unlink(self._tmp)
        except OSError:
            pass


def iter_staged_rows(path: Path | str) -> Iterator[Listing]:
    """Stream back a file written by :class:`StagedBatchWriter`, as ``Listing``s, one row at a
    time (constant memory) -- the same ``share_row`` key/value interning ``checkpoint.load()``
    and ``merge_prior_board()`` already use on every other board re-read, so this costs no more
    per row than either of those."""
    from .board_parts import iter_gz_rows
    key_cache: dict = {}
    for rec in iter_gz_rows(path):
        yield Listing.model_validate(share_row(rec, key_cache))
