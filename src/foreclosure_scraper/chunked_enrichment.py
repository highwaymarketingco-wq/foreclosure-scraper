"""Hoisted batch-lookup builders for the sequential enrichment chain (link
validation, court records), split out so main.py can process that chain in
bounded chunks (Phase 3 of the 2026-12-16 merge_prior_board streaming fix,
see project memory) without losing the batching optimizations
link_validator.validate() / enrichment_courts.enrich_with_court_records()
rely on when called on the full board at once.

Phase 2 (2026-12-16) found both functions build a call-scoped batch lookup
(validate()'s url->rows map; enrich_with_court_records()'s NC case index and
SC per-county case map) that a naive "call this once per chunk" loop would
rebuild from scratch every chunk -- for the SC path specifically, that means
re-scraping SC Public Index (legally access-gated, breaker-protected) once
per chunk instead of once per run. This module builds each lookup ONCE, from
a cheap up-front scan that never constructs full Listing objects just to read
a handful of scalar fields, then the per-chunk `apply_*` functions do only
cheap dict lookups -- no network.

Every apply_* function reuses the owning module's existing private helper
(``_apply_nc_hit``, ``_check_one``) directly rather than re-implementing its
field-filling logic, so a future fix there still applies here automatically.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Iterable
from urllib.parse import urlparse

import structlog

from .http_client import client
from .models import Listing

log = structlog.get_logger()


# ---------------------------------------------------------------------------
# Link validation: build the url -> verdict map once, apply it per chunk.
# ---------------------------------------------------------------------------

async def build_url_verdicts(
    raw_rows: Iterable[dict],
    *, workers: int = 24,
) -> dict[str, dict]:
    """One HTTP check per DISTINCT source_url needing a recheck, across every
    row `raw_rows` yields (plain dicts from a cheap scan -- never full
    Listing objects, so the caller isn't holding the whole board to build
    this). Mirrors link_validator.validate()'s own by_url/_needs_recheck/
    _check_one logic exactly, just computed once up front instead of once
    per chunk.
    """
    from . import link_validator as lv

    now = datetime.utcnow()
    stamp = now.isoformat(timespec="seconds") + "Z"
    distinct: dict[str, None] = {}
    seen = 0
    for rec in raw_rows:
        seen += 1
        url = rec.get("source_url")
        if not url or url in distinct:
            continue
        raw = rec.get("raw")
        link_check = raw.get("link_check") if isinstance(raw, dict) else None
        fake = SimpleNamespace(raw={"link_check": link_check} if link_check else {})
        if lv._needs_recheck(fake, now):
            distinct[url] = None

    sem = asyncio.Semaphore(workers)
    host_sems: dict[str, asyncio.Semaphore] = {}

    def _host_sem(url: str) -> asyncio.Semaphore:
        try:
            host = urlparse(url).hostname or ""
        except ValueError:
            host = ""
        if host not in host_sems:
            host_sems[host] = asyncio.Semaphore(lv.PER_HOST_WORKERS)
        return host_sems[host]

    verdicts: dict[str, dict] = {}

    async with client(timeout=20.0) as c:
        async def task(url: str) -> None:
            async with sem, _host_sem(url):
                label, status = await lv._check_one(c, url)
            verdicts[url] = {"status": label, "http": status, "checked": stamp}

        await asyncio.gather(*(task(u) for u in distinct))

    log.info("chunked_enrichment.url_verdicts_built",
             distinct_urls=len(distinct), rows_scanned=seen)
    return verdicts


def apply_url_verdicts(listings: list[Listing], url_verdicts: dict[str, dict]) -> list[Listing]:
    """Tag each listing from the precomputed map. A listing whose url has no
    entry (not seen in the up-front scan, or didn't need a recheck) is left
    untouched -- same "never drop, tag only" contract as validate() itself."""
    for li in listings:
        v = url_verdicts.get(li.source_url)
        if v is not None:
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw["link_check"] = dict(v)
    return listings


# ---------------------------------------------------------------------------
# Court records: build the NC index + SC county map once, apply per chunk.
# ---------------------------------------------------------------------------

async def build_nc_case_index() -> dict:
    """Thin re-export: enrichment_courts._build_nc_case_index() is already
    100% listing-independent (an unconditional 2yr Tyler crawl), so there is
    nothing to scan -- just call it once and hold the result."""
    from .enrichment_courts import _build_nc_case_index
    return await _build_nc_case_index()


async def build_sc_case_map(raw_rows: Iterable[dict]) -> dict[str, dict]:
    """Scan for which counties have an SC + case_number row (cheap -- 3
    scalar fields off a raw dict, no Listing construction), then run the
    EXISTING scrape-each-needed-county loop unchanged, once. This is the
    piece that matters: it preserves enrich_with_court_records()'s "once per
    county, never per case" access pattern against SC Public Index exactly,
    rather than just making a per-chunk re-scrape less frequent.
    """
    from .enrichment_courts import log as courts_log
    from .scrapers.counties_sc.sc_public_index import (
        _scrape_county as _scpi_scrape,
        COUNTIES as _SCPI_COUNTIES,
    )

    needed: set[str] = set()
    scanned = 0
    for rec in raw_rows:
        if rec.get("state") != "SC" or not rec.get("case_number"):
            continue
        scanned += 1
        c = (rec.get("county") or "").replace(" County", "").strip().split(",")[0].strip()
        if c and c in _SCPI_COUNTIES:
            needed.add(c)

    sc_case_map: dict[str, dict] = {}
    if not needed:
        return sc_case_map

    for county in sorted(needed):
        try:
            results = await _scpi_scrape(county)
            for r in results:
                cn = (r.case_number or "").replace(" ", "").upper()
                if cn:
                    sc_case_map[cn] = {"plaintiff": r.plaintiff, "defendant": r.defendant}
        except Exception as exc:  # noqa: BLE001 -- one county's failure must not lose the rest
            courts_log.warning("courts.enrich.sc_county_fail", county=county, error=str(exc)[:200])
        await asyncio.sleep(2.5)  # same polite pause as enrich_with_court_records()

    log.info("chunked_enrichment.sc_case_map_built",
             sc_rows_scanned=scanned, counties_scraped=len(needed), cases_found=len(sc_case_map))
    return sc_case_map


def apply_court_lookups(listings: list[Listing], nc_index: dict, sc_case_map: dict[str, dict],
                         counts: dict[str, int] | None = None) -> list[Listing]:
    """Apply both precomputed lookups to one chunk. `counts`, if given, is
    updated in place with the same keys enrich_with_court_records() logs, so
    a caller summing it across chunks gets an equivalent total."""
    from .enrichment_courts import _apply_nc_hit, _norm_case

    c = counts if counts is not None else {}
    for li in listings:
        if li.state == "NC" and li.case_number:
            c["nc_targets"] = c.get("nc_targets", 0) + 1
            hit = nc_index.get(_norm_case(li.case_number))
            if hit:
                c["nc_matched"] = c.get("nc_matched", 0) + 1
                c["fields_filled"] = c.get("fields_filled", 0) + _apply_nc_hit(li, hit)
                if isinstance(li.raw, dict) and li.raw.get("court_record"):
                    c["court_records"] = c.get("court_records", 0) + 1
        elif li.state == "SC" and li.case_number:
            c["sc_queried"] = c.get("sc_queried", 0) + 1
            cn = (li.case_number or "").replace(" ", "").upper()
            hit = sc_case_map.get(cn)
            if hit:
                c["sc_matched"] = c.get("sc_matched", 0) + 1
                if hit.get("plaintiff") and not li.plaintiff:
                    li.plaintiff = hit["plaintiff"]
                    c["fields_filled"] = c.get("fields_filled", 0) + 1
                if hit.get("defendant") and not li.defendant:
                    li.defendant = hit["defendant"]
                    c["fields_filled"] = c.get("fields_filled", 0) + 1
    return listings
