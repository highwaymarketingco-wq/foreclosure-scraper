"""tax_lien, Charleston County SC's own weekly tax-sale inventory (RP + MH), re-fetched live and
re-parsed with the EXISTING, already-production XLSX parser the scraper itself uses -- the SAME
PARSER, DIFFERENT TRANSPORT idiom tax_lien_polk.py uses for Polk's own detail page.

ONE VERIFIER, TWO PRODUCERS (counties_sc.charleston_tax_sale_xlsx, counties_sc.charleston_delinquent_tax):
confirmed the SAME underlying county list in two file formats -- charleston_tax_sale_xlsx.py's own
module docstring: "Both write the same parcel key (the 10-digit PIN), so a row present in both
merges on the board instead of doubling." A board row from EITHER scraper is answered by the SAME
re-fetch of the live XLSX, never the PDF (the XLSX reader parses the full sheet; the scraper's own
docstring measured the PDF reader at 834 of 2,416 real-property rows the same month).

WHY THIS IS A STATUS CLAIM, NOT SOURCE-ATTESTED (2026-12-21 wall-audit rule: source-attested is a
government record whose point-in-time fact cannot become untrue; a verifier is for a claim whose
status can change, where a free re-check exists). charleston_delinquent_tax.py's own module
docstring: the county's PDFs are "weekly-updated" and the list "shrinks as bills are paid" -- the
scraper's own published inventory is a snapshot, and the SAME office re-publishes the current one
every week at a fixed URL. This verifier answers whether the SAME PIN is STILL on TODAY's list.

ONE FETCH PER SWEEP RUN, NOT PER ROW: the live XLSX files are a few hundred KB and a few thousand
rows each; re-downloading them once per checked row would be thousands of redundant fetches
against one county host for the same two files. Cached on the sweep's own `client`
(comps_gaston.py's own weakref.WeakKeyDictionary idiom, dies with the client) so every row this
run checks shares one fetch of each file.

VERDICTS:
  confirmed    the PIN is still on today's list with a Total Due > 0.
  stale        the PIN is still on today's list with a Total Due of exactly $0.00 (resolved since
               the row was scraped), OR the PIN is no longer on either list at all (paid, redeemed
               or sold out of the tax sale -- "no longer there" means the same thing a lien search
               coming back empty does for every other tax_lien verifier here).
  unconfirmed  the row carries no PIN at all (no_pin, out of this verifier's scope already by
               applies()); both files failed to fetch or parse (fetch_failed, retried on the
               transient cadence); a PIN that IS still listed but whose own Total Due cell could
               not be read (no_amount_on_record -- never guessed at as stale, same discipline
               tax_lien_polk.py keeps for its own equivalent case).
  refuted      never: like every sibling tax_lien verifier here, this source has no payment-DATE
               field (only a resulting Total Due figure), so a bill paid before it was ever late
               cannot be told from one paid after -- there is no evidence here to refute on.

Evidence is a whitelist (public ledger): no owner names, no mailing addresses. The county's own
PIN is published, the same choice tax_lien_polk.py makes for its own Parcel Number.
"""
from __future__ import annotations

import weakref
from typing import Any, Optional

from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 7
RETRY_DAYS = 3
SOURCE = "charlestoncounty.gov delinquent-tax tax-sale XLSX (RP + MH)"
GOVERNS = tc.GOVERNS
priority = tc.flag_priority
ROW_SUMMARY_EXCLUDE = ("owner_name",)
#: fetch_failed only: no_pin / no_amount_on_record are about this row or record's own shape, not
#: the site's health, so they keep the normal RETRY_DAYS cadence
TRANSIENT_REASONS = ("fetch_failed",)

#: only these two scrapers ever write the shared `raw['charleston_delinquent_tax']` block keyed
#: by the same 10-digit PIN (module docstring above)
SOURCE_SLUGS = ("counties_sc.charleston_tax_sale_xlsx", "counties_sc.charleston_delinquent_tax")
_NAME = __name__.rsplit(".", 1)[-1]

_XLSX_URLS = (
    "https://www.charlestoncounty.gov/departments/delinquent-tax/files/tax_sale/RP-Tax-Sale-Listing.xlsx",
    "https://www.charlestoncounty.gov/departments/delinquent-tax/files/tax_sale/MH-Tax-Sale-Listing.xlsx",
)

#: client -> {"pins": ("ok", {pin: total_due}) | ("error", msg)}; dies with the sweep's client
#: (comps_gaston.py's own idiom)
_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()


def _cache(client: Any) -> dict:
    try:
        return _RUNS.setdefault(client, {})
    except TypeError:                       # not weak-referenceable: no sharing
        return {}


def _xlsx_module():
    """scrapers.counties_sc.charleston_tax_sale_xlsx, imported lazily on first use -- the registry
    imports every verifier module at discovery time, and a scraper module's own imports should
    not load in just to answer applies(), the same lazy-import idiom tax_lien_polk.py's own
    _polk_tax() uses."""
    from ...scrapers.counties_sc import charleston_tax_sale_xlsx as m
    return m


def applies(row: dict) -> bool:
    if str(tc.g(row, "state") or "").strip().upper() != "SC":
        return False
    if str(tc.g(row, "county") or "").strip().replace(" County", "").lower() != "charleston":
        return False
    if str(tc.g(row, "source") or "") not in SOURCE_SLUGS:
        return False
    if not str(tc.g(row, "parcel_id") or "").strip():
        return False
    return tc.claims_property_tax(row, True)


async def _live_pins(client: Any) -> tuple:
    """("ok", {pin: total_due}) merged across both RP/MH files, or ("error", message) -- one
    fetch of each file per sweep run (cached on `client`), shared by every row this run checks."""
    cache = _cache(client)
    if "pins" in cache:
        return cache["pins"]
    m = _xlsx_module()
    merged: dict[str, Optional[float]] = {}
    errs: list[str] = []
    for url in _XLSX_URLS:
        try:
            data = await client.get_bytes(url, timeout=60.0)
            for li in m.parse_workbook(data, url):
                if li.parcel_id:
                    merged[li.parcel_id] = li.opening_bid
        except Exception as exc:  # noqa: BLE001 - every outcome is an answer
            errs.append(f"{type(exc).__name__}: {str(exc)[:160]}")
    out = ("error", "; ".join(errs)) if (errs and not merged) else ("ok", merged)
    cache["pins"] = out
    return out


_KEYS = ("reason", "pin", "total_due", "checked_urls")


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, tc.pick(ev, _KEYS), source=SOURCE, version=VERSION,
                 verifier=_NAME)


async def verify(row: dict, client: Any, *, today: Any = None) -> VerificationResult:
    pin = str(tc.g(row, "parcel_id") or "").strip()
    if not pin:
        return _res("unconfirmed", {"reason": "no_pin"})
    ev: dict[str, Any] = {"pin": pin, "checked_urls": list(_XLSX_URLS)}

    state, data = await _live_pins(client)
    if state == "error":
        return _res("unconfirmed", dict(ev, reason="fetch_failed"))

    if pin not in data:
        return _res("stale", dict(ev, reason="no_longer_listed"))

    total_due = data[pin]
    if not isinstance(total_due, (int, float)):
        return _res("unconfirmed", dict(ev, reason="no_amount_on_record"))

    ev["total_due"] = round(float(total_due), 2)
    if total_due > 0:
        return _res("confirmed", ev)
    return _res("stale", dict(ev, reason="paid_since_snapshot"))
