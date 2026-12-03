"""Gaston County NC elderly/disabled/veteran tax exclusions -- read live, per parcel, from the
SAME gastonnc.devnetwedge.com parcel page tax_lien_devnet.py and enrichment_gaston_multiyear_tax.py
already fetch for this county's Payment History panel.

WHY THIS EXISTS (docs/gap_matrix/declined_registry.json, NC/Gaston/lt_elderly_disabled, confirmed
    2026-11-16: "gis.gastoncountync.gov PublicGIS/Parcels/FeatureServer/11, EXEMPT_COD field: every
    sampled value is institutional (GOV, CLMI)" -- the SAME institutional-only trap already
    documented for Henderson/Rutherford/Burke/Wake). That finding is still true: the county GIS
    layer's own exemption-code field never names a personal elderly/disabled/veteran exclusion.
    BUT gastonnc.devnetwedge.com's own parcel detail page -- the SAME page tax_lien_devnet.py
    already reads for Payment History, enrichment_gaston_multiyear_tax.py for multi-year
    delinquency -- carries a SEPARATE, real "Exclusions" panel the GIS layer never exposes. This
    module is the SUPERSEDING fix for that one gap cell: the GIS field is still a dead end, this
    page is not.

LIVE-VERIFIED 2026-12-03 (this session). Sampled 80 real Gaston board owners with an individual-
    looking name (board_stream.iter_board_rows, filtered off LLC/INC/ASSOC/CORP/etc.), resolved
    each through the SAME GIS PIN->PID chain tax_lien_devnet.lookup_pin already proves, then
    fetched gastonnc.devnetwedge.com/parcel/view/<PID>/<year> directly (plain GET, no login, no
    CAPTCHA, no session/CSRF token needed -- same as that module's own docstring already says). 6
    of 80 (7.5%) carried a REAL active exclusion:
      PID 111219 (712 Crestwood Ave)  -- ELDERLY OR DISABLED, entered 6/9/2020,   $76,180 excluded
      PID 166434 (1101 Brookwood Dr)  -- ELDERLY OR DISABLED, entered 1/1/2019,   $107,650 excluded
      PID 152682 (115 Rhyne St)       -- ELDERLY OR DISABLED, entered 3/4/2024,   $45,735 excluded
      PID 182567 (3110 Carson St)     -- ELDERLY OR DISABLED, entered 1/1/2019,   $106,760 excluded
      PID 209302 (6301 Brockton Ct)   -- DISABLED VETERANS,   entered 1/13/2023,  $45,000 excluded
      PID 305439 (1506 Rye Rd)        -- DISABLED VETERANS,   entered 10/21/2026, $45,000 excluded
    Every "ELDERLY OR DISABLED" amount is close to half the parcel's own land+building total (NC
    G.S. 105-277.1's "greater of $25,000 or 50%" rule); both "DISABLED VETERANS" hits are exactly
    $45,000 (G.S. 105-277.1C's flat amount). The other 74 of 80 parcels' pages carried the
    vendor's own clean negative marker (see SHAPE below), not a parsing miss -- a real ~7.5% yield
    on an individual-owner sample.

SHAPE (gastonnc.devnetwedge.com/parcel/view/<PID>/<year>, live-read exactly as rendered).
    No exclusion:
        <div id="Exclusions1" class="panel panel-info">
          <div class="panel-heading"><h2 class="panel-title">No Exclusions</h2></div>
        </div>
    An exclusion:
        <div id="Exclusions1" class="panel panel-info">
          <h2 class='collapsable-panel-heading'>...<span class="collapsable-panel-title">
              Exclusions </span>...</h2>
          <div class="panel-body"><div class="overflow-auto">
            <table class="table table-bordered table-hover">
              <thead><tr><th>Exclusion Code</th><th>Status</th><th>Entered</th><th>Amount</th>
                         <th>Exclusion %</th><th>Reason</th><th>Land</th><th>Building</th></tr></thead>
              <tbody><tr class="text-center"><td>ELDERLY OR DISABLED</td><td>ACTIVE</td>
                     <td>6/9/2020</td><td class="text-right">76,180</td><td>1.00</td><td></td>
                     <td>18,000</td><td>134,360</td></tr></tbody>
            </table>
          </div></div>
        </div>
    Exclusion Code values seen live: "ELDERLY OR DISABLED" (NC G.S. 105-277.1), "DISABLED
    VETERANS" (G.S. 105-277.1C, $45,000 flat). A parcel can carry more than one row (an inactive/
    historical entry beside an active one); only a Status=="ACTIVE" row is treated as a live claim.

SEARCH MECHANICS (investigated per this task, NOT used by this module -- the GIS PIN->PID chain
    is the reliable, already-proven path and needs no name search at all). /search/advanced is a
    plain GET; its two tabs POST to /search/ExecuteJointSearch (owner name / parcel number /
    address) and /search/ExecuteParcelSearch (value/acreage/sale-date ranges), method="post", no
    hidden CSRF/session token found in either form this session -- the same "plain httpx
    GETs/POSTs, no render needed" shape assessor_cards/gaston_nc.py already documents for this
    same vendor.

NO BULK ROLL (enrichment_gaston_multiyear_tax.py's own finding, unchanged, re-confirmed this
    session): neither search tab offers an exclusions-only filter, and there is no county-wide
    export of exclusion data anywhere on the site. The ONLY path to this fact is one parcel page
    per already-known PIN -- so, exactly like that sibling module, this one walks the board's OWN
    already-resolved Gaston rows rather than discovering a roll from scratch.

ARCHITECTURE. An ENRICHMENT (not a standalone scraper): it mutates the SAME in-run Listing objects
    main.py's scraper phase already collected, reassigning li.listing_type to ELDERLY_DISABLED on
    a confirmed hit -- the same precedent enrichment_court_owner_verify.py already sets
    ("li.listing_type = ListingType.LIEN_CLAIM if kind == 'lien_claim' else ListingType.DISTRESSED")
    -- rather than emitting a second, competing Listing for the same parcel. That sidesteps a real
    risk checked this session: Listing.merge()'s generic per-field loop (models.py) keeps
    WHICHEVER row is `self` in `self.merge(other)`'s own listing_type outright (the field is
    never falsy, so the generic not-falsy-wins-from-other rule never fires) -- a second,
    separately-discovered Listing for the SAME parcel would have its listing_type survive or
    vanish purely by scraper import/run order, which dedupe.py documents no priority rule for.
    Mutating the one Listing object counties_nc.gaston_vacant.py already created for this parcel
    (its own listing_type: ListingType.DISTRESSED, confirmed in that file -- a generic bucket this
    module upgrades on a confirmed statutory exclusion, the same direction
    enrichment_court_owner_verify.py's own fallback already treats DISTRESSED) has no such risk:
    there is nothing to merge-collide with.
    This file lives under scrapers/ (not at the package root, unlike
    enrichment_gaston_multiyear_tax.py) because gap_matrix.py's own
    built_in_code()/listing_type_producers() ONLY rglobs PKG / "scrapers" for a literal
    `ListingType.ELDERLY_DISABLED` + county-name match when crediting a county "built" for a
    scope="feed" column such as lt_elderly_disabled -- confirmed by reading that function directly
    this session; it does not require the file to be an auto-discovered BaseScraper.

CONVERGENCE / IDEMPOTENCY. raw['_gaston_elderly_checked'] (CHECKED_KEY), stamped on a row that was
    fetched but did NOT clear (no GIS match, no parcel page, no ACTIVE elderly/disabled/veteran
    row) -- the same pattern enrichment_gaston_multiyear_tax.py already uses, and it works
    identically here: because this module mutates the persisted Listing object directly (not a
    freshly-created one), the sentinel survives into next run's prior board exactly like that
    sibling's, so repeated runs advance through the backlog instead of re-checking the same first-
    N rows forever. A qualifying hit needs no sentinel: raw['gaston_exclusion'] itself is the
    "done" mark. Gate off entirely with FORECLOSURE_GASTON_ELDERLY=0; GASTON_ELDERLY_MAX/
    GASTON_ELDERLY_BUDGET_S/GASTON_ELDERLY_CONCURRENCY tune the per-run cap, wall-clock budget and
    concurrency (defaults mirror the sibling module's own: 300 / 600s / 4).

SCORING. li.raw['gis_exempt'] = {"code", "tag", "source"} in the SAME shape
    counties_nc.buncombe_elderly.py and enrichment_gis_attrs already write, so
    enrichment_life_events.py's existing, tag-string-generic fold (`ex.get("tag")`, no fixed
    whitelist -- confirmed by reading that function directly) picks it up into raw['life_events']
    for free. NOT wired here: raw['tax_relief'] (enrichment_tax_relief.py's own shape), which
    would additionally feed distress_score._collect's senior_exemption LIFE_EVENT path -- left for
    a future pass rather than guessed at without reading that module's exact contract.

PRIVACY. Same policy as tax_lien_devnet.py/enrichment_gaston_multiyear_tax.py: no owner name or
    mailing address is read from the DevNetWedge page itself (the board row's own owner_name,
    already public, is left untouched); raw['gaston_exclusion'] carries only the exclusion code,
    status, entered date, amount, land/building figures and the parcel page URL.
"""
from __future__ import annotations

