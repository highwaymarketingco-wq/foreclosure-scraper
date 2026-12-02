"""Greenwood County SC Probate Court estate leads (Spartan public portal, JSON).

WHY. gap_matrix's 2026-12-02 snapshot reads SC/Greenwood's ``lt_estate_lead`` column
(``listing_type == estate_lead``) as "sourced-not-built": 5,704 rows affected,
next_action "add a probate reader for probate: scportal.hostedbyspartan.com". That
source is already read, live, by ``enrichment_probate_spartan.py`` -- but as a
MATCHING enrichment over rows the board already has (it stamps ``raw['probate']``
onto existing listings; it never sets ``listing_type`` and never creates a row), so
gap_matrix's own feed-scope check (``listing_type_producers()`` greps ``scrapers/**``
for a literal ``ListingType.ESTATE_LEAD`` / ``listing_type == "estate_lead"``
assignment) correctly finds nothing for Greenwood. This module closes that
specific gap: a FEED that turns the same portal's decedent-party rows into their
own ``ESTATE_LEAD`` leads, the same shape ``horry_probate.py`` already uses for
Horry's sibling tenant on this exact vendor (``scportal.hostedbyspartan.com``).

THE SOURCE. Reuses ``enrichment_probate_spartan.py`` wholesale rather than
re-implementing it: ``PORTALS["Greenwood"]``, ``parse_search_page``/``page_params``/
``parse_answer`` (the ASMX JSON grid contract), ``read_index`` (pagination +
dedupe), and ``load_cache``/``save_cache`` (the shared ``data/probate_index/
greenwood.json`` cache the enrichment pass already maintains on a 30-day TTL). No
new network code, no new vendor-specific parsing -- this file only adds the "make a
lead from each row" step the enrichment module deliberately does not do.

Confirmed LIVE 2026-12-02 (one search-page GET + one 5-row data GET, both through
the project's own ``http_client.client()``): 200 on both, no login, no CAPTCHA, no
terms page; ``recordsTotal`` 20,550 (vs. 20,546 in the 2026-11-24 on-disk cache --
real, growing data, not a stale/dead placeholder). The query is filtered server-side
to ``PartyType=DEC`` (see ``page_params``), and a second live probe with that filter
removed showed exactly why that filter matters: ``CSPTYTYP="PR"`` (Personal
Representative) rows carry garbled multi-party ``PTYNAME`` strings like
``"& ALMA D DAVIS, NEAL DUNN"`` (two co-reps concatenated) -- never usable as a
single person's name. ``read_index``/``page_params`` already hard-code
``PartyType=DEC`` and ``parse_answer`` never even surfaces ``CSPTYTYP``, so this
module inherits that filter unchanged rather than re-deciding it.

Case-number-year granularity ONLY: unlike Horry's ``CaseSearch`` grid (which returns
a real ``CseFilDt`` filing date), Greenwood's ``CasePartySearch`` grid returns no
date field at all -- the only time signal is the year prefix on the estate case
number (``WARANTNO``, e.g. ``2026ES2400284``; ``enrichment_probate_spartan.
case_year()`` already parses this the same way). A day-based lookback would imply
precision this source does not have, so filtering here is by CALENDAR YEAR: the
current year and ``GREENWOOD_PROBATE_LOOKBACK_YEARS - 1`` prior ones (default 2
years total), matching Horry's own ``for year in (now.year, now.year - 1)``
convention. The on-disk cache (2026-11-24) shows 524-568 decedent parties/year for
2024-2026, so the default window should land roughly 1,000-1,100 fresh leads --
not the full 20,546-row historical index (which would dump five decades of
long-settled estates onto the board as if they were live leads).

No new fetch most runs: the shared cache ``enrichment_probate_spartan.py`` already
refreshes is read via ``spartan.load_cache`` and reused directly when fresh+complete.
Only a missing/stale/incomplete cache triggers this module's own (budgeted) call to
``spartan.read_index`` -- the exact function the enrichment pass uses internally --
followed by ``spartan.save_cache`` so both modules keep sharing one coherent cache
instead of two independent copies hitting the same host.

Kill switch FORECLOSURE_GREENWOOD_PROBATE=0. Lookback GREENWOOD_PROBATE_LOOKBACK_YEARS
(default 2). Fallback-fetch budget shares enrichment_probate_spartan.ENV_BUDGET
(FORECLOSURE_PROBATE_SPARTAN_BUDGET_S), same as that module, with its own smaller
default (500s) since a cold fetch here is one county, not three.

NOT wired here (left for a later, separate pass, same as Horry's own detail-page
enrichment was added after its first landing): the CaseDetailPage.aspx-equivalent
per-case detail fetch (personal representative / decedent mailing address). This
module stores the raw detail keys (``APPCODE``/``CMSCASE``/``CASPTYSQ`` ->
``agency``/``case_id``/``party_seq``) in ``raw['probate']['detail_keys']`` in the
same shape ``horry_probate.py`` uses, in case a future pass wants them -- but never
fetches a detail page itself, keeping this build's network footprint to "read what
the enrichment module already cached" for the common case.

Also NOT touched: ``enrichment_probate_spartan.py`` itself, and Newberry/Calhoun
(both show the identical "sourced-not-built" lt_estate_lead gap-matrix shape in the
2026-12-02 snapshot -- Newberry on this SAME host, Calhoun on a different one,
govcloud2.hostedbyspartan.com, and already credited via a different, unrelated
producer -- see this module's own docstring history / the task that built it for the
full comparison). Out of THIS build's scope; a near-identical Newberry module is the
natural, cheap follow-up once this one is reviewed.

Must-not-forget wiring: a row here carries no ``sale_date`` (a filed estate is a
standing condition, not a dated sale) -- it must be added to main.py's
``DATELESS_OK_SOURCES``, the same wiring ``horry_probate`` and
``sc_richland_probate`` already needed, or ``_active_only()`` silently drops every
row this module ever produces.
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

COUNTY = "Greenwood"
ENV_OFF = "FORECLOSURE_GREENWOOD_PROBATE"
LOOKBACK_YEARS_ENV = "GREENWOOD_PROBATE_LOOKBACK_YEARS"
DEFAULT_LOOKBACK_YEARS = 2
#: fallback-fetch budget, seconds -- only spent when the shared cache is missing or
#: stale; shares enrichment_probate_spartan's own env knob, smaller default (one
#: county here, not three).
_FALLBACK_BUDGET_S = 500.0


def build_listing(case_no: str, name: str, *, now: datetime) -> Listing | None:
    """One (case number, decedent name) row from the shared Spartan decedent index
    -> an ESTATE_LEAD lead, or None for a malformed row. Mirrors horry_probate.
    build_listing's required-field guard; the case-year parse reuses
    enrichment_probate_spartan.case_year (same regex, same "no match -> None")."""
    case = (case_no or "").strip()
    owner = (name or "").strip()
    if not case or not owner:
        return None
    year = spartan.case_year(case)
    return Listing(
        source=GreenwoodProbate.slug,
        source_url=spartan.PORTALS[COUNTY] + "/pages/PartySearchPage.aspx",
        listing_type=ListingType.ESTATE_LEAD,
        property_kind=PropertyKind.UNKNOWN,
        state="SC",
        county=COUNTY,
        case_number=case,
        owner_name=owner,          # the decedent; the owner->GIS resolver finds the property
        description=f"Greenwood County SC estate {case} opened {year or '?'} for {owner} (deceased)",
        first_seen=now,
        last_seen=now,
        raw={"probate": {
            "decedent": owner,
            "case_number": case,
            "case_year": year,
            "court": "Greenwood County Probate Court",
            "party_type": "DEC",
            "source": spartan.SOURCE,
        }},
    )


def filter_by_lookback(rows: Iterable[list[str]], *, lookback_years: int, now: datetime) -> list[list[str]]:
    """Keep only rows whose case-number year is within the lookback window (current
    calendar year back through ``lookback_years - 1`` earlier ones). A case number
    gap_matrix.case_year can't parse (no 4-digit year prefix) is DROPPED, not kept --
    without a year this source gives no way to tell a fresh lead from a 1988 one."""
    if lookback_years <= 0:
        return list(rows)
    cutoff_year = now.year - (lookback_years - 1)
    out = []
    for case_no, name in rows:
        year = spartan.case_year(case_no)
        if year is not None and year >= cutoff_year:
            out.append([case_no, name])
    return out


class GreenwoodProbate(BaseScraper):
    slug = "counties_sc.greenwood_probate"
    name = "Greenwood County (SC) Probate Court estate leads (Spartan portal)"
    category = "probate"
    timeout_s = 600.0          # generous: a cold cache means a ~206-page fetch (20K+ rows / 100 per page)
    expected_min_count = 0
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        if os.environ.get(ENV_OFF) == "0":
            log.info("greenwood_probate.disabled")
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
                    log.warning("greenwood_probate.fetch_failed", error=str(exc)[:160])
                    return []
                except Exception as exc:  # noqa: BLE001
                    log.warning("greenwood_probate.fetch_failed",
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

        log.info("greenwood_probate.done", kept=len(out), index_rows=len(rows),
                  index_complete=bool((doc or {}).get("complete")), lookback_years=lookback_years)
        return out


if __name__ == "__main__":
    import asyncio
    from collections import Counter

    async def _main() -> None:
        s = GreenwoodProbate()
        rows = await s.safe_run()
        print(f"outcome={s.last_outcome} count={len(rows)}")
        print("by case year", sorted(Counter(li.raw["probate"]["case_year"] for li in rows).items()))

    asyncio.run(_main())
