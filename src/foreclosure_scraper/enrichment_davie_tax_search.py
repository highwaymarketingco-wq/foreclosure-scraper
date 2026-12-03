"""Davie County NC real-estate tax bill search (maps.daviecountync.gov/itsnet/TaxBill.aspx):
fetches an owner's full multi-parcel bill history by NAME (last + first) in ONE request, narrows
it to the ONE parcel this row names (module doc, THE NAME-SEARCH + PARCEL-ID-TOKEN FILTER), and
restates it into raw['multi_year_delinquent_tax'] / raw['two_year_delinquent'] via
enrichment_ustaxdata_multiyear_tax.py's own build_block() / build_two_year_block() -- same
bills[] shape (year, status, total_due), same tax_calendar delinquency rules, so the two sources
never disagree about what counts as late.

WHY THIS EXISTS (2026-12-02/03, gap_matrix NC/Davie tax_aging_surfaced (~638 rows) +
atty_tax_verified_confirmed (~196 rows) research pass, both 0% built). The gap list names the
source as "tax/property card: maps.daviecountync.gov" -- live-confirmed real: the county's own
"Tax Bill Search" (linked today from www.daviecountync.gov/383/Tax-Bill-Search), a classic
ASP.NET WebForms app at maps.daviecountync.gov/itsnet/TaxBill.aspx (Microsoft-IIS/10.0, no
CAPTCHA, no login, NO __EVENTVALIDATION field at all -- simpler than Watauga's own sibling
site).

THE SITE, live-verified 2026-12-03 (the original research pass's own live sample re-confirmed,
plus one correction -- see THE ONE CORRECTION below):
    GET  https://maps.daviecountync.gov/itsnet/TaxBill.aspx
         -> fresh __VIEWSTATE / __VIEWSTATEGENERATOR every time (no __EVENTVALIDATION field
            exists on this page at all, unlike Watauga's three-hidden-field set).
    POST the same URL. __EVENTTARGET must be
         "ctl00$contentplaceholdertaxBillSearch$UsercontrolTaxbillSearch$buttonSearch" (a real
         <input type=submit> wired to WebForm_DoPostBackWithOptions, the same postback-button
         shape Watauga's own btnSearch uses -- a bare POST of the button's own name=value pair
         with no __EVENTTARGET set just re-renders the blank form, confirmed live). Every other
         field blank except ...textboxLastName / ...textboxFirstName (the search terms) and
         ...dropdownlistTaxYear="ALL" (this portal's own "All Years" option value, not a blank
         string the way Watauga's txtYear field works).
    -> a #...gridviewSearchResults table, one <tr> per bill YEAR-AND-PARCEL (an owner with
       several parcels gets one row per parcel per year, all interleaved), 10 <td> cells: [Year
       + Bill# ("2024  010730"), Account#, Owner Name, Owner Name2, Orig Levy, Balance, Disc
       Year, Property ID, Property Address, Message]. The Property ID cell joins its two id
       tokens with a bare <br/>, not a space or comma (live-captured; _parse_rows() replaces
       every tag with a SPACE before splitting it, not an empty string, or the two tokens would
       run together). Balance is ALWAYS a literal dollar string ("0.00" for a paid year -- never
       blank the way Watauga's Total Due cell can be), so delinquency here is read directly off
       a positive amount. A zero-match search renders the portal's own "No records found"
       sentinel instead (both shapes live-captured 2026-12-03; see
       tests/fixtures/davie_tax_search_*.html, captured verbatim that day).

THE ONE CORRECTION TO THE RESEARCH PASS (live-reverified 2026-12-03, not assumed). The research
wrote that the PIN column "matched byte-for-byte" the board's own parcel id, suggesting a
direct, crosswalk-free PIN/Parcel-Number search. Live-tested against this repo's OWN board rows
(several real Davie parcel ids, both this county's own alpha Map/Sub/Blk/Lot scheme -- e.g.
"L600000064", the law_firms.kania tax-sale leads' own identifier -- and the bare 10-digit
NCPIN-local scheme -- e.g. "5872806772", the liensnc/heir-estate rows' own identifier): NEITHER
the "Alternate Identifier" txtPIN box (tried bare, with a leading zero, and as the combined
"ALPHA NUMERIC" string exactly as the results grid displays it) NOR the 4-box "Parcel Number"
Map/Sub/Blk/Lot fields (tried splitting the alpha id's own characters into them) ever matched --
every one came back "No records found", even for a parcel confirmed moments later, by name, to
have real bills on file. Those two search fields evidently key off some OTHER identifier this
project has not isolated (the county's own internal CAMA parcel key is a reasonable guess, not
confirmed). The NAME search (Last/First Name boxes) is NOT similarly broken: it reliably returns
the owner's FULL bill history, and -- the actual finding this module relies on -- EVERY matched
row's own "Property ID" grid cell contains BOTH id schemes for that one parcel ("L600000064" /
"5766077390" for the same parcel), so the research's core claim (our parcel id is recoverable
from this portal without fabricating a translation) holds, just via a name search + a
parcel-id-TOKEN filter on the result grid instead of a direct PIN lookup. rows_for_parcel()
below is that filter.

REAL SAMPLE, LIVE 2026-12-03 (a genuine board row, a law_firms.kania tax-sale lead, re-checked
against the SAME portal the research pass used): FREEMAN MICHAEL / parcel_id "L600000064" ->
Property ID "L600000064" / "5766077390" on every one of its 6 bill-year rows (2021-2026), with
REAL unpaid balances on 2023 ($5.62, under tc.DE_MINIMIS), 2024 ($210.80) and 2025 ($265.16) -- a
genuine, still-open multi-year delinquency, not a paid-up test case. 2026's $231.77 is the
current levy, not yet matured. See tests/fixtures/davie_tax_search_multiyear.html.

NAME SEARCH, NOT A PARCEL SEARCH -- WHY THIS IS SAFE. Last name alone is NOT used (live-tested: a
bare "WALKER" last-name-only search returned only 51 rows spread across 10 DIFFERENT
same-surname owners -- the grid's own GridView pager, see PAGINATION below, had already cut the
page before reaching the one owner this test wanted). Last name is the board's owner_name's
first whitespace token; first name is its second (split_owner_name()). A one-token owner_name (a
company, an estate with no given name) never reaches this module -- see _eligible(). Searching
first+last narrows the match to ONE named person in practice (live-confirmed: FREEMAN MICHAEL and
WALKER LEWIS each returned exactly one owner's own rows, never a different same-surname person's)
-- and rows_for_parcel()'s own id-token filter is the real safety net regardless: a wrong-owner
row can never pass it, because it can never carry THIS row's own parcel id in its Property ID
cell. Same defensive shape as tax_lien_corebtpay.py's own _matching_rows(), adapted from a
prefix-resolve check to an exact-token-after-normalizing check (_norm_id).

PAGINATION, FLAGGED NOT CHASED (live-discovered 2026-12-03, not in the research pass at all): the
results grid is a standard ASP.NET GridView pager (confirmed live: a real "Page 1"/"Page 2" link
pair appeared for WALKER LEWIS, an 11-parcel landowner with 51+ bill rows on one search; see
tests/fixtures/davie_tax_search_pager.html). This module reads PAGE 1 ONLY -- it does not follow
a Page$2 postback. For the overwhelming majority of board rows (one or two parcels per owner, not
eleven) this never matters; for a rare large multi-parcel owner it can only ever UNDER-count (miss
a real delinquent year sitting on page 2), the same safe, non-fabricating direction every other
gap in this module already takes -- never an over-claim. has_next_page() exists so a caller (the
verifier) can tell the two "found nothing for this parcel" cases apart: genuinely absent vs.
possibly-just-on-page-2; enrich_davie_tax_search() below treats the latter the same way (skips
the row rather than writing a confident-looking empty block it cannot actually prove).

VERDICTS: none -- this is a fetch+restate module, not a verifier (tax_lien_davie.py is that). It
never guesses a bill is late; it only reads the county's own posted dollar amount for a year
that is already matured (tax_calendar's rules, the same ones every sibling multiyear module here
already uses).

NOT YET DONE (left for a future round, matching enrichment_watauga_tax_search.py's own stated
scope): scripts/backfill_davie_tax_search.py exists and wires this into patch_existing_rows()
against the live board, but has not been run at scale -- page_delay / rate-limit tuning here is
unverified past the handful of manual live-verification requests this module's own docstring
describes.
"""
from __future__ import annotations

