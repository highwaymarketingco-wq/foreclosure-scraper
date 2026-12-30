"""Heir / estate owner-of-record parcels for SC, read from the already-downloaded
`parcel_cache` SQLite files instead of a live GIS query.

nc_heir_estate_parcels.py (NC statewide + 8 Upstate/broader SC counties) proved the
same owner-of-record retitling signal ("<NAME> HEIRS", "ESTATE OF <NAME>") works
across many SC county GIS layers. But that producer's SC coverage runs through
`enrichment_owner_mailing.COUNTY_GIS`, a DIFFERENT county registry from
`parcel_cache.PARCEL_LAYERS` (the one this project already bulk-downloads for
mailing-address/vacant-lot/comps work). As of 2026-10-19, 18 of parcel_cache's SC
counties carry a cached `owner` column that `nc_heir_estate_parcels.py` never reads at
all (York/Charleston/Beaufort are the only overlap, and those three stay on the live
producer) -- the data was already on disk, just never scanned for this signal.

Live-sampled all 18 (`scripts/` scratch scan, 2026-10-19, pure local, zero network)
with the SAME classifiers nc_heir_estate_parcels.py uses (`_is_decedent`/
`_excluded_row`, imported here, not reimplemented): ~8,100 real decedent-titled
parcels after exclusions, cleanly separated from noise (LLC/HOA/church/bank names,
"REAL ESTATE"/"ESTATES" false positives). Greenville alone came back to 38 after
fixing a real gap the sampling found in the shared classifier (Greenville's cache
spells it "LIFE-ESTATE", hyphen -- see that module's 2026-10-19 comment) -- matching
the ~40 Greenville parcels an entirely separate live check already found and reported
in project_gap_matrix_sweep1_2026-10-18.md. That match is the calibration check for
this module: the same signal, read a different way, lands on the same number.

UPDATE 2026-11-10: nc_heir_estate_parcels.py's `_EXCLUDE` no longer discards
"LIFE ESTATE"/"LIFE-ESTATE" as noise -- DPA treats a living life-tenant as a real,
distinct lead type (buying a remainderman's future interest), not noise. Since this
module imports that file's `_excluded_row` directly rather than reimplementing it,
life-estate rows from these 18 counties now pass through here too; see `_is_life_estate`
below for how they're tagged (never as `"probate"`/`"estate"` -- the owner hasn't died).

Pure-local, no network, no rate-limit risk: reads a SQLite file already on disk. Each
physical parcel is indexed under 1-3 id-format variants in the cache (one row per
variant) -- rows are deduped on (owner, address, acreage, market_value, tax_value,
sale_date) before classification so one parcel emits exactly one Listing.

2026-11-10 AUDIT -- gap_matrix flagged heir/estate detection as "built-but-low-yield"
across most of the footprint and asked whether this module's county coverage is a
too-narrow hardcoded list. It is not: `_candidate_counties()` has NO hardcoded list at
all, by design (see its own docstring) -- it already auto-tracks every SC entry
`parcel_cache` carries with an "owner" field, 23 counties as of this check (grew from
the 2026-10-19 sample's 18/20 on its own, zero code changes, as parcel_cache itself
gained Kershaw/Richland since). The registry worth widening, if any, is
`parcel_cache.PARCEL_LAYERS`/`SC_DUAL_LAYERS` itself, a different file than this one.

Re-checked the remaining ~13 SC counties with no parcel_cache entry at all (Abbeville,
Allendale, Bamberg, Chesterfield, Clarendon, Dillon, Edgefield, Fairfield, Lee, Marion,
Marlboro, McCormick, Newberry): a uniform statewide "Parcels - SC - <County>" ArcGIS
Online catalog (org "GDITAdmin") covering all 46 SC counties looked like an easy add,
but live-checked dead -- every item now 403s "Subscription is canceled, the item is
not accessible". Not addable without fresh, county-by-county discovery of each one's
OWN live GIS, same as every other county here was originally found. See the sibling
nc_heir_estate_parcels.py's own 2026-11-10 note for the live-GIS-side half of this
same audit, including a second, independent re-confirmation that Anderson's owner
field is genuinely null (not just stale) under parcel_cache's own "OWNER" mapping.

NOTE for a future editor: `_candidate_counties()`'s `cfg.get("state") == "SC"` check
only matches PARCEL_LAYERS entries that carry an explicit "state" key (used for
DUAL_STATE_COUNTIES disambiguation). Anderson/Laurens/Oconee/Pickens/Spartanburg all
have "owner" mapped in PARCEL_LAYERS too but carry state=None (they don't need
disambiguating) and so never surface as a candidate here. Harmless today only because
4 of those 5 are already covered live by nc_heir_estate_parcels.py's _HEIR_COUNTIES
and the 5th (Anderson) is the confirmed dead end above -- but widening this filter
without ALSO widening _ALREADY_LIVE_COVERED would silently double-source those 4.

2026-11-16 GAP_MATRIX SWEEP -- 34 of the 39 "sourced-not-built" heir_estate cells
gap_matrix flagged this day were SC. Split them against this module's own real,
live `_candidate_counties()` (not the stale hand-copied list from an old note) rather
than assume every flagged county needs a brand-new source:

  20 of the 34 (Aiken, Barnwell, Berkeley, Calhoun, Chester, Colleton, Darlington,
  Dorchester, Florence, Georgetown, Greenville, Hampton, Horry, Jasper, Lancaster,
  Lexington, Orangeburg, Saluda, Sumter, Williamsburg) are ALREADY in
  `_candidate_counties()` today -- this module already runs for every one of them,
  no code change needed. A direct board_stream audit (read-only, this same day)
  found this producer has ALREADY published real rows for every single one of
  them -- and the row counts match gap_matrix's own `est_rows_affected` for that
  cell almost exactly (e.g. Colleton 1,817 published vs. 1,817 flagged, Sumter
  1,339 vs. 1,339, Berkeley 716 vs. 716). The mechanism is not missing or broken
  for these 20 -- the real leads are already on the board. Re-deriving gap_matrix
  fresh the same way (scripts/gap_matrix.py --no-verifiers) reproduced the same
  flag against the same live board, so this is not simply an hour-old snapshot
  either; it did not resolve on a fresh pass, and the exact cause of the
  mismatch between gap_matrix's own credit-function count and the real board
  count for this column was not run down further this session -- flagged here so
  a future editor does not re-discover "sc_heir_estate_parcel_cache doesn't cover
  county X" from the matrix alone without first checking the real board, the way
  this note now does.

  The other 14 (the 13 listed in the 2026-11-10 note above + Cherokee) genuinely
  have no parcel_cache entry. Live-reprobed each one's OWN county GIS host (not
  the dead GDITAdmin catalog re-checked above -- the vendor site next_action
  itself names): 7 (Cherokee, Clarendon, Bamberg, Abbeville, Allendale, Lee on
  qpublic.schneidercorp.com; Fairfield on beacon.schneidercorp.com -- both
  Schneider Corp products) answer with a Cloudflare "Just a moment..." bot-check
  (HTTP 403) on a plain unauthenticated GET -- a real wall, not an unbuilt
  source; consistent with Cherokee's existing "qPublic-only, no ArcGIS layer"
  note elsewhere in this project. 5 (Dillon, Marlboro, Chesterfield, McCormick,
  Marion -- all on the shared "<county>sc.wthgis.com" platform) answered the
  standard ArcGIS REST discovery paths (/arcgis/rest/services, /server/rest/
  services) with a plain generic 404, not a wall -- inconclusive without
  deeper, county-specific discovery of whatever path or product that GIS
  platform actually uses, not attempted this pass. Newberry's custom domain
  (map.newberrycounty.net) did not respond to either path. Edgefield's
  qpublic.net (note: a DIFFERENT host than the Schneider Corp qpublic.
  schneidercorp.com above) answered 200 or an ordinary HTML search page, not a
  wall -- reachable but not explored further this pass; still genuinely
  unbuilt, not confirmed addable.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Iterable

import structlog

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind
from ... import parcel_cache
from ..counties_nc.nc_heir_estate_parcels import (
    _excluded_row,
    _heir_names,
    _is_decedent,
    _is_life_estate,
    _HEIR_TOKEN,
)

log = structlog.get_logger()

#: SC counties already served live by nc_heir_estate_parcels.py's own
#: `_HEIR_COUNTIES` (enrichment_owner_mailing.COUNTY_GIS, a different registry from
#: parcel_cache) -- never double-source the same county from two producers.
_ALREADY_LIVE_COVERED = frozenset({"York", "Charleston", "Beaufort"})

#: Every parcel_cache SC county (PARCEL_LAYERS + the SC half of SC_DUAL_LAYERS) whose
#: `map` carries an `owner` field, minus the three already live-covered above.
#: Resolved at import time from parcel_cache's own config, not hand-copied, so a county
#: added to parcel_cache with an owner field is picked up here automatically.
def _candidate_counties() -> tuple[str, ...]:
    out: set[str] = set()
    for name, cfg in parcel_cache.PARCEL_LAYERS.items():
        if cfg.get("state") == "SC" and "owner" in (cfg.get("map") or {}):
            out.add(name)
    for name, cfg in parcel_cache.SC_DUAL_LAYERS.items():
        if "owner" in (cfg.get("map") or {}):
            out.add(name)
    return tuple(sorted(out - _ALREADY_LIVE_COVERED))


#: Columns read from the cache's `parcels` table (all live in parcel_cache._COLS),
#: plus the table's own `id` (one of the county's id_fields, re-keyed per variant).
_READ_COLS = ("owner", "address", "owner_mailing", "acreage", "market_value",
              "tax_value", "sale_date", "land_use")
#: The dedup key: a physical parcel's 1-3 id-variant rows share identical values here
#: (they are the SAME source record, just re-keyed by id format), so grouping on this
#: tuple collapses variants to one row per real parcel without needing to know each
#: county's own id_fields order.
_DEDUP_COLS = ("owner", "address", "acreage", "market_value", "tax_value", "sale_date")


def _county_rows(county: str) -> list[dict]:
    """One deduped row per physical parcel for `county`'s cache, or [] if the cache
    file is missing/unreadable (never raises -- a missing cache is a skip, not a
    scraper failure).

    `id` is picked as the SHORTEST of each physical parcel's 1-3 id-variant strings
    (observed live across Berkeley/Sumter/Dorchester/Horry: the zero-expanded long
    form is always a variant of a shorter dashed/undashed form that matches the
    board's own parcel_id convention for that county -- a best-effort pick, not
    verified per-county the way parcel_cache.py's own per-county comments are, so a
    county whose convention differs just gets an id string that still identifies the
    right physical parcel for GIS/cache re-lookup even if it isn't the exact string
    another board row for the same parcel already uses).
    """
    try:
        path = parcel_cache._db_path(county, "SC")  # noqa: SLF001
    except Exception:  # noqa: BLE001 - no SC layer configured for this name
        return []
    if not path.exists():
        return []
    cols_sql = ", ".join(_READ_COLS)
    groups: dict[tuple, dict] = {}
    try:
        con = sqlite3.connect(str(path))
        try:
            rows = con.execute(
                f"SELECT id, {cols_sql} FROM parcels "
                "WHERE owner IS NOT NULL AND owner != ''"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:  # noqa: BLE001 - a corrupt/locked cache is a skip
        log.warning("sc_heir_cache.read_fail", county=county, error=str(exc)[:160])
        return []
    for row in rows:
        pid, *rest = row
        if parcel_cache.holds_assessed_value(county, path):
            rest = [None if c in ("market_value", "tax_value") else v for c, v in zip(_READ_COLS, rest)]
        key = tuple(dict(zip(_READ_COLS, rest)).get(c) for c in _DEDUP_COLS)
        existing = groups.get(key)
        if existing is None:
            rec = dict(zip(_READ_COLS, rest))
            rec["_id"] = pid
            groups[key] = rec
        elif pid and (not existing.get("_id") or len(str(pid)) < len(str(existing["_id"]))):
            existing["_id"] = pid
    return list(groups.values())


def _parse_iso_date(v) -> datetime | None:
    if not v:
        return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt)
        except ValueError:
            continue
    return None


class SCHeirEstateParcelCache(BaseScraper):
    slug = "counties_sc.sc_heir_estate_parcel_cache"
    name = "SC Heir / Estate Owner-of-Record Parcels (parcel_cache, dateless)"
    category = "motivated_seller"
    expected_min_count = 5
    # Pure local SQLite reads across ~18 counties (largest, Horry, is ~280k deduped
    # owner rows) -- no network wait, but still generous: a slow disk / cold cache
    # file should not look like a scraper failure.
    timeout_s = 120.0
    requires_apify = False
    optional = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.run_stats: dict = {"counties": 0, "rows_read": 0, "kept": 0}

    async def fetch(self) -> Iterable[Listing]:
        out = self.partial
        for county in _candidate_counties():
            rows = _county_rows(county)
            if not rows:
                continue
            self.run_stats["counties"] += 1
            self.run_stats["rows_read"] += len(rows)
            kept = 0
            cfg = parcel_cache.resolve_layer_cfg(county, "SC") or {}
            source_url = cfg.get("url") or ""
            for rec in rows:
                owner = (rec.get("owner") or "").strip()
                if not owner:
                    continue
                owner_fields = [owner]
                is_life_estate = _is_life_estate(owner_fields)
                if not is_life_estate and (
                        not _is_decedent(owner_fields) or _excluded_row(owner_fields)):
                    continue
                mailing = rec.get("owner_mailing")
                mail = str(mailing).strip() if mailing else None
                # Same convention as enrichment_vacant_landuse.py: a bare numeric DOR
                # code (Horry's LandUseCode) is not human-readable text, so it is never
                # written to Listing.land_use -- left for that enrichment's own
                # improvement-value-based reading instead.
                lu_raw = str(rec.get("land_use") or "").strip()
                lu = lu_raw if (lu_raw and not lu_raw.isdigit()) else None
                deed = _parse_iso_date(rec.get("sale_date"))
                li = Listing(
                    source=self.slug,
                    source_url=source_url,
                    acreage=rec.get("acreage"),
                    market_value=rec.get("market_value"),
                    tax_value=rec.get("tax_value"),
                    land_use=lu,
                    listing_type=ListingType.ESTATE_LEAD,
                    property_kind=PropertyKind.UNKNOWN,
                    state="SC",
                    county=county,
                    street_address=(rec.get("address") or None),
                    parcel_id=(str(rec["_id"]).strip() if rec.get("_id") else None),
                    defendant=owner,
                    # the roll's sale_date is the LAST DEED, not a coming sale
                    sale_date=None,
                    description=(
                        f"Life estate owner of record ({owner}) in {county} County, SC"
                        if is_life_estate else
                        f"Heir/estate owner of record ({owner}) in {county} County, SC"
                    ),
                    first_seen=datetime.utcnow(),
                    last_seen=datetime.utcnow(),
                    raw={
                        "heir_estate": {
                            "owner_of_record": owner,
                            "heir_names": _heir_names(owner_fields),
                            "mailing": mail,
                            "match": ("life_estate" if is_life_estate else
                                       "heirs" if _HEIR_TOKEN.search(owner) else "estate"),
                            "life_estate": is_life_estate,
                            "source": "parcel_cache",
                            **({"last_deed_date": deed.date().isoformat()} if deed else {}),
                        },
                        "relationship_signal": {
                            "kind": "life_estate" if is_life_estate else "probate",
                            "keyword": ("life_estate_owner_of_record" if is_life_estate else
                                        "heir_estate_owner_of_record"),
                            "source": self.slug,
                        },
                        **({"life_events": ["life_estate"]} if is_life_estate else {}),
                    },
                )
                out.append(li)
                kept += 1
            self.run_stats["kept"] += kept
            log.info("sc_heir_cache.county", county=county, rows=len(rows), kept=kept)
        log.info("sc_heir_cache.done", listings=len(out), **self.run_stats)
        return out


if __name__ == "__main__":
    import asyncio

    async def _main() -> None:
        s = SCHeirEstateParcelCache()
        rows = await s.safe_run()
        print(f"outcome={s.last_outcome} count={len(rows)} stats={s.run_stats}")
        for li in rows[:12]:
            print(f"  {li.county:12} {(li.defendant or '')[:40]:40} "
                  f"situs={(li.street_address or '')[:34]}")

    asyncio.run(_main())
