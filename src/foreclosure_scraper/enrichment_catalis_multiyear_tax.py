"""SC Catalis/Sturgis delinquent-tax roll (Pickens/Chester/Hampton/Fairfield/Aiken/Georgetown,
scrapers/counties_sc/sc_catalis_delinquent_roll.py) multi-year delinquent-tax HISTORY — a pure,
no-network restatement of data that scraper already aggregates per parcel, into the one shared
contract key gap_matrix.checked_columns() actually credits for "multi_year_delinquent_tax":
raw['multi_year_delinquent_tax']. raw['two_year_delinquent'] is written defensively too, in case
a future change to the scraper ever drops its own unconditional write.

WHY THIS EXISTS (docs/gap_matrix/, chasing an Aiken "multi_year_delinquent_tax"/"tax_aging_surfaced"
"sourced-not-built" ask, next_action "add a tax-roll reader for tax/property card:
aikencountysctax.com"). That reader already exists and already runs: sc_catalis_delinquent_roll.py
has carried Aiken (CATALIS_COUNTIES["Aiken"]) since 2026-09-21, is NOT disabled, and the
superseded counties_sc.aiken_delinquent_tax scraper's own disabled_reason says so explicitly
("Aiken's real delinquent roll is already covered by counties_sc.sc_catalis_delinquent_roll.py").
Live-reconfirmed 2026-12-02: https://aikencountysctax.com/ answers HTTP 200 with the same Catalis/
Sturgis Angular app shell (`ng-bind="'Aiken County - S C'..."`) the scraper's own docstring
documents — not dead, not gated, the gap-list "sourced" premise holds.

THE REAL GAP IS IDENTICAL IN SHAPE to the qPayBill/Gaston/ptscloud/ustaxdata precedent this
codebase already fixed four times (enrichment_qpaybill_multiyear_tax.py,
enrichment_gaston_multiyear_tax.py, enrichment_ptscloud_multiyear_tax.py, the ustaxdata credit in
scripts/gap_matrix.py's built_in_code()): an upstream vendor scraper already reads the full
multi-year bill history per parcel, but nothing ever restates it under the ONE raw key
checked_columns() actually reads. sc_catalis_delinquent_roll.py's own aggregate_bills() computes
exactly this — raw['catalis_roll']['years']/['years_delinquent']/['unpaid_bill_years']/
['is_two_year_plus']/['bills']/['total_due'], for every county whose CountyRule aggregates by
parcel (every one of the six Catalis counties except Pickens, see below) — but only ever writes
the COUNT of late years (['years_delinquent']), never the matured-years LIST itself, and never the
shared raw['multi_year_delinquent_tax'] key at all. Measured live against the module's own
docstring: 2,120+ board rows across 11 counties were reaching tax_aging_surfaced via the separate
raw['tax_owed'] chain (enrichment_tax_aging.py, already wired every run, already derives
tax_aging_surfaced from tax_owed/catalis_roll generically — NOT this module's job, nothing to fix
there), but raw['multi_year_delinquent_tax'] itself was never written for a single catalis_roll
row, on any of the six counties, by any code in this repo.

NOT a new scraper, NOT a new vendor integration, and does NOT touch sc_catalis_delinquent_roll.py
(whose own two test files — tests/test_catalis_delinquent_roll.py,
tests/test_catalis_new_counties_2026_09_21.py — this avoids putting at any risk, the same reason
enrichment_qpaybill_multiyear_tax.py's own docstring gives for leaving qpaybill_delinquent_roll.py
alone).

LATENESS IS RECOMPUTED FRESH, NOT TRUSTED FROM THE STORED COUNT. catalis_roll only ever persists
the COUNT of late years (['years_delinquent']), never the matured-years list itself — the `late`
local variable aggregate_bills() computes internally is discarded after its length is taken. So
this module recomputes it from the full ['years'] list via tax_calendar.completed_delinquent_years
(the EXACT function sc_catalis_delinquent_roll.py itself calls at scrape time), evaluated against
TODAY at enrichment time rather than frozen at scrape time — the same "recompute every run from
whatever the source currently says" discipline enrichment_tax_aging.py's own module docstring
states outright, so a parcel whose only unpaid bill ages into "late" between scrape and enrichment
is never stuck on a stale count. This is not invented data: completed_delinquent_years is applied
to the row's own, already-real ['years'] list, nothing more.

PICKENS IS A SAFE NO-OP, BY DESIGN, NOT BY A COUNTY-NAME FILTER. Pickens alone keeps the original
one-bill-per-row shape (sc_catalis_delinquent_roll.RULE_DEFAULT: aggregate_by_parcel=False) — its
own catalis_roll block never carries a ['years'] list at all, so this module's own gate
(`isinstance(cr.get("years"), list)`) skips it structurally, the same way build_multiyear_block()
returning None on too few years skips a genuinely single-year parcel on any county. Vendor-wide,
not Aiken-only, matching this codebase's existing vendor-level bridge convention (qpaybill/
ustaxdata/its_public/ptscloud are all vendor-wide, never per-county filtered).

PARCEL_KEY IS NOT OPTIONAL POLISH — WITHOUT IT, enrich_tax_owed()'S OWN scrub_unbound_tax() PASS
DELETES THIS BLOCK ON THE SAME RUN. Live-verified directly against tax_binding.bind_block() before
this was added: a raw['multi_year_delinquent_tax'] block has no entry of its own in tax_binding.
_BLOCK_SOURCE_TAILS (that registry only ever maps a VENDOR-NAMED block — 'catalis_roll',
'qpaybill_roll' — back to its scraper's slug; the shared 'multi_year_delinquent_tax' name only
self-matches the ONE generic scraper literally named that, scrapers/counties_generic/
multi_year_delinquent_tax.py), so block_from_source() can never recognize ANY vendor bridge's own
block as "own_source" for this key, and with no address field either, bind_block() fell straight
through every other test to "no_evidence" -- scrub_unbound_tax() removes exactly that verdict.
tax_binding.BLOCK_PARCEL_FIELDS["multi_year_delinquent_tax"] = ("parcel_key",) is the one check
that actually binds it (id_relation() matches the block's own parcel_key against the row's own
parcel_id -> "own_parcel", which scrub_unbound_tax() keeps) — the exact mechanism
enrichment_qpaybill_multiyear_tax.py's own build_multiyear_block() already relies on for the
identical reason. Confirmed empirically (ad hoc, not committed): the same fixture bound
"no_evidence" without parcel_key and "own_parcel" with it; tests/test_catalis_multiyear_tax.py's
own test_enrich_block_survives_scrub_unbound_tax below pins this against the real tax_binding
module so a future change to either file breaks a test, not production data silently.

GAP_MATRIX CREDIT CAVEAT (reported, not fixed here — same class the qpaybill module's own
docstring flags and explicitly leaves alone). scripts/gap_matrix.py's built_in_code() credits a
column's producer files by a blanket text grep for a county's literal name in real code; adding
sc_catalis_delinquent_roll.py to multi_year_delinquent_tax's producers tuple (this module's own
filename carries no county names at all, being fully vendor-generic, so it is not itself a useful
grep target) correctly credits Aiken/Chester/Hampton/Fairfield/Georgetown — but ALSO Pickens,
whose literal name sits in the same CATALIS_COUNTIES dict even though it structurally never
qualifies (above). A cosmetic over-credit on one county among six, not a functional bug; left
exactly where the qpaybill precedent left its own analogous Horry/Sumter imprecision.

Gate off entirely with FORECLOSURE_CATALIS_MYDT=0.
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any, Iterable, Optional

import structlog

from .models import Listing, _normalize_parcel
from .scrapers.counties_generic.multi_year_delinquent_tax import _longest_run
from .tax_calendar import completed_delinquent_years

log = structlog.get_logger()

MYDT_KEY = "multi_year_delinquent_tax"
TYD_KEY = "two_year_delinquent"
SOURCE_KEY = "catalis_roll"
SOURCE_SLUG = "counties_sc.sc_catalis_delinquent_roll"

ENABLED = os.environ.get("FORECLOSURE_CATALIS_MYDT") != "0"
MIN_YEARS = int(os.environ.get("CATALIS_MYDT_MIN_YEARS", "2"))


def _already_done(raw: dict) -> bool:
    return isinstance(raw.get(MYDT_KEY), dict) and isinstance(raw.get(TYD_KEY), dict)


def late_years(cr: dict, state: str = "SC", county: Optional[str] = None,
               today: Optional[date] = None) -> list[int]:
    """The matured/late unpaid years on one row's own raw['catalis_roll'], oldest first —
    recomputed fresh via tax_calendar (see module docstring), not read from the stored count.
    [] when the block carries no ['years'] list at all (Pickens' own per-bill shape)."""
    years = cr.get("years") if isinstance(cr, dict) else None
    if not isinstance(years, list) or not years:
        return []
    return completed_delinquent_years(years, state, county or cr.get("county"), today)


def build_two_year_block(cr: dict, late: list[int]) -> dict:
    """Pure: the raw['two_year_delinquent'] wrapper, same shape sc_catalis_delinquent_roll.py's
    own aggregate_bills() already writes unconditionally for every aggregating county ('years' is
    a COUNT of late years, not a list — matches every sibling vendor's own two_year_delinquent
    shape, qpaybill included)."""
    return {
        "is_two_year_plus": len(late) >= 2,
        "years": len(late),
        "oldest_year": late[0] if late else cr.get("oldest_year"),
        "source": SOURCE_SLUG,
    }


def build_multiyear_block(cr: dict, late: list[int],
                          parcel_id: Optional[str] = None) -> Optional[dict]:
    """Pure: the raw['multi_year_delinquent_tax'] block from one row's own raw['catalis_roll'] and
    its already-computed `late` years, or None when it doesn't clear the multi-year gate (fewer
    than MIN_YEARS matured/late years). `parcel_id` (the row's OWN Listing.parcel_id — Catalis
    always sets this directly from the API's own ParcelNumber, never an account id) becomes
    `parcel_key`, same convention and same guard as qpaybill's sibling bridge, and for the same
    reason: without it tax_binding.bind_block() has no way to recognize this block as the row's
    own record and scrub_unbound_tax() deletes it on the very next enrich_tax_owed() pass (see
    module docstring)."""
    if len(late) < MIN_YEARS:
        return None
    total_due = cr.get("total_due")
    if not isinstance(total_due, (int, float)) or isinstance(total_due, bool):
        total_due = None
    years_raw = cr.get("years") if isinstance(cr.get("years"), list) else []
    bills = cr.get("bills") if isinstance(cr.get("bills"), list) else None
    block: dict[str, Any] = {
        "years": late,
        "years_delinquent": len(late),
        "unpaid_bill_years": int(cr.get("unpaid_bill_years") or len(years_raw) or len(late)),
        "consecutive_years": _longest_run(late),
        "first_year": late[0],
        "latest_year": late[-1],
        "year": late[-1],
        "total_due": total_due,
        "total_owed": total_due,
        "amount_basis": "aggregate_across_years",
        "layers": ["sc_catalis_delinquent_roll"],
        "source": SOURCE_SLUG,
    }
    if cr.get("county"):
        block["county"] = cr["county"]
    if bills is not None:
        block["bills"] = bills
    if parcel_id:
        key = _normalize_parcel(str(parcel_id))
        if len(key) >= 4 and len(set(key)) > 1:
            block["parcel_key"] = key
    return block


def enrich_catalis_multiyear_tax(listings: Iterable[Listing],
                                 today: Optional[date] = None) -> dict[str, Any]:
    """Walk every board row already carrying raw['catalis_roll'] (sc_catalis_delinquent_roll.py's
    own aggregated per-parcel block, six SC counties) and restate its multi-year shape into
    raw['multi_year_delinquent_tax'] / raw['two_year_delinquent']. Pure, no network, no cap needed
    — the source data is already on the row. Idempotent: a row that already carries both
    canonical keys (from a prior run of this module, or written directly by the scraper itself) is
    left untouched for whichever key it already has."""
    stats = {"eligible": 0, "two_year_written": 0, "multiyear_qualified": 0,
             "multiyear_insufficient_years": 0, "no_years_list": 0}
    if not ENABLED:
        return stats
    for li in listings:
        raw = li.raw
        if not isinstance(raw, dict):
            continue
        cr = raw.get(SOURCE_KEY)
        if not isinstance(cr, dict) or _already_done(raw):
            continue
        if not isinstance(cr.get("years"), list):
            stats["no_years_list"] += 1
            continue
        stats["eligible"] += 1
        late = late_years(cr, li.state or "SC", li.county, today)
        if not isinstance(raw.get(TYD_KEY), dict):
            raw[TYD_KEY] = build_two_year_block(cr, late)
            stats["two_year_written"] += 1
        if not isinstance(raw.get(MYDT_KEY), dict):
            block = build_multiyear_block(cr, late, li.parcel_id)
            if block is None:
                stats["multiyear_insufficient_years"] += 1
            else:
                raw[MYDT_KEY] = block
                stats["multiyear_qualified"] += 1
    log.info("catalis_mydt.done", **stats)
    return stats
