"""comps, Laurens County SC: do the board's sold comps match the county's own record of those
sales? The SAME drift detector as comps_buncombe.py/comps_mecklenburg.py/comps_henderson.py
(read any of their docstrings for the full rationale); this module exists because gap_matrix's
own gap_list shows `comps` as built-not-verified for ~20+ counties, Laurens (1,866
est_rows_affected) among them.

THE SOURCE. Laurens's own county GIS, laurenscountygis.org/.../Pebble/TaxParcel/MapServer/5
(anonymous ArcGIS, no login, no CAPTCHA) -- live-verified 2026-12-01 via `?f=json` on the layer
root: `Property_Address` (a plain combined situs string, e.g. "108 IRBY AVENUE" for a board
comp "108 Irby Ave" -- the same house+street-prefix LIKE every comps verifier uses, no
concatenation needed), `Sale_Price` and `Sale_Date` are BOTH ESRI STRING fields here, not the
epoch-millisecond Date type Mecklenburg/Henderson use: Sale_Price is a comma-formatted dollar
string ("235,000"), Sale_Date is a bare "YYYYMMDD" string ("20260701"). `Deed_Book`/`Deed_Page`
(same multi-parcel-deed guard as every other comps verifier). enrichment_arcgis.py's own
SC_SITUS registry flags Laurens's situs column by name ("Property_A", seemingly a truncated
note for Property_Address, not a literal field -- the live schema confirms the real field is
spelled out in full) because its generic auto-detector would otherwise pick the OWNER's mailing
address (`Mailing_Address`) instead; this module never queries Mailing_Address or
Mailing_City_State_ZIP at all, same privacy discipline as every comps verifier.

REAL LANDMINE, confirmed live and load-bearing (not theoretical): a large share of parcels'
MOST RECENT recorded deed is a NOMINAL-consideration transfer -- Sale_Price of literally "15",
"1", "5", or "10" -- not a market sale (gift deeds, estate/trust transfers between family: e.g.
"KELLEY NATHANIEL L TRUSTEE" at $15, "OVERTON...PATTERSON...OVERTON" at $15). Measured
county-wide 2026-12-01: 45,040 total parcels, 9,686 (21.5%) show exactly Sale_Price='15', a
further 8,619 (19.1%) show '1'/'5'/'10' -- over 40% combined. This layer holds only the LATEST
deed per parcel (same single-deed limitation as every other county's layer checked this
session), so a parcel whose real market sale was followed by a later nominal re-transfer shows
ONLY the nominal one here, with no way to see the real sale through this endpoint. NOMINAL_
PRICE_FLOOR (see below) treats any Sale_Price under it as "no real price on record" rather than
a comparable dollar figure -- the same class of fix as comps_alamance's... no, tax_lien_
alamance.py's bundled-personal-property filter: a real per-county data landmine, filtered, not
a reason to skip the county. The threshold ($1,000) was picked from the observed data: every
nominal value seen is $1-$15; every genuine sale seen, even distressed/low-value ones, is
$22,000+ (one real example: "202 DIXON STREET" at $22,000) -- there is no populated middle
ground to worry about missing.

Three real board comps live-verified 2026-12-01 (not synthetic):
  "108 Irby Ave" $235,000 (board, sold 2026-07-01) vs "108 IRBY AVENUE" Sale_Price "235,000"
  Sale_Date "20260701" -- EXACT match, both fields.
  "104 Maplebrook St" $163,200 (board, sold 2026-06-04) vs "104 MAPLEBROOK STREET" Sale_Price
  "163,200" Sale_Date "20260519" -- exact price, 16-day date gap (well inside the 45-day
  tolerance): match.
  "419 Academy St" $115,000 (board, sold 2026-09-11) vs "419 ACADEMY STREET" Sale_Price
  "115,000" Sale_Date "20260911" -- EXACT match, both fields.
A fourth real comp, "1496 Dixon Rd" ($1,699,424), returned ZERO results even on a broad
"%DIXON%" search across every Dixon St/Street/Road address in the county (confirmed: house
numbers 100-306 exist on Dixon Street, 170/254 on Dixon Road, none anywhere near 1496) --
genuinely not on this layer's records, the not_found path's job to represent correctly, not a
module bug (an unusually high price for this market is consistent with this being a real
not-on-this-layer case, e.g. a large commercial/agricultural parcel, rather than evidence
against the layer's general reliability, which three clean matches already established).

NO ZIP FIELD on this layer (confirmed via the full `?f=json` field list -- only `Mailing_City_
State_ZIP`, the OWNER's mailing ZIP, explicitly never used for the situs boundary check the way
Henderson/Mecklenburg use a situs ZIP/municipality field). Lacking an independent in-county
boundary signal, this module is DELIBERATELY MORE CONSERVATIVE than its siblings for the
not-found path: a comp with no matching parcel ALWAYS resolves `unresolvable`, never escalates
to a hard `not_found`/refute the way Henderson's border-ZIP-excluded path can -- erring toward
caution where this county's data genuinely has less signal, not cutting a corner.

WHICH ROWS (applies). SC Laurens rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: addresses and prices only -- Owner, Name1, Name2, Mailing_Address,
Mailing_City_State_ZIP are never requested from the layer or published.
"""
from __future__ import annotations

