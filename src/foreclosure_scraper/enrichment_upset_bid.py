"""Tag listings inside the NC upset-bid window per NCGS §45-21.27.

NC upset-bid mechanics:
  * §45-21.26: trustee must file the report of sale with the clerk
    within FIVE days after the sale.
  * §45-21.27: any person may file an upset bid within TEN days after
    the report of sale is filed (5% minimum increase, $750 min raise).

In practice we only know the sale_date, not the report-of-sale filing
date. The conservative operational model that NC foreclosure investors
use is the statutory 10 days, counted from the sale date (state_law.
NC_UPSET_PERIOD_DAYS). Where the report of sale is filed later, or an upset bid restarts the
period, the true close is later; the block says its basis so it is read as an estimate.

This is one of the highest-leverage foreclosure plays — the property
is already under court oversight, the sale price is public, and the
prior bidder's deposit is at risk.

Where the signal comes from in our existing data:
  * Law-firm trustee scrapers (Hutchens, Brock Scott, Bell Carrington,
    Finkel) publish upcoming sale calendars and keep listings live
    for 1-2 days post-sale before removing them
  * County tax-foreclosure scrapers (Forsyth, Mecklenburg, Wake, etc.)
    surface sale_date for their court calendar
  * National auction sites (auction.com, bid4assets) tag sale dates
    when they sync NC properties

What this enrichment does:
  1. For every NC listing with sale_date in the past 0-10 calendar days
     (inclusive), attach raw.upset_bid = {in_window, deadline_iso,
     days_remaining, sale_occurred_on_iso, statute, source_signal}
  2. Set li.upset_bid_deadline = sale_date + 10 days

What this enrichment does NOT do:
  * It does NOT touch a listing whose raw.upset_bid was PUBLISHED by the
    source (raw.upset_bid["source"] == "published" — set by
    scrapers.national.nc_upset_bids from a clerk/county/firm feed that
    prints the actual close date). Every successful upset restarts a
    fresh 10-day clock, so a published close date legitimately sits weeks
    past the sale date; the sale_date+10 rule below would judge those
    "outside the window" and null out a real, still-open deadline.
  * It does NOT cause listings to survive the active-only filter on
    its own — that's main._active_only's job (state-aware past cutoff).
  * It does NOT scrape clerk-of-court "Notice of Sale" / "Report of
    Sale" filings — those would be a future per-county effort.
  * It does NOT verify the sale actually happened (trustees occasionally
    leave sold listings up; occasionally postpone sales without updating).
    raw.upset_bid.confidence reflects that ambiguity.

A CLOSED window is recorded by rewriting the block with `in_window: False`, which is still a
non-empty dict. Readers must test `in_window is True`, never the truthiness of the dict; the
scorer used to (audit 2026-09-21, F2) and kept crediting a window that closed 60 days earlier.
The block also carries `as_of` (the date it was computed), because `in_window` and
`days_remaining` are frozen at build time (F15): anything reading them later should re-derive
openness from `deadline_iso`.

Pure-Python, no I/O, idempotent.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from .distress_score import sale_date_is_event
from .models import TERMINAL_AUCTION_STATUSES, Listing
from .state_law import NC_UPSET_PERIOD_DAYS

log = structlog.get_logger()


# NCGS §45-21.27: 10 days from filing of the report of sale (state_law). The row carries only the
# sale date, so sale + 10 is the EARLIEST the first window can close; §45-21.26 allows 5 days to
# file the report. A published close date always wins over this estimate.
UPSET_BID_WINDOW_DAYS = NC_UPSET_PERIOD_DAYS

# DPA audit 2026-12-22: a label, never an override. A published upset-bid block
# (raw.upset_bid["source"] == "published", e.g. zacchaeus.py / law_firms.hutchens / national.
# nc_upset_bids) carries the SOURCE's own status and deadline_iso verbatim -- some sites keep
# showing "Upset Bidding in Progress" after their own printed deadline has passed, because the
# clerk hasn't re-confirmed the sale yet (it is not our enrichment's place to decide the sale is
# over, only to say the published deadline has passed). "passed" means strictly past the
# published date, nothing cleverer about the clerk's office being closed that day -- the next
# refresh of the source's own data is what rolls the deadline forward, if it does.
UPSET_WINDOW_DEADLINE_PASSED = "deadline passed, awaiting confirmation"


def _naive_utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d.replace(tzinfo=None) if d.tzinfo else d


def _confidence_for(li: Listing) -> str:
    """How sure are we this listing represents an actual recent sale?

    HIGH: source is a law-firm trustee scraper or county Master-in-Equity
          (these are the parties who actually conduct the sale)
    MEDIUM: source is a county tax-foreclosure or NC eCourts (sale_date
            comes from court calendar, may be scheduled rather than
            executed)
    LOW: anything else
    """
    src = (li.source or "").lower()
    if "law_firms" in src or "master_in_equity" in src or "courtrosters" in src:
        return "HIGH"
    if "county" in src or "ecourts" in src or "tax" in src:
        return "MEDIUM"
    return "LOW"


def _tag_published_deadline_passed(li: Listing, existing_raw: dict, now: datetime) -> None:
    """Recomputed every run from `now`, never from what a prior run wrote -- so it self-clears
    the moment either condition stops holding, with no dependence on how a fresh scrape merges
    into raw.upset_bid: a new, later deadline_iso (the next fetch) or a closed auction_status
    (TERMINAL_AUCTION_STATUSES) both make `passed` False below."""
    deadline_iso = existing_raw.get("deadline_iso")
    passed = False
    if deadline_iso:
        try:
            deadline_dt = _naive_utc(datetime.fromisoformat(deadline_iso))
        except (ValueError, TypeError):
            deadline_dt = None
        if deadline_dt is not None:
            passed = now.date() > deadline_dt.date()
    closed = (li.auction_status or "").lower() in TERMINAL_AUCTION_STATUSES
    if passed and not closed:
        if existing_raw.get("upset_window") != UPSET_WINDOW_DEADLINE_PASSED:
            li.raw["upset_bid"] = {**existing_raw, "upset_window": UPSET_WINDOW_DEADLINE_PASSED}
    elif "upset_window" in existing_raw:
        li.raw["upset_bid"] = {k: v for k, v in existing_raw.items() if k != "upset_window"}


def is_ecourts_order_date_window(li: Any) -> bool:
    """True for an upset-bid block the NC eCourts judgment scraper derived from a judgment's
    order date: the row carries raw.nc_ecourts, no sale date, and the block is neither published
    by a feed (`source` == "published") nor derived from a sale date here (`source_signal`)."""
    raw = getattr(li, "raw", None) if not isinstance(li, dict) else li.get("raw")
    if not isinstance(raw, dict) or not isinstance(raw.get("nc_ecourts"), dict):
        return False
    ub = raw.get("upset_bid")
    sale = getattr(li, "sale_date", None) if not isinstance(li, dict) else li.get("sale_date")
    return (isinstance(ub, dict) and sale in (None, "") and ub.get("source") != "published"
            and ub.get("source_signal") is None)


def enrich_upset_bid(listings: list[Listing], now: datetime | None = None) -> dict[str, Any]:
    """Tag NC listings inside the 10-day upset-bid window. Idempotent.

    Returns stats dict for the run summary. Existing listings whose
    raw.upset_bid is already set (from the NC eCourts scraper's per-
    listing tagging) are re-evaluated — if their sale_date is now
    outside the window, we clear the flag. `now` (naive UTC) is injectable for tests.
    """
    stats = {
        "scanned": 0,
        "tagged_in_window": 0,
        "tag_cleared_outside_window": 0,
        "no_sale_date": 0,
        "non_nc": 0,
        "published_skipped": 0,
        "not_a_sale_date": 0,
    }
    now = _naive_utc(now) if now is not None else datetime.now(timezone.utc).replace(tzinfo=None)
    as_of = now.date().isoformat()

    for li in listings:
        stats["scanned"] += 1
        if li.state != "NC":
            stats["non_nc"] += 1
            continue
        # A source that PRINTS the close date beats a date we derive. Stacked
        # upsets restart the 10-day clock, so the published deadline routinely
        # sits outside sale_date+10 and the derived rule would delete it.
        existing_raw = li.raw.get("upset_bid") if isinstance(li.raw, dict) else None
        if isinstance(existing_raw, dict) and existing_raw.get("source") == "published":
            _tag_published_deadline_passed(li, existing_raw, now)
            stats["published_skipped"] += 1
            continue
        sd = _naive_utc(li.sale_date)
        if sd is None:
            stats["no_sale_date"] += 1
            # A window the NC eCourts judgment scraper opened from a judgment ORDER date (claims
            # of lien, transcripts of judgment, tax liens: never a sale; that stamp is gone from
            # the scraper since the court_signals audit of 2026-10-09) rides on carried rows that
            # have no sale date, so the branch below never re-judged it. It is not published and
            # not derived here (no `source`, no `source_signal`): removed.
            if is_ecourts_order_date_window(li):
                li.raw.pop("upset_bid", None)
                li.upset_bid_deadline = None
                stats["ecourts_order_date_window_removed"] = (
                    stats.get("ecourts_order_date_window_removed", 0) + 1)
            continue
        if not sale_date_is_event(li):
            # A LiensNC or nc_sos_ucc `sale_date` is a lien FILING date, and only a sale-type lead
            # has an auction date. A filing made last week must not open an "upset-bid window";
            # a window an earlier run derived from one is removed.
            stats["not_a_sale_date"] += 1
            existing = li.raw.get("upset_bid") if isinstance(li.raw, dict) else None
            if (isinstance(existing, dict) and existing.get("source") != "published"
                    and existing.get("source_signal") is not None):
                li.raw.pop("upset_bid", None)
                li.upset_bid_deadline = None
                stats["tag_cleared_outside_window"] += 1
            continue

        days_since_sale = (now - sd).days
        in_window = 0 <= days_since_sale <= UPSET_BID_WINDOW_DAYS

        if not isinstance(li.raw, dict):
            li.raw = {}

        if in_window:
            deadline = sd + timedelta(days=UPSET_BID_WINDOW_DAYS)
            li.upset_bid_deadline = deadline
            li.raw["upset_bid"] = {
                "in_window": True,
                "window_days": UPSET_BID_WINDOW_DAYS,
                "deadline_iso": deadline.isoformat(),
                "days_remaining": max(0, UPSET_BID_WINDOW_DAYS - days_since_sale),
                "days_since_sale": days_since_sale,
                "sale_occurred_on_iso": sd.isoformat(),
                "statute": "NCGS §45-21.27",
                "deadline_basis": "estimated from the sale date; runs from the report of sale",
                "confidence": _confidence_for(li),
                "source_signal": li.source,
                "as_of": as_of,
            }
            stats["tagged_in_window"] += 1
        else:
            # Clear stale upset-bid flags — important when a listing's
            # sale_date moves (postponed/rescheduled) or this enrichment
            # runs on data scraped earlier that the NC eCourts scraper
            # had falsely tagged based on judgment date.
            existing = li.raw.get("upset_bid")
            if isinstance(existing, dict) and existing.get("in_window"):
                li.raw["upset_bid"] = {
                    **existing,
                    "in_window": False,
                    "days_remaining": 0,
                    "days_since_sale": days_since_sale,
                    "as_of": as_of,
                    "stale_reason": (
                        "outside 10-day window now"
                        if days_since_sale > UPSET_BID_WINDOW_DAYS
                        else "sale not yet"
                    ),
                }
                if days_since_sale > UPSET_BID_WINDOW_DAYS:
                    li.upset_bid_deadline = None
                stats["tag_cleared_outside_window"] += 1

    log.info("upset_bid.done", **stats)
    return stats
