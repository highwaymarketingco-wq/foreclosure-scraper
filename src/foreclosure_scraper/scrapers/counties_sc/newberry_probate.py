"""Newberry County SC Probate Court estate leads (Spartan public portal, JSON).

WHY. gap_matrix's 2026-12-04 snapshot reads SC/Newberry's ``lt_estate_lead`` column
(``listing_type == estate_lead``) as "sourced-not-built": 170 rows affected, next_action
"add a probate reader for probate: scportal.hostedbyspartan.com". That source is already
read, live, by ``enrichment_probate_spartan.py`` -- confirmed on the live board: 113 real
Newberry SC rows already carry ``raw['probate_index_match']`` and 145 carry ``raw['probate']``
-- but as a MATCHING enrichment over rows the board already has (it stamps fields onto
existing listings; it never sets ``listing_type`` and never creates a row), so gap_matrix's
own feed-scope check (``listing_type_producers()`` greps ``scrapers/**`` for a literal
``ListingType.ESTATE_LEAD`` assignment) correctly finds nothing for Newberry. This module
closes that specific gap -- the near-identical Newberry follow-up
``counties_sc/greenwood_probate.py``'s own docstring already named as "the natural, cheap
follow-up once this one is reviewed."

THE SOURCE. Reuses ``enrichment_probate_spartan.py`` wholesale, exactly as
``greenwood_probate.py`` does: ``PORTALS["Newberry"]``, ``parse_search_page``/``page_params``/
``parse_answer`` (the shared ASMX JSON grid contract), ``read_index`` (pagination + dedupe),
and ``load_cache``/``save_cache`` (the shared ``data/probate_index/newberry.json`` cache the
enrichment pass already maintains on a 30-day TTL -- confirmed on disk, 2026-11-24, well within
TTL as of this build). No new network code, no new vendor-specific parsing.

Case-number-year granularity ONLY, same as Greenwood: Newberry's ``CasePartySearch`` grid
returns no date field, only the year prefix on the estate case number
(``enrichment_probate_spartan.case_year()``). Filtering here is by CALENDAR YEAR: the current
year and ``NEWBERRY_PROBATE_LOOKBACK_YEARS - 1`` prior ones (default 2 years total), the same
convention Greenwood/Horry use.

No new fetch most runs: the shared cache ``enrichment_probate_spartan.py`` already refreshes is
read via ``spartan.load_cache`` and reused directly when fresh+complete. Only a missing/stale/
incomplete cache triggers this module's own (budgeted) call to ``spartan.read_index``.

Kill switch FORECLOSURE_NEWBERRY_PROBATE=0. Lookback NEWBERRY_PROBATE_LOOKBACK_YEARS (default 2).
Fallback-fetch budget shares enrichment_probate_spartan.ENV_BUDGET
(FORECLOSURE_PROBATE_SPARTAN_BUDGET_S), same as Greenwood's module, with its own smaller default
(500s) since a cold fetch here is one county, not three.

Must-not-forget wiring (same as Greenwood/Horry/Richland): a row here carries no ``sale_date``
(a filed estate is a standing condition, not a dated sale) -- added to main.py's
``DATELESS_OK_SOURCES``, or ``_active_only()`` silently drops every row this module produces.

NOT touched: ``enrichment_probate_spartan.py`` itself, and Calhoun (same "sourced-not-built"
lt_estate_lead gap-matrix shape, but on govcloud2.hostedbyspartan.com and already flagged
separately per greenwood_probate.py's own docstring) -- out of this build's scope.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any, Iterable

import structlog

from ... import enrichment_probate_spartan as spartan
from ...base_scraper import BaseScraper
from ...http_client import client
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

COUNTY = "Newberry"
ENV_OFF = "FORECLOSURE_NEWBERRY_PROBATE"
LOOKBACK_YEARS_ENV = "NEWBERRY_PROBATE_LOOKBACK_YEARS"
DEFAULT_LOOKBACK_YEARS = 2
#: fallback-fetch budget, seconds -- only spent when the shared cache is missing or
#: stale; shares enrichment_probate_spartan's own env knob, smaller default (one
#: county here, not three).
_FALLBACK_BUDGET_S = 500.0


def build_listing(case_no: str, name: str, *, now: datetime) -> Listing | None:
    """One (case number, decedent name) row from the shared Spartan decedent index
    -> an ESTATE_LEAD lead, or None for a malformed row. Mirrors greenwood_probate.
    build_listing's required-field guard; the case-year parse reuses
    enrichment_probate_spartan.case_year (same regex, same "no match -> None")."""
    case = (case_no or "").strip()
    owner = (name or "").strip()
    if not case or not owner:
        return None
    year = spartan.case_year(case)
    return Listing(
        source=NewberryProbate.slug,
        source_url=spartan.PORTALS[COUNTY] + "/pages/PartySearchPage.aspx",
        listing_type=ListingType.ESTATE_LEAD,
        property_kind=PropertyKind.UNKNOWN,
        state="SC",
        county=COUNTY,
        case_number=case,
        owner_name=owner,          # the decedent; the owner->GIS resolver finds the property
        description=f"Newberry County SC estate {case} opened {year or '?'} for {owner} (deceased)",
        first_seen=now, last_seen=now,
        raw={"probate": {
            "decedent": owner,
            "case_number": case,
            "case_year": year,
            "court": "Newberry County Probate Court",
            "party_type": "DEC",
            "source": spartan.SOURCE,
        }},
    )


def filter_by_lookback(rows: Iterable[list[str]], *, lookback_years: int, now: datetime) -> list[list[str]]:
    """Keep only rows whose case-number year is within the lookback window (current
    calendar year back through ``lookback_years - 1`` earlier ones). A case number
    gap_matrix.case_year can't parse (no 4-digit year prefix) is DROPPED, not kept --
    without a year this source gives no way to tell a fresh lead from an old one."""
    if lookback_years <= 0:
        return list(rows)
    cutoff_year = now.year - (lookback_years - 1)
    out = []
    for case_no, name in rows:
        year = spartan.case_year(case_no)
        if year is not None and year >= cutoff_year:
            out.append([case_no, name])
    return out


class NewberryProbate(BaseScraper):
    slug = "counties_sc.newberry_probate"
    name = "Newberry County (SC) Probate Court estate leads (Spartan portal)"
    category = "probate"
    timeout_s = 600.0          # generous: a cold cache means a many-page fetch (13K+ rows / 100 per page)
    expected_min_count = 0
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        if os.environ.get(ENV_OFF) == "0":
            log.info("newberry_probate.disabled")
            return []
        now = datetime.utcnow()
        lookback_years = int(os.environ.get(LOOKBACK_YEARS_ENV, str(DEFAULT_LOOKBACK_YEARS)))

        doc = spartan.load_cache(COUNTY)
        if not (doc and doc.get("complete")):
            budget = float(os.environ.get(spartan.ENV_BUDGET, str(_FALLBACK_BUDGET_S)))
            deadline = time.monotonic() + budget
            async with client(timeout=60.0) as http:
                try:
                    doc = await spartan.read_index(http, spartan.PORTALS[COUNTY], doc, deadline)
                except spartan.SpartanError as exc:
                    log.warning("newberry_probate.fetch_failed", error=str(exc)[:160])
                    return []
                except Exception as exc:  # noqa: BLE001
                    log.warning("newberry_probate.fetch_failed",
                                error=f"{type(exc).__name__}: {str(exc)[:120]}")
                    return []
            spartan.save_cache(COUNTY, doc)

        rows = (doc or {}).get("rows") or []
        kept_rows = filter_by_lookback(rows, lookback_years=lookback_years, now=now)

        out: list[Listing] = []
        seen: set[str] = set()
        for case_no, name in kept_rows:
            li = build_listing(case_no, name, now=now)
            if li is None or li.case_number in seen:
                continue
            seen.add(li.case_number)
            out.append(li)

        log.info("newberry_probate.done", kept=len(out), index_rows=len(rows),
                  index_complete=bool((doc or {}).get("complete")), lookback_years=lookback_years)
        return out


if __name__ == "__main__":
    import asyncio
    from collections import Counter

    async def _main() -> None:
        s = NewberryProbate()
        rows = await s.safe_run()
        print(f"outcome={s.last_outcome} count={len(rows)}")
        print("by case year", sorted(Counter(li.raw["probate"]["case_year"] for li in rows).items()))

    asyncio.run(_main())
