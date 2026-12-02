"""ROSTER SYNC 2026-12-02: NC Carteret, ported into enrichment_jail_bookings.ROSTERS.

Carteret NC already had a live, tested fetcher in national.jail_bookings.ROSTERS
(built+tested 2026-12-01 -- test_jail_bookings_carteret.py covers that entry, the
DevExpress-grid pagination gotcha and the _to_listing source_url shape at the
standalone-scraper level) but was never ported to enrichment_jail_bookings.ROSTERS,
so its own property owners never got cross-referenced against the county's own
jail roster (same-county jail_booking) and no other county's owner could be
flagged as newly booked there (jail_booking_new) -- the same gap this file's own
"ROSTER SYNC" comments document for Horry/Johnston/Aiken/Moore/Lancaster/etc.

Like Horry/Johnston/Aiken (and unlike the Lancaster/Moore sub-case), Carteret's
vendor slug ("carteret_dxgrid") needed a brand-new dispatch branch in THIS
module's own _load_roster -- the fetcher function itself (_fetch_carteret) is
not new code, it already existed and was already dispatched in
national.jail_bookings, so this sync adds an import + one elif branch + one
ROSTERS tuple here, zero new fetcher code.

IMPORTANT, read before extending this file: _fetch_carteret's own live dry-run
has hung TWICE against the real site (project memory:
"carteret-confirmed-hang-twice" -- same stuck-single-TCP-connection signature
both times, root cause not yet identified). These tests exercise only the
WIRING this sync adds (ROSTERS registration + dispatch + match_rosters
consuming _fetch_carteret's real output shape), never the live network --
_fetch_carteret is monkeypatched at the name enrichment_jail_bookings imported
it under, same convention as test_jail_bookings_horry_johnston_aiken_moore_sync.py
and test_jail_bookings_lancaster_sync.py. Do not add a real-network test for
Carteret to this file without an explicit short timeout, per the project's own
caution around this fetcher.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

CARTERET = ("NC", "Carteret", "carteret_dxgrid", "https://inmateinfo.carteretcountync.gov")


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_carteret_is_registered_in_enrichment():
    assert CARTERET in ej.ROSTERS


def test_carteret_matches_national_scrapers_own_entry():
    # Carteret already lived in the standalone scraper's own ROSTERS (built 2026-12-01)
    # -- confirm the sync ported it verbatim rather than drifting the vendor slug or
    # target URL, same "both lists" check the Horry/Johnston/Aiken/Lancaster syncs used.
    assert CARTERET in scraper.ROSTERS


def test_carteret_dxgrid_vendor_is_dispatched_exactly_once():
    # This sync's dispatch branch is brand-new here (unlike Lancaster's reused
    # tyler_inmate_inquiry) -- confirm exactly one ROSTERS row uses this vendor, so the
    # new elif branch has exactly one caller and no accidental duplicate registration.
    entries = [r for r in ej.ROSTERS if r[2] == "carteret_dxgrid"]
    assert entries == [CARTERET]


def _carteret_rec(**overrides):
    # Real _fetch_carteret() output shape (scrapers/national/jail_bookings.py) --
    # mirrors the dict built in test_jail_bookings_carteret.py's own fixtures.
    rec = {
        "last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": None, "age": 40,
        "arrest_date": "9/21/2026", "booking_date_raw": "4:12 PM",
        "charge": "PLACEHOLDER CHARGE", "other_charges": None, "total_bond_amount": None,
        "race": "W", "sex": "M", "release_status": "in_custody", "release_date": None,
        "book_id": "61723", "agency": "Carteret",
    }
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_carteret_match_sets_jail_booking(monkeypatch):
    # Patch the name enrichment_jail_bookings actually calls (_load_roster looks it up
    # in THIS module's own globals, not the scraper module's) with the already-parsed
    # record shape _fetch_carteret itself returns -- re-parsing the real DevExpress grid
    # HTML/pagination belongs to test_jail_bookings_carteret.py, not to this wiring test.
    calls: list[str] = []

    async def fake_fetch_carteret(target):
        calls.append(target)
        return [_carteret_rec()]

    monkeypatch.setattr(ej, "_fetch_carteret", fake_fetch_carteret)

    li = _lead("NC", "Carteret", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [CARTERET[3]]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Carteret" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_carteret(monkeypatch):
    async def fake_fetch_carteret(target):
        return [_carteret_rec()]

    monkeypatch.setattr(ej, "_fetch_carteret", fake_fetch_carteret)

    other = _lead("NC", "Carteret", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


@pytest.mark.asyncio
async def test_carteret_fetch_failure_degrades_to_no_match_not_a_crash(monkeypatch):
    # _fetch_carteret itself never raises (see its own docstring/try-except) and
    # returns [] on failure -- confirm the enrichment layer handles an empty roster
    # for this county the same as every other vendor, rather than assuming a crash
    # means "touch the live network to find out."
    async def fake_fetch_carteret(target):
        return []

    monkeypatch.setattr(ej, "_fetch_carteret", fake_fetch_carteret)

    li = _lead("NC", "Carteret", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 0
    assert "jail_booking" not in li.raw
