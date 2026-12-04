"""comps, Wake County NC: do the board's sold comps match the county's own record of those
sales? The SAME drift detector as comps_buncombe.py/comps_gaston.py/comps_mecklenburg.py/
comps_henderson.py/comps_laurens.py/comps_rutherford.py (read any of their docstrings for the
full rationale); this module exists because gap_matrix's own gap_list shows `comps` as
built-not-verified for Wake, one of the largest counties in that bucket (439,950 parcels).

THE SOURCE -- NOT a layer enrichment_arcgis.py already registers; Wake is not referenced
anywhere in that file at all. Live-queried `?f=json` on the layer root (maps.wake.gov,
anonymous, 2026-12-04): `https://maps.wake.gov/arcgis/rest/services/Property/Parcels/
FeatureServer/0`. `SITE_ADDRESS` (a plain combined "<house> <street...>" situs string, e.g.
"2608 PIVOT RIDGE DR" -- confirmed live, the same house+street-prefix LIKE every comps verifier
uses, no concatenation needed), `TOTSALPRICE` (esriFieldTypeDouble, a real numeric field -- NOT
a comma-formatted string), `SALE_DATE` (esriFieldTypeDate, epoch-millisecond -- the same numeric
Date type Gaston/Mecklenburg/Henderson/Rutherford use), `DEED_DATE` (ALSO esriFieldTypeDate,
epoch-millisecond -- a SEPARATE field from SALE_DATE here, see CRITICAL QUIRK below),
`DEED_BOOK`/`DEED_PAGE` (short fixed-length strings, same multi-parcel-deed guard every comps
verifier uses). A `ZIPNUM` field also exists on this layer but is NOT used for an in-county
boundary check here (see NO BOUNDARY SIGNAL below).

LIVE CHECKS RUN BEFORE WRITING ANY MATCHING CODE (2026-12-04, the same discipline that correctly
registered Rutherford's sibling SALES_FINAL layer and correctly rejected several SC/NC dead
ends the same week):
  1. Populated: `SITE_ADDRESS IS NOT NULL` returns 439,826 of 439,950 parcels; `TOTSALPRICE IS
     NOT NULL AND TOTSALPRICE > 0` returns 359,248 (81.7%) -- comfortably above every other
     comps county's own usable-row bar.
  2. The silent-zero-rows quirk (a backend landmine, not a data landmine): `SITE_ADDRESS <> ''`
     returns 0 rows on the SAME 439,950-parcel layer where `SITE_ADDRESS IS NOT NULL` returns
     439,826 -- this backend silently drops every row on a not-equal-empty-string filter. Every
     WHERE clause this module builds uses `IS NOT NULL`, never `<> ''`, for exactly this reason.
  3. Nominal-consideration garbage (the Laurens landmine): `TOTSALPRICE > 0 AND TOTSALPRICE <=
     100` returns only 15 of 359,248 priced rows (0.004%) -- negligible, nothing like Laurens's
     40%+. A defensive NOMINAL_PRICE_FLOOR is kept anyway, at Gaston's/Rutherford's own value:
     the data here is genuinely clean, a higher floor would just hide real low-value sales.
  4. Freshness: the 10 most recent `SALE_DATE` values are all 2026-11-24/25 -- squarely inside
     the 180-day comps window.
  5. A live LIKE-pattern test against a real sampled address ("2608 Pivot Ridge Dr") correctly
     resolved to exactly one parcel: TOTSALPRICE 425500.0, SALE_DATE/DEED_DATE both 2026-11-25,
     DEED_BOOK/PAGE 020389/00482 (confirmed to cover exactly that one parcel).

CRITICAL QUIRK -- DEED_DATE IS NOT RELIABLY THE SALE'S OWN DEED. Live-measured 2026-12-04 over
every priced row with both dates populated (359,209 rows): SALE_DATE == DEED_DATE on 77.3%,
SALE_DATE < DEED_DATE on 22.6% (a LATER, unrelated instrument -- a refinance, a corrective deed,
a trust transfer -- was recorded on the parcel after the sale this row's TOTSALPRICE describes),
and SALE_DATE > DEED_DATE on a negligible 0.04%. Two consequences, both load-bearing:
  (a) MATCHING DATE: this module's date-gap/tolerance check against the comp's claimed sold_date
      uses SALE_DATE, never DEED_DATE -- the same convention every sibling's single "SALE_DATE"-
      style field already follows, just explicit here because Wake exposes the two as separate
      columns where other counties expose only one.
  (b) THE MULTI-PARCEL-DEED GUARD: before a price disagreement is allowed to become a hard
      `mismatch`, every sibling verifies DEED_BOOK/DEED_PAGE do not cover several parcels (whose
      combined price would be recorded on each). That guard's DEED_BOOK/DEED_PAGE values are
      only trustworthy here when DEED_DATE equals SALE_DATE exactly (confirmed equal on all 10
      freshest real sales checked above) -- otherwise the book/page may belong to the LATER,
      unrelated instrument, and counting ITS parcels would be the wrong count entirely. When
      DEED_DATE differs from SALE_DATE, this module skips the guard and resolves `unresolvable`
      rather than risk either a false `mismatch` (wrong count said "several parcels") or a false
      `match`-adjacent pass-through (wrong count said "one parcel"). Caution on an unverifiable
      guard, not a corner cut on the match side (which the live checks above confirm is sound).

NO EXCISE-TAX-STAMPS FIELD. Unlike Buncombe/Rutherford, this layer carries no stamps/revenue
field at all -- confirmed absent from the live field list. Not a blocker: the same shape
comps_gaston.py already ships (TOTSALPRICE is already a clean direct-dollar field; no stamps
cross-check or `stamps` match_basis entry here).

NO BOUNDARY SIGNAL USED, DELIBERATELY. Wake borders 7 other NC counties (Franklin, Nash,
Johnston, Harnett, Durham, Granville, and Chatham/Orange nearby); a `ZIPNUM` field exists on
this layer but vetting it as an in-county boundary signal needs sampling its distinct ZIPs and
identifying the border ZIPs shared with those neighbors, which this pass did not do. Following
Gaston's/Rutherford's/Laurens's own documented precedent for exactly this situation: a not-found
comp here ALWAYS resolves `unresolvable`, never a hard refute. Caution where a boundary check
hasn't been built, not a corner cut on the match/mismatch side.

WHICH ROWS (applies). NC Wake rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: addresses and prices only. The layer's own OWNER column (and ADDR1/ADDR2/ADDR3, the
owner's mailing address) are never requested -- only SITE_ADDRESS/TOTSALPRICE/SALE_DATE/
DEED_DATE/DEED_BOOK/DEED_PAGE are queried.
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
SOURCE = "Wake County NC parcel layer (maps.wake.gov Property/Parcels, anonymous FeatureServer)"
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
#: defensive floor only -- live-measured 2026-12-04: just 15 of 359,248 priced parcels show
#: TOTSALPRICE in (0, 100], cleaner even than Gaston's own 26/118,239. Kept at Gaston's/
#: Rutherford's same value on purpose: the data is genuinely clean, a higher floor would just
#: hide real low-value rural sales.
NOMINAL_PRICE_FLOOR = 100.0

LAYER_QUERY = ("https://maps.wake.gov/arcgis/rest/services/"
              "Property/Parcels/FeatureServer/0/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + sale columns only -- OWNER/ADDR1/ADDR2/ADDR3 (the owner's mailing address) are never
#: requested from this layer.
_FIELDS = "SITE_ADDRESS,TOTSALPRICE,SALE_DATE,DEED_DATE,DEED_BOOK,DEED_PAGE"
RESULT_COUNT = "10"

_NAME = __name__.rsplit(".", 1)[-1]

_COMP_FIELDS = ("address", "status", "reason", "board_price", "county_price", "delta",
               "delta_pct", "claimed_sold_date", "deed_date", "deed_recorded_date",
               "date_gap_days", "county_pin", "match_basis", "candidates",
               "county_correction_applied", "homeharvest_price", "deed", "deed_parcels",
               "county_sales_matching", "error")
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
    if county != "wake":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """SITE_ADDRESS is one plain combined "<house> <street...>" string -- confirmed live
    2026-12-04 ("2608 PIVOT RIDGE DR" for a board comp "2608 Pivot Ridge Dr"): the house-number
    + street-prefix LIKE, anchored at the START and wildcarded at the end, matches with no
    special-casing. `broad`: just the longest word of the street (a comp whose street spelling
    differs from the county's). IS NOT NULL is never swapped for `SITE_ADDRESS <> ''` here --
    see the module docstring's silent-zero-rows quirk; a LIKE filter against the column itself
    is unaffected (no empty-string comparison is ever built), but no other WHERE this module
    writes uses `<> ''` either, on purpose."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(SITE_ADDRESS) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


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
    """TOTSALPRICE is a real numeric (esriFieldTypeDouble) field here -- no string parsing
    needed. Returns None for zero/missing AND for nominal-consideration deeds below
    NOMINAL_PRICE_FLOOR (see module docstring: this layer is genuinely clean, but a defensive
    floor is kept anyway)."""
    f = _num(v)
    if f is None:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _epoch_date(v: Any) -> Optional[date]:
    """SALE_DATE and DEED_DATE are BOTH ArcGIS epoch-millisecond Date fields here -- confirmed
    live 2026-12-04, the same numeric type Gaston/Mecklenburg/Henderson/Rutherford use. This one
    helper parses either column: SALE_DATE is this record's own match date (see module
    docstring's CRITICAL QUIRK -- matching against the comp's claimed sold_date always uses
    SALE_DATE, never DEED_DATE); DEED_DATE is parsed separately and used ONLY to decide whether
    DEED_BOOK/DEED_PAGE may be trusted for the multi-parcel-deed-count guard."""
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
    """No parcel at the comp's address. Wake borders 7 other NC counties and no ZIP/
    municipality boundary signal has been vetted on this layer (see the module docstring's NO
    BOUNDARY SIGNAL USED section -- a `ZIPNUM` field exists but was not sampled for border
    ZIPs) -- a not-found comp here ALWAYS resolves `unresolvable`, never a hard refute, the same
    conservative choice comps_gaston.py and comps_rutherford.py made for the same reason."""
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
            dd = _epoch_date(f.get("SALE_DATE"))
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

    county_price = _sale_price(rec.get("TOTSALPRICE"))
    sale_date = _epoch_date(rec.get("SALE_DATE"))
    deed_recorded = _epoch_date(rec.get("DEED_DATE"))
    book = str(rec.get("DEED_BOOK") or "").strip()
    page = str(rec.get("DEED_PAGE") or "").strip()
    view.update(county_pin=f"{book}/{page}" if book and page else None, county_price=county_price,
                deed_date=sale_date.isoformat() if sale_date else None,
                deed=f"{book}/{page}" if book and page else None,
                deed_recorded_date=deed_recorded.isoformat() if deed_recorded else None)
    if sale_date is None or claimed is None:
        return _done(view, "unresolvable", "no_date")
    gap = (sale_date - claimed).days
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
    # CRITICAL QUIRK (module docstring): DEED_BOOK/DEED_PAGE is only reliably THIS record's own
    # instrument when DEED_DATE equals SALE_DATE exactly -- 22.6% of priced rows disagree, which
    # means a LATER, unrelated document (a refinance, a corrective deed, a trust transfer) was
    # recorded on the parcel after the sale this TOTSALPRICE describes. Trusting that book/page
    # for the multi-parcel-deed-count guard would risk counting the WRONG instrument's parcels.
    # Skip the guard and resolve unresolvable rather than risk a wrong deed-parcel count.
    if deed_recorded is None or deed_recorded != sale_date:
        return _done(view, "unresolvable", "deed_date_differs_from_sale_date")
    if not (book and page):
        return _done(view, "unresolvable", "price_differs_deed_unidentified")
    dw = f"DEED_BOOK='{_esc(book)}' AND DEED_PAGE='{_esc(page)}'"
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
