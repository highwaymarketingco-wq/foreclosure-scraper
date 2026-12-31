"""Vacant-land-use proxy — a FREE substitute for the paywalled USPS 90-day vacancy feed.

The county parcel layers we already bulk-download into the parcel cache carry a
land-class / land-use field (Rutherford `Land_Class`, Burke/Henderson `LAND_CLASS`,
Spartanburg `LandUse`). Where that field says the parcel is a VACANT / UNDEVELOPED lot,
we stamp a `vacant_lot` distress facet. This is an undeveloped-land signal (feeds the
LAND_WHOLESALE lane + stacks with absentee/tax), distinct from `vacant` (an unoccupied
HOUSE). Pure-local: reads the cache, no network. No-op for un-cached counties.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Iterable

import structlog

from .models import Listing
from . import parcel_cache

log = structlog.get_logger(__name__)

# land-class text that means "undeveloped / vacant lot" across the county schemas.
#
# 2026-10-16: the full word was not enough. Scanned every cached county's actual distinct
# land_use strings (288 containing "VAC" in some form) and found 169,077 rows across 99
# (county, land_use) pairs whose assessor abbreviates "vacant" instead of spelling it --
# Charleston alone: '905 - VAC-RES-LOT' 38,782 rows, '952 - VAC-COMM-LOT' 4,859 (the WHOLE
# reason Charleston/Horry/Oconee/Lexington -- fully cached, land_use 99%+ populated -- showed
# ZERO vacant_lot stamps on the board: every one of these rows was silently falling through).
# Other counties' own conventions: 'AG LAND VAC', 'CLASS: RESIDENTIAL - VAC', '7.90-Vacnt
# Ind-OP-SC', 'VACRES/LT-SMLTR/REAR'. \b(...)\b alone catches all of those (a hyphen, slash or
# space is a word boundary) WITHOUT also matching the two real false-positive risks the same
# scan turned up -- 'CRYOVAC BLVD (103.51 ACRES)' (a street name) and a mobile-home serial
# number ending '...S#VAC012120' -- because in both, the letters immediately next to "VAC" are
# ALSO word characters, so \b never fires there. VAC_CAMEL below is the second shape the scan
# found that \b cannot see at all: assessor codes that glue "Vac" straight onto the category
# with NO separator character ('ResVac', 'HOAVac', 'CommVac', 'AgVac', 'ManufVac', 'TCUVac',
# 'MHVac') -- matched by exact case (Title-case "Vac" only, never bare "VAC") specifically so it
# stays out of unrelated all-caps text that merely contains the three letters.
_VACANT_RE = re.compile(r"\b(VACANT|VACNT|UNDEVELOPED|VACRES|VAC)\b", re.I)
_VAC_CAMEL_RE = re.compile(r"[A-Za-z]Vac(?=[A-Z]|[^a-zA-Z]|$)")


def _is_vacant_land_use(lu: str) -> bool:
    return bool(_VACANT_RE.search(lu)) or bool(_VAC_CAMEL_RE.search(lu))


# 2026-10-20: Greenwood and Aiken SC. Both map a `land_use` field confirmed LIVE to carry
# no vacant/improved signal at all, even though -- unlike Horry/Barnwell's bare numeric DOR
# codes -- it is text: Greenwood's PropType is a coarse land-use CATEGORY (Residential/
# Commercial/Farm-Timber/Mobile Home/Multi-Family/Other; live-sampled, zero rows carry a
# "Vacant" bucket) and Aiken's PropertyClassType is the SC 4-6% owner-occupancy ratio class
# spelled out as text (OWNER OCCUPIED RESIDENTIAL/NON-OWNER OCCUPIED RESIDENTIAL/
# AGRICULTURAL/.../NON-QUALIFIED LAND) -- the same kind of field as Barnwell's digit-coded
# PT163_Class, just spelled out; a live full-table LIKE check found ZERO of 103,317 Aiken
# rows contain "VACANT"/"VAC"/"UNDEVELOPED"/"UNIMPROVED" anywhere in it, disproving the
# pasted-document claim that Aiken spells vacancy out in this field. Both counties DO map a
# real improvement-dollar-value field (parcel_cache.py's PARCEL_LAYERS), so they are let
# through the bare-digit gate below to reach that fallback -- scoped to just these two
# counties, not every text land_use, because a real land-use CATEGORY for most other
# counties (e.g. "SINGLE FAMILY RES") is already a complete and correct answer on its own
# and must not be silently reinterpreted (see the test for that invariant).
_TEXT_LANDUSE_SKIP_VACANT_GATE = frozenset({"Greenwood", "Aiken"})

# Greenwood's BuildingValue encodes "no structure" as a database NULL, never a literal 0
# (live-confirmed: `BuildingValue = 0` returns 0 of 39,555 rows; NULL on 17,114 of them).
# Every other improvement_value-mapped county (Horry, Barnwell, Aiken) uses a literal 0 for
# "no improvements" and a genuine NULL there means "no reading" -- which the code below
# correctly stays silent on. Only Greenwood gets NULL reinterpreted as the zero-value
# reading; live correlation check (1,800-row NULL-BuildingValue sample, ground truth
# SqFt>0 or YearBuilt set): 76.1% precision overall (1,108/1,455), but that varies a lot
# by PropType -- Farm/Timber 89.9% (268/298), Residential 86.0% (770/895), Other 75.3%
# (143/190) and Mobile Home 56.7% (174/307) are all well above the 38.1% base rate, but
# Commercial 19.4% (14/72) and Multi-Family 10.5% (4/38) are BELOW it -- worse than a coin
# flip, because a large commercial/multi-unit structure's value is evidently tracked
# somewhere this one field doesn't capture. Those two PropTypes are excluded below; the
# rest are wired in at the existing weak (weight-10, non-attribute) vacant_lot level
# rather than trusted as a hard fact.
_NULL_IMPROVEMENT_VALUE_MEANS_ZERO = frozenset({"Greenwood"})
_GREENWOOD_NULL_IMPROVEMENT_EXCLUDED_PROPTYPES = frozenset({"Commercial", "Multi-Family"})

# 2026-10-20: Sumter SC. Its parcel_cache.py layer carries NO land_use/property-type field
# of any kind -- not even a bare-digit DOR code, which is what the numeric-gate branch below
# normally requires before it will even look at improvement_value. It DOES map a real
# improvement_value (market_value_building, live-confirmed on the layer's own field
# metadata). Precision was measured against World Imagery satellite tiles cropped to each
# sampled parcel's own polygon boundary (see parcel_cache.py's Sumter entry for the full
# live-verification note): 10/10 clean (5 zero-value parcels genuinely wooded/undeveloped,
# 5 nonzero parcels each showing a real rooftop inside the boundary). No property-type field
# exists to segment by, so this is a flat, county-wide rule, not a per-type allowlist.
#
# 2026-10-20: Williamsburg SC, same shape. Its WTH-tgis-sourced cache (see
# parcel_cache.py's Williamsburg entry and scripts/ingest_williamsburg_wthgis_parcels.py)
# carries no land_use/property-type field either (only General/Assessment/History tabs
# exist on the source record), but DOES map a real improvement_value
# (MarketValueBuildingsValue) -- the source also publishes a building COUNT field
# (MarketValueBuildings) that was 0/0 and nonzero/nonzero in lockstep with the dollar
# value on every sample checked, corroborating the same zero-means-vacant read. 8 live
# satellite spot-checks: 6/6 clean on <2-acre parcels, 2 more on 30-93 acre tracts
# inconclusive (not contradicted) for the structural reason a single point can't rule
# out a building elsewhere on a huge parcel -- see that script's docstring.
#
# 2026-11-06: Kershaw SC, same shape. Its parcel_cache layer (a third-party AGOL item, see
# parcel_cache.py's Kershaw entry) has a `Land_Use` field that is a real column name but
# 100% NULL (confirmed live, returnDistinctValues, 0 of 43,383 rows). `improvement_value`
# maps to `taxTotalBl`, a building-value-ONLY field live-verified against the county's own
# `taxBuildin` building-TYPE text column sitting next to it: every row with a building type
# ("Residential", "Church", ...) carries a matching nonzero taxTotalBl, and every row with
# no building type carries taxTotalBl == 0 while the market-value field (`market_value` /
# Kershaw's M_Value) stays positive -- 17,681 rows at exactly that "zero improvement, real
# market value" shape vs. 25,187 improved (taxTotalBl > 0), out of ~42,968 populated rows.
#
# 2026-11-18 (round 42): Chesterfield SC, same shape, same WTH "tgis" platform family as
# Williamsburg above (chesterfieldsc.wthgis.com, scripts/ingest_chesterfield_wthgis.py).
# That script's CHESTERFIELD_MAP maps improvement_value -> MarketValueBuildingsValue but
# no land_use field (none exists on this county's getftr.aspx template -- confirmed live,
# same th-label sweep used to build CHESTERFIELD_MAP). data/parcel_cache/chesterfield.sqlite
# (already populated by that script, 1,016 parcels) checked directly tonight: 1,016/1,016
# rows carry a non-null improvement_value, 653 of those are exactly 0 while market_value is
# positive on all 1,016 -- the identical "zero improvement, real market value" shape as
# Williamsburg (2,194/3,348 at the same ratio, ~65%) and Sumter, not a new pattern guessed
# for this county.
# 2026-11-19 (round 43): Marlboro SC, same WTH "tgis" platform family as Chesterfield/
# Williamsburg above (marlborosc.wthgis.com, scripts/backfill_marlboro_wthgis_deed_ref.py).
# That script's MARLBORO_MAP maps improvement_value -> Building&nbsp;Market&nbsp;Appraisal,
# no land_use field (none exists on this county's getftr.aspx template -- live-checked,
# same th-label sweep used to build MARLBORO_MAP). data/parcel_cache/marlboro.sqlite
# checked directly: every cached row carries a non-null improvement_value, 866 of 2,054
# are exactly 0 while market_value/acreage is present -- the identical "zero improvement,
# real market value" shape as Chesterfield/Williamsburg/Sumter, not a new pattern guessed
# for this county. Total&nbsp;Number&nbsp;Buldings (a building-count field, fetched for
# corroboration only -- no parcel_cache column exists for it) was 0 on the same sample
# live-checked, in lockstep with the 0 Building Market Appraisal reading. Live dry run
# (scripts/backfill_vacant_lot_counties.py --dry-run --counties "Marlboro,SC") against
# the real board: of 1,620 eligible rows, 433 would newly stamp vacant_lot and 595 more
# would newly mark Improved -- not yet applied (see that script's --apply path).
#
# 2026-11-19 (round 58): McCormick SC, same WTH "tgis" platform family as Dillon above
# (mccormicksc.wthgis.com, scripts/backfill_mccormick_wthgis_vacant_lot.py). Schema
# field-for-field IDENTICAL to Dillon's (live-diffed), so the same mapping applies:
# improvement_value -> MarketValueBuildingsValue, market_value -> MarketValueTotalValue,
# no land_use field on this county's template (confirmed live, same full-field dump used
# for every sibling WTH county above). data/parcel_cache/mccormick.sqlite (311 records,
# built this round from a surname-crawl match against 416 of 527 McCormick board rows that
# carry a parcel_id) checked directly: 311/311 rows carry a non-null improvement_value, 167
# of those are exactly 0 while market_value is present -- the identical "zero improvement,
# real market value" shape as every other county in this set. Marion SC (same round's other
# WTH candidate, DSID=1064, schema CONFIRMED DIFFERENT -- Land&nbsp;Value/Building&nbsp;Value
# split, no MarketValueTotalValue at all) was investigated but NOT added here: only 7 of 287
# Marion board rows carry any parcel_id at all (live-measured), and all 7 already came from
# the one producer (sc_wthgis_heir_estate.py) that populates them, so a dedicated cache
# adapter has a hard 7-row ceiling with no crawl-discoverable upside -- a real yield floor,
# not a platform wall, same "not worth it at this ceiling" judgment this project already
# applied to Beaufort's 1.4% parcel_id coverage (see backfill_vacant_lot_counties.py's own
# docstring). Not attempted; a future round could revisit if Marion's own parcel_id coverage
# ever improves from elsewhere.
_VALUE_ONLY_NO_LANDUSE = frozenset({
    "Sumter", "Williamsburg", "Kershaw", "Chesterfield", "Marlboro", "Dillon", "McCormick",
})


def _has_cache(memo: dict, county: str, state: str | None) -> bool:
    """A parcel-cache file exists for the county. cached_counties() lists only the dedicated
    PARCEL_LAYERS counties; the other ~60 NC counties are cached off the statewide OneMap layer
    (nc_onemap_cfg) and were skipped here, so their rows never got a land use (Wake's cache holds
    1.74M parcels, all with a land-use value, and 0 board rows used it). State-aware for the
    dual-state names."""
    key = (county, (state or "").upper())
    if key not in memo:
        try:
            memo[key] = parcel_cache._db_path(county, state).exists()  # noqa: SLF001
        except Exception:  # noqa: BLE001 - a dual-state name with no state: nothing cached
            memo[key] = False
    return memo[key]


#: An improvement value proves a building from this much up (less can be a shed) ...
BUILDING_MIN = 20_000
#: ... or from this much up when the record also describes a dwelling.
DWELLING_MIN = 10_000
#: Counties that put a flat site amount (well, septic) in the improvement value of a bare lot.
#: It is subtracted before judging. Davidson: 1,049 parcels on the state layer hold exactly
#: 12,000, none with a year built, many described "vacant single family lot" (2026-12-30).
SITE_VALUE = {("NC", "davidson"): 12_000}


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def has_building(rec: dict | None, county: str = "", state: str | None = "") -> bool:
    rec = rec or {}
    if _num(rec.get("living_sqft")) >= 400:   # the county measures a dwelling
        return True
    name = str(county or "").lower().replace(" county", "").strip()
    value = max(_num(rec.get("bldg_value")), _num(rec.get("improvement_value")))
    value -= SITE_VALUE.get(((state or "").upper(), name), 0)
    if value >= BUILDING_MIN:
        return True
    return value >= DWELLING_MIN and _num(rec.get("year_built")) > 1700


def row_building(li: Listing) -> dict:
    """What the row itself already holds from the county about a building: some county layers
    publish no building value, while the row carries the state layer's (raw.value_split)."""
    split = (li.raw or {}).get("value_split") if isinstance(li.raw, dict) else None
    measured = None if getattr(li, "living_sqft_estimated", False) else getattr(li, "living_sqft", None)
    return {"bldg_value": (split or {}).get("building_value"), "living_sqft": measured}


