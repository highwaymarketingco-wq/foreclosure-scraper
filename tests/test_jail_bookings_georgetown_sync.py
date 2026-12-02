"""ROSTER SYNC 2026-12-02: SC Georgetown, ported into enrichment_jail_bookings.ROSTERS.

Georgetown SC is a genuinely NEW county (zero prior registration anywhere) built the same day
its real source was found and re-verified live -- see test_jail_bookings_georgetown.py (the
fetcher's own HTML parsing, at the national-scraper level) and _fetch_georgetown's own
docstring in jail_bookings.py for the full story (a 2026-12-01 pass wrongly flagged this county
as reCAPTCHA-gated/unbuildable; corrected the same day the real page was re-verified with a
plain curl -- no CAPTCHA ever gates the booking data itself).

Like Horry/Johnston/Aiken/Carteret (and unlike the Lancaster/Moore/Chesterfield reused-vendor
sub-case), Georgetown's vendor slug ("georgetown_bookings") needed a brand-new import + dispatch
branch in THIS module's own _load_roster, in addition to the ROSTERS tuple.

These tests exercise only the WIRING this sync adds (ROSTERS registration + dispatch +
match_rosters consuming _fetch_georgetown's real output shape), never the live network --
_fetch_georgetown is monkeypatched at the name enrichment_jail_bookings imported it under, same
convention as every other sync test today.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

GEORGETOWN = ("SC", "Georgetown", "georgetown_bookings",
              "https://www.gcsheriff.org/enforcement-division/booking-and-release/")


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_georgetown_is_registered_in_enrichment():
    assert GEORGETOWN in ej.ROSTERS


def test_georgetown_matches_national_scrapers_own_entry():
    # Confirm the sync ported the ROSTERS tuple verbatim rather than drifting the vendor
    # slug or target URL, same "both lists" check every other sync today used.
    assert GEORGETOWN in scraper.ROSTERS


def test_georgetown_bookings_vendor_is_dispatched_exactly_once():
    entries = [r for r in ej.ROSTERS if r[2] == "georgetown_bookings"]
    assert entries == [GEORGETOWN]


def _georgetown_rec(**overrides):
    # Real _fetch_georgetown() output shape (scrapers/national/jail_bookings.py).
    rec = {
        "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": "1990-01-01", "age": 36,
        "sex": "MALE", "arrest_date": "2026-12-02 08:00", "booking_date_raw": "2026-12-02 08:00",
        "charge": "PLACEHOLDER CHARGE", "other_charges": None, "total_bond_amount": None,
        "agency": "Georgetown City Police", "release_status": "in_custody", "release_date": None,
        "book_id": "deadbeef-0000-0000-0000-000000000000", "mugshot_url": None,
    }
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_georgetown_match_sets_jail_booking(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_georgetown(target):
        calls.append(target)
        return [_georgetown_rec()]

    monkeypatch.setattr(ej, "_fetch_georgetown", fake_fetch_georgetown)

    li = _lead("SC", "Georgetown", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [GEORGETOWN[3]]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Georgetown" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_georgetown(monkeypatch):
    async def fake_fetch_georgetown(target):
        return [_georgetown_rec()]

    monkeypatch.setattr(ej, "_fetch_georgetown", fake_fetch_georgetown)

    other = _lead("SC", "Georgetown", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


@pytest.mark.asyncio
async def test_a_released_georgetown_record_still_matches(monkeypatch):
    # Georgetown is historical-inclusive (see _fetch_georgetown's docstring) -- a released
    # record must still match and stamp release_status, not be treated as absent. _apply_hit's
    # jail_booking dict (unlike _to_listing's) never carries a release_date field for ANY
    # vendor -- that is a pre-existing scope limit of this match path, not something this
    # sync adds or should fix, so it is not asserted here.
    async def fake_fetch_georgetown(target):
        return [_georgetown_rec(release_status="released", release_date="2026-12-01 10:00")]

    monkeypatch.setattr(ej, "_fetch_georgetown", fake_fetch_georgetown)

    li = _lead("SC", "Georgetown", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["release_status"] == "released"


@pytest.mark.asyncio
async def test_georgetown_fetch_failure_degrades_to_no_match_not_a_crash(monkeypatch):
    async def fake_fetch_georgetown(target):
        return []

    monkeypatch.setattr(ej, "_fetch_georgetown", fake_fetch_georgetown)

    li = _lead("SC", "Georgetown", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 0
    assert "jail_booking" not in li.raw
