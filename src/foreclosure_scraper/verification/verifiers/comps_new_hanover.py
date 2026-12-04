"""comps, New Hanover County NC: do the board's sold comps match the county's own record of
those sales? The SAME drift detector as comps_buncombe.py/comps_mecklenburg.py/comps_henderson.py/
comps_laurens.py/comps_gaston.py/comps_lincoln.py/comps_rutherford.py (read any of their
docstrings for the full rationale). This module exists because gap_matrix's own gap_list shows
`comps` as built-not-verified for New Hanover.

THE ARCHITECTURE WRINKLE THIS MODULE EXISTS TO SOLVE. Every sibling county above has ONE plain
combined situs column (PHYSICAL_ADDR, PHYSSTRADD, PHYSICALADDR, ...) that a single
`UPPER(<col>) LIKE '<house> <street>%'` can match against. New Hanover's usable layer (below) has
NO such column -- the situs is split across ADRNO (house number, esriFieldTypeInteger),
ADRDIR (direction, optional, e.g. "N"/"S", often blank), ADRSTR (street name, e.g. "CRESTWOOD"),
ADRSUF (street suffix, e.g. "DR"/"CT"), UNITNO (optional unit) and CITYNAME. This is the SAME
split-column shape `enrichment_arcgis.py` already solves for Brunswick NC (its
`_BRUNSWICK_CONCAT` sentinel + `_stitch_situs`/`_concat_fields` machinery, built for owner/value
enrichment, NOT comps) -- read there for the PATTERN (pin the house-number column with its own
equality, LIKE the street-name column separately), not copied verbatim: that machinery rebuilds a
full situs string for DISPLAY, which this module never needs (every sibling verifier echoes back
the BOARD's own claimed address string in evidence, never the county's), and ADRNO here is a real
ArcGIS Integer field (Brunswick's HouseNumber is a string), so the house-number side of the WHERE
is a bare numeric equality, not a quoted string compare.

THE SOURCE. `https://gis.nhcgov.com/server/rest/services/Layers/IASTAX/MapServer/1` -- an
UNREGISTERED SIBLING of the layer `enrichment_arcgis.py` DOES register for New Hanover
(`Layers/IASTAX/MapServer/0`, see its NC_GIS entry: "Geometry + PID/PIN only on this layer (no
owner/value/situs)"). Confirmed live 2026-12-04: MapServer/0 ("Parcel_Polygon") is a Feature
Layer with ONLY OBJECTID/PID/PIN/MAPID/MAPIDKEY/FTR_CODE/SUBIDKEY/ACRES/geometry -- no
address/price/date field at all, a dead end for comps exactly as that file's own comment says.
MapServer/1 ("IASTAX") is its sibling: `type: "Table"` (a non-spatial ArcGIS object, NOT a
Feature Layer -- it carries no `geometryType` and no `Shape` field) but queryable through the
identical `?f=json` / `/query?where=...` REST contract every other layer in this codebase uses.
A further sibling, `Layers/Parcels/MapServer/0`, was also checked live and ruled out (same
geometry-only shape as MapServer/0 here).

Live-queried `?f=json` on MapServer/1's own schema, then re-verified with real WHERE/
returnCountOnly queries against the full 116,021-row table (2026-12-04):
  - ADRNO (esriFieldTypeInteger), ADRDIR/ADRSTR/ADRSUF/UNITNO/CITYNAME (esriFieldTypeString) --
    the split situs described above. ADRNO IS NULL on 4,027 rows (3.5%) and ADRSTR IS NULL/''
    on 2,359 (2.0%) -- parcels with no usable situs this module can ever address-match, which
    simply never appear as a WHERE hit (not a bug: a comp naming one of them resolves
    `unresolvable` via the same not-found path every sibling already uses for a genuine miss).
  - SALE_PRICE (esriFieldTypeString, length 20) -- a PLAIN DIGIT STRING, not the numeric
    esriFieldTypeDouble Gaston/Mecklenburg/Henderson/Rutherford have, nor Lincoln's
    esriFieldTypeInteger. Confirmed live: `SALE_PRICE LIKE '%,%'` and `SALE_PRICE LIKE '%$%'`
    both return 0 of 116,021 rows -- no comma/dollar-sign formatting anywhere, so
    `float(str(v))` parses every populated value directly, no stripping needed (unlike
    Laurens's comma-formatted Sale_Price). Non-null, non-zero on 70,468/116,021 rows (60.7%) --
    SALE_PRICE IS NULL on 1,060, SALE_PRICE='0' on 44,493, SALE_PRICE='' on 0.
  - SALE_DATE (esriFieldTypeString, length 19), format "YYYY-MM-DD HH:MM:SS" (e.g.
    "2026-12-01 00:00:00") -- a FOURTH distinct date-field shape in this vein (after
    Gaston/Mecklenburg/Henderson/Rutherford's epoch-millisecond esriFieldTypeDate, Lincoln's
    slash-delimited MM/DD/YYYY string and Laurens's bare YYYYMMDD string), but the simplest to
    parse: the first 10 characters are already ISO, `date.fromisoformat(s[:10])`. Freshness
    confirmed live into 2026-12-01/12-02 -- the freshest layer found in this vein so far, well
    inside the 180-day comps window.
  - SALE_BOOK/SALE_PAGE (both esriFieldTypeString length 20, zero-padded e.g. "006889"/"001565")
    -- populated on the SAME 114,961 rows as SALE_PRICE/SALE_DATE. Same multi-parcel-deed guard
    every comps verifier uses.
  - SALE_INSTRUMENT (esriFieldTypeString length 20) exists -- 44 distinct codes observed live
    (WD/QC/SW/AF/EA/OB plus **/AGMT/AM/AOM/BLA/BS/CA/CD/D/DC/DF/DG/DOI/DT/DV/ED/EF/GS/IOR/JD/LP/
    LW/M/MEMO/NC/NOT/NW/OR/PA/REN/ROW/SA/SD/SP/TD/TOC/TR/WR/null/""), FAR more than Lincoln's own
    QUALIFIEDCODE legend problem (~29 codes) and no published legend found either -- NOT
    requested or gated on, the exact same judgment call Lincoln's own module docstring makes
    about QUALIFIEDCODE (an empirical nominal-price floor is the right tool here, not a guess
    at an unpublished code's meaning).
  - No excise-tax-stamps field exists on this layer (unlike Buncombe/Rutherford's
    Stamps/Revenue_Stamp) -- SALE_PRICE alone is the price signal, same as Gaston/Lincoln/
    Laurens/Henderson/Mecklenburg.
  - No ZIP/municipality boundary field suitable for a not-found escalation -- CITYNAME exists
    but is never requested (see NO BOUNDARY SIGNAL below); MUNI is a coded field on the layer,
    not a situs ZIP, and was not sampled.

NOMINAL-PRICE FLOOR, MEASURED LIVE FOR THIS COUNTY (2026-12-04), NOT COPIED FROM A SIBLING:
`CAST(SALE_PRICE AS float) > 0 AND CAST(SALE_PRICE AS float) <= 100` returns 26 of 70,468
non-zero-populated rows (0.037%) -- comfortably under Rutherford's own "well under 0.1%" bar and
in the same genuinely-clean territory as Gaston (26/118,239) and Lincoln (3/57,148). NOMINAL_
PRICE_FLOOR is kept at the SAME $100 every other county in this vein uses, now independently
confirmed for New Hanover rather than assumed: `SALE_PRICE='100'` alone accounts for 24 of the 26.

TWO GARBAGE SALE_DATE ROWS EXIST ("3025-06-24 00:00:00" on PARID R01800-007-258-000, "2029-03-27
00:00:00" on R05009-004-018-004) but both carry SALE_PRICE='0' -- confirmed live. Neither needs
special-casing: `date.fromisoformat` parses year 3025/2029 without error (Python's `date` allows
years 1-9999), so `_sale_date()` returns a real (if absurd) date rather than None, but
`check_comp()`'s own date-gap check (inherited unchanged from comps_gaston.py/comps_rutherford.py,
and run BEFORE the price check) already rejects a centuries-wide gap against any sane
`claimed_sold_date` as `later_sale_on_record` well before the price check is ever reached -- and
even if some future comp's claimed date were itself absurd enough to land inside tolerance, the
SALE_PRICE=0 on both rows would still resolve `no_price_on_record` right after. Belt AND
suspenders, inherited for free from the sibling template, not a case this module added logic for.

ONE ROW PER PARCEL, NOT ONE ROW PER ADDRESS. `CUR='Y'` on literally 100% of the 116,021 rows
(confirmed live) -- this table carries the CURRENT record for each PARID only, never a multi-year
sale history to additionally disambiguate within (the same single-latest-deed shape every
sibling's date-tolerance check already assumes for ITS layer). That does NOT mean one row per
ADDRESS: house number + street name is NOT guaranteed unique to one parcel here, unlike every
sibling's single combined field (condo/subdivided-lot buildings share one street address across
many PARIDs -- confirmed live via a GROUP BY ADRNO,ADRSTR statistics query: 1,721 address pairs
return exactly 2 parcels, up to 171 for "2700 Lumina", a condo tower -- none of it visible in
ADRNO/ADRSTR alone, since UNITNO is the only column that actually distinguishes them and this
module never queries or filters on it). `check_comp()`'s multi-candidate branch (unchanged from
comps_gaston.py/comps_rutherford.py: disambiguate by whichever candidate's SALE_DATE sits closest
to the comp's claimed `sold_date`, refuse to guess on a genuine tie) is therefore NOT a
copy-pasted precaution here -- it is load-bearing. Live-verified real case: "1903 Legare Ct"
returns PARID R06007-004-003-033 (SALE_DATE 2022-09-01, SALE_PRICE 495000, WD) AND PARID
R06007-004-003-000 (SALE_DATE 2005-06-02, SALE_PRICE 0, EA) for the identical ADRNO=1903/
ADRSTR='LEGARE' pair -- a comp claiming a 2022-09 sale correctly date-pins the first and ignores
the second, never averaging or guessing between them.

THE WHERE CLAUSE ITSELF -- THE PART THAT IS GENUINELY NEW. `street_where()` below is this
module's own analog of comps_gaston.py's `street_where()`, built from `xc.parse_address()`'s
parsed `{house, direction, street, street_type}` the same way every sibling already does, but
emitting TWO column predicates joined by AND instead of one LIKE on a combined field:
`ADRNO=<house>` (bare integer equality -- `parse_address()`'s own `_HOUSE_RE` guarantees
`parts['house']` is pure digits, and ADRNO being a real Integer field means no quoting and no
risk of a numeric-prefix false match an equivalent string LIKE could have) AND
`UPPER(ADRSTR) LIKE '<street>%'` (case-insensitive prefix, the SAME convention every sibling
uses on its own combined field). TRIED AND REJECTED: folding ADRSUF into the WHERE too (e.g.
`AND ADRSUF='DR'`) -- `parse_address()` already normalizes a spelled-out suffix ("Drive") to the
same abbreviation ADRSUF stores ("DR") via its own `_EXTRA_TYPES` table, so it would often be
harmless, but the live research behind this module found no case where it was NEEDED and every
sibling's own precedent (Rutherford/Gaston's `street_where` docstrings) explicitly prefers the
MORE PERMISSIVE query as primary, falling back to broader only when the tight query comes up
empty -- so ADRSUF is read back from the matched row for `match_basis` bookkeeping only (the
field isn't even requested) and never constrains the WHERE. `broad=True` (the standard fallback
every sibling's own `street_where` already has, tried only when the primary query returns
nothing): the single longest word of the street, same convention, now anchored on ADRSTR instead
of a combined field. Live-verified real broad-fallback case: a comp spelled "238 Old Crestwood
Dr" (the qualifier "Old" the board text adds, not present in the county's own ADRSTR='CRESTWOOD')
misses on the primary query (`ADRNO=238 AND UPPER(ADRSTR) LIKE 'OLD CRESTWOOD%'`, confirmed live:
zero rows) and correctly recovers via broad (`UPPER(ADRSTR) LIKE 'CRESTWOOD%'`, confirmed live:
the real parcel, PARID R04317-012-016-000, SALE_PRICE 522500, SALE_DATE 2026-12-01).

THE OTHER NEW WRINKLE, AND A FIX THAT WAS TRIED AND REVERTED after it was caught live. `xc.
parse_address()`'s own `_DIRECTIONS` set recognizes only an ALREADY-ABBREVIATED leading
direction word (N/S/E/W/NE/NW/SE/SW) and splits it into `parts['direction']`, leaving
`parts['street']` direction-free. For every sibling this never mattered: their one combined
field holds the direction as part of the same string regardless of whether `parts['street']`
includes it or not, since the whole point is a single LIKE over that one field. New Hanover's
ADRSTR excludes direction ENTIRELY (it lives on its own ADRDIR column) -- so a comp spelled
with the direction written OUT IN FULL ("238 North Crestwood Dr" rather than the already-
abbreviated "238 N Crestwood Dr" the real county record and this module's own live fixture both
use) leaves `parts['street'] == "NORTH CRESTWOOD"` (`parse_address()` has no rule for the
unabbreviated form), and the real `ADRSTR='CRESTWOOD'` row's primary query misses (confirmed
live: `ADRNO=238 AND UPPER(ADRSTR) LIKE 'NORTH CRESTWOOD%'` returns zero rows).

An EARLIER version of this module added a helper that stripped a leading spelled-out direction
word from `parts['street']` before either query, specifically to paper over that miss. Live-
testing that "fix" against the full table caught a real regression before it shipped: New
Hanover has 340 real, populated ADRSTR values that themselves START WITH "NORTH"/"SOUTH"/
"EAST"/"WEST" as part of the OFFICIAL street name, not a direction qualifier -- confirmed live,
with ADRDIR correctly NULL on every one of them: "NORTH CAROLINA" (807 North Carolina Ave,
SALE_PRICE 850000, SALE_DATE 2021-04-14, among others), "NORTH BEND", "NORTH HILLS", "NORTH
RIDGE", "NORTH COUNTY", "SOUTH BRANCH", "SOUTH CAROLINA" (213 "NORTH %" rows, 103 "SOUTH %", 6
"EAST %", 18 "WEST %"). Stripping the leading word for one of THESE would have turned a comp
for "807 North Carolina Ave" into a search for `UPPER(ADRSTR) LIKE 'CAROLINA%'` -- missing the
real `ADRSTR='NORTH CAROLINA'` row entirely (a false not_found), with no sibling's own test
suite able to catch it since no sibling's combined field ever has this ambiguity. The helper and
its direction table were removed; `street_where()` passes `parts['street']` straight through,
UNMODIFIED, exactly like every sibling's own version does.

Removing that helper does not reopen the "238 North Crestwood Dr" gap it was built for: the
PRIMARY query still misses (confirmed live, as above), but the BROAD fallback -- the same
longest-single-word fallback every sibling's own `street_where()` already has, completely
unmodified here -- recovers it for free: "NORTH CRESTWOOD".split() -> the longest word is
"CRESTWOOD" (9 letters, beating "NORTH"'s 5), so `broad=True` computes
`UPPER(ADRSTR) LIKE 'CRESTWOOD%'` and finds the real parcel (confirmed live). The one scenario
broad mode could theoretically get wrong -- a genuine "NORTH ___" street whose OWN longest word
also happens to equal what a spelled-out-direction comp's longest word would be -- was not found
in the live sample above (every "NORTH ___"/"SOUTH ___" name sampled has a second word at least
as distinctive as the first), and in any case is the SAME class of residual risk the broad
fallback already carries for every sibling (a spelling difference broad mode cannot perfectly
disambiguate), not a new one this module introduces.

NO BOUNDARY SIGNAL USED, DELIBERATELY. No ZIP or in-county-municipality field was sampled for a
border-county allowlist (New Hanover borders Pender and Brunswick, plus the Atlantic -- a
different kind of border than most of this vein's land-locked counties). Following Gaston's/
Rutherford's/Lincoln's own documented precedent for exactly this situation: a not-found comp
here ALWAYS resolves `unresolvable`, never a hard refute. Caution where a boundary check hasn't
been built, not a corner cut on the match/mismatch side (the live checks above, plus the real
crestwood/legare cases, confirm that side is sound).

WHICH ROWS (applies). NC New Hanover rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: addresses and prices only -- OWN1/OWNER_NUM/OWNER_STREET/OWNER_STREETTYPE/OWNER_DIR/
OWNER_UNITDESC/OWNER_UNITNO/OWNER_CITY/OWNER_STATE/OWNER_ZIP/OWNER_COUNTRY/OWNER_ADDR1/
OWNER_ADDR2/OWNER_ADDR3 (owner identity and mailing address, confirmed present on this same
layer) are never requested or published. UNITNO and CITYNAME are also never requested (see THE
WHERE CLAUSE ITSELF above and NO BOUNDARY SIGNAL above) even though neither is personal data.
"""
from __future__ import annotations