def _blanket_label(memo: dict, county: str, state: str | None) -> bool:
    """True when the county's cache calls (all but) every parcel vacant: the label says nothing.
    Surry's cache held "Vacant" on all 88,833 parcels (2026-12-30)."""
    key = ("blanket", county, (state or "").upper())
    if key not in memo:
        memo[key] = False
        try:
            path = parcel_cache._db_path(county, state)  # noqa: SLF001
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                got = con.execute("select land_use, count(*) from parcels group by 1").fetchall()
            finally:
                con.close()
            total = sum(n for _, n in got)
            top, n = max(got, key=lambda g: g[1])
            memo[key] = total >= 1000 and n >= 0.99 * total and _is_vacant_land_use(str(top or ""))
        except Exception:  # noqa: BLE001 - no readable cache: nothing to judge
            pass
    return memo[key]


def enrich_vacant_landuse(listings: Iterable[Listing]) -> dict:
    memo: dict = {}
    stats = {"eligible": 0, "stamped": 0, "land_use_filled": 0, "stamped_by_improvement_value": 0}
    for li in listings:
        pid = (li.parcel_id or "").strip()
        county = (li.county or "").strip()
        if not pid or not county:
            continue
        if (li.state or "").upper() == "NC":
            county = parcel_cache._nc_name_ci(county.replace(" County", "").strip()) or county  # noqa: SLF001
        if not _has_cache(memo, county, li.state):
            continue
        rec = parcel_cache.lookup(county, pid, li.state)
        lu = (rec or {}).get("land_use")
        if lu and _is_vacant_land_use(str(lu)):
            if (has_building(rec, county, li.state) or has_building(row_building(li), county, li.state)
                    or _blanket_label(memo, county, li.state)):
                continue  # the label is contradicted or worthless: no stamp, no land use
        # A county on _VALUE_ONLY_NO_LANDUSE (Sumter: no land_use field exists at all) skips
        # straight to the improvement_value fallback below instead of being dropped here --
        # see that set's own docstring for the live verification backing this.
        if not lu and county not in _VALUE_ONLY_NO_LANDUSE:
            continue
        stats["eligible"] += 1
        # The county's own class string is the row's land use. It was only ever stamped inside
        # raw.vacant_lot, so a row that is NOT a vacant lot carried no land use at all and the
        # cube counted vacant_lot as unchecked on it (top-80 2026-10-09: Mecklenburg 5 of 17,733
        # rows, Spartanburg 6,995 of 19,380). The comps pass runs earlier in the same run, so this
        # does not change this run's valuation; Listing.land_use is documented as GIS-backfilled.
        if lu and not (getattr(li, "land_use", None) or "").strip():
            clean = str(lu).strip()
            if clean and not clean.isdigit():
                li.land_use = clean.title() if clean.isupper() else clean
                stats["land_use_filled"] = stats.get("land_use_filled", 0) + 1
        if lu and _is_vacant_land_use(str(lu)):
            if not isinstance(li.raw, dict):
                li.raw = {}
            # idempotent — don't re-stamp on a re-run
            if not li.raw.get("vacant_lot"):
                li.raw["vacant_lot"] = {"land_use": str(lu).strip()[:60], "source": "parcel_cache_landuse"}
                stats["stamped"] += 1
            continue
        # 2026-10-19: a BARE NUMERIC land_use (Horry's DOR code, "101"/"300"/...) never
        # matches the text regex above and never has a published legend (checked live --
        # see parcel_cache.py's improvement_value comment). Fall back to the layer's own
        # improvement-dollar-value field when the cache maps one: zero/no improvement
        # value on a real parcel (acreage or market value present, so this is not a
        # blank/degenerate row) is the same "no structure built" signal this project
        # already uses elsewhere for vacant LAND (see the vacant/condemned investigation's
        # Lincoln/Buncombe note), just read from a dollar field instead of a text flag.
        # Only engages when land_use is ALL DIGITS -- a real text land_use that merely
        # didn't match the VACANT/VAC wordlist is left alone, not silently reinterpreted --
        # UNLESS this county is on the allowlist above (its text land_use is confirmed to
        # carry no vacant/improved signal of its own, live-verified per-county).
        if lu and not str(lu).strip().isdigit() and county not in _TEXT_LANDUSE_SKIP_VACANT_GATE:
            continue
        imprv = (rec or {}).get("improvement_value")
        has_other_signal = (rec or {}).get("market_value") or (rec or {}).get("acreage")
        if (imprv is None and county in _NULL_IMPROVEMENT_VALUE_MEANS_ZERO
                and str(lu).strip() not in _GREENWOOD_NULL_IMPROVEMENT_EXCLUDED_PROPTYPES):
            imprv = 0.0
        if imprv is None or not has_other_signal:
            continue  # no determinate reading -- stay silent, don't guess
        if isinstance(li.raw, dict) and li.raw.get("vacant_lot"):
            continue
        if float(imprv) == 0.0:
            if not isinstance(li.raw, dict):
                li.raw = {}
            # lu is None for a _VALUE_ONLY_NO_LANDUSE county (no land_use field exists at
            # all there) -- omit the key rather than stamp the literal string "None".
            stamp = {"improvement_value": 0, "source": "parcel_cache_improvement_value"}
            if lu:
                stamp["land_use"] = str(lu).strip()[:60]
            li.raw["vacant_lot"] = stamp
            stats["stamped"] += 1
            stats["stamped_by_improvement_value"] += 1
        # improved (imprv > 0): genuinely not a vacant lot. Still record that this row
        # WAS checked (same "a healthy screen that found nothing is still a check"
        # convention gis_fill.py already uses elsewhere) so it reads correctly as
        # improved rather than unchecked.
        elif not (getattr(li, "land_use", None) or "").strip():
            li.land_use = "Improved"
            stats["land_use_filled"] = stats.get("land_use_filled", 0) + 1
    if stats["stamped"] or stats["land_use_filled"]:
        log.info("vacant_landuse.done", **stats)
    return stats