import asyncio
import html as _html
import os
import re
import time
from datetime import date
from typing import Any, Iterable, Optional

import structlog

from ...models import Listing, ListingType
from ...verification.fetch import Fetcher
from ...verification.verifiers import tax_lien_devnet as _devnet

log = structlog.get_logger()

RAW_KEY = "gaston_exclusion"
CHECKED_KEY = "_gaston_elderly_checked"

ENABLED = os.environ.get("FORECLOSURE_GASTON_ELDERLY") != "0"
MAX_ROWS = int(os.environ.get("GASTON_ELDERLY_MAX", "300"))
BUDGET_S = float(os.environ.get("GASTON_ELDERLY_BUDGET_S", "600"))
CONCURRENCY = int(os.environ.get("GASTON_ELDERLY_CONCURRENCY", "4"))

_SITE = _devnet.SITES["gaston"]

#: NC statutory exclusion codes this vendor's "Exclusions" panel names, and the life_events-style
#: tag each maps to (enrichment_life_events.py reads raw['gis_exempt']['tag'] generically, no
#: fixed whitelist -- see module docstring). "ELDERLY OR DISABLED" is G.S. 105-277.1's combined
#: age-65-or-disabled exclusion (Gaston's own system does not split elderly from disabled the way
#: Buncombe's ELD/DIS codes do); "DISABLED VETERANS" is G.S. 105-277.1C.
TAG_OF = {
    "ELDERLY OR DISABLED": "elderly_exemption",
    "DISABLED VETERANS": "disabled_veteran_exemption",
}


