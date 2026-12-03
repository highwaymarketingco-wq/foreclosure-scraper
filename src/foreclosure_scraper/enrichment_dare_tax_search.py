"""Dare County NC tax certification lookup (tax.darecountync.gov/taxcert.php): fetches a
parcel's full multi-year bill history in ONE plain GET (no session, no VIEWSTATE -- simpler
than Watauga's portal) and restates it into raw['multi_year_delinquent_tax'] /
raw['two_year_delinquent'] via enrichment_ustaxdata_multiyear_tax.py's own build_block() /
build_two_year_block(), same as enrichment_watauga_tax_search.py.

WHY THIS EXISTS (docs/gap_matrix/gap_list_2026-11-28.csv). Dare carried 4 sourced-not-built
cells (multi_year_delinquent_tax, rollback_exposure, tax_aging_surfaced, atty_tax_verified_
confirmed; ~879 NC rows each) against "tax/property card: tax.darecountync.gov".

ONLY A SUBSET IS COVERED, ON PURPOSE -- READ BEFORE EXTENDING. Dare runs TWO parallel parcel
identifiers: a 9-digit "tax parcel number" (what this portal's own search wants, e.g.
"014822090") and a 12-digit dashed "PIN#" (e.g. "054913-14-4650", stripped "054913144650" --
what the county's GIS/assessment system and, apparently, THIS BOARD'S OWN SCRAPER store as
parcel_id for most Dare rows). Measured 2026-11-28 against the live board: of 368 NC Dare rows
carrying a parcel_id, only 50 (14%) are already in the plain 9-digit shape this portal accepts
directly; 310 (84%) carry the 12-digit PIN shape, which this portal's search does NOT accept
(live-confirmed: a 12-digit value here returns the same "CONTACT TAX OFFICE... FOR
CERTIFICATION" no-record sentinel as any other unrecognized string). NO live PIN -> tax-parcel-
number crosswalk was found or attempted this round (the GIS portal at maps.darecountync.gov
takes a parcel param in its URL the same shape this module searches by, suggesting it is PIN-
aware, but a real crosswalk call was not built or tested) -- _eligible() below gates on the
9-digit shape specifically so this module only ever touches rows it can actually search, rather
than silently no-op'ing on the other 84%. Closing that majority needs the crosswalk step first;
flagging it here rather than letting a future round assume this module already covers it.

THE SITE (live-verified 2026-11-28): GET https://tax.darecountync.gov/taxcert.php?parcel=<9-
digit>, no session, no POST, no form tokens of any kind -- the simplest of the tax portals
built against on this project so far. Response is a single HTML <table>, one <tr> per bill
year: [Listed Owner, Year, Bill Ref, Orig Amt, Adj Amt, Orig Pd, Activity Date, Int Pd/Refund,
UnPd Bal, Int Due, Taxes Due]. A paid year has Orig Pd == Orig Amt (adjusted) and a populated
Activity Date; an unpaid year has Orig Pd=0.00, no Activity Date, and Taxes Due > 0 -- read
directly off Taxes Due (the final column, principal + interest), the same "read the county's
own posted total" convention enrichment_watauga_tax_search.py uses for Watauga's Total Due.
A parcel with no record on file renders a short "CONTACT TAX OFFICE ... FOR CERTIFICATION"
message instead of a table (live-confirmed both shapes 2026-11-28; see tests/fixtures/
dare_taxcert_*.html, captured verbatim from the real site that day).

THE PIN CROSSWALK (added 2026-12-03, closing most of the 84% gap above). Dare's own GeoServer
WFS layer Production:tax_polygons24 -- already configured as enrichment_arcgis.NC_WFS["Dare"]
for OTHER field enrichment (owner/value/situs via address search); its own altid/parid fields
just were never read before this change -- carries BOTH the board's 12-digit PIN
(altid/altidmaster) and this portal's own 9-digit tax-parcel-number (parid) on the SAME feature
row. One CQL_FILTER altid='<pin>' GetFeature call therefore resolves the crosswalk with no
second layer (gis_polygons) needed. Live-verified 2026-12-03 against 7 independently-pulled
PIN/parcel pairs (not just reproducing an earlier report's one sample): every pair's taxcert.php
round-trip returned a real bill table whose owner name matched the WFS feature's own own1 field,
including one (009547000, ROY VANCE A) with a genuine live unpaid balance. The raw PIN itself
(unstripped, 12 digits) still returns the portal's "CONTACT TAX OFFICE" sentinel, as before --
only the crosswalked 9-digit value works.

KNOWN LIMITATION, FLAGGED NOT FIXED (same discipline as the 84% gap above): a prior research
pass reported that a single base PIN can cover several condo-unit sub-parcels, each its own
distinct parid (disambiguated on the county's side by pin14, the PIN plus a 2-digit unit
suffix) -- not independently re-confirmed here with a live condo example. This crosswalk never
guesses: parse_crosswalk_response() requires EXACTLY one matching WFS feature; zero or 2+
matches both resolve to None (a crosswalk miss, counted separately in enrich_dare_tax_search's
own stats), never a wrong unit's bill attached to this row. A PIN needing condo disambiguation
therefore stays uncrosswalked here.

VERDICTS: none -- fetch+restate only, not a verifier, same stance as Watauga's module. (A
separate verifier, verification/verifiers/tax_lien_dare.py, re-checks this same source live for
atty_tax_verified_confirmed and does carry verdicts -- see that module's own docstring.)
"""
from __future__ import annotations

