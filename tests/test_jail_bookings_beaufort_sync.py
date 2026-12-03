"""ROSTER SYNC 2026-12-02: SC Beaufort, ported into enrichment_jail_bookings.ROSTERS.

Beaufort SC is a genuinely NEW county (zero prior registration anywhere -- the only
"Beaufort" previously in this codebase was Beaufort NC, an unrelated county in
national.jail_bookings' own round-15 "no source known" bucket comment) built the same day a
dedicated jail research pass found and live-verified its real source -- see
test_jail_bookings_beaufort.py (the fetcher's own JSON-extraction/parsing, at the
national-scraper level) and _fetch_beaufort_mugshots' own docstring in jail_bookings.py for the
full story.

Like Horry/Johnston/Aiken/Carteret/Georgetown (and unlike the Lancaster/Moore/Chesterfield
reused-vendor sub-case), Beaufort's vendor slug ("beaufort_mugshots") needed a brand-new import
+ dispatch branch in THIS module's own _load_roster, in addition to the ROSTERS tuple.

These tests exercise only the WIRING this sync adds (ROSTERS registration in both files +
dispatch + match_rosters consuming _fetch_beaufort_mugshots' real output shape), never the live
network -- _fetch_beaufort_mugshots is monkeypatched at the name enrichment_jail_bookings
imported it under, same convention as every other sync test today.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

BEAUFORT = ("SC", "Beaufort", "beaufort_mugshots",
            "https://apps.beaufortcountysc.gov/inmate-inquiry/")


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_beaufort_is_registered_in_enrichment():
    assert BEAUFORT in ej.ROSTERS


def test_beaufort_matches_national_scrapers_own_entry():
    # Confirm the sync ported the ROSTERS tuple verbatim rather than drifting the vendor
    # slug or target URL, same "both lists" check every other sync today used.
    assert BEAUFORT in scraper.ROSTERS


def test_beaufort_mugshots_vendor_is_dispatched_exactly_once():
    entries = [r for r in ej.ROSTERS if r[2] == "beaufort_mugshots"]
    assert entries == [BEAUFORT]


def _beaufort_rec(**overrides):
    # Real _fetch_beaufort_mugshots() output shape (scrapers/national/jail_bookings.py).
    rec = {
        "last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": "01/02/90",
        "race": "W", "sex": "M", "arrest_date": "12/01/2026 17:45",
        "charge": "PLACEHOLDER CHARGE", "other_charges": None, "agency": "Test Agency",
        "total_bond_amount": None, "height": "5'09\"", "weight": "180",
        "home_address": "123 TEST ST, Beaufort, SC 29902",
        "release_status": "in_custody", "release_date": None,
        "mugshot_url": None, "book_id": "99999",
    }
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_beaufort_match_sets_jail_booking(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_beaufort(target):
        calls.append(target)
        return [_beaufort_rec()]

    monkeypatch.setattr(ej, "_fetch_beaufort_mugshots", fake_fetch_beaufort)

    li = _lead("SC", "Beaufort", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [BEAUFORT[3]]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Beaufort" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"
    assert jbk["charge"] == "PLACEHOLDER CHARGE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_beaufort(monkeypatch):
    async def fake_fetch_beaufort(target):
        return [_beaufort_rec()]

    monkeypatch.setattr(ej, "_fetch_beaufort_mugshots", fake_fetch_beaufort)

    other = _lead("SC", "Beaufort", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


@pytest.mark.asyncio
async def test_a_released_beaufort_record_still_matches(monkeypatch):
    async def fake_fetch_beaufort(target):
        return [_beaufort_rec(release_status="released", release_date="12/01/2026 09:00")]

    monkeypatch.setattr(ej, "_fetch_beaufort_mugshots", fake_fetch_beaufort)

    li = _lead("SC", "Beaufort", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["release_status"] == "released"


@pytest.mark.asyncio
async def test_beaufort_fetch_failure_degrades_to_no_match_not_a_crash(monkeypatch):
    async def fake_fetch_beaufort(target):
        return []

    monkeypatch.setattr(ej, "_fetch_beaufort_mugshots", fake_fetch_beaufort)

    li = _lead("SC", "Beaufort", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 0
    assert "jail_booking" not in li.raw