import hashlib
import json
import weakref
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from ... import enrichment_gis_sale_crosscheck as xc
from ..core import VerificationResult, result

SIGNAL = "comps"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 14
SOURCE = ("New Hanover County NC parcel tax layer "
          "(gis.nhcgov.com Layers/IASTAX, MapServer/1 'IASTAX' table)")
GOVERNS: tuple[str, ...] = ()
DETAIL_KEYS = ("comps",)
ROW_SUMMARY_EXCLUDE = ("owner_name",)

#: enrichment_comps' sold pool: scrape_property(listing_type="sold", past_days=180) -- the
#: same window every comps verifier shares, pinned by a test in each module.
FRESHNESS_WINDOW_DAYS = 180
PRICE_TOLERANCE = xc.PRICE_DISAGREEMENT_TOLERANCE
DATE_TOLERANCE_DAYS = xc.DATE_TOLERANCE_DAYS
#: a comp sale this recent may not be on the layer yet
RECORDING_LAG_DAYS = 90
#: defensive floor only -- live-measured 2026-12-04 FOR THIS COUNTY (see module docstring): 26 of
#: 70,468 non-zero-populated SALE_PRICE rows (0.037%) sit at or below this floor, in the same
#: genuinely-clean territory as Gaston (26/118,239) and Lincoln (3/57,148). Kept at their same
#: $100 value because the data independently earns it here too, not copied unverified.
NOMINAL_PRICE_FLOOR = 100.0