import json
import re
import traceback
from datetime import datetime, timezone
from typing import Iterable, Optional
from urllib.parse import urlencode

import structlog

from .enrichment_arcgis import NC_WFS, _cql_escape
from .enrichment_ustaxdata_multiyear_tax import build_block, build_two_year_block
from .models import Listing

log = structlog.get_logger()

BASE_URL = "https://tax.darecountync.gov/taxcert.php"
SRC_KEY = "dare_delinquent_tax"
RAW_KEY = "multi_year_delinquent_tax"
TWO_YEAR_KEY = "two_year_delinquent"
SOURCE_SLUG = "enrichment_dare_tax_search"
COUNTY = "Dare"

#: the Dare GeoServer WFS config enrichment_arcgis.py already carries for other field work --
#: reused here, not duplicated, so the two modules can never drift onto two different URLs for
#: the same county's WFS endpoint.
_WFS_CFG = NC_WFS["Dare"]

# ONLY the plain 9-digit tax-parcel-number shape -- the 12-digit PIN shape the board mostly
# carries for Dare is NOT accepted by this portal's search (see module docstring).
_PARCEL_RE = re.compile(r"^\d{9}$")
#: the board's own 12-digit PIN shape (module docstring's "987309166326"-style value) -- NOT
#: accepted directly by taxcert.php, crosswalked to a _PARCEL_RE value first (crosswalk_pin()).
_PIN_RE = re.compile(r"^\d{12}$")
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_AMOUNT_RE = re.compile(r"[\d,.]+")


def bills_url(parcel_id: str) -> str:
    """The exact taxcert.php GET url for one 9-digit tax-parcel-number. A plain string build
    (parcel_id is always digits-only by the time either caller reaches this, never escaped
    user input) -- one shared builder so fetch_bills() below and
    verification/verifiers/tax_lien_dare.py's client.get_text(url) (whose ReplayFetcher test
    fixtures key a recording by the exact URL string asked) can never drift onto two different
    query strings for what must be the identical request."""
    return f"{BASE_URL}?parcel={parcel_id}"


def crosswalk_url(pin: str) -> str:
    """The exact GeoServer WFS GetFeature GET url that resolves one 12-digit board PIN to this
    portal's own 9-digit tax-parcel-number (module docstring, THE PIN CROSSWALK). count=2, not 1:
    just enough to tell "exactly one match" from "an ambiguous 2+ match" without over-fetching --
    parse_crosswalk_response() below trusts only the former. Same one-shared-builder reasoning as
    bills_url(): this verifier's own crosswalk GET and enrich_dare_tax_search()'s live fetch must
    build the identical request, so both call this function rather than each building their own
    query string."""
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": _WFS_CFG["type_names"], "outputFormat": "application/json",
        "CQL_FILTER": f"altid = '{_cql_escape(pin)}'", "count": "2",
    }
    return f"{_WFS_CFG['url']}?{urlencode(params)}"


def parse_crosswalk_response(body: str) -> Optional[str]:
    """Pure: the live WFS GetFeature response's own 9-digit parid, or None -- for a malformed/
    non-JSON body, zero matching features (no WFS feature carries this altid), or 2+ matching
    features (an ambiguous altid -- module docstring's KNOWN LIMITATION; never guess which
    unit's parid is the row's own)."""
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    feats = data.get("features") if isinstance(data, dict) else None
    if not isinstance(feats, list) or len(feats) != 1:
        return None
    props = feats[0].get("properties") if isinstance(feats[0], dict) else None
    parid = str((props or {}).get("parid") or "").strip()
    return parid if _PARCEL_RE.match(parid) else None


def crosswalk_pin(session, pin: str) -> Optional[str]:
    """One live GET against Dare's GeoServer WFS -- the board's 12-digit PIN -> this portal's
    own 9-digit tax-parcel-number, or None (parse_crosswalk_response: never a guess on an
    ambiguous match). Raises on a network/HTTP failure, same contract as fetch_bills() below."""
    resp = session.get(crosswalk_url(pin), timeout=20)
    return parse_crosswalk_response(resp.text)


def _already_done(raw) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


