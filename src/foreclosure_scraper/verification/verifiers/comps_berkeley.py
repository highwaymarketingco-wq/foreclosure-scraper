"""comps, Berkeley County SC: do the board's sold comps match the county's own record of those
sales? The SAME drift detector as comps_buncombe.py/comps_gaston.py/comps_mecklenburg.py/
comps_henderson.py/comps_laurens.py/comps_lincoln.py/comps_rutherford.py (read any of their
docstrings for the full rationale); this module exists because gap_matrix's own gap_list shows
`comps` as built-not-verified for Berkeley.

THE SOURCE -- NOT a fresh discovery, but one that needed independent verification before reuse.
gis.berkeleycountysc.gov/arcgis/rest/services/internet/MapServer/4 (anonymous, no login) is
ALREADY referenced twice in this codebase: parcel_cache.py's PARCEL_LAYERS["Berkeley"] and
gis_fill.py's own Berkeley entry, both for a DIFFERENT job (owner-name/market-value correction
and situs fill-in), neither for comps. Live-queried `?f=json` on the layer root (2026-12-04) to
confirm it independently, rather than trusting that prior registration: `GIS_Address` (a plain
combined situs string, e.g. "3 TOMMY CIR" for a board comp "3 Tommy Cir" -- the same
house+street-prefix LIKE every comps verifier uses, no concatenation needed; ~86.5% populated,
106,792 of 123,512 parcels -- the other ~13.5% simply surface as ordinary not-found misses, the
standard not_found path, not a special case), `SalePrice` (esriFieldTypeDouble, a real numeric
field -- the SAME type Gaston/Mecklenburg/Henderson/Rutherford use, NOT the comma-formatted
string Laurens's Sale_Price is; populated >0 on 107,550 of 123,512, 87.1%), `SaleDate`
(esriFieldTypeDate, epoch-millisecond, real day-level granularity -- confirmed live with sales
as recent as 2026-11-24, squarely inside the 180-day comps window), `DeedBook`/`DeedPage`
(string fields, same multi-parcel-deed guard every comps verifier uses). `Zip` also exists on
this layer but is part of the OWNER's mailing block (StreetAddress1/StreetAddress2/City/
StateProvince/Zip, confirmed via the full field list) -- never the situs, and never requested
(see NO BOUNDARY SIGNAL below). No excise-tax-stamps field exists here (an SC county, same as
Laurens -- not expected, not built).

THE NOMINAL-CONSIDERATION LANDMINE -- SIGNIFICANT here, the Laurens case, not Gaston's/
Rutherford's negligible one, and WORSE than first scoped. Live-measured 2026-12-04: `SalePrice >
0 AND SalePrice <= 100` returns 33,042 of 123,512 parcels county-wide (26.8%), and even inside
the 180-day comps window, 1,068 of the 5,589 recent sales (19.1%) fall in that same range --
Laurens-scale, not Gaston-scale. (Refining the earlier scouting pass that first flagged this:
the cluster is NOT literally bimodal at exactly "$1.00 and $100.00" -- the real distribution
is wider and the single most common value is $5, not $1 or $100: $5 (21,635 parcels), $10
(6,955), $1 (3,667), other values from $11-$99 (559), and $100 itself (173). All of it is the
same thing functionally -- gift/trust/estate transfers recorded for a token consideration, not
a market sale -- so NOMINAL_PRICE_FLOOR still treats the whole 0-100 band as "no real price on
record", just not for the simplistic two-point reason first assumed.

A floor of 100.0 (Gaston's/Rutherford's own low defensive value) would NOT be enough here --
100.0 is itself inside the nominal cluster (173 parcels sold for exactly $100), so `f >=
100.0` would wrongly accept those as real prices. The fix is not just "go above 100", though:
a live query of the supposedly empty `(100, 1000)` gap turned up a THIRD, previously-unscoped
nominal cluster sitting right inside it -- `SalePrice > 100 AND SalePrice < 1000` in the
180-day window returns 7 rows, and EVERY ONE of them is exactly $550.00 (31 of them all-time),
spread across different streets and different deed books over several months, not a handful of
genuinely cheap market sales. Two of those $550 rows are REAL board comps, live-matched
2026-12-04 (not synthetic, see below): "601 Levee Dr" and "743 Levee Dr", both Moncks Corner,
both on a street where several lots have evidently passed through a flat $550 non-market
transfer. Between $551 and $999 the window is then genuinely empty (confirmed: 0 rows), and
bulk real sale data resumes at $1,000 and above (3,183 of the 3,190 non-nominal recent sales).
NOMINAL_PRICE_FLOOR = 1000.0 is set at exactly that resumption point -- comfortably above
every discovered nominal value ($1/$5/$10/$15/$100/$550), costing nothing in the 180-day window
(zero genuine addressed sales sit between $551 and $999 to misclassify), and matching
comps_laurens.py's own round-number choice and sizing discipline (a defensive floor set well
clear of the nominal ceiling, not shaved tight against it, because there is no populated middle
ground in this window to worry about missing).

Two real board comps live-verified 2026-12-04 (not synthetic):
  "3 Tommy Cir" $269,325 (board, sold 2026-06-12) vs "3 TOMMY CIR" SalePrice 269325.0, SaleDate
  resolving to 2026-06-11 -- EXACT price match, 1-day date gap: match.
  "601 Levee Dr" $290,000 (board, sold 2026-05-20, a genuine realtor.com-sourced sale) vs "601
  LEVEE DR" SalePrice 550.0, SaleDate resolving to 2026-06-04 -- this parcel's LATEST recorded
  deed (the only one this layer ever shows, same single-deed-per-parcel limitation every other
  county's layer has) is the $550 nominal re-transfer described above, not the real $290,000
  sale. NOMINAL_PRICE_FLOOR correctly reads this as "no real price on record"
  (`no_price_on_record`, unresolvable) rather than either a false match (550 != 290000) or,
  worse, a false `mismatch`/refuted "price drift" on a perfectly good sale -- the exact failure
  mode this floor exists to prevent, caught here with real data rather than a hypothetical.

NO BOUNDARY SIGNAL USED, DELIBERATELY. No situs ZIP or municipality field was observed on this
layer -- the only `Zip` present is the owner's mailing ZIP, part of the StreetAddress1/
StreetAddress2/City/StateProvince/Zip mailing block, never GIS_Address's own situs block.
Following Gaston's/Laurens's/Rutherford's own documented precedent for exactly this situation,
a not-found comp here ALWAYS resolves `unresolvable`, never a hard refute. Caution where a
boundary check hasn't been built, not a corner cut on the match/mismatch side.

WHICH ROWS (applies). SC Berkeley rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: addresses and prices only. The layer's own owner/mailing columns (OwnerName, CareOf,
StreetAddress1/2, City, StateProvince, Zip) are never requested -- only GIS_Address/SalePrice/
SaleDate/DeedBook/DeedPage are queried.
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
SOURCE = ("Berkeley County SC parcel sales layer "
          "(gis.berkeleycountysc.gov internet MapServer/4)")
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
#: SalePrice below this is a nominal-consideration deed (gift/trust/estate transfer), not a
#: market sale -- see the module docstring's live-measured three-cluster ($1/$5/$10/$15/$100,
#: then a THIRD cluster at exactly $550) landmine and why 1000.0, not Gaston's/Rutherford's
#: 100.0, is the correct floor here.
NOMINAL_PRICE_FLOOR = 1000.0

LAYER_QUERY = ("https://gis.berkeleycountysc.gov/arcgis/rest/services/"
              "internet/MapServer/4/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + sale columns only -- never OwnerName/CareOf/StreetAddress1/StreetAddress2/City/
#: StateProvince/Zip (owner identity or mailing address, personal data this verifier never
#: requests).
_FIELDS = "GIS_Address,SalePrice,SaleDate,DeedBook,DeedPage"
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
    if str(_get(row, "state") or "").strip().upper() != "SC":
        return False
    county = str(_get(row, "county") or "").strip().lower()
    if county.endswith(" county"):
        county = county[: -len(" county")]
    if county != "berkeley":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """GIS_Address is one plain combined "<house> <street...>" string -- confirmed live
    2026-12-04: the house-number + street-prefix LIKE, anchored at the START and wildcarded at
    the end, matches with no special-casing. `broad`: just the longest word of the street (a
    comp whose street spelling differs from the county's)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(GIS_Address) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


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
    """Plain float parse (ArcGIS numeric field)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _sale_price(v: Any) -> Optional[float]:
    """SalePrice is a real numeric (esriFieldTypeDouble) field here -- no string parsing
    needed. Returns None for zero/missing AND for nominal-consideration deeds below
    NOMINAL_PRICE_FLOOR (see module docstring: a significant, THREE-cluster landmine here --
    $1/$5/$10/$15/$100 gift/trust/estate transfers, plus a $550 cluster hiding in what first
    looked like a clean gap -- not Gaston's/Rutherford's negligible case)."""
    f = _num(v)
    if f is None:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _sale_date(v: Any) -> Optional[date]:
    """SaleDate is an ArcGIS epoch-millisecond Date field here -- confirmed live 2026-12-04,
    the same type Gaston/Mecklenburg/Henderson/Rutherford use, not the YYYYMMDD/MM-DD-YYYY
    strings Laurens/Lincoln have."""
    n = _num(v)
    if n is None:
        return None
    try:
        return datetime.fromtimestamp(n / 1000.0, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def _done(view: dict, status: str, reason: Optional[str] = None) -> dict:
    view["status"] = status
    if reason:
        view["reason"] = reason
    return view


async def _not_found(view: dict) -> dict:
    """No parcel at the comp's address. No situs ZIP/municipality field was observed on this
    layer (see module docstring's NO BOUNDARY SIGNAL USED section) -- a not-found comp here
    ALWAYS resolves `unresolvable`, never a hard refute, the same conservative choice
    comps_gaston.py/comps_laurens.py/comps_rutherford.py made for the same reason."""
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
            dd = _sale_date(f.get("SaleDate"))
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

    county_price = _sale_price(rec.get("SalePrice"))
    deed = _sale_date(rec.get("SaleDate"))
    book = str(rec.get("DeedBook") or "").strip()
    page = str(rec.get("DeedPage") or "").strip()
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
    dw = f"DeedBook='{_esc(book)}' AND DeedPage='{_esc(page)}'"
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