LAYER_QUERY = ("https://gis.nhcgov.com/server/rest/services/"
              "Layers/IASTAX/MapServer/1/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: split situs (ADRNO/ADRDIR/ADRSTR/ADRSUF -- see module docstring's THE WHERE CLAUSE ITSELF) plus
#: sale columns only -- never OWN1/OWNER_NUM/OWNER_STREET/OWNER_STREETTYPE/OWNER_DIR/
#: OWNER_UNITDESC/OWNER_UNITNO/OWNER_CITY/OWNER_STATE/OWNER_ZIP/OWNER_COUNTRY/OWNER_ADDR1/
#: OWNER_ADDR2/OWNER_ADDR3 (owner identity or mailing address, personal data this verifier never
#: requests), and never UNITNO/CITYNAME (not used for matching or boundary -- see docstring).
_FIELDS = "ADRNO,ADRDIR,ADRSTR,ADRSUF,SALE_PRICE,SALE_DATE,SALE_BOOK,SALE_PAGE"
RESULT_COUNT = "10"

_NAME = __name__.rsplit(".", 1)[-1]

_COMP_FIELDS = ("address", "status", "reason", "board_price", "county_price", "delta",
               "delta_pct", "claimed_sold_date", "deed_date", "date_gap_days", "county_pin",
               "match_basis", "candidates", "county_correction_applied", "homeharvest_price",
               "deed", "deed_parcels", "county_sales_matching", "error")
_TOP_FIELDS = ("layer", "as_of", "price_tolerance_pct", "date_tolerance_days",
              "freshness_window_days", "comp_set_id", "comps_total", "comps_matched",
              "comps_mismatched", "comps_not_found", "comps_unresolvable",
              "comps_lookup_failed", "comps_outside_window", "newest_comp_sold",
              "window_ends", "reason", "requests_this_row")


# ---------------------------------------------------------------------------
# which rows
# ---------------------------------------------------------------------------

def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def comps_of(row: Any) -> list[dict]:
    raw = _get(row, "raw")
    comps = raw.get("comps") if isinstance(raw, dict) else None
    if not isinstance(comps, list):
        return []
    return [c for c in comps if isinstance(c, dict)]


def applies(row: dict) -> bool:
    if str(_get(row, "state") or "").strip().upper() != "NC":
        return False
    county = str(_get(row, "county") or "").strip().lower()
    if county.endswith(" county"):
        county = county[: -len(" county")]
    if county != "new hanover":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """New Hanover has NO single combined situs column (see module docstring's THE WHERE CLAUSE
    ITSELF) -- ADRNO (house number, esriFieldTypeInteger -- confirmed live, a bare integer
    equality, no quoting) and ADRSTR (street name, confirmed live e.g. "CRESTWOOD") are separate
    columns. `parts['street']` is passed straight through, UNMODIFIED -- deliberately NOT
    stripping a leading direction word some other representation might treat as a qualifier
    (see module docstring's THE OTHER NEW WRINKLE for the real live regression that caught: 340
    real ADRSTR values genuinely START with "NORTH"/"SOUTH"/"EAST"/"WEST" as part of the street
    name itself). `broad`: just the longest word of the street (the SAME fallback every sibling
    verifier's own street_where() already has, now anchored on ADRSTR instead of one combined
    field) -- this is what recovers a comp whose street spelling differs from the county's,
    including a spelled-out direction the county splits into its own ADRDIR column (live-
    verified real case: "238 Old Crestwood Dr" and "238 North Crestwood Dr" both miss the
    primary query but the real parcel's ADRSTR='CRESTWOOD' is recovered this way)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return f"ADRNO={int(parts['house'])} AND UPPER(ADRSTR) LIKE '{_esc(street)}%'"


def query_url(where: str) -> str:
    return LAYER_QUERY + "?" + urlencode({"where": where, "outFields": _FIELDS,
                                          "returnGeometry": "false", "f": "json",
                                          "resultRecordCount": RESULT_COUNT})


# client -> {where: ("ok", [attrs]) | ("error", msg)}; dies with the sweep's client.
_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()


def _cache(client: Any) -> dict:
    try:
        return _RUNS.setdefault(client, {})
    except TypeError:                       # not weak-referenceable: no sharing
        return {}


def count_url(where: str) -> str:
    return LAYER_QUERY + "?" + urlencode({"where": where, "returnCountOnly": "true", "f": "json"})


async def _query(client: Any, where: str, counter: list, *, count: bool = False
                 ) -> tuple[str, Any]:
    """("ok", [attribute dicts]) or, count=True, ("ok", n); ("error", message) on a failure.
    One request per distinct query per sweep run."""
    cache = _cache(client)
    key = ("count:" if count else "rows:") + where
    if key in cache:
        return cache[key]
    counter[0] += 1
    try:
        data = await client.get_json(count_url(where) if count else query_url(where))
        if not isinstance(data, dict) or data.get("error"):
            err = (data or {}).get("error") if isinstance(data, dict) else type(data).__name__
            out: tuple[str, Any] = ("error", f"ArcGIS error: {str(err)[:160]}")
        elif count:
            out = ("ok", int(data["count"]))
        else:
            out = ("ok", [f.get("attributes") or {} for f in (data.get("features") or [])
                          if isinstance(f, dict)])
    except Exception as exc:  # noqa: BLE001 - the comp answers lookup_failed
        out = ("error", f"{type(exc).__name__}: {str(exc)[:160]}")
    cache[key] = out
    return out


# ---------------------------------------------------------------------------
# one comp
# ---------------------------------------------------------------------------

def _num(v: Any) -> Optional[float]:
    """Plain float parse for the comp's OWN board-side numbers (sold_price,
    sold_price_homeharvest -- already-numeric JSON values from enrichment_comps, not ArcGIS
    fields)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _sale_price(v: Any) -> Optional[float]:
    """SALE_PRICE is a plain digit STRING on this layer (esriFieldTypeString, length 20) --
    confirmed live 2026-12-04 across the full 116,021-row table: zero comma- or dollar-sign-
    formatted values anywhere (two full-table returnCountOnly probes, one per punctuation mark,
    both returned 0), so `float(str(v))` parses every populated value directly -- no stripping
    needed, unlike Laurens's comma-formatted Sale_Price. Returns None for zero/missing/unparsable
    AND for nominal-consideration deeds below NOMINAL_PRICE_FLOOR (see module docstring: this
    layer is genuinely clean, independently measured for New Hanover, but a defensive floor is
    kept anyway)."""
    try:
        f = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _sale_date(v: Any) -> Optional[date]:
    """SALE_DATE is a plain STRING here (esriFieldTypeString, length 19), format
    "YYYY-MM-DD HH:MM:SS" (e.g. "2026-12-01 00:00:00") -- confirmed live 2026-12-04, a FOURTH
    distinct date-field shape in this vein (after Gaston/Mecklenburg/Henderson/Rutherford's
    epoch-millisecond esriFieldTypeDate, Lincoln's MM/DD/YYYY string and Laurens's bare YYYYMMDD
    string) but the simplest to parse: the first 10 characters are already ISO."""
    s = str(v or "").strip()
    if len(s) < 10:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _done(view: dict, status: str, reason: Optional[str] = None) -> dict:
    view["status"] = status
    if reason:
        view["reason"] = reason
    return view