def _eligible(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else None
    pid = (li.parcel_id or "").strip()
    return bool(
        (li.state or "").strip().upper() == "NC"
        and (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()
        # the 9-digit tax-parcel-number shape (searchable directly) OR the board's 12-digit PIN
        # shape (crosswalked first in enrich_dare_tax_search() below -- module docstring)
        and (_PARCEL_RE.match(pid) or _PIN_RE.match(pid))
        and not _already_done(raw)
    )


def _parse_bills(html: str) -> list[dict]:
    """Pure: one dict per bill year from the taxcert table, or [] for the portal's own
    "CONTACT TAX OFFICE" no-record sentinel. Cell text read by position (index 1 = Year,
    index 10 = Taxes Due) so a stray attribute on any one cell can't break the match."""
    bills: list[dict] = []
    for row_html in _ROW_RE.findall(html):
        cells = [_TAG_RE.sub("", c).strip() for c in _CELL_RE.findall(row_html)]
        if len(cells) != 11 or not cells[1].isdigit():
            continue  # the header row and the no-record page both fail this shape
        year = int(cells[1])
        amt_s = _AMOUNT_RE.search(cells[10])
        amt = float(amt_s.group(0).replace(",", "")) if amt_s else 0.0
        bills.append({"year": year, "status": "unpaid" if amt > 0 else "paid",
                      "total_due": amt if amt > 0 else None})
    return bills


def fetch_bills(session, parcel_id: str) -> list[dict]:
    """One live GET, no session state needed across calls (unlike Watauga's VIEWSTATE dance).
    Raises on a network/HTTP failure -- the caller (enrich_dare_tax_search) decides how to
    treat that."""
    resp = session.get(bills_url(parcel_id), timeout=20)
    return _parse_bills(resp.text)


def enrich_dare_tax_search(listings: Iterable[Listing], *, session=None,
                           max_rows: Optional[int] = None) -> dict[str, int]:
    """Walk NC Dare rows with a 9-digit (tax-parcel-number-shaped) OR 12-digit (board PIN-shaped)
    parcel_id, fetch each one's full bill history LIVE, and write raw['dare_delinquent_tax'] (the
    fetched bills) plus -- reusing enrichment_ustaxdata_multiyear_tax.py's own logic unmodified --
    raw['multi_year_delinquent_tax'] / raw['two_year_delinquent']. A 12-digit PIN row is
    crosswalked to its 9-digit tax-parcel-number first (crosswalk_pin(), module docstring's THE
    PIN CROSSWALK); a PIN the crosswalk cannot resolve to exactly one WFS feature is counted in
    crosswalk_misses and otherwise left untouched, same "leave alone, do not fabricate" stance as
    every other gap in this module. build_block()/the SRC_KEY block are still keyed by the row's
    OWN li.parcel_id (the PIN, unchanged) even for a crosswalked row -- the 9-digit value is only
    ever used for the live HTTP fetch itself, never written in place of the row's own identity."""
    from curl_cffi import requests as creq  # deferred: only this function needs the network dep

    stats = {"eligible": 0, "fetched": 0, "qualified": 0, "two_year_written": 0, "fetch_errors": 0,
             "crosswalked": 0, "crosswalk_misses": 0}
    sess = session or creq.Session(impersonate="chrome")
    for li in listings:
        if not _eligible(li):
            continue
        stats["eligible"] += 1
        if max_rows is not None and stats["fetched"] >= max_rows:
            break
        pid = li.parcel_id.strip()
        tax_parcel = pid
        if _PIN_RE.match(pid):
            try:
                tax_parcel = crosswalk_pin(sess, pid)
            except Exception:  # noqa: BLE001 -- one bad crosswalk must not kill the run
                stats["fetch_errors"] += 1
                log.error("dare_tax_search.crosswalk_failed", parcel_id=pid,
                          traceback=traceback.format_exc())
                continue
            if not tax_parcel:
                stats["crosswalk_misses"] += 1
                continue
            stats["crosswalked"] += 1
        try:
            bills = fetch_bills(sess, tax_parcel)
        except Exception:  # noqa: BLE001 -- one bad fetch must not kill the run
            stats["fetch_errors"] += 1
            log.error("dare_tax_search.fetch_failed", parcel_id=pid,
                      traceback=traceback.format_exc())
            continue
        stats["fetched"] += 1
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw[SRC_KEY] = {"bills": bills, "fetched_at": datetime.now(timezone.utc).isoformat(),
                           **({"tax_parcel": tax_parcel} if tax_parcel != pid else {})}
        block = build_block(bills, COUNTY, li.parcel_id)
        if block:
            li.raw[RAW_KEY] = block
            stats["qualified"] += 1
        li.raw[TWO_YEAR_KEY] = build_two_year_block(bills, COUNTY)
        stats["two_year_written"] += 1
    log.info("dare_tax_search.done", **stats)
    return stats
