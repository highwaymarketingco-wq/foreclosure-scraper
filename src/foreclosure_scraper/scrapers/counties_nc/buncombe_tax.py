"""Buncombe County NC tax foreclosures via the public Trumba JSON calendar.

The taxforeclosures.buncombenc.gov page renders a Trumba calendar widget; we
bypass it and hit the JSON endpoint directly. Free, pure HTTP, no Apify needed.

2026-08-02 REGRESSION FIX (source had gone to 0 rows). Three compounding bugs:

1. WRONG DATE WINDOW — the whole reason it returned nothing. Each Trumba event's
   startDateTime is the *bidding-begins* date, NOT a future auction date, and the
   county leaves a parcel on the calendar until it is redeemed or sold. So every
   currently-open foreclosure has a start date in the PAST. Querying
   ``startdate=today`` therefore matched zero events even though the county was
   publishing an active list. Live probe 2026-08-02: today..+400d = 0 events;
   -2000d..+400d = 58 events (33 not yet redeemed). We now look BACK
   ``LOOKBACK_DAYS`` and forward ``LOOKAHEAD_DAYS``.

2. WRONG CUSTOM-FIELD KEY — Trumba names a custom field ``label``, not ``name``.
   ``cf.get("name")`` was always None, so case_number and opening_bid were never
   populated on any row this scraper ever produced.

3. REDEEMED ROWS NOT FILTERED — the feed carries a "Redeemed" field; 25 of the 58
   live events are Redeemed=Yes (the taxpayer paid, nothing to buy). Those are now
   dropped so the board only sees live inventory.

4. STALE sale_date DROPPED EVERY ROW (found in verification, after 1-3 were
   fixed). Because startDateTime is bidding-BEGINS, fixing the window recovered
   33 parcels that all carried a 2022-2026 past date — and main._active_only
   dropped 33 of 33. The fetch went 0 -> 33 while the board stayed at 0. A past
   start is now withheld from sale_date (kept in raw.bidding_begins_iso, flagged
   by raw.sale_date_withheld) so the row travels the dateless lane; only a
   genuinely future start is dated. Same remedy already used by
   scrapers.national.nc_upset_bids. This REQUIRES "counties_nc.buncombe_tax" in
   main.DATELESS_OK_SOURCES — measured 0/33 surviving without that entry and
   33/33 with it.

Also added: the "PIN lookup" custom field carries the Buncombe GIS PIN, which is
the parcel key the address/GIS backfill needs — it is now parsed into parcel_id.

EXTRACTION-COMPLETENESS AUDIT 2026-10-03: `location`'s own <a> link is a Google
Maps query URL that embeds the EXACT inspection lat/lng the county itself
geocoded the parcel to (e.g. ``maps.google.com/?q=35.785141,-82.432815(LARRY+A+
WOOTEN)``) -- live-confirmed on 43 of 66 current events. The code already
strips that link down to its anchor TEXT to regex out a street address, but
threw the href (and the precise point inside it) away entirely; latitude/
longitude were never set on this scraper's Listings at all. Now parsed into
li.latitude/li.longitude, a free, already-fetched, county-verified point --
no geocoding API call needed.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Iterable

import httpx
import structlog
from dateutil import parser as dateparser
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from ...base_scraper import BaseScraper
from ...http_client import client
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

JSON_URL = "https://www.trumba.com/calendars/tax-foreclosures-all.json"

# Bidding-begins dates run years back on parcels still awaiting sale; the oldest
# live (un-redeemed) event on 2026-08-02 was filed 2022-01. Look back far enough
# to catch the whole standing list, forward for newly-scheduled ones.
LOOKBACK_DAYS = 2000
LOOKAHEAD_DAYS = 400

_TAG_RE = re.compile(r"<[^>]+>")
# EXTRACTION-COMPLETENESS AUDIT 2026-10-03: found while verifying the GEO_RE fix
# below against real events -- the street-suffix alternation had no word
# boundaries, so it matched a suffix abbreviation EMBEDDED inside a longer word
# with no preceding boundary needed. Live-confirmed real damage: "368 N FORK RD
# BARNARDSVILLE" truncated to "...RD BARNARD" (the "RD" inside "BARNARDsville"
# matched instead of the real one); "539 Deaverview" mangled to "539 Deave" (the
# "AVE" inside "DeAVErview" matched). \b on both sides of the suffix group fixes
# both: a suffix can only match as a genuine separate token.
ADDR_RE = re.compile(
    r"(\d+\s+[A-Z][\w .'\-]+\b(?:Road|Rd|Street|St|Drive|Dr|Lane|Ln|Avenue|Ave|"
    r"Highway|Hwy|Boulevard|Blvd|Circle|Cir|Court|Ct|Way|Place|Pl|Trail|Trl|Parkway|Pkwy)\b\.?)",
    re.I,
)
# Buncombe GIS PIN, e.g. .../buncomap/Default.aspx?PINN=966738953300000
PIN_RE = re.compile(r"PINN=([0-9]{8,20})", re.I)
MONEY_RE = re.compile(r"\$?\s*([\d,]+(?:\.\d{2})?)")
# The county's own Google Maps pin for this parcel, e.g.
#   <a href="http://maps.google.com/?q=35.785141,-82.432815(LARRY+A+WOOTEN)">
GEO_RE = re.compile(r"maps\.google\.com/\?q=(-?\d{1,3}\.\d+),(-?\d{1,3}\.\d+)", re.I)


def _strip(value: str | None) -> str:
    return _TAG_RE.sub(" ", value or "").replace("&#160;", " ").strip()


def _custom_fields(ev: dict) -> dict[str, str]:
    """Map Trumba custom fields by their LABEL (the key Trumba actually emits)."""
    out: dict[str, str] = {}
    for cf in ev.get("customFields") or []:
        label = (cf.get("label") or cf.get("name") or "").strip().lower()
        if label:
            out[label] = cf.get("value") or ""
    return out


def _money(value: str) -> float | None:
    m = MONEY_RE.search(value or "")
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return v if v > 0 else None


class BuncombeTax(BaseScraper):
    slug = "counties_nc.buncombe_tax"
    name = "Buncombe County (NC) Tax Foreclosures"
    category = "county_tax"
    timeout_s = 60.0
    expected_min_count = 1

    async def fetch(self) -> Iterable[Listing]:
        today = datetime.utcnow()
        params = {
            "startdate": (today - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d"),
            "enddate": (today + timedelta(days=LOOKAHEAD_DAYS)).strftime("%Y%m%d"),
        }
        try:
            async with client(timeout=30.0) as c:
                # Retried up to 3 times (short exponential-jitter backoff) on a transport
                # error or timeout -- 2026-10-17: http_client.client() sets the transport's
                # own retries=0 BY DESIGN ("callers already wrap their own AsyncRetrying";
                # see its docstring), and this call never did, so a single transient blip
                # fell straight through to the bare `except Exception: return []` below and
                # silently zeroed the whole scrape. This source carries no fallback date
                # window (it's in main.DATELESS_OK_SOURCES), so a zeroed run can't self-heal
                # later -- it just reports an empty/healthy result until someone notices by
                # hand. A real non-200 status is still handled, unretried, right after.
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(3),
                    wait=wait_exponential_jitter(initial=1, max=8),
                    retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                    reraise=True,
                ):
                    with attempt:
                        r = await c.get(JSON_URL, params=params)
                if r.status_code != 200:
                    return []
                # Trumba returns a JSONP-like response sometimes; sniff the JSON body
                text = r.text
                start = text.find("{")
                if start < 0:
                    # A bare "[]" (no objects) is a legitimate empty calendar.
                    return []
                import json
                try:
                    data = json.loads(text[start:])
                except json.JSONDecodeError:
                    # Try parsing as raw JSON array
                    data = json.loads(text)
        except Exception:
            return []

        events = data if isinstance(data, list) else data.get("events", [])
        out: list[Listing] = []
        redeemed_dropped = 0
        for ev in events:
            sd = ev.get("startDateTime") or ev.get("start") or ev.get("startdate")
            if not sd:
                continue
            try:
                bidding_begins = dateparser.parse(sd)
            except (ValueError, TypeError):
                continue
            if bidding_begins.tzinfo is not None:
                bidding_begins = bidding_begins.replace(tzinfo=None)

            # bidding_begins is a START of availability, not an auction date. A
            # parcel stays biddable until it is redeemed or sold, so 31 of the 33
            # live rows have a start date years in the past (2022-2025). Stamping
            # it as sale_date made main._active_only read it as a long-dead
            # auction and drop EVERY row (measured 0/33 survive) — the same class
            # of bug already handled in scrapers.national.nc_upset_bids. Only a
            # genuinely FUTURE start is a scheduled event worth dating; anything
            # already open travels the dateless lane with the date kept in raw.
            sale_date = bidding_begins if bidding_begins > datetime.utcnow() else None

            fields = _custom_fields(ev)
            # The taxpayer redeemed — the parcel is off the market. Used to `continue` here,
            # dropping the row entirely: the same zacchaeus-style bug (DPA audit 2026-12-22,
            # TERMINAL_AUCTION_STATUSES convention already used by gaston_tax_foreclosures.py
            # etc.) -- an already-on-the-board row would then never get a fresh read that
            # closes it (Listing.merge() can only close a row it still sees). Keep the row,
            # tag it closed; the "never add an already-dead parcel as new" rule lives in the
            # append path, not here (this function has no board access).
            redeemed = (fields.get("redeemed") or "").strip().lower().startswith("y")
            if redeemed:
                redeemed_dropped += 1

            title = ev.get("title", "")  # defendant name
            location = ev.get("location") or ""
            # location often contains an HTML <a> with the address; strip tags
            addr_m = ADDR_RE.search(_TAG_RE.sub(" ", location))
            address = addr_m.group(1) if addr_m else None
            # The SAME <a>'s href carries the county's own precise geocode for
            # this parcel (FIXED 2026-10-03) -- a free, already-fetched point.
            geo_m = GEO_RE.search(location)
            lat, lng = (float(geo_m.group(1)), float(geo_m.group(2))) if geo_m else (None, None)

            case_num = _strip(fields.get("case number")) or None
            bid = None
            for key, value in fields.items():
                if "bid" in key and ("opening" in key or "current" in key):
                    bid = _money(value)
                    break
            pin_m = PIN_RE.search(fields.get("pin lookup") or "")
            parcel = pin_m.group(1) if pin_m else None

            out.append(
                Listing(
                    source=self.slug,
                    source_url=ev.get("permaLinkUrl") or "https://taxforeclosures.buncombenc.gov/",
                    listing_type=ListingType.TAX_SALE,
                    property_kind=PropertyKind.UNKNOWN,
                    street_address=address,
                    state="NC",
                    county="Buncombe",
                    latitude=lat,
                    longitude=lng,
                    parcel_id=parcel,
                    sale_date=sale_date,
                    case_number=case_num,
                    opening_bid=bid,
                    auction_status="redeemed" if redeemed else None,
                    defendant=title.strip() or None,
                    description=_strip(ev.get("description"))[:400] or None,
                    first_seen=datetime.utcnow(),
                    last_seen=datetime.utcnow(),
                    raw={"buncombe_tax": {
                        "property_type": _strip(fields.get("property type")) or None,
                        "fire_district": _strip(fields.get("fire district")) or None,
                        "bidding_begins": sd,
                        "bidding_begins_iso": bidding_begins.isoformat(),
                        "sale_date_withheld": sale_date is None,
                        "pin": parcel,
                    }},
                )
            )
        log.info("buncombe_tax.counts", events=len(events), kept=len(out),
                 redeemed_dropped=redeemed_dropped)
        return out