import re
import traceback
from datetime import datetime, timezone
from typing import Iterable, Optional

import structlog

from .enrichment_ustaxdata_multiyear_tax import build_block, build_two_year_block
from .models import Listing

log = structlog.get_logger()

BASE_URL = "https://maps.daviecountync.gov/itsnet/TaxBill.aspx"
_PREFIX = "ctl00$contentplaceholdertaxBillSearch$UsercontrolTaxbillSearch$"
SRC_KEY = "davie_delinquent_tax"
RAW_KEY = "multi_year_delinquent_tax"
TWO_YEAR_KEY = "two_year_delinquent"
SOURCE_SLUG = "enrichment_davie_tax_search"
COUNTY = "Davie"

#: the two parcel-id shapes live-confirmed on this county's own board rows (module doc): the
#: alpha Map/Sub/Blk/Lot scheme (law_firms.kania / national.nc_upset_bids tax-sale leads: a
#: letter, then 7-14 more alnum-or-dash characters, e.g. "L600000064", "I5-000-00-024") and the
#: bare 10-digit NCPIN-local scheme (liensnc / heir-estate / environmental rows: exactly 10
#: digits, e.g. "5872806772"). Both are recognized because both are real, live board parcel_id
#: values for this county -- see _eligible()/applies().
_ALPHA_PARCEL_RE = re.compile(r"^[A-Z][0-9A-Z-]{7,14}$")
_NUMERIC_PARCEL_RE = re.compile(r"^\d{10}$")

