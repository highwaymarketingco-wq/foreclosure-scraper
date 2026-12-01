"""Lancaster County SC -- same Tyler New World InmateInquiry vendor as Gaston NC (2026-12-01).
Zero new fetcher code: _fetch_tyler_inmate_inquiry/_parse_tyler_rows/_parse_tyler_detail are
already thoroughly covered against Gaston's live fixtures in test_jail_bookings_new_counties.py
and test_jail_bookings_vendor_field_capture.py. This file covers only what's genuinely NEW for
Lancaster: the ROSTERS entry and the _to_listing source_url branch -- found via
lacoso.net/detention's own "Click Here" inmate-search link, not guessed."""
from __future__ import annotations

from foreclosure_scraper.scrapers.national.jail_bookings import ROSTERS, _to_listing


def test_rosters_carries_a_lancaster_entry_on_the_shared_tyler_vendor():
    entries = [r for r in ROSTERS if r[1] == "Lancaster"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "SC" and vendor == "tyler_inmate_inquiry"
    assert target == "https://inmate.lancastercountysc.net/NewWorld.InmateInquiry/SC0290000"


def test_to_listing_builds_lancasters_real_source_url():
    rec = {
        "last": "ABBOTT", "first": "WILLIAM", "middle": None,
        "dob": None, "age": None, "arrest_date": None, "charge": "",
        "release_status": "in_custody", "release_date": None,
        "book_id": None, "detail_id": "9999999", "mugshot_url": None,
    }
    listing = _to_listing(rec, "SC", "Lancaster")
    assert listing.source_url == (
        "https://inmate.lancastercountysc.net/"
        "NewWorld.InmateInquiry/SC0290000?InCustody=True")
    assert listing.county == "Lancaster" and listing.state == "SC"
    assert listing.defendant == "ABBOTT, WILLIAM"
