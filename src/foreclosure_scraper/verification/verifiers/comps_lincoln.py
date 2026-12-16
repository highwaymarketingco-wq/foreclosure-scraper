"""comps, Lincoln County NC: do the board's sold comps match the county's own record of those
sales? The SAME drift detector as comps_buncombe.py/comps_mecklenburg.py/comps_henderson.py/
comps_laurens.py/comps_gaston.py (read any of their docstrings for the full rationale); this
module exists because gap_matrix's own gap_list shows `comps` as built-not-verified for ~20+
counties, Lincoln (1,271 est_rows_affected) among them.

THE SOURCE -- TWO TABLES, as of the 2026-12-15 host migration off the dead
arcgisserver.lincolncountync.gov (see enrichment_owner_mailing.py / f18aa83b for the
canonical replacement host). The Parcels layer this module originally used for BOTH
situs and sale data (Tax/Server_OperationalSP/MapServer/6, the SAME layer registered in
enrichment_arcgis.py) now carries SALEPRICE/SDATE for ZERO of its 57,146 rows -- live-
confirmed 2026-12-15 (`returnCountOnly` on `SALEPRICE IS NOT NULL` -> 0). Sale history
has moved to its own table, Tax/Server_Tables/MapServer/4 ("Sales", 317,471 rows),
joined by the Parcels layer's AKPAR_ == the Sales table's AMPAR. So: resolve the comp's
address to a parcel on the Parcels layer (AKPAR_, PHYSICALADDR -- no sale data requested
there anymore), then fetch that parcel's sale history from the Sales table (AMSLAM,
AMDBOK, AMDPGE, AMDDATESTR) -- one extra query per distinct parcel, not per comp (same
per-sweep cache as the address query).

Live-verified 2026-12-15 against the SAME three real comps this module was built and
tested against on 2026-12-01 (byte-for-byte matching results, confirming the sale DATA
itself is unchanged, only its table moved): "156 Shields Dr" -> AKPAR_ 103722 -> Sales
row AMSLAM 399000, AMDBOK/AMDPGE "3520"/"74", AMDDATESTR "07/14/2026" (3 sale-history
rows total for this parcel: 2021, 2023, 2026 -- the date-pin disambiguation below
resolves to the 2026 row, same logic the old single-parcel-collision case already used,
now exercised on sale HISTORY instead). `AMDDATESTR` (esriFieldTypeString, slash-
delimited MM/DD/YYYY, e.g. "07/14/2026") is the string counterpart of `AMDTSL`
(esriFieldTypeInteger, YYYYMMDD) -- using AMDDATESTR keeps `_sale_date`'s existing
MM/DD/YYYY parser unchanged. `AMSLAM` (esriFieldTypeInteger) is the same real-numeric
shape SALEPRICE was. The Sales table carries no situs/address field at all (confirmed
from its own field list), so the two-step join is required, not a design choice.

`QUALIFIEDCODE` (on the Parcels layer) and `AMQFCD` (on the Sales table, almost
certainly its successor) are CAMA qualified/disqualified-sale codes, still not used for
filtering here -- unchanged reasoning from the original 2026-12-01 analysis: three real
comps verified below (QUAL codes T, C, E on the old layer) spanned three different codes
with no correlation to data quality, so the empirical nominal-price check is the right
tool, not a guess at an unpublished code's meaning.

THREE LIVE CHECKS, RE-RUN AGAINST THE SALES TABLE 2026-12-15 (originally run against the
single Parcels layer 2026-12-01; the same discipline that correctly rejected Spartanburg SC
and Pickens SC as dead ends and correctly cleared Henderson/Gaston/Laurens):
  1. Populated: `AMSLAM > 0` returns 99,333 of 317,471 sale-history ROWS (31.3% -- not directly
     comparable to the old PARCEL-level 48.5%, since this table is one row per sale EVENT, not
     per parcel, and most parcels carry 2-3+ historical rows).
  2. Nominal-consideration garbage (the Laurens landmine): `AMSLAM > 0 AND AMSLAM <= 100`
     returns only 36 of 317,471 (0.01%) -- still negligible. NOMINAL_PRICE_FLOOR kept at the
     same value, unchanged.
  3. Freshness (the Pickens landmine): `AMDDATESTR LIKE '%/2026'` returns 7,669 real sales,
     confirming the table is actively, currently maintained -- not stale.

Three real board comps live-verified 2026-12-15 against the new Sales table (the SAME three
addresses this module was built and tested against on 2026-12-01 -- the sale data itself is
unchanged, only its table moved):
  "156 Shields Dr" $399,000 (board, sold 2026-07-13) -> AKPAR_ 103722 -> 3 Sales rows (2021,
  2023, 2026); date-pinned to AMSLAM 399000, AMDDATESTR "07/14/2026" -- EXACT price match,
  1-day date gap: match.
  "2720 Startown Rd" $93,000 (board, sold 2026-05-07) -> AKPAR_ 18110 -> AMSLAM 93000,
  AMDDATESTR "05/07/2026" -- EXACT match both fields: match.
  "401 Little St" $145,000 (board, sold 2026-04-30) -> AKPAR_ 106648 -> 3 Sales rows: AMSLAM
  145000/AMDDATESTR "04/30/2026" (gap 0 days), AMSLAM 0/"06/14/2023", AMSLAM 0/"08/20/2026".
  THE MIGRATION FIXED A REAL LIMITATION: on the old single-latest-deed layer this comp read as
  SALEPRICE 0, SDATE "08/20/2026" (112 days off, correctly resolved unresolvable rather than a
  false mismatch -- the scenario this module's date-gap guard was built and tested against).
  With the full Sales history now visible, date-pinning against the comp's claimed 2026-04-30
  sale correctly finds the 04/30/2026 row instead (gap 0, exact price match): this comp now
  resolves `match`, not `unresolvable`. The date-gap guard is unchanged and still covers a
  genuinely-missing-sale case (see test_a_claimed_sale_with_no_matching_history_entry_is_
  unresolvable) -- this one specific comp just no longer needs it, because the data it was
  missing is no longer missing.

NO BOUNDARY SIGNAL USED, DELIBERATELY. No ZIP/municipality field was sampled for a border-
county allowlist (Lincoln borders Mecklenburg, Gaston, Catawba, Iredell) -- following Laurens's
and Gaston's own precedent, a not-found comp here ALWAYS resolves `unresolvable`, never a hard
refute. Caution where a boundary check hasn't been built, not a corner cut on the match/mismatch
side (which all three live checks above confirm is sound).

WHICH ROWS (applies). NC Lincoln rows whose raw carries sold comps (`raw.comps`, non-empty).
DETAIL_KEYS = ("comps",): comps live in the lazy-detail sidecar, same as every comps verifier.

PER COMP / VERDICT: identical vocabulary to every comps verifier (match/mismatch/not_found/
unresolvable/lookup_failed; refuted/stale/confirmed/unconfirmed).

GOVERNS = () (informational): comps feed calc's ARV, not the distress score directly.

TTL 30 days, retry 14: a deed changes rarely, this is a drift check.

EVIDENCE: address, sale price, sale date, and deed book/page only -- NAME1/NAME2/ADDRESS1/
ADDRESS2/CITY/STATE/ZIP/COOWNERID/OWNERID (owner identity and mailing address, on the Parcels
layer) and AMOWID (the Sales table's own owner reference) are never requested from either
table or published, even though they exist on both.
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
SOURCE = "Lincoln County NC parcel + sales tables (gis.lincolncountync.gov)"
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
#: defensive floor only -- live-measured 2026-12-15 against the Sales table: 36 of 317,471
#: sale-history rows show AMSLAM in (0, 100] (0.01%), still negligible. Kept low on purpose:
#: this data is genuinely clean, a high floor here would just hide real low-value rural sales.
NOMINAL_PRICE_FLOOR = 100.0

#: Parcels layer: resolves a comp's street address to a parcel (AKPAR_). Sale price/date no
#: longer live here (see module docstring) -- this query is situs-only.
PARCEL_LAYER_QUERY = ("https://gis.lincolncountync.gov/server/rest/services/"
                      "Tax/Server_OperationalSP/MapServer/6/query")
PARCEL_LAYER = PARCEL_LAYER_QUERY.rsplit("/query", 1)[0]
#: situs + join-key only -- never NAME1/NAME2/ADDRESS1/ADDRESS2/CITY/STATE/ZIP/COOWNERID/
#: OWNERID (owner identity or mailing address, personal data this verifier never requests).
_PARCEL_FIELDS = "AKPAR_,PHYSICALADDR"

#: Sales table: full sale history for a parcel, keyed by AMPAR == the Parcels layer's AKPAR_.
SALES_LAYER_QUERY = ("https://gis.lincolncountync.gov/server/rest/services/"
                     "Tax/Server_Tables/MapServer/4/query")
SALES_LAYER = SALES_LAYER_QUERY.rsplit("/query", 1)[0]
#: sale price/date/deed only -- never AMOWID (the Sales table's own owner reference).
_SALES_FIELDS = "AMSLAM,AMDBOK,AMDPGE,AMDDATESTR"
#: kept for the no-personal-column test, which checks every field this module requests
#: from either table.
_FIELDS = _PARCEL_FIELDS + "," + _SALES_FIELDS

LAYER = f"{PARCEL_LAYER} + {SALES_LAYER}"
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
    if county != "lincoln":
        return False
    return any(c.get("address") for c in comps_of(row))


# ---------------------------------------------------------------------------
# the layer, one query per distinct WHERE per sweep run
# ---------------------------------------------------------------------------

def _esc(v: str) -> str:
    return v.replace("'", "''")


def street_where(parts: dict, *, broad: bool = False) -> str:
    """PHYSICALADDR is one plain combined "<house> <street...>" string -- confirmed live
    2026-12-01 ("156 SHIELDS DR" for a board comp "156 Shields Dr"): the house-number +
    street-prefix LIKE, anchored at the START and wildcarded at the end, matches with no
    special-casing. `broad`: just the longest word of the street (a comp whose street spelling
    differs from the county's)."""
    street = parts["street"]
    if broad:
        street = max(street.split(), key=len)
    return (f"UPPER(PHYSICALADDR) LIKE '{_esc(parts['house'])} {_esc(street)}%'")


def parcel_query_url(where: str) -> str:
    return PARCEL_LAYER_QUERY + "?" + urlencode({"where": where, "outFields": _PARCEL_FIELDS,
                                                  "returnGeometry": "false", "f": "json",
                                                  "resultRecordCount": RESULT_COUNT})


def sales_query_url(ampar: str) -> str:
    return SALES_LAYER_QUERY + "?" + urlencode({"where": f"AMPAR='{_esc(ampar)}'",
                                                 "outFields": _SALES_FIELDS, "f": "json"})


def deed_count_url(book: str, page: str) -> str:
    where = f"AMDBOK='{_esc(book)}' AND AMDPGE='{_esc(page)}'"
    return SALES_LAYER_QUERY + "?" + urlencode({"where": where, "returnCountOnly": "true",
                                                "f": "json"})


# client -> {cache_key: ("ok", ...) | ("error", msg)}; dies with the sweep's client.
_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()


def _cache(client: Any) -> dict:
    try:
        return _RUNS.setdefault(client, {})
    except TypeError:                       # not weak-referenceable: no sharing
        return {}


async def _query(client: Any, kind: str, key_value: str, counter: list) -> tuple[str, Any]:
    """kind='parcel' (where-clause -> situs rows), 'sales_hist' (AKPAR_/AMPAR -> that
    parcel's full sale history), or 'deed_count' (book+page, joined by "\\x1f", -> a row
    count on the Sales table). ("ok", [attribute dicts]) for parcel/sales_hist, ("ok", n)
    for deed_count; ("error", message) on a failure. One request per distinct (kind,
    key_value) per sweep run -- cache keys are kind-qualified so a parcel WHERE-clause and
    a sales AMPAR value can never collide even if the literal strings matched."""
    cache = _cache(client)
    cache_key = f"{kind}:{key_value}"
    if cache_key in cache:
        return cache[cache_key]
    counter[0] += 1
    if kind == "parcel":
        url = parcel_query_url(key_value)
    elif kind == "sales_hist":
        url = sales_query_url(key_value)
    elif kind == "deed_count":
        book, page = key_value.split("\x1f", 1)
        url = deed_count_url(book, page)
    else:  # pragma: no cover - programmer error, not a runtime condition
        raise ValueError(f"unknown query kind {kind!r}")
    try:
        data = await client.get_json(url)
        if not isinstance(data, dict) or data.get("error"):
            err = (data or {}).get("error") if isinstance(data, dict) else type(data).__name__
            out: tuple[str, Any] = ("error", f"ArcGIS error: {str(err)[:160]}")
        elif kind == "deed_count":
            out = ("ok", int(data["count"]))
        else:
            out = ("ok", [f.get("attributes") or {} for f in (data.get("features") or [])
                          if isinstance(f, dict)])
    except Exception as exc:  # noqa: BLE001 - the comp answers lookup_failed
        out = ("error", f"{type(exc).__name__}: {str(exc)[:160]}")
    cache[cache_key] = out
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
    """AMSLAM (Sales table; was SALEPRICE on the old single-layer design) is a real numeric
    (esriFieldTypeInteger) field -- no string-comma parsing needed, unlike Laurens's
    Sale_Price. Returns None for zero/missing AND for nominal-consideration deeds below
    NOMINAL_PRICE_FLOOR."""
    f = _num(v)
    if f is None:
        return None
    return f if f >= NOMINAL_PRICE_FLOOR else None


def _sale_date(v: Any) -> Optional[date]:
    """AMDDATESTR (Sales table; was SDATE on the old single-layer design) is a plain
    MM/DD/YYYY string -- confirmed live (e.g. "07/14/2026"), a THIRD date-field shape in
    this vein (not the epoch-ms of Mecklenburg/Henderson/Gaston, not the bare YYYYMMDD
    string of Laurens)."""
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        return datetime.strptime(v.strip(), "%m/%d/%Y").date()
    except ValueError:
        return None


def _done(view: dict, status: str, reason: Optional[str] = None) -> dict:
    view["status"] = status
    if reason:
        view["reason"] = reason
    return view


async def _not_found(view: dict) -> dict:
    """No parcel at the comp's address. This module does not attempt a ZIP-based in-county
    boundary check (see module docstring's NO BOUNDARY SIGNAL USED section) -- a not-found
    comp here ALWAYS resolves `unresolvable`, never a hard refute, the same conservative
    choice comps_laurens.py/comps_gaston.py made for the same reason."""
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
    st, parcels = await _query(client, "parcel", where, counter)
    if st != "ok":
        view["error"] = parcels
        return _done(view, "lookup_failed", "lookup_error")
    identified = "street"
    if not parcels:
        broad = street_where(parts, broad=True)
        if broad != where:
            st, parcels = await _query(client, "parcel", broad, counter)
            if st != "ok":
                view["error"] = parcels
                return _done(view, "lookup_failed", "lookup_error")
            identified = "street_broad"
    if not parcels:
        return await _not_found(view)

    # One or more parcels matched the address (almost always one; the street-collision case
    # the old design guarded against). For each, pull its FULL sale history from the Sales
    # table (one query per distinct AKPAR_, not per comp) and pool every row together --
    # date-pinning below then finds the sale closest to this comp's claimed date, whether
    # that's disambiguating between colliding parcels or between one parcel's own past sales
    # (the common case: most parcels carry 2-3+ historical sale-history rows).
    akpars = sorted({str(p.get("AKPAR_") or "").strip() for p in parcels if p.get("AKPAR_")})
    if not akpars:
        return await _not_found(view)
    multi_parcel = len(akpars) > 1
    cands: list[dict] = []
    for ak in akpars:
        st, rows = await _query(client, "sales_hist", ak, counter)
        if st != "ok":
            view["error"] = rows
            return _done(view, "lookup_failed", "lookup_error")
        cands.extend(rows)
    if not cands:
        # A real parcel, but no sale-history row at all -- e.g. never resold, or too old to
        # be digitized. Same conservative label as a nominal/zero-price row: there is simply
        # no usable price here to compare against.
        return _done(view, "unresolvable", "no_price_on_record")

    rec: Optional[dict]
    if len(cands) > 1:
        # Two distinct kinds of ambiguity get disambiguated the same way (nearest sale date
        # to the comp's claim) but are NOT equally trustworthy: multiple candidate PARCELS
        # (multi_parcel, the street-collision case the old design guarded against) means
        # real identification uncertainty, while one parcel's own sale HISTORY (the common
        # case now that full history is visible) is a confidently-identified parcel, just
        # picking which of its past sales this comp refers to. "+sale_pin" (not "+date_pin")
        # for the latter, so the hard-mismatch guard below can still fire for it.
        dated: list[tuple[int, dict]] = []
        for f in cands:
            dd = _sale_date(f.get("AMDDATESTR"))
            if dd is not None and claimed is not None:
                dated.append((abs((dd - claimed).days), f))
        ambiguous_reason = "ambiguous_parcel" if multi_parcel else "ambiguous_sale"
        if not dated:
            view["candidates"] = len(cands)
            return _done(view, "unresolvable", ambiguous_reason)
        dated.sort(key=lambda t: t[0])
        if len(dated) >= 2 and dated[0][0] == dated[1][0]:
            view["candidates"] = len(cands)
            return _done(view, "unresolvable", ambiguous_reason)
        rec = dated[0][1]
        view["candidates"] = len(cands)
        identified += "+date_pin" if multi_parcel else "+sale_pin"
    else:
        rec = cands[0]

    county_price = _sale_price(rec.get("AMSLAM"))
    deed = _sale_date(rec.get("AMDDATESTR"))
    book, page = str(rec.get("AMDBOK") or "").strip(), str(rec.get("AMDPGE") or "").strip()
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
        # The date-pinned record (closest Sales-history row to the comp's claimed date) is
        # zero/missing or a nominal-consideration deed (NOMINAL_PRICE_FLOOR). With the full
        # sale history now visible (see module docstring), this is a genuinely price-less
        # record close to the claimed date, not a hidden-behind-a-later-deed case -- that
        # case is now resolved correctly by date-pinning instead.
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
    # "+sale_pin" is excluded from NEITHER a street_broad match NOR a multi-parcel
    # "+date_pin" -- it's a confidently-identified single parcel, just disambiguated among
    # its own past sales (see the comment where it's set, above). "street_broad" and
    # "+date_pin" (genuine identification uncertainty) still bar a hard mismatch verdict.
    if identified not in ("street", "street+sale_pin"):
        return _done(view, "unresolvable", "price_differs_identity_by_date_only")
    # A deed that conveys several parcels records their combined price on each: not this
    # comp's one-house price. One count request, only for a prospective mismatch.
    if not (book and page):
        return _done(view, "unresolvable", "price_differs_deed_unidentified")
    st, n = await _query(client, "deed_count", f"{book}\x1f{page}", counter)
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