def _county_key(li: Listing) -> str:
    return (li.county or "").replace(" County", "").strip().lower()


def _already_done(li: Listing) -> bool:
    if not isinstance(li.raw, dict):
        return False
    return isinstance(li.raw.get(RAW_KEY), dict) or bool(li.raw.get(CHECKED_KEY))


def _eligible(li: Listing) -> bool:
    return (
        (li.state or "").strip().upper() == "NC"
        and _county_key(li) == "gaston"
        and bool(_devnet.pin_of(li.parcel_id))
        and not _already_done(li)
    )


# ---------------------------------------------------------------------------
# parsing (pure)
# ---------------------------------------------------------------------------

_EXCL_SEG_RE = re.compile(r'id="Exclusions1"[^>]*>(.*?)(?:<div id="Names1"|\Z)', re.S)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_NO_EXCLUSIONS_RE = re.compile(r">\s*No Exclusions\s*<")


def _cell_text(cell_html: str) -> str:
    return _html.unescape(re.sub(r"\s+", " ", _TAG_RE.sub(" ", cell_html))).strip()


def _money(s: Any) -> Optional[float]:
    t = re.sub(r"[^\d.\-]", "", str(s or ""))
    try:
        return round(float(t), 2) if t not in ("", ".", "-") else None
    except ValueError:
        return None


def _pct(s: Any) -> Optional[float]:
    t = re.sub(r"[^\d.\-]", "", str(s or ""))
    try:
        return float(t) if t not in ("", ".", "-") else None
    except ValueError:
        return None


def _entered_iso(s: Any) -> Optional[str]:
    """'6/9/2020' -> '2020-06-09'; junk -> None."""
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*$", str(s or ""))
    if not m:
        return None
    mo, da, yr = (int(x) for x in m.groups())
    try:
        return date(yr, mo, da).isoformat()
    except ValueError:
        return None


def parse_exclusions(page: str) -> list[dict]:
    """Every row of the parcel's own "Exclusions" panel:
    [{code, status, entered, amount, exclusion_pct, reason, land, building}], table order
    preserved. Empty when the panel reads the vendor's own "No Exclusions" marker, or the panel
    is missing from the page entirely (not a parcel page / unexpected shape)."""
    m = _EXCL_SEG_RE.search(page or "")
    if not m:
        return []
    seg = m.group(1)
    if _NO_EXCLUSIONS_RE.search(seg):
        return []
    rows: list[dict] = []
    for rm in _ROW_RE.finditer(seg):
        cells = [_cell_text(c) for c in _CELL_RE.findall(rm.group(1))]
        if len(cells) < 8:
            continue
        code = cells[0].strip()
        if not code or code.upper() == "EXCLUSION CODE":  # blank / header row
            continue
        rows.append({
            "code": code.upper(),
            "status": cells[1].strip().upper() or None,
            "entered": _entered_iso(cells[2]),
            "amount": _money(cells[3]),
            "exclusion_pct": _pct(cells[4]),
            "reason": cells[5].strip() or None,
            "land": _money(cells[6]),
            "building": _money(cells[7]),
        })
    return rows


def active_exclusion(rows: list[dict]) -> Optional[dict]:
    """The best ACTIVE elderly/disabled/veteran row, or None. A parcel can carry more than one
    row (an inactive/historical entry beside an active one, or an unrelated future exclusion
    code this module does not recognize); only a Status=='ACTIVE' row of a KNOWN code (TAG_OF)
    is a live claim here."""
    for r in rows:
        if r.get("status") == "ACTIVE" and r.get("code") in TAG_OF:
            return r
    return None