_HIDDEN_RE = re.compile(r'name="(__VIEWSTATE|__VIEWSTATEGENERATOR|__EVENTVALIDATION)"[^>]*value="([^"]*)"')
_TABLE_RE = re.compile(r"gridviewSearchResults[^>]*>(.*?)</table>", re.S)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_AMOUNT_RE = re.compile(r"[\d,.]+")
#: a page-2-or-later GridView pager link (module doc, PAGINATION) -- any digit, not just "2":
#: a future, larger owner could show "Page$3" on an already-paged-once read.
_NEXTPAGE_RE = re.compile(r"gridviewSearchResults'\s*,\s*'Page\$\d+")


def parcel_shape_ok(pid: str) -> bool:
    pid = (pid or "").strip().upper()
    return bool(_ALPHA_PARCEL_RE.match(pid) or _NUMERIC_PARCEL_RE.match(pid))


def _norm_id(s: str) -> str:
    """Identifier comparison key: [0-9A-Z] only, uppercase -- the same discipline as
    verification.verifiers._tax_common.alnum(), duplicated here (this module stays
    verifier-independent; it is read BY the verifier, not the other way around) so
    "I5-000-00-024" and a dash-free board value compare equal."""
    return re.sub(r"[^0-9A-Z]", "", (s or "").upper())


def split_owner_name(owner_name: Optional[str]) -> Optional[tuple[str, str]]:
    """(last, first) -- the board's first two whitespace tokens, "LAST FIRST [MIDDLE/SUFFIX]"
    (module doc; confirmed against this county's own live Owner Name column, which shows the
    identical ordering). None for a one-token name (a company, an estate with no given name) --
    this portal's search has no field for that, and guessing one risks matching nobody, or the
    wrong somebody."""
    toks = (owner_name or "").split()
    return (toks[0], toks[1]) if len(toks) >= 2 else None


