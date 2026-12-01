"""comps, Henderson County NC: do the board's sold comps match the county's own record of
those sales? The SAME drift detector as comps_buncombe.py/comps_mecklenburg.py (read either
module's docstring for the full rationale); this module exists because gap_matrix's own
gap_list shows `comps` as built-not-verified (the pipeline computes comps, nothing checks them
against an independent source) for ~20+ counties, Henderson (1,231 est_rows_affected) among
them.

THE SOURCE. Henderson's Parcels layer, gisweb.hendersoncountync.gov/.../Parcels/FeatureServer/0
(anonymous ArcGIS, no login, no CAPTCHA -- though the county's own PLAIN website, as opposed to
this GIS subdomain, sits behind Cloudflare and occasionally 403s a bare curl; the ArcGIS REST
endpoint itself has not shown that) -- live-verified 2026-12-01: `LOCATION_ADDR` (a single
combined string including a trailing directional suffix sometimes, e.g. "923 5TH AVE W" for a
board comp address of "923 5th Ave" -- same house+street-prefix LIKE match as Mecklenburg
handles this, no special-casing needed), `PKG_SALE_DATE` (epoch-MILLISECOND, same convention as
Mecklenburg's dte_dateofsale), `PKG_SALE_PRICE`, `DEED_BOOK`/`DEED_PAGE` (same multi-parcel-deed
guard as every other comps verifier), and `PHYADDR_ZIP` (the parcel's own physical/situs ZIP --
NOT OWNER_MAIL_ZIP, which is the owner's mailing address and never requested here -- used as
the in-county boundary check the way Mecklenburg uses municipality_desc).

Two real live-verified cases this module's logic was built against (2026-12-01):
  "923 5th Ave" $450,000 (board, sold 2026-07-31) vs the layer's "923 5TH AVE W" $450,000,
  PKG_SALE_DATE 2026-07-31 -- EXACT match on both price and date.
  "204 Oak Grove Rd" $355,000 (board, sold 2026-07-22) vs "204 OAK GROVE RD" $355,000,
  PKG_SALE_DATE 2026-07-22 -- EXACT match.
A fabricated address ("99999 Fakestreet") returns zero features, confirming the not-found path.
There is also a separate `LAND_SALE_PRICE`/`LAND_SALE_DATE` pair on this layer (a land-only
sale, not the improved parcel) -- deliberately NOT used here; PKG_SALE_PRICE/PKG_SALE_DATE is
the whole-package sale a board comp actually claims.

PKG_SALE_PRICE is populated (>0) on 32,973 of 71,591 parcels (46%, confirmed via a server-side
count) -- a real, usable share, unlike Spartanburg SC's CAMA_Parcels layer (same gap_list run,
checked first: SaleAmount is null on literally all 183,465 parcels there, so no verifier was
built for Spartanburg despite it being registered and the single largest comps gap).

WHICH ROWS (applies). NC Henderson rows whose raw carries sold comps (`raw.comps`, a non-empty
list). DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every other
comps verifier; the sweep merges them in (board_stream.iter_board_rows_with_detail).

PER COMP / VERDICT: identical vocabulary to comps_buncombe.py/comps_mecklenburg.py (match/
mismatch/not_found/unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed) -- see
either module's docstring for the exact meanings, reused verbatim here. The only behavioral
difference: "not found and confidently in-county" is decided by `PHYADDR_ZIP` naming a real
Henderson-only ZIP (see HENDERSON_ZIPS) rather than a municipality field (this layer has none)
or Buncombe's ZIP set. 28704 (Arden) and 28732 (Fletcher) are DELIBERATELY EXCLUDED even though
parcels carrying them exist in this layer -- comps_buncombe.py's own docstring documents these
as border ZIPs reaching into Henderson/Madison from the Buncombe side, so a not-found comp
there is not confidently Henderson's alone; same caution, applied symmetrically.

GOVERNS = () (informational), same reasoning as every comps verifier: comps feed calc's ARV,
not the distress score directly, so a refuted set never suppresses a scorer signal.

TTL 30 days, retry 14: a deed changes rarely and this is a drift check.

EVIDENCE: the same public whitelist as every comps verifier -- addresses and prices only, no
owner/mailing-address fields are ever requested from the layer or published (PROPERTY_OWNER,
OWNER_MAIL_*, PHYADDR_CITY are never in the outFields list below).
"""
from __future__ import annotations

import hashlib
import json
import re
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
SOURCE = "Henderson County parcel layer (gisweb.hendersoncountync.gov Parcels)"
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

LAYER_QUERY = ("https://gisweb.hendersoncountync.gov/arcgis/rest/services/"
              "Parcels/FeatureServer/0/query")