def build_block(row: dict, *, pid: str, source_url: str) -> dict:
    """The raw['gaston_exclusion'] block for one confirmed active exclusion row."""
    return {
        "code": row["code"],
        "tag": TAG_OF.get(row["code"]),
        "status": row["status"],
        "entered": row.get("entered"),
        "amount": row.get("amount"),
        "exclusion_pct": row.get("exclusion_pct"),
        "land": row.get("land"),
        "building": row.get("building"),
        "pid": pid,
        "source_url": source_url,
        "source": "gaston_devnetwedge_exclusions",
    }


# ---------------------------------------------------------------------------
# fetching + orchestration
# ---------------------------------------------------------------------------

async def _resolve_and_fetch(client: Fetcher, pin: str, today: date) -> tuple[Optional[str], Optional[str], str]:
    """(pid, page_html, status) for one Gaston PIN via tax_lien_devnet's own live-proven GIS
    lookup (reused verbatim, including its shared PortalDown circuit breaker), then a plain fetch
    of the SAME parcel page tax_lien_devnet/enrichment_gaston_multiyear_tax already read for
    Payment History -- this module just keeps the raw HTML instead of discarding it after parsing
    bills. status is "ok" with page set, else a short machine reason."""
    try:
        hit = await _devnet.lookup_pin(client, _SITE, pin)
    except _devnet.PortalDown as exc:
        return None, None, f"portal_unhealthy:{str(exc)[:60]}"
    except Exception as exc:  # noqa: BLE001
        return None, None, f"gis_fetch_failed:{type(exc).__name__}"
    if hit is None:
        return None, None, "gis_no_match"
    pid = hit["pid"]
    try:
        page = await client.get_text(_devnet.parcel_url(_SITE, pid, today.year))
    except Exception as exc:  # noqa: BLE001
        return pid, None, f"no_parcel_page:{type(exc).__name__}"
    return pid, page, "ok"


async def enrich_with_gaston_elderly(listings: Iterable[Listing],
                                     *, client: Optional[Fetcher] = None) -> dict[str, Any]:
    """Walk not-yet-checked Gaston NC board rows and, when the parcel's own DevNetWedge
    "Exclusions" panel shows a real ACTIVE elderly/disabled/veteran exclusion, stamp
    raw['gaston_exclusion'] + raw['gis_exempt'] and upgrade the row's listing_type to
    ELDERLY_DISABLED. `client` is exposed for tests; the real pipeline always lets it default (a
    fresh Fetcher, this call's own rate limit)."""
    stats = {"eligible": 0, "attempted": 0, "confirmed": 0, "no_active_exclusion": 0,
             "no_gis_match": 0, "no_parcel_page": 0, "fetch_errors": 0,
             "skipped_cap": 0, "skipped_budget": 0}
    if not ENABLED:
        return stats
    targets = [li for li in listings if _eligible(li)]
    stats["eligible"] = len(targets)
    if not targets:
        return stats
    capped = targets[:MAX_ROWS]
    stats["skipped_cap"] = len(targets) - len(capped)

    today = date.today()
    cli = client or Fetcher(min_interval_s=0.2)
    start = time.monotonic()
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(li: Listing) -> None:
        if (time.monotonic() - start) > BUDGET_S:
            stats["skipped_budget"] += 1
            return
        pin = _devnet.pin_of(li.parcel_id)
        async with sem:
            pid, page, status = await _resolve_and_fetch(cli, pin, today)
        stats["attempted"] += 1
        if not isinstance(li.raw, dict):
            li.raw = {}
        if status != "ok":
            bucket = ("no_gis_match" if status == "gis_no_match"
                      else "no_parcel_page" if status.startswith("no_parcel_page")
                      else "fetch_errors")
            stats[bucket] += 1
            li.raw[CHECKED_KEY] = status
            return
        rows = parse_exclusions(page)
        hit = active_exclusion(rows)
        if hit is None:
            stats["no_active_exclusion"] += 1
            li.raw[CHECKED_KEY] = "no_active_exclusion"
            return
        source_url = _devnet.parcel_url(_SITE, pid, today.year)
        block = build_block(hit, pid=pid, source_url=source_url)
        li.raw[RAW_KEY] = block
        li.raw["gis_exempt"] = {"code": block["code"], "tag": block["tag"],
                                "source": "gaston_devnetwedge_exclusions"}
        li.listing_type = ListingType.ELDERLY_DISABLED
        stats["confirmed"] += 1

    await asyncio.gather(*(one(li) for li in capped))
    log.info("gaston_elderly.done", **stats)
    return stats