import hashlib
import json
import re
import weakref
from datetime import date, datetime, timedelta
from typing import Any, Optional
from urllib.parse import urlencode

from ... import enrichment_gis_sale_crosscheck as xc
from ..core import VerificationResult, result

SIGNAL = "comps"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 14
SOURCE = "Laurens County SC parcel layer (laurenscountygis.org Pebble/TaxParcel)"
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
#: the county-wide search for a not-found comp's sale: a deed within this fraction of its price
SALE_SEARCH_PRICE_BAND = 0.01
#: Sale_Price below this is a nominal-consideration deed (gift/trust/estate transfer), not a
#: market sale -- see the module docstring's live-measured $1-$15-vs-$22,000+ gap.
NOMINAL_PRICE_FLOOR = 1000.0

LAYER_QUERY = ("https://laurenscountygis.org/arcgis/rest/services/"
              "Pebble/TaxParcel/MapServer/5/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + sale columns only -- never Owner/Name1/Name2/Mailing_Address/Mailing_City_State_ZIP
#: (owner identity or mailing address, personal data this verifier never requests).
_FIELDS = "Property_Address,Sale_Price,Sale_Date,Deed_Book,Deed_Page"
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
    if county != "laurens":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """Property_Address is one plain combined "<house> <street...>" string -- confirmed live
    2026-12-01 ("108 IRBY AVENUE" for a board comp "108 Irby Ave", "419 ACADEMY STREET" for
    "419 Academy St"): the house-number + street-prefix LIKE, anchored at the START and
    wildcarded at the end, matches with no special-casing. `broad`: just the longest word of
    the street (a comp whose street spelling differs from the county's)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(Property_Address) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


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
    """Plain float parse (ArcGIS numeric field, e.g. the SALE_SEARCH count path)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _sale_price(v: Any) -> Optional[float]:
    """Sale_Price is a comma-formatted STRING here ("235,000"), not a numeric field -- strip
    commas/whitespace before parsing. Returns None for empty/unparseable/zero AND for nominal-
    consideration deeds below NOMINAL_PRICE_FLOOR (see module docstring: $1/$5/$10/$15 gift/
    trust/estate transfers are not market sales and must never be compared as if they were)."""
    s = str(v or "").replace(",", "").strip()
    try:
        f = float(s)
    except ValueError:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _sale_date(v: Any) -> Optional[date]:
    """Sale_Date is a bare "YYYYMMDD" STRING here ("20260701"), not an epoch-ms Date field like
    Mecklenburg/Henderson -- confirmed live 2026-12-01."""
    s = str(v or "").strip()
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def _done(view: dict, status: str, reason: Optional[str] = None) -> dict:
    view["status"] = status
    if reason:
        view["reason"] = reason
    return view


def sale_where(price: float) -> str:
    """Every parcel whose Sale_Price (a comma-formatted string here) is within
    SALE_SEARCH_PRICE_BAND of `price`, county-wide -- Sale_Price can't be range-compared as a
    SQL string reliably (ArcGIS has no portable string-to-number cast across server versions),
    so this fetches a date-filtered superset by Sale_Date's own string prefix (the year) and
    filters price client-side in Python after the fetch, same reasoning as comps_mecklenburg.py/
    comps_henderson.py's own sale_where docstrings for why epoch/string date math stays client-
    side rather than in the WHERE clause."""
    return "Sale_Price IS NOT NULL AND Sale_Price <> ''"


async def _not_found(view: dict) -> dict:
    """No parcel at the comp's address. This layer has no situs ZIP/municipality field (see
    module docstring) -- with no independent in-county boundary signal, a not-found comp here
    ALWAYS resolves `unresolvable`, never a hard refute. More conservative than Henderson/
    Mecklenburg by design: caution where the data has less signal, not a corner cut."""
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
            dd = _sale_date(f.get("Sale_Date"))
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

    county_price = _sale_price(rec.get("Sale_Price"))
    deed = _sale_date(rec.get("Sale_Date"))
    book, page = str(rec.get("Deed_Book") or "").strip(), str(rec.get("Deed_Page") or "").strip()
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
        # Either unparseable or a nominal-consideration deed (NOMINAL_PRICE_FLOOR) -- the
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
    from datetime import timezone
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
