"""tax_lien_watauga v1 (Watauga County NC's wataugacounty.org "Real Estate Tax Bill Search"): is
there a real delinquent property-tax balance on this parcel, re-checked live against the SAME
ASP.NET WebForms search enrichment_watauga_tax_search.py already reads?

WHY THIS EXISTS (2026-12-02, gap_matrix Surry/Person/Watauga "BT vendor" sweep). Watauga's own
tax portal is NOT the bttaxpayerportal.com vendor at all -- live-confirmed 2026-12-02: GET
https://wataugacounty.org/App_Pages/Dept/Tax/searchbills.aspx answers its own Microsoft-IIS/
ASP.NET page directly (server header Microsoft-IIS/10.0, x-powered-by ASP.NET, 0 redirects) --
a plain county-hosted ASP.NET WebForms app, a completely different vendor from the NC
"ITSPublic" family Surry/Person actually use (www.bttaxpayerportal.com/ITSPublic<code>/
TaxBillSearch; see tax_lien_itspublic.py, which already covers both of those counties). The
gap-list "source: wataugacounty.org" for this county was correct all along -- it was never a
bttaxpayerportal.com misattribution the way Surry/Person's SOURCED-NOT-BUILT verdict was also
investigated to be, in that sweep, already fully built (nc_its_public_tax.py PORTALS + tax_lien_
itspublic.py PORTALS, commits 3c9b7a34/ab2d6fd5, landed 2026-11-29/30).

tax_aging_surfaced already has a real producer for this county (enrichment_watauga_tax_search.py,
wired into main.py's regular enrichment tail via enrich_tax_aging -- that module reads this
one's raw['multi_year_delinquent_tax'] output generically, no county-specific code needed).
atty_tax_verified_confirmed's Spec (scripts/gap_matrix.py) carries NO producers tuple at all --
like every other atty_tax_verified_confirmed cell, it is driven purely by a ledger="tax_lien"
'confirmed' verdict from verification_sweep.py -- and no verifier module existed for this county
at all before this file. This closes that gap, mirroring tax_lien_corebtpay.py's own shape (a
live, targeted, per-row re-check of a vendor this project already reads elsewhere) adapted to
this different vendor's own session mechanics.

THE SITE (enrichment_watauga_tax_search.py's own module doc, live-verified 2026-11-28; repeated
here only as far as this verifier's own decision rules need it). A GET of the search page
returns a FRESH __VIEWSTATE / __VIEWSTATEGENERATOR / __EVENTVALIDATION set every time -- this
portal rejects a stale/reused VIEWSTATE (live-confirmed) -- so, UNLIKE tax_lien_corebtpay's one-
GET-per-run session, this verifier does one GET + one POST PER ROW, every time, reusing only the
cookie jar (form_session) across rows in one run, never the VIEWSTATE tokens themselves. The
POST's txtParcel field is an EXACT match on one parcel (confirmed: a real search for
2848-99-0061-000 returned bills for exactly that one parcel, nothing else) -- not a prefix
search, so none of tax_lien_corebtpay's cross-parcel-contamination defensive re-check
(_matching_rows()) is needed here. A blank "Total Due" cell means that year is paid; a dollar
amount is still owed, read directly off the amount -- no separate status word exists on this
portal (enrichment_watauga_tax_search._parse_bills already encodes this).

VERDICTS (same shape/meaning as tax_lien_corebtpay.py's own four, same reason: applies() only
ever matches a row already claiming property-tax delinquency, so there is no 'refuted' branch --
a claim this verifier checks was never inferred by this module itself):
  confirmed    the parcel's own live search answers a bill, with a balance, for at least one
               MATURED (tax_calendar.completed_delinquent_years) levy year.
  stale        the search answers the portal's own "No record found" sentinel (bills == []), or
               every matured year on it now reads paid ($0 / blank).
  unconfirmed  no usable (board-TMS-shaped, "NNNN-NN-NNNN-NNN") parcel id on the row, or the live
               fetch/parse failed.
  refuted      never (see above).

Evidence is a whitelist (public ledger): the parcel id and amounts/years only -- no owner name,
no address.
"""
from __future__ import annotations

import weakref
from datetime import date
from typing import Any, Optional

from ...enrichment_watauga_tax_search import BASE_URL, _hidden_fields, _parse_bills, _PARCEL_RE
from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly, same cadence as sibling tax verifiers
RETRY_DAYS = 7          # an unreadable portal is retried after a week
SOURCE = "wataugacounty.org"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "NC", "Watauga"
#: enrichment_watauga_tax_search.SRC_KEY, duplicated on purpose -- applies() is on the sweep's
#: hot path for every row in the board, same discipline tax_lien_corebtpay's own ROLL_KEY /
#: tax_lien_johnston_crosswalk's RAW_KEY already use.
RAW_KEY = "watauga_delinquent_tax"