def hidden_fields(html: str) -> dict[str, str]:
    out = {"__VIEWSTATE": "", "__VIEWSTATEGENERATOR": "", "__EVENTVALIDATION": ""}
    for name, val in _HIDDEN_RE.findall(html):
        out[name] = val
    return out


def search_fields(last: str, first: str) -> dict[str, str]:
    """Every other field blank (module doc) -- the exact search-field portion of the POST body
    for every search this module makes, built in ONE place so the verifier computes the
    identical body for form_key() replay matching rather than hand-duplicating this list."""
    return {
        _PREFIX + "textboxLastName": last,
        _PREFIX + "textboxFirstName": first,
        _PREFIX + "textboxAccountNumber": "",
        _PREFIX + "ctrlParcelNumber$txtMAP": "",
        _PREFIX + "ctrlParcelNumber$txtSUB": "",
        _PREFIX + "ctrlParcelNumber$txtBLK": "",
        _PREFIX + "ctrlParcelNumber$txtLOT": "",
        _PREFIX + "ctrlParcelNumber$txtINT": "",
        _PREFIX + "ctrlParcelNumber$txtT": "",
        _PREFIX + "ctrlAlternateIdentifier$txtPIN": "",
        _PREFIX + "dropdownlistTaxYear": "ALL",
        _PREFIX + "textboxBillNumber": "",
        _PREFIX + "ddlOrderBy": "asc",
    }


def post_body(last: str, first: str, get_html: str) -> dict[str, str]:
    """The full POST body for one name search: the postback target, the GET's own fresh hidden
    fields, and search_fields()."""
    return {"__EVENTTARGET": _PREFIX + "buttonSearch", "__EVENTARGUMENT": "", "__LASTFOCUS": "",
            **hidden_fields(get_html), **search_fields(last, first)}


def has_next_page(html: str) -> bool:
    """True when the GridView pager shows a page beyond the one this module read (module doc,
    PAGINATION)."""
    return bool(_NEXTPAGE_RE.search(html or ""))


def _parse_rows(html: str) -> list[dict]:
    """Pure: every bill-year-and-parcel row from a #gridviewSearchResults grid (one owner's FULL
    multi-parcel history), or [] for the portal's own "No records found" sentinel. Cell text is
    read by POSITION (module doc's 10-cell shape), tags replaced with a SPACE (not stripped bare
    -- the Property ID cell's two id tokens are joined by a bare <br/>, module doc) rather than
    one long regex over the row, so a stray attribute on any cell can't break the match --
    live-verified against a real multi-parcel, multi-year result and the no-records page."""
    m = _TABLE_RE.search(html or "")
    if not m:
        return []
    rows: list[dict] = []
    for row_html in _ROW_RE.findall(m.group(1)):
        if "<th" in row_html or "PagerStyle" in row_html:
            continue
        cells = [_TAG_RE.sub(" ", c).strip() for c in _CELL_RE.findall(row_html)]
        if len(cells) != 10:
            continue  # the header row (no <td>s matched above) and a pager row both fail this
        year_bill = cells[0].split()
        if not year_bill or not year_bill[0].isdigit():
            continue  # defensive: a stray non-data <tr> inside the table wrapper
        amt_s = _AMOUNT_RE.search(cells[5])
        amt = float(amt_s.group(0).replace(",", "")) if amt_s else 0.0
        rows.append({
            "year": int(year_bill[0]),
            "bill_number": year_bill[1] if len(year_bill) > 1 else None,
            "account": cells[1] or None,
            "owner": cells[2] or None,
            "status": "unpaid" if amt > 0 else "paid",
            "total_due": amt if amt > 0 else None,
            "property_id_raw": cells[7] or None,
            "property_id_tokens": frozenset(_norm_id(t) for t in cells[7].split() if t),
            "address": cells[8] or None,
        })
    return rows