async def _not_found(view: dict) -> dict:
    """No parcel at the comp's address. No ZIP/municipality field was observed on this layer
    (see module docstring's NO BOUNDARY SIGNAL USED section) -- a not-found comp here ALWAYS
    resolves `unresolvable`, never a hard refute, the same conservative choice comps_gaston.py
    and comps_rutherford.py made for the same reason."""
    return _done(view, "unresolvable", "not_found_no_boundary_signal")


async def check_comp(comp: dict, client: Any, counter: list, today: date) -> dict:
    addr = str(comp.get("address") or "").split(",")[0].strip()
    claimed = xc.parse_any_date(comp.get("sold_date"))
    board_price = _num(comp.get("sold_price"))
    view: dict[str, Any] = {"address": addr or None, "board_price": board_price,
                            "claimed_sold_date": claimed.isoformat() if claimed else None}
    corrected = comp.get("sold_price_homeharvest") is not None
    if corrected:
        view["county_correction_applied"] = True
        view["homeharvest_price"] = _num(comp.get("sold_price_homeharvest"))
    if not addr:
        return _done(view, "unresolvable", "no_address")
    parts = xc.parse_address(addr)
    if parts is None:
        if xc._MULTI_PARCEL_RE.match(addr):
            return _done(view, "unresolvable", "multi_parcel_address")
        m = xc._HOUSE_RE.match(addr)
        if m and xc.is_placeholder_house(m.group(1)):
            return _done(view, "unresolvable", "placeholder_house_number")
        return _done(view, "unresolvable", "no_house_number")

    where = street_where(parts)
    st, feats = await _query(client, where, counter)
    if st != "ok":
        view["error"] = feats
        return _done(view, "lookup_failed", "lookup_error")
    identified = "street"
    if not feats:
        broad = street_where(parts, broad=True)
        if broad != where:
            st, feats = await _query(client, broad, counter)
            if st != "ok":
                view["error"] = feats
                return _done(view, "lookup_failed", "lookup_error")
            identified = "street_broad"
    if not feats:
        return await _not_found(view)

    cands = feats
    rec: Optional[dict]
    if len(cands) > 1:
        dated: list[tuple[int, dict]] = []
        for f in cands:
            dd = _sale_date(f.get("SALE_DATE"))
            if dd is not None and claimed is not None:
                dated.append((abs((dd - claimed).days), f))
        if not dated:
            view["candidates"] = len(cands)
            return _done(view, "unresolvable", "ambiguous_parcel")
        dated.sort(key=lambda t: t[0])
        if len(dated) >= 2 and dated[0][0] == dated[1][0]:
            view["candidates"] = len(cands)
            return _done(view, "unresolvable", "ambiguous_parcel")
        rec = dated[0][1]
        view["candidates"] = len(cands)
        identified += "+date_pin"
    else:
        rec = cands[0]

    county_price = _sale_price(rec.get("SALE_PRICE"))
    deed = _sale_date(rec.get("SALE_DATE"))
    book = str(rec.get("SALE_BOOK") or "").strip()
    page = str(rec.get("SALE_PAGE") or "").strip()
    view.update(county_pin=f"{book}/{page}" if book and page else None, county_price=county_price,
                deed_date=deed.isoformat() if deed else None,
                deed=f"{book}/{page}" if book and page else None)
    if deed is None or claimed is None:
        return _done(view, "unresolvable", "no_date")
    gap = (deed - claimed).days
    view["date_gap_days"] = gap
    if abs(gap) > DATE_TOLERANCE_DAYS:
        if identified.startswith("street_broad"):
            return _done(view, "unresolvable", "no_exact_street_match")
        return _done(view, "unresolvable",
                    "later_sale_on_record" if gap > 0 else "claimed_sale_not_recorded")
    if county_price is None:
        # Either zero/missing or a nominal-consideration deed (NOMINAL_PRICE_FLOOR) -- the
        # real sale this comp claims may simply not be the LATEST deed this layer shows.
        return _done(view, "unresolvable", "no_price_on_record")
    if board_price is None:
        return _done(view, "unresolvable", "no_board_price")

    delta = county_price - board_price
    pct = abs(delta) / county_price
    view.update(delta=round(delta, 2), delta_pct=round(100.0 * delta / county_price, 1))
    basis = [identified, "date", "price"]
    if corrected:
        basis.append("county_corrected")
    view["match_basis"] = "+".join(basis)
    if pct <= PRICE_TOLERANCE:
        return _done(view, "match")
    if corrected:
        return _done(view, "unresolvable", "county_changed_since_correction")
    if identified != "street":
        return _done(view, "unresolvable", "price_differs_identity_by_date_only")
    # A deed that conveys several parcels records their combined price on each: not this
    # comp's one-house price. One count request, only for a prospective mismatch.
    if not (book and page):
        return _done(view, "unresolvable", "price_differs_deed_unidentified")
    dw = f"SALE_BOOK='{_esc(book)}' AND SALE_PAGE='{_esc(page)}'"
    st, n = await _query(client, dw, counter, count=True)
    if st != "ok":
        view["error"] = n
        return _done(view, "lookup_failed", "deed_count_error")
    view["deed_parcels"] = n
    if n > 1:
        return _done(view, "unresolvable", "deed_covers_several_parcels")
    return _done(view, "mismatch", "price_differs_uncorrected")


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def comp_set_id(comps: list[dict]) -> str:
    key = sorted((str(c.get("address") or ""), str(c.get("sold_price") or ""),
                 str(c.get("sold_date") or "")[:10]) for c in comps)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


