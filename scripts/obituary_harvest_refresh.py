#!/usr/bin/env python3
"""Daily refresh of the ObituaryStore from the obituary harvesters that are actually reachable
and in scope for this (plain-HTTP/RSS, no browser automation) lane:

  gannett_obituaries, funeral_home_rss, obituary_feeds

Two of the five harvesters the owner named are deliberately excluded here, not just slow:
  - legacy_obituaries: probed 2026-12-22, got HTTP 429 on 16/16 city queries across both NC and
    SC in a row -- an across-the-board rate limit right now, not a per-city fluke. Revisit later
    with a longer per-request gap; don't retry-storm it in the meantime.
  - ncpublicnotices.py (PublicNoticeNC): drives a real Scrapling/Playwright stealth browser
    against a site with a Turnstile gate. Browser automation and anything in the CAPTCHA-bypass
    class is not for this lane to invoke -- that belongs to Hermes under the owner's separate
    authorization (Hermes already tested ncnotices detail pages and found them dead). It is also
    not itself an obituary harvester (it scrapes foreclosure/divorce/probate legal notices), so
    even setting the browser question aside it doesn't belong in this loop.

Only grows the store (ObituaryStore.upsert + save) -- no board read, no board_lock, no patch
export. The board-wide obituary_match step (which DOES touch the board) is a separate script,
run on its own schedule against whatever the store currently holds.

    python scripts/obituary_harvest_refresh.py
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.enrichment_obituary_match import harvest_records  # noqa: E402
from foreclosure_scraper.heirs_store import ObituaryStore  # noqa: E402
from foreclosure_scraper.scrapers.public_notices.funeral_home_rss import FuneralHomeRss  # noqa: E402
from foreclosure_scraper.scrapers.public_notices.gannett_obituaries import GannettObituaries  # noqa: E402
from foreclosure_scraper.scrapers.public_notices.obituary_feeds import ObituaryFeeds  # noqa: E402

HARVESTERS = (GannettObituaries, FuneralHomeRss, ObituaryFeeds)


async def run() -> int:
    store = ObituaryStore().load()
    size_before = len(store)
    print(f"[{time.strftime('%H:%M:%S')}] store loaded, size_before={size_before}")

    total_fetched = 0
    total_added = 0
    for cls in HARVESTERS:
        try:
            rows = list(await cls().fetch())
        except Exception as exc:  # noqa: BLE001 - one dead harvester must not kill the others
            print(f"[{time.strftime('%H:%M:%S')}] {cls.__name__} failed: "
                  f"{type(exc).__name__}: {exc}")
            continue
        added = harvest_records(rows, store)
        total_fetched += len(rows)
        total_added += added
        print(f"[{time.strftime('%H:%M:%S')}] {cls.__name__}: fetched={len(rows)} "
              f"new_or_changed={added}")

    store.save()
    size_after = len(store)
    print(f"[{time.strftime('%H:%M:%S')}] done: store_size_before={size_before} "
          f"store_size_after={size_after} total_fetched={total_fetched} "
          f"total_new_or_changed={total_added}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