def rows_for_parcel(rows: list[dict], parcel_id: str) -> list[dict]:
    """Every row (paid or unpaid) whose own Property ID cell names EXACTLY this parcel (module
    doc, THE ONE CORRECTION) -- the real safety net against a same-surname different owner, or a
    different one of the SAME owner's several parcels, ever being counted as this row's own
    bill. Never a prefix/substring match: _norm_id() strips punctuation on both sides, then the
    normalized id must be ONE OF the (up to two) tokens the cell actually carries, not merely
    contained in one."""
    key = _norm_id(parcel_id)
    if not key:
        return []
    return [r for r in rows if key in r["property_id_tokens"]]


def fetch_rows(session, last: str, first: str) -> tuple[list[dict], bool]:
    """One live GET (fresh tokens -- this module does not know whether a stale VIEWSTATE would
    be accepted, and never risks finding out against a live county server) + one live POST of
    the owner's name, every other field blank. Returns (every row the owner's page 1 carries,
    whether a page 2 exists). Raises on a network/HTTP failure -- the caller decides how to
    treat that, same contract as every sibling multiyear module's own fetch_bills()."""
    html = session.get(BASE_URL, timeout=20).text
    resp = session.post(BASE_URL, data=post_body(last, first, html), timeout=20)
    return _parse_rows(resp.text), has_next_page(resp.text)


def _already_done(raw) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


def _eligible(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else None
    return bool(
        (li.state or "").strip().upper() == "NC"
        and (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and parcel_shape_ok((li.parcel_id or "").strip())
        and split_owner_name(li.owner_name) is not None
        and not _already_done(raw)
    )


def enrich_davie_tax_search(listings: Iterable[Listing], *, session=None,
                            max_rows: Optional[int] = None) -> dict[str, int]:
    """Walk NC Davie rows with a usable (shape-matched) parcel_id AND a two-token owner_name,
    fetch each owner's full bill history LIVE (one GET + one POST per row; module doc explains
    why this is a name search, not a direct parcel lookup), narrow it to THIS row's own parcel
    via rows_for_parcel(), and write raw['davie_delinquent_tax'] (the matched bills) plus --
    reusing enrichment_ustaxdata_multiyear_tax.py's own logic unmodified --
    raw['multi_year_delinquent_tax'] / raw['two_year_delinquent']. A row whose parcel has no
    matched row AND whose read might be page-truncated (module doc, PAGINATION) is skipped
    entirely rather than written as a confident empty result it cannot actually prove."""
    from curl_cffi import requests as creq  # deferred: only this function needs the network dep

    stats = {"eligible": 0, "fetched": 0, "qualified": 0, "two_year_written": 0,
             "fetch_errors": 0, "no_match": 0, "possibly_truncated": 0}
    sess = session or creq.Session(impersonate="chrome")
    for li in listings:
        if not _eligible(li):
            continue
        stats["eligible"] += 1
        if max_rows is not None and stats["fetched"] >= max_rows:
            break
        split = split_owner_name(li.owner_name)
        if split is None:
            continue  # _eligible() already required this; defensive only
        last, first = split
        try:
            all_rows, more = fetch_rows(sess, last, first)
        except Exception:  # noqa: BLE001 -- one bad fetch must not kill the run
            stats["fetch_errors"] += 1
            log.error("davie_tax_search.fetch_failed", parcel_id=li.parcel_id,
                      traceback=traceback.format_exc())
            continue
        stats["fetched"] += 1
        matched = rows_for_parcel(all_rows, li.parcel_id)
        if not matched:
            stats["no_match"] += 1
            if more:
                stats["possibly_truncated"] += 1
                continue  # module doc, PAGINATION: never write an absence this can't prove
        bills = [{"year": r["year"], "status": r["status"], "total_due": r["total_due"]}
                for r in matched]
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw[SRC_KEY] = {"bills": bills, "fetched_at": datetime.now(timezone.utc).isoformat()}
        block = build_block(bills, COUNTY, li.parcel_id)
        if block:
            li.raw[RAW_KEY] = block
            stats["qualified"] += 1
        li.raw[TWO_YEAR_KEY] = build_two_year_block(bills, COUNTY)
        stats["two_year_written"] += 1
    log.info("davie_tax_search.done", **stats)
    return stats