LAYER = LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + sale columns only -- never PROPERTY_OWNER/OWNER_MAIL_*/PHYADDR_CITY (owner identity
#: or mailing address, personal data this verifier never requests).
_FIELDS = "LOCATION_ADDR,PKG_SALE_DATE,PKG_SALE_PRICE,DEED_BOOK,DEED_PAGE,PHYADDR_ZIP"
RESULT_COUNT = "10"

#: ZIPs confidently wholly inside Henderson County (live-sampled from the layer's own
#: PHYADDR_ZIP distinct values, 2026-12-01) -- 28704 (Arden) and 28732 (Fletcher) are EXCLUDED,
#: documented border ZIPs reaching into Buncombe/Madison (see comps_buncombe.py's own
#: docstring) -- a not-found comp there is not confidently Henderson's alone.
HENDERSON_ZIPS = frozenset({
    "28710", "28711", "28718", "28726", "28729", "28731", "28733", "28735",
    "28739", "28742", "28756", "28759", "28766", "28773", "28790", "28791", "28792"})

_NAME = __name__.rsplit(".", 1)[-1]

_COMP_FIELDS = ("address", "status", "reason", "board_price", "county_price", "delta",
               "delta_pct", "claimed_sold_date", "deed_date", "date_gap_days", "county_pin",
               "match_basis", "candidates", "county_correction_applied", "homeharvest_price",
               "zip", "deed", "deed_parcels", "county_sales_matching", "error")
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
    if county != "henderson":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """LOCATION_ADDR is one combined "<house> <street...>" string that sometimes carries a
    trailing directional suffix the board's comp address lacks (e.g. "923 5TH AVE W" for a
    board comp "923 5th Ave") -- the house-number + street-prefix LIKE, anchored at the START
    and wildcarded at the end, already absorbs that trailing suffix with no special-casing
    (confirmed live). `broad`: just the longest word of the street (a comp whose street
    spelling differs from the county's)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(LOCATION_ADDR) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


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
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _epoch_date(v: Any) -> Optional[date]:
    """PKG_SALE_DATE is an ArcGIS Date field: epoch MILLISECONDS, same convention as
    Mecklenburg's dte_dateofsale (confirmed live 2026-12-01: 1785511820000 -> 2026-07-31)."""
    n = _num(v)
    if not n:
        return None
    try:
        return datetime.fromtimestamp(n / 1000.0, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def _zip(rec: dict) -> Optional[str]:
    z = str(rec.get("PHYADDR_ZIP") or "").strip()
    return z or None


def _done(view: dict, status: str, reason: Optional[str] = None) -> dict:
    view["status"] = status
    if reason:
        view["reason"] = reason
    return view


def sale_where(claimed: date, price: float) -> str:
    """Every parcel whose PKG_SALE_PRICE is within SALE_SEARCH_PRICE_BAND of `price`,
    county-wide; PKG_SALE_DATE is epoch-ms like Mecklenburg's dte_dateofsale, so the date bound
    is applied client-side in Python after the price-banded fetch, same reasoning as
    comps_mecklenburg.py's own sale_where docstring (ArcGIS epoch-ms date-range WHERE clauses
    are not reliably portable across server versions)."""
    plo = int(price * (1 - SALE_SEARCH_PRICE_BAND))
    phi = int(price * (1 + SALE_SEARCH_PRICE_BAND)) + 1
    return f"PKG_SALE_PRICE >= {plo} AND PKG_SALE_PRICE <= {phi} AND PKG_SALE_DATE IS NOT NULL"


async def _not_found(view: dict, claimed: Optional[date], price: Optional[float], client: Any,
                     counter: list, today: date, comp_zip: Optional[str]) -> dict:
    """No parcel at the comp's address. Refutes only when the comp's own claimed ZIP is
    confidently inside Henderson (HENDERSON_ZIPS, excluding the documented Arden/Fletcher
    border ZIPs), its sale is at least RECORDING_LAG_DAYS old, and NO parcel in the county has
    a deed within 1% of its price within DATE_TOLERANCE_DAYS of its date."""
    z = (comp_zip or "").strip()
    if z not in HENDERSON_ZIPS:
        return _done(view, "unresolvable", "not_found_border_or_unknown_zip" if z
                    else "not_found_no_zip")
    if claimed is None or price is None:
        return _done(view, "unresolvable", "not_found_undated")
    if (today - claimed).days < RECORDING_LAG_DAYS:
        return _done(view, "unresolvable", "not_found_recent_sale")
    st, feats = await _query(client, sale_where(claimed, price), counter)
    if st != "ok":
        view["error"] = feats
        return _done(view, "lookup_failed", "sale_search_error")
    n = sum(1 for f in feats
            if (d := _epoch_date(f.get("PKG_SALE_DATE"))) and abs((d - claimed).days) <= DATE_TOLERANCE_DAYS)
    view["county_sales_matching"] = n
    if n:
        return _done(view, "unresolvable", "sale_on_record_at_another_address")
    return _done(view, "not_found", "no_parcel_and_no_such_sale")


async def check_comp(comp: dict, client: Any, counter: list, today: date) -> dict:
    addr = str(comp.get("address") or "").split(",")[0].strip()
    claimed = xc.parse_any_date(comp.get("sold_date"))
    board_price = _num(comp.get("sold_price"))
    comp_zip_match = re.search(r"\b(\d{5})\s*$", str(comp.get("address") or ""))
    comp_zip = comp_zip_match.group(1) if comp_zip_match else comp.get("zip")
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
        return await _not_found(view, claimed, board_price, client, counter, today, comp_zip)

    cands = feats
    rec: Optional[dict]
    if len(cands) > 1:
        dated: list[tuple[int, dict]] = []
        for f in cands:
            dd = _epoch_date(f.get("PKG_SALE_DATE"))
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

    county_price = _num(rec.get("PKG_SALE_PRICE"))
    deed = _epoch_date(rec.get("PKG_SALE_DATE"))
    book, page = str(rec.get("DEED_BOOK") or "").strip(), str(rec.get("DEED_PAGE") or "").strip()
    view.update(county_pin=f"{book}/{page}" if book and page else None, county_price=county_price,
                deed_date=deed.isoformat() if deed else None,
                deed=f"{book}/{page}" if book and page else None,
                zip=_zip(rec))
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

    if by["mismatch"] or by["not_found"]:
        why = []
        if by["mismatch"]:
            why.append("price_mismatch")
        if by["not_found"]:
            why.append("comp_not_on_county_record")
        ev["reason"] = "+".join(why)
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
