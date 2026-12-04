"""tax_lien_ustaxdata v1 (the ustaxdata.com vendor -- Robeson/Vance/Alexander/Rockingham NC):
is there a real delinquent property-tax balance on this parcel, re-checked live against the
SAME search enrichment_ustaxdata_tax_search.py already reads.

WHY THIS EXISTS (2026-12-04, Round 3 gap-batch follow-up). atty_tax_verified_confirmed's own
Spec (scripts/gap_matrix.py) carries NO producers tuple at all -- like every sibling tax_lien
cell, it is driven purely by a ledger="tax_lien" 'confirmed' verdict from verification_sweep.py
-- and no verifier module existed for this vendor at all, despite enrichment_ustaxdata_tax_
search.py already enriching 4 real counties. This reuses that module's own TENANTS/
NAME_SEARCH_TENANTS registries, search_url()/search_url_by_name()/parse_results()/
bill_detail_url()/parse_bill_detail() -- fragile, single-correct-answer parsing with no safety
value in a second, independently-drifting copy, same discipline tax_lien_dare.py already
applies to enrichment_dare_tax_search.py.

ONE TENANT HAS NO WORKING DOLLAR AMOUNT AT ALL -- CONFIRMED HONESTLY, NOT FUDGED. The vendor's
summary table (parse_results()) gives a `status` per bill -- paid/unpaid/partial, read directly
off the vendor's own bill_paid.gif/bill_open.gif/bill_partial.gif icon, never inferred -- plus
either a `taxable_value` (assessed value) or, on tenants whose list page itself labels that same
column "Taxes Owed" (Vance, confirmed live 2026-12-04), a real `total_due` straight off the list
page, no second hop needed. Where neither is available the real dollar figure lives one hop
deeper on taxbill.cfm (bill_detail_url/parse_bill_detail). That hop is a genuine, long-standing
wall on Alexander specifically -- enrichment_ustaxdata_tax_search.py's own docstring already
documented this live 2026-10-16 ("Connection Timeout Alexander County Tax Record Application...
We are experiencing technical difficulties", HTTP 200, not a bill), re-confirmed live 2026-12-04
by an independent Hermes research pass on the same host. Robeson and Rockingham's detail hop
works fine (that module's own docstring, 2026-10-16 / 2026-10-20) and Vance no longer needs it
(the list-page fix above), so those three reach `confirmed` with a real total_due the same way
tax_lien_dare.py does. Alexander alone reaches `confirmed` from the summary table's own status
icon with NO dollar figure at all -- not a fabricated or guessed number, the same "still_listed
on the county's own roll, no dollar amount available" shape tax_lien_york.py already uses for
York's published list. Evidence always says plainly whether total_due is a real number or
genuinely unavailable.

VERDICTS (same shape as tax_lien_dare.py -- applies() only ever matches a row already claiming
property-tax delinquency, so there is no 'refuted' branch here either):
  confirmed    at least one bill, for a MATURED (tax_calendar.completed_delinquent_years) levy
               year, reads unpaid/partial on the live search -- with a real total_due when one
               is available (Robeson/Rockingham's detail hop, or Vance's own list-page column),
               status-only otherwise (Alexander, evidence['total_due_unavailable'] = True).
  stale        the search answers a genuine 0-match ("no_record"), or every matured year now
               reads paid.
  unconfirmed  no usable search path for this row (no parcel id for a TENANTS county, no
               owner_name/street_address for a NAME_SEARCH_TENANTS county, or a name search
               that couldn't be confirmed to one account -- _confirm_by_address's own fail-
               closed policy, never guessed between two same-named people), or the live
               fetch/parse itself failed.
  refuted      never (see above).

Evidence is a whitelist (public ledger): parcel id/account, years, status, total_due when
known -- no owner name, no address.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from ...enrichment_ustaxdata_tax_search import (
    _DETAIL_WALLED_TENANTS,
    _NAME_SEARCH_TENANTS_CI,
    _TENANTS_CI,
    _confirm_by_address,
    _county_key,
    bill_detail_url,
    parse_bill_detail,
    parse_results,
    search_url,
    search_url_by_name,
)
from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30            # a balance/status changes when paid; same cadence as sibling tax verifiers
RETRY_DAYS = 7           # an unreadable search is retried after a week
SOURCE = "ustaxdata.com"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE = "NC"
RAW_KEY = "ustaxdata_delinquent_tax"   # enrichment_ustaxdata_tax_search.py's own raw block name

_NAME = __name__.rsplit(".", 1)[-1]

#: Every county this vendor covers (either search path), lowercased.
_ALL_TENANTS = set(_TENANTS_CI) | set(_NAME_SEARCH_TENANTS_CI)


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    if str(tc.g(row, "state") or "").strip().upper() != STATE:
        return False
    county = _county_key(tc.g(row, "county"))
    if county not in _ALL_TENANTS:
        return False
    has_search_path = bool(
        (county in _TENANTS_CI and str(tc.g(row, "parcel_id") or "").strip())
        or (county in _NAME_SEARCH_TENANTS_CI and tc.g(row, "owner_name") and tc.g(row, "street_address"))
    )
    return has_search_path and tc.claims_property_tax(row, _own_claim(row) is not None)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def _fetch_search(client: Any, county: str, row: Any) -> tuple[list[dict], bool, Optional[str]]:
    """Returns (bills, by_name, account). account is the one name-search-confirmed account
    (NAME_SEARCH_TENANTS counties only), or None when the search is by parcel id already."""
    key = _county_key(county)
    pid = str(tc.g(row, "parcel_id") or "").strip()
    url = search_url(county, pid) if key in _TENANTS_CI else None
    by_name = url is None
    if by_name:
        url = search_url_by_name(county, tc.g(row, "owner_name"))
    if not url:
        return [], by_name, None
    html = await client.get_text(url)
    bills = parse_results(html)
    account = None
    if by_name and bills:
        account = _confirm_by_address(bills, tc.g(row, "street_address"))
        if account is None:
            return [], by_name, None  # ambiguous/unconfirmed -- caller reports unconfirmed
        bills = [b for b in bills if b.get("account") == account]
    return bills, by_name, account


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    county = tc.g(row, "county")
    key = _county_key(county)

    try:
        bills, by_name, account = await _fetch_search(client, county, row)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        return _res("unconfirmed", {"reason": "fetch_failed",
                                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"})

    if by_name and not bills and account is None:
        return _res("unconfirmed", {"reason": "name_search_unconfirmed"})
    if not bills:
        return _res("stale", {"reason": "no_record"})

    all_years = sorted({b["year"] for b in bills})
    unpaid = [b for b in bills if b.get("status") in ("unpaid", "partial")]
    unpaid_years = sorted({b["year"] for b in unpaid})
    matured = completed_delinquent_years(unpaid_years, STATE, county, today)
    ev: dict[str, Any] = {"all_years": all_years, "account": account}
    if not matured:
        ev["reason"] = "not_yet_delinquent" if unpaid else "paid_since_snapshot"
        return _res("stale", ev)

    matured_bills = [b for b in unpaid if b["year"] in matured]
    detail_walled = key in _DETAIL_WALLED_TENANTS
    # parse_results() itself can already carry a real total_due per bill (the vendor's list
    # page labels its own balance column "Taxes Owed" on some tenants, e.g. Vance -- confirmed
    # live 2026-12-04, same discovery enrich_ustaxdata()'s own fetch_detail() now skips on) --
    # trust that over fetching the detail hop again for the same bill, same policy as that
    # function. Only a bill with NO list-page total_due and a non-walled tenant needs the hop.
    need_detail = [b for b in matured_bills
                   if "total_due" not in b and not detail_walled]
    if need_detail:
        async def fetch_one(b: dict) -> None:
            url = bill_detail_url(county, b.get("account"), b.get("bill_no"), b.get("year"))
            if not url:
                return
            try:
                html = await client.get_text(url)
            except Exception:  # noqa: BLE001 - leaves this bill's total_due unset, not wrong
                return
            got = parse_bill_detail(html)
            if "amount_owed" in got:
                b["total_due"] = got["amount_owed"]

        for b in need_detail:
            await fetch_one(b)
    amounts = [b["total_due"] for b in matured_bills if b.get("total_due")]
    total_due: Optional[float] = round(sum(amounts), 2) if amounts else None

    ev.update(years=matured, years_delinquent=len(matured))
    if total_due is not None:
        ev.update(total_due=total_due, under_500=total_due < 500.0,
                  balance_under_25=total_due < tc.DE_MINIMIS)
        return _res("confirmed", ev)
    if detail_walled:
        # Status-only confirmation -- the vendor's own icon says unpaid/partial for a matured
        # year, but its detail page (the only place with a dollar figure) is a known, long-
        # standing wall for this tenant (module docstring). Never invent a number: say plainly
        # it is unavailable, the same "still_listed, no amount" shape tax_lien_york.py uses.
        ev["total_due_unavailable"] = True
        return _res("confirmed", ev)
    # Detail hop is NOT walled for this tenant but still returned nothing usable this run
    # (a transient fetch/parse miss) -- unconfirmed, not a guessed confirm/stale.
    ev["reason"] = "detail_unreadable"
    return _res("unconfirmed", ev)
