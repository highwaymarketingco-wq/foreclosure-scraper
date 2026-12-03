"""tax_lien_dare v1 (Dare County NC's tax.darecountync.gov "Real Estate Tax Bill Search", via a
live PIN -> 9-digit tax-parcel-number crosswalk): is there a real delinquent property-tax
balance on this parcel, re-checked live against the SAME taxcert.php source
enrichment_dare_tax_search.py already reads?

WHY THIS EXISTS (2026-12-02/03, gap_matrix NC/Dare tax_aging_surfaced + atty_tax_verified_
confirmed research pass; ~880 / ~400 applicable rows, both 0% built). enrichment_dare_tax_
search.py's own module docstring (2026-11-28) already explained the real limitation it shipped
with: Dare's taxcert.php only accepts the plain 9-digit "tax parcel number", while ~84% of
Dare's own board rows carry the board's 12-digit PIN shape that portal's search rejects outright
-- and no live PIN -> tax-parcel-number crosswalk was found or attempted in that round.
atty_tax_verified_confirmed's own Spec (scripts/gap_matrix.py) carries NO producers tuple at
all -- like every sibling tax_lien cell, it is driven purely by a ledger="tax_lien" 'confirmed'
verdict from verification_sweep.py -- and no verifier module existed for this county at all.

THE CROSSWALK (live-verified 2026-12-02, round-tripped against 7 independently-pulled
PIN/parcel pairs, not just reproducing an earlier research pass's one sample -- see
enrichment_dare_tax_search.py's own docstring, THE PIN CROSSWALK, for the full detail). Dare's
own GeoServer WFS layer Production:tax_polygons24 (already configured as
enrichment_arcgis.NC_WFS["Dare"] for other field work) carries BOTH the board's 12-digit PIN
(altid/altidmaster) and this portal's own 9-digit tax-parcel-number (parid) on the SAME feature
row, so one CQL_FILTER altid='<pin>' GetFeature call resolves it. This verifier reuses
enrichment_dare_tax_search.py's own crosswalk_url()/parse_crosswalk_response()/bills_url()/
_parse_bills() -- fragile, single-correct-answer parsing and URL-building with no safety value
in a second, independently-drifting copy, the same call tax_lien_watauga.py already makes for
its own enrichment module's _parse_bills()/_PARCEL_RE. Both GETs are plain, stateless requests
(no cookies, no VIEWSTATE) -- simpler than Watauga's own GET+POST dance, so this verifier needs
no cookie session at all, unlike tax_lien_watauga._Session / tax_lien_corebtpay._Session.

KNOWN LIMITATION, FLAGGED NOT FIXED (enrichment_dare_tax_search.py's own docstring, same
discipline): a PIN that needs condo-unit disambiguation (several sub-parcels sharing one base
PIN) crosswalks to None here rather than guessing a unit -- such a row answers `unconfirmed`,
reason pin_crosswalk_failed, never a wrong unit's balance.

VERDICTS (same shape/meaning as tax_lien_watauga.py's own four, same reason: applies() only ever
matches a row already claiming property-tax delinquency, so there is no 'refuted' branch -- a
claim this verifier checks was never inferred by this module itself):
  confirmed    the parcel's own live search (after crosswalking a 12-digit PIN when needed)
               answers a bill, with a balance, for at least one MATURED
               (tax_calendar.completed_delinquent_years) levy year.
  stale        the search answers the portal's own "CONTACT TAX OFFICE" no-record sentinel
               (bills == []), or every matured year on it now reads paid (Taxes Due 0.00).
  unconfirmed  no usable parcel id on the row (neither the 9-digit nor the 12-digit PIN shape),
               the live PIN crosswalk found no single matching WFS feature
               (pin_crosswalk_failed), or the live fetch/parse itself failed (fetch_failed).
  refuted      never (see above).

Evidence is a whitelist (public ledger): the parcel id(s) and amounts/years only -- no owner
name, no address.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from ...enrichment_dare_tax_search import (
    _PARCEL_RE, _PIN_RE, _parse_bills, bills_url, crosswalk_url, parse_crosswalk_response,
)
from ...tax_calendar import completed_delinquent_years
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly, same cadence as sibling tax verifiers
RETRY_DAYS = 7          # an unreadable portal/crosswalk is retried after a week
SOURCE = "tax.darecountync.gov"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "NC", "Dare"
#: enrichment_dare_tax_search.SRC_KEY, duplicated on purpose -- applies() is on the sweep's hot
#: path for every row in the board, same discipline tax_lien_watauga's own RAW_KEY already uses.
RAW_KEY = "dare_delinquent_tax"

_NAME = __name__.rsplit(".", 1)[-1]


def _own_claim(row: Any) -> Optional[dict]:
    blk = tc.raw_of(row).get(RAW_KEY)
    return blk if isinstance(blk, dict) else None


def applies(row: Any) -> bool:
    pid = str(tc.g(row, "parcel_id") or "").strip()
    return bool(
        str(tc.g(row, "state") or "").strip().upper() == STATE
        and str(tc.g(row, "county") or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and (_PARCEL_RE.match(pid) or _PIN_RE.match(pid))
        and tc.claims_property_tax(row, _own_claim(row) is not None)
    )


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def _crosswalk(client: Any, pin: str) -> Optional[str]:
    """One live GET against Dare's GeoServer WFS -- the board's 12-digit PIN -> this portal's
    own 9-digit tax-parcel-number, or None (enrichment_dare_tax_search.parse_crosswalk_response:
    never a guess on an ambiguous match). No session/cookies needed -- same stateless-GET shape
    as _fetch() below."""
    body = await client.get_text(crosswalk_url(pin))
    return parse_crosswalk_response(body)


async def _fetch(client: Any, tax_parcel: str) -> list[dict]:
    """One live GET of the taxcert.php bill table. bills_url() is the SAME builder
    enrichment_dare_tax_search.fetch_bills() uses, so the two call sites can never drift onto
    two different query strings for what must be the identical request."""
    body = await client.get_text(bills_url(tax_parcel))
    return _parse_bills(body)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    pid = str(tc.g(row, "parcel_id") or "").strip()
    if not (_PARCEL_RE.match(pid) or _PIN_RE.match(pid)):
        return _res("unconfirmed", {"reason": "parcel_unresolvable", "parcel_id": pid or None})

    tax_parcel = pid
    if _PIN_RE.match(pid):
        try:
            tax_parcel = await _crosswalk(client, pid)
        except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
            return _res("unconfirmed", {"reason": "fetch_failed", "parcel_id": pid,
                                        "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
        if not tax_parcel:
            return _res("unconfirmed", {"reason": "pin_crosswalk_failed", "parcel_id": pid})

    try:
        bills = await _fetch(client, tax_parcel)
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        ev: dict[str, Any] = {"reason": "fetch_failed", "parcel_id": pid,
                              "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        if tax_parcel != pid:
            ev["tax_parcel"] = tax_parcel
        return _res("unconfirmed", ev)

    all_years = sorted({b["year"] for b in bills})
    ev = {"parcel_id": pid, "bills_found": len(bills), "all_years": all_years}
    if tax_parcel != pid:
        ev["tax_parcel"] = tax_parcel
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
