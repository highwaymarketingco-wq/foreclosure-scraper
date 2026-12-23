"""McMichael Taylor Gray — PowerBI iframe (NC + SC).

mtglaw.com/foreclosure-sales/ embeds a public PowerBI dashboard at
  https://app.powerbi.com/view?r=eyJrIjoiOTQwOTdiYWYtOGQwMy00OGUzLWI4MjktOTczNDc0ODE2ZGY1IiwidCI6IjEzZDFlNzhjLTgyNDgtNGVlYS04OWY3LWQzNGIzZWJkOGM3OSIsImMiOjN9

We scrape that URL directly (skipping the host page). The dashboard has a
state slicer (AL/FL/GA/MD/NC/NY/SC/TN/VA) and a virtualized data table.
Strategy: click NC, mouse-wheel-scroll the table until stagnant, collect
unique [role=row] tuples. Repeat for SC. Parse the row layout into
Listings.

Row layout (verified 2026-05-14):
  cells[0] "Select Row" (button text)
  cells[1] state code (NC, SC, ...)
  cells[2] county
  cells[3] sale_date (m/d/yyyy) or blank
  cells[4] MTG internal file#
  cells[5] NC SP case# (e.g. "25 SP000484-000") or blank for non-NC
  cells[6] full address ("STREET, CITY, STATE, ZIP")
  cells[7] bid ("$X") or blank

If the iframe layout changes (new column order, slicer aria-labels), the
NC click or row-cell index will silently miss — return 0 and log a warning.

Live-reverified 2026-10-04 (extraction-completeness audit): column order,
count (8 cells inc. "Select Row"), and labels (State/County/SALE DATE/MTG
Case Number/Court Case Number/Property Address/Opening Bid Amount) are
UNCHANGED. Confirmed via the report's own DOM there is no second page, no
drill-through detail panel behind "Select Row", and no hidden column --
this is a genuinely flat 8-column table with nothing else on it to harvest.
Court Case Number is real and populated for SC rows too (e.g.
"2025-CP-04-01726"), not NC-only as the row-layout comment above might
suggest; `_parse_row` already reads it state-agnostically, so this was a
stale comment, not a functional gap. The 4/85 rows with no sale_date
(MTG file numbers shaped "NC2019-00180"/"SC2023-00031", several years old,
and -- unlike every dated row -- with no Court Case Number at all) are
genuinely stale archival entries the dashboard never purges, not a live
scheduled sale with a missing date; main._active_only correctly drops them
since this slug is not (and should not be) in DATELESS_OK_SOURCES.

FIX 2026-10-04: county normalization used a naive `.title()`, which the
sibling law_firms/_footprint.py module's own docstring explicitly warns
against ("'mcdowell'.title() -> 'Mcdowell', not 'McDowell', and a dozen
enrichments key on the exact string"). This is not hypothetical: the live
source itself emits the county cell as literally "Mcdowell" for a real,
currently active, in-footprint NC row (195 Old River Road, Marion --
$49,472.39 opening bid, real court case 25 SP 000063-580) -- `.title()`
does nothing to fix that spelling, so this row's county landed on the
board as "Mcdowell" and would have silently missed every enrichment keyed
on the exact string "McDowell" (ArcGIS parcel layer, FHFA value, geocode
centroid, Helene damage, etc.). Switched to `_footprint.normalize_county`,
the same canonicalization helper brock_scott.py / hutchens.py already use,
which maps any casing back to the one true "McDowell" via its precomputed
lowercase->canonical lookup.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

from dateutil import parser as dateparser

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind
from ._footprint import normalize_county

HOST_PAGE = "https://mtglaw.com/foreclosure-sales/"

# Fallback only. The firm re-publishes the report under a new embed key (found
# 2026-12-22: the key hard-coded here, ...94097baf..., was a retired report frozen at
# a 2026-10-15 newest sale date; the live page embeds ...fbbf1f90...). The live URL is
# discovered from the host page on every run; this constant is used only if that fails.
POWERBI_URL = (
    "https://app.powerbi.com/view?r=eyJrIjoiZmJiZjFmOTAtMjRhMS00OGZmLTg3NzktNDQ1ZDlhMjE2YmZkIiwidCI6IjEzZDFlNzhjLTgyNDgtNGVlYS04OWY3LWQzNGIzZWJkOGM3OSIsImMiOjN9"
)
_PBI_RE = re.compile(r"https://app\.powerbi\.com/view\?r=[A-Za-z0-9=_%-]+")


def discover_powerbi_url() -> str:
    """Read the CURRENT embed URL off the firm's own page (it is in the raw HTML)."""
    try:
        import httpx
        r = httpx.get(HOST_PAGE, timeout=30, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0"})
        found = _PBI_RE.findall(r.text) if r.status_code == 200 else []
    except Exception:  # noqa: BLE001
        found = []
    return found[0] if found else POWERBI_URL


ADDR_TAIL_RE = re.compile(
    r"^(.*?),\s*([A-Za-z .'-]+?),?\s+([A-Z]{2}),?\s+(\d{5})(?:-\d{4})?\s*$"
)
BID_RE = re.compile(r"\$\s*([\d,]+(?:\.\d{2})?)")


def _parse_row(cells: list[str], slug: str) -> Listing | None:
    """Convert one [role=row] tuple into a Listing. Drop rows where the
    address doesn't parse as US-format STREET, CITY, ST, ZIP."""
    if len(cells) < 7:
        return None
    state = (cells[1] or "").strip().upper()
    if state not in ("NC", "SC"):
        return None
    county_raw = (cells[2] or "").strip().replace(" County", "") or None
    county = None
    if county_raw:
        # PowerBI emits "Guilford-Forsyth" composites — split, keep the
        # first. normalize_county (not a bare .title()) fixes real source-
        # side casing issues like the live "Mcdowell" cell back to the
        # canonical "McDowell" every downstream enrichment keys on.
        county = normalize_county(county_raw.split("-")[0].strip())
    raw_date = (cells[3] or "").strip()
    file_no = (cells[4] or "").strip() or None
    sp_no = (cells[5] or "").strip() or None
    addr_raw = (cells[6] or "").strip()
    bid_raw = (cells[7] if len(cells) > 7 else "").strip()

    if not addr_raw:
        return None
    m = ADDR_TAIL_RE.match(addr_raw)
    street = city = zip_code = None
    if m:
        street, city, _state_addr, zip_code = m.group(1), m.group(2), m.group(3), m.group(4)
    else:
        street = addr_raw  # let downstream parser try

    sale_date = None
    if raw_date:
        try:
            sale_date = dateparser.parse(raw_date)
        except (ValueError, TypeError):
            sale_date = None

    bid = None
    if bid_raw:
        bm = BID_RE.search(bid_raw)
        if bm:
            try:
                v = float(bm.group(1).replace(",", ""))
                if 100 <= v <= 5_000_000:
                    bid = v
            except ValueError:
                pass

    # NC SP case# is the legally-identifying number; prefer it for case_number,
    # fall back to MTG's internal file#.
    case_number = sp_no or file_no
    return Listing(
        source=slug,
        source_url=POWERBI_URL,
        listing_type=ListingType.FORECLOSURE_SALE,
        property_kind=PropertyKind.UNKNOWN,
        state=state,
        county=county,
        street_address=street,
        city=city,
        zip_code=zip_code,
        sale_date=sale_date,
        case_number=case_number,
        opening_bid=bid,
        description=f"MTG Law trustee sale: {state} {county or ''} {file_no or ''}".strip(),
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
        raw={"mtg_file": file_no, "sp_case": sp_no} if (file_no or sp_no) else None,
    )


async def _fetch_filtered_state(state: str, url: str | None = None) -> list[list[str]]:
    """Drive PowerBI: load, click state slicer, mouse-wheel-scroll the
    virtualized table to load all rows. Returns the raw cell tuples.
    Empty list on any failure (parser handles []).
    """
    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        return []

    captured: dict[str, list[list[str]]] = {"rows": []}

    async def page_action(page):
        try:
            await page.wait_for_selector('div[role="row"]', timeout=60000)
        except Exception:
            return
        # PowerBI mounts the visuals progressively — give the table a beat
        # after first-row to finish laying out the slicer.
        await page.wait_for_timeout(15000)

        # Click the state-code option in the State slicer
        ok = await page.evaluate(
            """(state) => {
                const els = [...document.querySelectorAll('div[role="option"]')];
                for (const e of els) {
                    if (e.getAttribute('aria-label') === state) {
                        e.scrollIntoView({block: 'center'});
                        e.click();
                        return true;
                    }
                }
                return false;
            }""",
            state,
        )
        if not ok:
            return
        await page.wait_for_timeout(4000)

        bbox = await page.evaluate(
            """() => {
                const vcs = [...document.querySelectorAll('.visualContainer, .modernVisualOverlay')];
                for (const v of vcs) {
                    if ((v.innerText || '').includes('Select Row')) {
                        const r = v.getBoundingClientRect();
                        return {x: r.x, y: r.y, w: r.width, h: r.height};
                    }
                }
                return null;
            }"""
        )
        if not bbox:
            return
        cx = bbox["x"] + bbox["w"] / 2
        cy = bbox["y"] + bbox["h"] / 2

        seen: set[tuple[str, ...]] = set()
        stagnant = 0
        for _ in range(80):  # cap loops; each is ~450ms = ~36s max
            rows = await page.evaluate(
                """() => {
                    return [...document.querySelectorAll('div[role="row"]')]
                        .map(r => [...r.querySelectorAll('[role=rowheader],[role=gridcell]')]
                            .map(c => c.innerText.trim()))
                        .filter(c => c.length > 1);
                }"""
            )
            before = len(seen)
            for r in rows:
                seen.add(tuple(r))
            if len(seen) == before:
                stagnant += 1
            else:
                stagnant = 0
            if stagnant >= 4:
                break
            await page.mouse.move(cx, cy)
            await page.mouse.wheel(0, 600)
            await page.wait_for_timeout(450)

        captured["rows"] = [list(r) for r in seen]

    try:
        await StealthyFetcher.async_fetch(
            url or POWERBI_URL,
            headless=True,
            network_idle=False,
            timeout=300000,
            page_action=page_action,
            solve_cloudflare=False,
        )
    except Exception:
        return []
    return captured["rows"]


class McMichaelTaylorGray(BaseScraper):
    slug = "law_firms.mcmichael_taylor_gray"
    name = "McMichael Taylor Gray (PowerBI iframe, stealth)"
    category = "law_firm"
    requires_apify = False
    requires_render = True
    expected_min_count = 0
    timeout_s = 720.0  # NC + SC = 2x ~5-min PowerBI loads

    async def fetch(self) -> Iterable[Listing]:
        out: list[Listing] = []
        url = discover_powerbi_url()
        for state in ("NC", "SC"):
            rows = await _fetch_filtered_state(state, url)
            for cells in rows:
                li = _parse_row(cells, self.slug)
                if li is not None:
                    out.append(li)
        return out
