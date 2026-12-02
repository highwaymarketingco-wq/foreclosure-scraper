"""Charleston County SC Register of Deeds — name search via the county's own docviewer app.

Charleston is NOT on any platform this project already has an adapter for (checked: absent from
rod/sc_online_record_system.py's SC_ORS_COUNTIES, and from every other sc_*.py module's county
list). It runs its own custom ASP.NET app, reached through a classic-PHP search form.

THE FLOW (live-verified 2026-12-02 with plain curl — no browser, no impersonation tier needed):
  1. GET  charlestoncounty.gov/departments/rod/                 an ordinary page; no cookie yet.
  2. GET  charlestoncounty.gov/departments/rod/rodsearch.php     redirects (sets PHPSESSID) to
                                                                  ds-DMNameandDateSearch.php#deeds.
  3. POST ds-DMNameandDateSearch.php   recordtype=DM4 (All Types: grantor/grantee/mortgagor/
                                        mortgagee), type=DM10 (Both individual/firm), lastname,
                                        firstname, rmcfrom/rmcto (MM/DD/YYYY), agreelegal=agreelegal
                                        (a GS-style accuracy-disclaimer checkbox — a ToS/disclaimer
                                        click, standing-authorized by this project's policy, NOT a
                                        CAPTCHA: no challenge widget anywhere in this flow, confirmed
                                        by a full-text scan of every page involved), send_button=
                                        Submit. MUST carry Referer=.../ds-DMNameandDateSearch.php
                                        and Origin=https://www.charlestoncounty.gov, and MUST be
                                        preceded by steps 1-2 in the SAME cookie jar — live-confirmed
                                        2026-12-02: skipping the real navigation chain or dropping
                                        either header makes step 4 silently 302 to /Home/Index
                                        (looks like a wall on first glance; it is an ordinary Referer
                                        check, not a block — reproduced and root-caused, not assumed).
                                        -> a small reply: window.open('.../ROD/Index?postData=
                                        <opaque token>', '_self').
  4. GET  docviewer.charlestoncounty.gov/ROD/Index?postData=<token>   Referer = step 3's URL. Sets
                                        ASP.NET_SessionId and pins this session's query server-side
                                        (confirmed: a LATER LoadData call on the same session reads
                                        whatever query was last pinned here, even if a subsequent
                                        Index call with a fresh token 302s — the session state, not
                                        the token itself, is what LoadData actually reads).
  5. POST docviewer.charlestoncounty.gov/ROD/LoadData   body '{}' (literally — the query isn't in
                                        this request, it's already pinned to the session by step 4),
                                        Content-Type: application/json; charset=utf-8, Referer =
                                        step 4's URL, X-Requested-With: XMLHttpRequest.
                                        -> a JSON array of up to ~2,000 index rows, one row per party
                                        per instrument:
    {"Last Name / Firm Name": "SMITH", "First Name / Firm Name": "ANNA C", "D & M": "D",
     "Record Date": "01/02/2025", "Instrument 1": "DEED", "Book Number": "1287",
     "Page Number": "175", "Sat Book-Page": "", "KEY_DOCID": "54781296",
     "Description 1 (Area, Sub, Phs, Sec, Lot, Blk, Tct)": "...", ...}

No CAPTCHA, no login, anywhere in this flow — confirmed by a full-text scan of the docviewer Index
page: zero hits for recaptcha/captcha/g-recaptcha/grecaptcha/subscriber/username/password; the one
"login" hit is an unrelated Employee Online nav link. The stub this module replaces
(scrapers/counties_sc/charleston_rod.py) had recorded a "reCAPTCHA Enterprise v3" wall from an
earlier, incomplete pass — that claim does not hold up against the real flow traced here.

INSTRUMENT-CODE NORMALIZATION. Charleston's own "Instrument 1" values are short vendor
abbreviations ("MECH/LN", "NOTICE/LN", "MTG/MOD"...) that do not contain the literal substrings
rod/classify.py's shared regexes key off: _MECHANIC_LIEN wants "MECHANIC"/"M&L"/"ML" (not "MECH"),
_ADVERSE and _KEEP both want the literal word "LIEN" (not "LN"), and _NOT_NEW_MORTGAGE wants
"MODIF" (not "MOD"). _NORMALIZE_DOC_TYPE expands exactly the codes this county's own confirmed-live
adverse/mortgage universe uses (a 2,000-row SMITH/All-Types/2-year sample, 2026-12-02) to full
words the EXISTING shared patterns already recognize correctly, instead of editing those shared
regexes (which every other county's doc-type universe also depends on staying as they are). A code
with no entry here passes through unchanged — harmless for anything that was never going to be
adverse/loss-relevant in the first place.

KNOWN LIMITATION, left open rather than guessed: a satisfied mortgage shows up here as one MTG row
with a non-blank "Sat Book-Page", not as a second SATISFACTION instrument — Charleston's index
never gave this build a real non-blank sample of that field to confirm its format (single value?
book-dash-page? something else?), so `open_mortgages_est` on a Charleston row currently counts every
MTG/MTG-MOD as still open even when Sat Book-Page says otherwise. Fixing it needs one live
non-blank sample first, not a guessed split.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Optional

from .. import http_client as HC
from ..name_normalize import owner_last_first_middle
from .models import RodDoc

PLATFORM = "sc_charleston"
BASE = "https://www.charlestoncounty.gov/departments/rod/"
HOME_URL = BASE
SEARCH_REDIRECT_URL = BASE + "rodsearch.php"
SEARCH_URL = BASE + "ds-DMNameandDateSearch.php"
DOCVIEWER = "https://docviewer.charlestoncounty.gov"
ORIGIN = "https://www.charlestoncounty.gov"

LOOKBACK_YEARS = 15
TIMEOUT_S = 40.0
#: the one sample pulled during live verification returned exactly this many rows for a broad
#: SMITH/All-Types/2-year query — treated as a possible page cap until proven otherwise, so a
#: result at this size is flagged `truncated` rather than reported as a clean "all results" set.
MAX_ROWS = 2000

# Maps Charleston's own abbreviated "Instrument 1" code to a full-word label that
# rod/classify.py's EXISTING regexes already recognize correctly — see module docstring.
_NORMALIZE_DOC_TYPE: dict[str, str] = {
    "MECH/LN": "MECHANIC LIEN",            # _MECHANIC_LIEN + _ADVERSE + _KEEP -- singular:
                                           # classify.py's _MECHANIC_LIEN checks \bMECHANIC\b,
                                           # which a plural "MECHANICS" does NOT satisfy (the
                                           # trailing S breaks the word boundary) -- confirmed
                                           # by this module's own test suite catching it.
    "NOTICE/LN": "NOTICE OF LIEN",        # _ADVERSE + _KEEP
    "AMEN/NT/LN": "AMENDMENT OF NOTICE OF LIEN",  # _ADVERSE + _KEEP (still an active/amended lien)
    "MTG/MOD": "MORTGAGE MODIFICATION",   # _MORTGAGE already matches "MTG"; this adds the
                                           # "MODIF" _NOT_NEW_MORTGAGE needs so a modification
                                           # stops being double-counted as a brand-new mortgage.
}

_MDY = re.compile(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*$")


def _parse_mdy(s: Optional[str]) -> Optional[datetime]:
    m = _MDY.match(s or "")
    if not m:
        return None
    mo, d, y = (int(x) for x in m.groups())
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def _extract_postdata(post_reply: str) -> Optional[str]:
    m = re.search(r"postData=([^'\"]+)", post_reply or "")
    return m.group(1) if m else None


def _search_form(last: str, first: str, since: date, until: date) -> dict:
    return {
        "test": "1",
        "recordtype": "DM4",   # All Types: grantor, grantee, mortgagor, mortgagee
        "type": "DM10",        # Both individual and firm
        "lastname": last,
        "firstname": first,
        "rmcfrom": since.strftime("%m/%d/%Y"),
        "rmcto": until.strftime("%m/%d/%Y"),
        "agreelegal": "agreelegal",
        "send_button": "Submit",
    }


def _row_to_docs(row: dict, state: str, county: str) -> RodDoc:
    code = (row.get("Instrument 1") or "").strip().upper()
    doc_type = _NORMALIZE_DOC_TYPE.get(code, code)
    last = (row.get("Last Name / Firm Name") or "").strip()
    first = (row.get("First Name / Firm Name") or "").strip()
    party = " ".join(p for p in (last, first) if p) or None
    desc_key = "Description 1 (Area, Sub, Phs, Sec, Lot, Blk, Tct)"
    return RodDoc(
        county=county, state=state, doc_type=doc_type,
        recorded_date=_parse_mdy(row.get("Record Date")),
        book=(row.get("Book Number") or None), page=(row.get("Page Number") or None),
        grantor=party, grantee=None,
        instrument_no=(row.get("KEY_DOCID") or None),
        notes=(row.get(desc_key) or "").strip() or None,
        raw={
            "ki": code, "source": PLATFORM,
            "docid": row.get("KEY_DOCID"),
            "sat_book_page": (row.get("Sat Book-Page") or "").strip() or None,
        },
    )


async def _run_search(name: str, max_docs: int) -> tuple[list[RodDoc], bool]:
    """(docs, truncated). Raises on any step of the flow that doesn't hold up."""
    parts = owner_last_first_middle(name)
    if parts is None:
        raise ValueError(f"not a parseable owner name: {name!r}")
    last, first, _middle = parts
    until = date.today()
    since = date(until.year - LOOKBACK_YEARS, until.month, until.day)

    async with HC.SharedSession() as session:
        await HC.get_text(HOME_URL, timeout=TIMEOUT_S, session=session)
        await HC.get_text(SEARCH_REDIRECT_URL, timeout=TIMEOUT_S,
                           headers={"Referer": HOME_URL}, session=session)
        post_reply = await HC.post_text(
            SEARCH_URL, timeout=TIMEOUT_S, session=session,
            data=_search_form(last, first, since, until),
            headers={"Referer": SEARCH_URL, "Origin": ORIGIN},
        )
        token = _extract_postdata(post_reply)
        if token is None:
            raise RuntimeError("search reply had no docviewer postData token")
        index_url = f"{DOCVIEWER}/ROD/Index?postData={token}"
        await HC.get_text(index_url, timeout=TIMEOUT_S, session=session,
                           headers={"Referer": SEARCH_URL})
        raw_json = await HC.post_text(
            f"{DOCVIEWER}/ROD/LoadData", timeout=TIMEOUT_S, session=session,
            data="{}",
            headers={"Content-Type": "application/json; charset=utf-8",
                     "Referer": index_url, "X-Requested-With": "XMLHttpRequest"},
        )
    import json
    rows = json.loads(raw_json)
    if not isinstance(rows, list):
        raise RuntimeError("LoadData reply was not a JSON array")
    truncated = len(rows) >= MAX_ROWS
    docs = [_row_to_docs(r, "SC", "Charleston") for r in rows[:max_docs]]
    return docs, truncated


async def search_by_name_status(state: str, county: str, name: str,
                                 max_docs: int = 80) -> tuple[list[RodDoc], str, bool]:
    """(docs, status, truncated). status is 'ok' (search ran, docs may be empty) or 'error'."""
    if (state or "").upper() != "SC" or (county or "").strip().lower() != "charleston":
        return [], "error", False
    try:
        docs, truncated = await _run_search(name, max_docs)
        return docs, "ok", truncated
    except Exception:  # noqa: BLE001 — a failed search degrades to a safe non-stamping "error"
        return [], "error", False


async def search_by_name(state: str, county: str, name: str, max_docs: int = 80) -> list[RodDoc]:
    docs, _status, _truncated = await search_by_name_status(state, county, name, max_docs=max_docs)
    return docs
