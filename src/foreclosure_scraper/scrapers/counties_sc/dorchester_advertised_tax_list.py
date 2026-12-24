"""Dorchester County SC: the county's own advertised delinquent real-property list.

SOURCE  https://as400.dorchestercounty.net/webapps/dtx000200.pgm (county server, one plain
HTML table, no login, no CAPTCHA, no terms page; read 2026-12-24). Columns: NAME, TMS#, TOTAL
BALANCE DUE, PRIOR YEARS UNPAID, with a footer "TOTAL ACCOUNTS" / "TOTAL BALANCE DUE".

WHAT IT SAYS  The account is on the county's delinquent advertised list, so at least one
completed levy year is unpaid; each year printed under PRIOR YEARS UNPAID is one more. The page
prints no sale date and not the advertised year itself, so neither is stored.

The footer is the completeness check: if the rows read do not add up to it, the layout changed
and nothing is emitted. The balance is the county's own figure for this account.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

import structlog
from selectolax.parser import HTMLParser

from ...base_scraper import BaseScraper
from ...http_client import get_text
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

SLUG = "counties_sc.dorchester_advertised_tax_list"
URL = "https://as400.dorchestercounty.net/webapps/dtx000200.pgm"

#: printed map number, e.g. 123-04-05-067.000-C (the trailing letter is not part of the parcel)
_TMS = re.compile(r"^(\d{3})-(\d{2})-(\d{2})-(\d{3})\.(\d{3})(?:-[A-Z0-9])?$")


def _money(text: str) -> float | None:
    s = text.replace("$", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"\d+(\.\d+)?", s) else None


def parcel_of(tms: str) -> str | None:
    """The dashed NNN-NN-NN-NNN-NNN form the county's tax roll (BillTrax) rows carry."""
    m = _TMS.match(tms.strip())
    return "-".join(m.groups()) if m else None


def parse(html: str) -> list[dict]:
    """[{name, tms, parcel_id, balance, prior_years}] -- raises when the footer does not agree."""
    tree = HTMLParser(html or "")
    table = tree.css_first("table.mainlist")
    if table is None:
        raise ValueError("no advertised-list table")
    rows: list[dict] = []
    for tr in table.css("tr"):
        cells = [td.text(strip=True) for td in tr.css("td")]
        if not cells:
            continue
        if len(cells) != 4:
            raise ValueError(f"row with {len(cells)} cells")
        name, tms, balance, prior = cells
        parcel, amount = parcel_of(tms), _money(balance)
        if not name or parcel is None or amount is None:
            raise ValueError("unreadable row")
        rows.append({"name": " ".join(name.split()), "tms": tms, "parcel_id": parcel,
                     "balance": amount,
                     "prior_years": sorted({int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", prior)})})
    text = tree.body.text(separator=" ") if tree.body else ""
    n = re.search(r"TOTAL ACCOUNTS:\s*([\d,]+)", text)
    total = re.search(r"TOTAL BALANCE DUE:\s*([\d,]+\.\d{2})", text)
    if not n or not total:
        raise ValueError("no footer totals")
    if int(n.group(1).replace(",", "")) != len(rows) or \
            abs(_money(total.group(1)) - sum(r["balance"] for r in rows)) > 0.005:
        raise ValueError("rows do not add up to the footer")
    return rows


def to_listing(row: dict, now: datetime) -> Listing:
    prior = row["prior_years"]
    years = 1 + len(prior)
    note = f" (also unpaid: {', '.join(map(str, prior))})" if prior else ""
    return Listing(
        source=SLUG,
        source_url=URL,
        listing_type=ListingType.TAX_LIEN,
        property_kind=PropertyKind.UNKNOWN,
        state="SC",
        county="Dorchester",
        parcel_id=row["parcel_id"],
        defendant=row["name"],
        owner_name=row["name"],
        description=f"On the county's advertised delinquent tax list: ${row['balance']:,.2f} due{note}",
        first_seen=now,
        last_seen=now,
        raw={
            "dorchester_advertised_tax_list": {
                "tms_printed": row["tms"], "prior_years_unpaid": prior,
                "years_delinquent": years, "is_two_year_plus": years >= 2,
                "total_due": row["balance"],
            },
            "tax_owed": {"balance": row["balance"], "kind": "delinquent_tax", "source": SLUG,
                         "year": None, "basis": "own_record"},
        },
    )


class DorchesterAdvertisedTaxList(BaseScraper):
    slug = SLUG
    name = "Dorchester SC Advertised Delinquent Tax List"
    category = "county_tax"
    timeout_s = 120.0
    expected_min_count = 0      # the list empties after the sale
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        rows = parse(await get_text(URL, timeout=60.0))
        now = datetime.utcnow()
        log.info("dorchester_advertised.done", rows=len(rows),
                 two_year_plus=sum(bool(r["prior_years"]) for r in rows))
        return [to_listing(r, now) for r in rows]
