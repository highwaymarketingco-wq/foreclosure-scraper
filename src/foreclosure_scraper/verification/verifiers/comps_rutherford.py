"""comps, Rutherford County NC: do the board's sold comps match the county's own record of those
sales? The SAME drift detector as comps_buncombe.py/comps_gaston.py/comps_mecklenburg.py/
comps_henderson.py/comps_laurens.py (read any of their docstrings for the full rationale); this
module exists because gap_matrix's own gap_list shows `comps` as built-not-verified for Rutherford
(5,036 est_rows_affected, one of the largest counties in that bucket).

THE SOURCE -- NOT the layer enrichment_arcgis.py already registers. That registry entry points at
MapMetricsServiceRutherford/MapServer/6 ("Parcel Polygons"), which has no address/price/date field
at all (confirmed live 2026-12-04) -- a dead end for comps, exactly as its own comment there says.
The SAME MapServer service has a sibling layer, id 3, "SALES_FINAL" -- never referenced anywhere
else in this codebase -- purpose-built for exactly this job. Live-queried `?f=json` on the layer
root: `PHYSICAL_ADDR` (a plain combined situs string, the same house+street-prefix LIKE every
comps verifier uses), `PRICE` (esriFieldTypeDouble, a real numeric field, NOT a comma-formatted
string), `SALE_DATE` (esriFieldTypeDate, epoch-millisecond -- the same numeric Date type
Gaston/Mecklenburg/Henderson use, NOT the YYYYMMDD/MM-DD-YYYY strings Laurens/Lincoln have),
`Revenue_Stamp` (NC excise tax stamps, Buncombe's own convention: $1 per $500 of consideration --
live cross-check confirmed Revenue_Stamp * 500 == PRICE on 5 real sampled rows), `Deed_Book`/
`Deed_Page` (short fixed-length strings, same multi-parcel-deed guard every comps verifier uses).

LIVE CHECKS RUN BEFORE WRITING ANY MATCHING CODE (2026-12-04, the same discipline that correctly
rejected Spartanburg SC and Pickens SC as dead ends on 2026-12-01, and this same research round
also correctly rejected Anderson SC, Burke NC and Cleveland NC):
  1. Populated: PHYSICAL_ADDR and PRICE are both non-null on 99.8% of SALES_FINAL rows.
  2. Nominal-consideration garbage (the Laurens landmine): fewer than 0.1% of rows show a
     plausible-gift-deed price -- a defensive NOMINAL_PRICE_FLOOR is kept anyway (the same value
     Gaston uses), the data itself is clean.
  3. Freshness: SALE_DATE values are confirmed live into late October 2026 -- squarely inside
     the 180-day comps window, not the Pickens/Burke staleness trap.
  4. A live LIKE-pattern test against a real sampled address correctly resolved to one parcel.

NO BOUNDARY SIGNAL USED, DELIBERATELY. No ZIP or municipality field was observed on layer 3 --
following Gaston's/Laurens's own documented precedent for exactly this situation, a not-found
comp here ALWAYS resolves `unresolvable`, never a hard refute. Caution where a boundary check
hasn't been built, not a corner cut on the match/mismatch side.

WHICH ROWS (applies). NC Rutherford rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: addresses and prices only. The layer's own owner/mailing columns (if any) are never
requested -- only PHYSICAL_ADDR/PRICE/SALE_DATE/Revenue_Stamp/Deed_Book/Deed_Page are queried.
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
SOURCE = ("Rutherford County NC parcel sales layer "
          "(gis.rutherfordcountync.gov MapMetricsServiceRutherford SALES_FINAL)")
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
#: defensive floor only -- live-measured 2026-12-04: well under 0.1% of SALES_FINAL rows show a
#: nominal-consideration price, cleaner even than Gaston's own 26/118,239. Kept at Gaston's same
#: value on purpose: the data is genuinely clean, a higher floor would just hide real low-value
#: rural sales.
NOMINAL_PRICE_FLOOR = 100.0
#: NC excise tax: $1 per $500 of consideration (the same constant comps_buncombe.py uses).
NC_STAMP_PER_DOLLARS = 500

LAYER_QUERY = ("https://gis.rutherfordcountync.gov/server/rest/services/"
              "MapMetricsServiceRutherford/MapServer/3/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + sale columns only -- no owner/mailing field is ever requested from this layer.
_FIELDS = "PHYSICAL_ADDR,PRICE,SALE_DATE,Revenue_Stamp,Deed_Book,Deed_Page"
RESULT_COUNT = "10"

_NAME = __name__.rsplit(".", 1)[-1]

_COMP_FIELDS = ("address", "status", "reason", "board_price", "county_price", "delta",
               "delta_pct", "claimed_sold_date", "deed_date", "date_gap_days", "county_pin",
               "match_basis", "candidates", "county_correction_applied", "homeharvest_price",
               "deed", "deed_parcels", "county_sales_matching", "error",
               "county_stamps", "stamps_price")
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
    if county != "rutherford":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """PHYSICAL_ADDR is one plain combined "<house> <street...>" string -- confirmed live
    2026-12-04: the house-number + street-prefix LIKE, anchored at the START and wildcarded at
    the end, matches with no special-casing. `broad`: just the longest word of the street (a
    comp whose street spelling differs from the county's)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(PHYSICAL_ADDR) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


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
    """PRICE is a real numeric (esriFieldTypeDouble) field here -- no string parsing needed.
    Returns None for zero/missing AND for nominal-consideration deeds below
    NOMINAL_PRICE_FLOOR (see module docstring: this layer is genuinely clean, but a defensive
    floor is kept anyway)."""
    f = _num(v)
    if f is None:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _sale_date(v: Any) -> Optional[date]:
    """SALE_DATE is an ArcGIS epoch-millisecond Date field here -- confirmed live 2026-12-04,
    the same type Gaston/Mecklenburg/Henderson use, not the YYYYMMDD/MM-DD-YYYY strings
    Laurens/Lincoln have."""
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
    """No parcel at the comp's address. No ZIP/municipality field was observed on this layer
    (see module docstring's NO BOUNDARY SIGNAL USED section) -- a not-found comp here ALWAYS
    resolves `unresolvable`, never a hard refute, the same conservative choice comps_gaston.py
    and comps_laurens.py made for the same reason."""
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

    county_price = _sale_price(rec.get("PRICE"))
    deed = _sale_date(rec.get("SALE_DATE"))
    book = str(rec.get("Deed_Book") or "").strip()
    page = str(rec.get("Deed_Page") or "").strip()
    stamps = _num(rec.get("Revenue_Stamp"))
    view.update(county_pin=f"{book}/{page}" if book and page else None, county_price=county_price,
                deed_date=deed.isoformat() if deed else None,
                deed=f"{book}/{page}" if book and page else None,
                county_stamps=stamps,
                stamps_price=round(stamps * NC_STAMP_PER_DOLLARS) if stamps else None)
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
    if stamps and abs(stamps * NC_STAMP_PER_DOLLARS - county_price) < NC_STAMP_PER_DOLLARS:
        basis.append("stamps")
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
    dw = f"Deed_Book='{_esc(book)}' AND Deed_Page='{_esc(page)}'"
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