def public_comp(view: dict) -> dict:
    return {k: view[k] for k in _COMP_FIELDS if view.get(k) is not None}


def public_evidence(ev: dict) -> dict:
    out = {k: ev[k] for k in _TOP_FIELDS if ev.get(k) is not None}
    out["comps"] = [public_comp(v) for v in ev.get("comps") or []]
    return out


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, public_evidence(ev), source=SOURCE, version=VERSION,
                 verifier=_NAME)


async def verify(row: dict, client, *, today: Optional[date] = None) -> VerificationResult:
    today = today or datetime.now(timezone.utc).date()
    comps = comps_of(row)
    ev: dict[str, Any] = {"layer": LAYER, "as_of": today.isoformat(),
                          "price_tolerance_pct": round(100 * PRICE_TOLERANCE, 1),
                          "date_tolerance_days": DATE_TOLERANCE_DAYS,
                          "freshness_window_days": FRESHNESS_WINDOW_DAYS,
                          "comps_total": len(comps)}
    if not comps:
        ev["reason"] = "no_comps"
        return _res("unconfirmed", ev)
    ev["comp_set_id"] = comp_set_id(comps)

    counter = [0]
    views = [await check_comp(c, client, counter, today) for c in comps]
    ev["comps"] = views
    ev["requests_this_row"] = counter[0]
    by = {s: [v for v in views if v["status"] == s]
          for s in ("match", "mismatch", "not_found", "unresolvable", "lookup_failed")}
    ev.update(comps_matched=len(by["match"]), comps_mismatched=len(by["mismatch"]),
              comps_not_found=len(by["not_found"]), comps_unresolvable=len(by["unresolvable"]),
              comps_lookup_failed=len(by["lookup_failed"]))

    sold = [d for d in (xc.parse_any_date(c.get("sold_date")) for c in comps) if d]
    cutoff = today - timedelta(days=FRESHNESS_WINDOW_DAYS)
    if sold:
        newest = max(sold)
        ev.update(newest_comp_sold=newest.isoformat(),
                  window_ends=(newest + timedelta(days=FRESHNESS_WINDOW_DAYS)).isoformat(),
                  comps_outside_window=sum(1 for d in sold if d < cutoff))

    if by["mismatch"]:
        ev["reason"] = "price_mismatch"
        return _res("refuted", ev)
    if by["lookup_failed"]:
        ev["reason"] = "lookup_failed"
        return _res("unconfirmed", ev)
    if sold and max(sold) < cutoff:
        ev["reason"] = "comps_outside_freshness_window"
        return _res("stale", ev)
    if by["match"]:
        return _res("confirmed", ev)
    ev["reason"] = "no_comp_resolvable"
    return _res("unconfirmed", ev)