_NAME = __name__.rsplit(".", 1)[-1]


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    return bool(
        str(tc.g(row, "state") or "").strip().upper() == STATE
        and str(tc.g(row, "county") or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and _PARCEL_RE.match(str(tc.g(row, "parcel_id") or "").strip())
        and tc.claims_property_tax(row, _own_claim(row) is not None)
    )


class _Session:
    __slots__ = ("session", "cm")

    def __init__(self) -> None:
        self.session: Any = None
        self.cm: Any = None


#: client -> _Session: one cookie session opened lazily per sweep run (the sweep makes one client
#: per run), reused across every Watauga row this run checks -- the VIEWSTATE tokens themselves
#: are NOT cached here (module doc: this site rejects a stale one), only the cookie jar is. Same
#: shape as tax_lien_corebtpay._RUNS.
_RUNS: "weakref.WeakKeyDictionary[Any, _Session]" = weakref.WeakKeyDictionary()


def _run(client: Any) -> _Session:
    try:
        sess = _RUNS.get(client)
    except TypeError:
        sess = None
    if sess is None:
        sess = _Session()
        try:
            _RUNS[client] = sess
        except TypeError:
            pass
    return sess


async def _search(client: Any, parcel_id: str) -> list[dict]:
    """One live search: GET the form for FRESH tokens (module doc -- this site rejects a stale
    VIEWSTATE), POST the exact parcel with Year left blank, parse the result. The cookie session
    is opened once per sweep run and reused across rows; the GET+POST pair itself happens every
    row, matching enrichment_watauga_tax_search.fetch_bills()'s own live-confirmed shape exactly
    (same two calls, same field set)."""
    run = _run(client)
    if run.session is None:
        cm = client.form_session()
        run.session, run.cm = await cm.__aenter__(), cm
    g = await run.session.get(BASE_URL)
    if g.status in (403, 429):
        raise RuntimeError(f"HTTP {g.status}: the host refused the request")
    if g.status != 200:
        raise RuntimeError(f"HTTP {g.status}")
    data = {
        "__EVENTTARGET": "ctl00$ContentPlaceHolder1$btnSearch",
        "__EVENTARGUMENT": "",
        **_hidden_fields(g.text),
        "ctl00$ContentPlaceHolder1$txtName": "",
        "ctl00$ContentPlaceHolder1$txtLocation": "",
        "ctl00$ContentPlaceHolder1$txtStreet": "",
        "ctl00$ContentPlaceHolder1$txtParcel": parcel_id,
        "ctl00$ContentPlaceHolder1$txtAcct": "",
        "ctl00$ContentPlaceHolder1$txtBill": "",
        "ctl00$ContentPlaceHolder1$txtYear": "",
    }
    p = await run.session.post_form(BASE_URL, data)
    if p.status in (403, 429):
        raise RuntimeError(f"HTTP {p.status}: the host refused the request")
    if p.status != 200:
        raise RuntimeError(f"HTTP {p.status}")
    return _parse_bills(p.text)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    pid = str(tc.g(row, "parcel_id") or "").strip()
    if not _PARCEL_RE.match(pid):
        return _res("unconfirmed", {"reason": "parcel_unresolvable", "parcel_id": pid or None})
    try:
        bills = await _search(client, pid)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        return _res("unconfirmed", {"reason": "fetch_failed", "parcel_id": pid,
                                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    all_years = sorted({b["year"] for b in bills})
    ev: dict[str, Any] = {"parcel_id": pid, "bills_found": len(bills), "all_years": all_years}
    if not bills:
        ev["reason"] = "not_in_current_search"
        return _res("stale", ev)
    unpaid = [b for b in bills if b.get("status") == "unpaid" and b.get("total_due")
             and b["total_due"] > 0]
    unpaid_years = sorted({b["year"] for b in unpaid})
    matured = completed_delinquent_years(unpaid_years, STATE, COUNTY, today)
    if not matured:
        ev["reason"] = "not_yet_delinquent" if unpaid else "paid_since_snapshot"
        return _res("stale", ev)
    total_due = round(sum(b["total_due"] for b in unpaid if b["year"] in matured), 2)
    ev.update(years=matured, years_delinquent=len(matured), total_due=total_due,
             under_500=total_due < 500.0, balance_under_25=total_due < tc.DE_MINIMIS)
    if total_due > 0:
        return _res("confirmed", ev)
    ev["reason"] = "paid_since_snapshot"
    return _res("stale", ev)
