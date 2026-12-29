"""tax_lien, Alamance County NC (property.spatialest.com/nc/alamance-tax): is there a real
delinquent property-tax balance on this parcel today?

A tax_lien adapter beside tax_lien_ustaxdata (closest sibling: same raw-block shape,
owner-name search confirmed by address, one PARID trusted for every bill year it carries) --
same SIGNAL, same GOVERNS, same verdict meanings, one tax_lien ledger.

THE SOURCE (enrichment_alamance_tax_search.py's own docstring, reused here, not reinvented):
    POST https://property.spatialest.com/nc/alamance-tax/data/getData.php
         qtype=search_results&search=<owner text>
    -> {"count": N, "results": [{"TaxYear", "Account", "PARID", "OwnerName",
        "AssetDescription" (situs), "BalanceDue", "DatePaid", "Status", "PropertyType", ...}]}
No CSRF token, no cookies, no login -- a bare POST answers directly. REUSES the enrichment
module's own pure functions verbatim: `_search_term` (owner_name cut at the first "&"/"/" --
the vendor's search silently returns 0 rows for a joined name) and `_confirm_parid`
(address_relation() match on AssetDescription, never "closest"/"only result"). Only the HTTP
transport is rebuilt (`client.form_session()`/`post_form`, the sweep's Fetcher/ReplayFetcher,
in place of that module's own httpx client) -- confirmed live 2026-12-01 the endpoint needs no
session/cookie, a bare POST through the verifier's own form_session answers identically.

ONE COUNTY, NOT A REGISTRY (unlike tax_lien_ustaxdata's TENANTS/NAME_SEARCH_TENANTS dicts --
Alamance has exactly one tenant, so applies() checks the county name directly, no live-registry
indirection needed).

THE VENDOR'S OWN PARID NEVER MATCHES THE BOARD'S PARCEL_ID (module doc: GHS Properties, board
parcel_id "8844451684" vs vendor PARID "106711" for the exact same parcel) -- name+address
match only, the same per-vendor-ID-format trap already documented for ustaxdata/BT TaxPayer
Portal. Once ONE row for a PARID address-confirms, every OTHER row sharing that PARID is
trusted (the vendor's own grouping), so a bill from an older year whose AssetDescription drops
the house number still counts.

LIVE-CONFIRMED 2026-12-01 (tests/fixtures/verification/tax_lien_alamance.json.gz, captured
through the real Fetcher against the real site, from real board rows):
  OAKLEY TAYLOR & RAGAN OAKLEY / 2959 Mine Creek Road (the enrichment module's own cited
  example): name search (cut to "OAKLEY TAYLOR") + address confirms PARID 141475, a real 2026
  unpaid balance -> confirmed.
  WILSON CHRISTOPHER ALLEN / 336 Sunrise Trail: confirms a different PARID, a real 2026 unpaid
  balance of $31.90 -> confirmed (DE_MINIMIS is a scorer-side flag elsewhere, not a different
  verdict here -- the sibling verifiers don't special-case it either).
  GHS PROPERTIES LIMITED PARTNER / 3949 Rural Retreat Road: confirms PARID 106711 (the module's
  own cited example), but every bill on that PARID now reads PAID IN FULL -> stale.
  A made-up owner name, no real match: 0 results -> unconfirmed, owner_not_found.

VERDICTS (mirrors tax_lien_ustaxdata's own rule: this vendor shows what is owed now, not what
the board's own aging/list snapshot held):
  confirmed    a confirmed PARID carries at least one bill year whose Status is not "paid in
               full" and whose BalanceDue parses to a real amount > 0 today.
  stale        a confirmed PARID exists (the search did find it) but every bill on it reads
               "paid in full", or the unpaid-looking years all parse to $0.00: the delinquency
               the board named has been paid since.
  unconfirmed  no usable search key (no owner_name, or an owner_name but no street_address to
               confirm a PARID with) / the search answered zero records (owner_not_found) / no
               single PARID address-confirms (ambiguous_parid) / the site did not answer
               (fetch_failed, retried in RETRY_DAYS).
  refuted      never: same rule as every sibling tax_lien verifier here.

Evidence is a whitelist (public ledger): no owner names, no mailing lines. The vendor's own
account number is published (the confirmed PARID) -- the vendor's own search-result identifier
for a tax account, not a person's name, the same choice tax_lien_ustaxdata.py's evidence
already makes for `account`.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from ..core import VerificationResult, result
from ... import payment_history as ph
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 14
RETRY_DAYS = 7
SOURCE = "property.spatialest.com/nc/alamance-tax (Alamance County NC tax-bill search)"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
priority = tc.flag_priority
ROW_SUMMARY_EXCLUDE = ("owner_name",)
TRANSIENT_REASONS = ("fetch_failed",)

COUNTY = "alamance"
SEARCH_URL = "https://property.spatialest.com/nc/alamance-tax/data/getData.php"
_PAID_STATUS = "paid in full"

_NAME = __name__.rsplit(".", 1)[-1]
_BLOCK_KEY = "alamance_tax_bills"


def _ats():
    """enrichment_alamance_tax_search.py, imported on first use (the registry imports every
    verifier; the full enrichment stack must not load in just to answer applies())."""
    from ... import enrichment_alamance_tax_search as m
    return m


def _block(row: Any) -> Optional[dict]:
    b = tc.raw_of(row).get(_BLOCK_KEY)
    return b if isinstance(b, dict) else None


def applies(row: dict) -> bool:
    if str(tc.g(row, "state") or "").strip().upper() != "NC":
        return False
    if str(tc.g(row, "county") or "").strip().lower() != COUNTY:
        return False
    return tc.claims_property_tax(row, _block(row) is not None)


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, tc.pick(ev, _KEYS), source=SOURCE, version=VERSION, verifier=_NAME)


_KEYS = ("payment_history", "reason", "parid", "bills_on_parid", "years_checked", "amount_due", "checked_on",
         "error")


async def _search(client: Any, term: str) -> list[dict]:
    async with client.form_session() as s:
        resp = await s.post_form(SEARCH_URL, data={"qtype": "search_results", "search": term})
    data = json.loads(resp.text)
    return [row for row in (data.get("results") or []) if isinstance(row, dict)]


async def verify(row: dict, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    m = _ats()
    ev: dict[str, Any] = {"checked_on": today.isoformat()}

    owner = tc.g(row, "owner_name")
    addr = tc.g(row, "street_address")
    if not owner:
        return _res("unconfirmed", dict(ev, reason="owner_unresolvable"))
    if not addr:
        return _res("unconfirmed", dict(ev, reason="ambiguous_parid"))

    try:
        rows = await _search(client, m._search_term(owner))
    except Exception as exc:  # noqa: BLE001 - every outcome is an answer
        return _res("unconfirmed", dict(ev, reason="fetch_failed",
                                        error=f"{type(exc).__name__}: {str(exc)[:120]}"))
    if not rows:
        return _res("unconfirmed", dict(ev, reason="owner_not_found"))

    confirmed = m._confirm_parid(rows, addr)
    if confirmed is None:
        return _res("unconfirmed", dict(ev, reason="ambiguous_parid"))
    parid, _confirmed_address = confirmed
    ev["parid"] = parid

    # PropertyType == "R" does NOT distinguish real estate from personal property on this vendor
    # (live-confirmed 2026-12-01: a boat ("1994 KEY WEST") and a trailer ("1992 TRACKER SUN
    # TRACKE") billed on the SAME PARID/account as the real parcel both carry PropertyType "R"
    # too). An address_relation() != "conflict" filter is NOT enough either: a bare, no-street
    # description ("1994", no make/model) returns "unknown" (not "conflict") and would still
    # slip through, carrying its own small unpaid balance as a false "confirmed" even though the
    # real 2026 bill on "336 SUNRISE TRL" itself was PAID IN FULL $0.00. tc.same_street() is the
    # right test: True for an exact match AND for an older year that dropped the house number but
    # kept the street name (module doc: "COTTONWOOD DR" with no "6815" -- the "confirm once,
    # trust every year on that PARID" design this reuses), False for every personal-property
    # description including the bare year-only one. All four confirmed live 2026-12-01 before
    # this shipped (tests/fixtures/verification/tax_lien_alamance.json.gz).
    mine = [r for r in rows if r.get("PARID") == parid
            and tc.same_street(r.get("AssetDescription"), addr)]
    ev["bills_on_parid"] = len(mine)
    if not mine:
        return _res("unconfirmed", dict(ev, reason="ambiguous_parid"))

    ev["payment_history"] = ph.public_block(
        [{"year": r.get("TaxYear"), "paid_on": r.get("DatePaid"), "owed": r.get("BalanceDue"),
          "status": r.get("Status")} for r in mine])
    unpaid = [r for r in mine if str(r.get("Status") or "").strip().lower() != _PAID_STATUS]
    if not unpaid:
        return _res("stale", dict(ev, reason="paid_since_snapshot",
                                  note="the vendor shows every bill on this account paid today"))
    ev["years_checked"] = [r.get("TaxYear") for r in unpaid]
    total = 0.0
    for r in unpaid:
        try:
            total = round(total + float(str(r.get("BalanceDue") or 0).replace(",", "")), 2)
        except (TypeError, ValueError):
            continue
    ev["amount_due"] = total
    if total > 0:
        return _res("confirmed", ev)
    return _res("stale", dict(ev, reason="paid_since_snapshot",
                              note="every unpaid-looking bill reads $0.00 now"))
