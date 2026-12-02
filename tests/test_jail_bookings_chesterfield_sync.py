"""ROSTER SYNC 2026-12-02: SC Chesterfield, a brand-new registration (found by jail
research round 2) in BOTH national.jail_bookings.ROSTERS and
enrichment_jail_bookings.ROSTERS.

Unlike the Horry/Johnston/Aiken/Moore/Lancaster/Carteret syncs (porting an
existing standalone fetcher into the enrichment module, or vice versa),
Chesterfield had zero prior registration anywhere -- but it rides the SAME
Southern Software Citizen Connect vendor already wired for 16 sibling
counties (Henderson/Polk/Transylvania/Rutherford/Duplin/Berkeley/Harnett/
Anson/Stokes/Scotland/Dorchester/Sampson/Surry/Edgecombe/Greene/Yancey), so
this adds zero new fetcher or dispatch code in either file -- only the two
ROSTERS tuples.

Live-verified directly (both steps of the real _fetch_citizen_connect flow,
2026-12-02): GET the session-seeding index page, then POST
fetch_current_confinements.php with AgencyID=ChesterfieldCoDetCtr -> 312 real
current inmates, e.g. CHARLES BOYD ALLEN (DOB 01/26/1975, BookingID 10058420).
No CAPTCHA, no login wall.

These tests cover the WIRING (ROSTERS registration in both files + the
already-generic citizen_connect dispatch + match_rosters consuming the real
_parse_citizen_connect_cards() dict shape), not the vendor's own HTTP/HTML
parsing, which the 16 sibling counties' live use already exercises. No
network in these tests -- the fetcher is monkeypatched at the name
enrichment_jail_bookings imported it under, same convention as the other
ROSTER SYNC test files.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

CHESTERFIELD = ("SC", "Chesterfield", "citizen_connect", "ChesterfieldCoDetCtr|")


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_chesterfield_is_registered_in_enrichment():
    assert CHESTERFIELD in ej.ROSTERS


def test_chesterfield_is_also_registered_in_national_scraper():
    # Unlike Lancaster/Carteret (already in national, only missing from
    # enrichment), Chesterfield was absent from BOTH lists -- this sync adds
    # it to both so it also produces standalone jail_booking leads, not just
    # the cross-county jail_booking_new match.
    assert CHESTERFIELD in scraper.ROSTERS


def test_citizen_connect_vendor_was_already_dispatched_before_this_sync():
    # Chesterfield reuses the pre-existing citizen_connect dispatch branch
    # verbatim (already live for 16 sibling counties) -- zero new
    # vendor-dispatch code, only the ROSTERS tuple in each file.
    assert any(v == "citizen_connect" and c != "Chesterfield" for _s, c, v, _t in ej.ROSTERS)
    assert any(v == "citizen_connect" and c != "Chesterfield" for _s, c, v, _t in scraper.ROSTERS)


def test_chesterfield_does_not_duplicate_or_disturb_a_sibling_citizen_connect_county():
    cc_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "citizen_connect"}
    assert cc_entries[("SC", "Dorchester")] == "DorchesterCoSC|"
    assert cc_entries[("SC", "Chesterfield")] == CHESTERFIELD[3]


def _cc_card(**overrides):
    # Real _parse_citizen_connect_cards() output shape (scrapers/national/jail_bookings.py).
    rec = {
        "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": "01/26/1975",
        "age": "50", "arrest_date": "12/01/2026", "charge": "PLACEHOLDER CHARGE",
        "release_status": "in_custody", "mugshot_url": None,
        "fields": {"Demographics": "50 years / W / M"},
    }
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_chesterfield_match_sets_jail_booking_via_shared_citizen_connect_fetcher(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_citizen_connect(target):
        calls.append(target)
        return [_cc_card()]

    monkeypatch.setattr(ej, "_fetch_citizen_connect", fake_fetch_citizen_connect)

    li = _lead("SC", "Chesterfield", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [CHESTERFIELD[3]]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Chesterfield" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_chesterfield(monkeypatch):
    async def fake_fetch_citizen_connect(target):
        return [_cc_card()]

    monkeypatch.setattr(ej, "_fetch_citizen_connect", fake_fetch_citizen_connect)

    other = _lead("SC", "Chesterfield", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


def test_national_scraper_to_listing_does_not_silently_drop_the_source_url():
    # ROUND 16 FIX's own documented failure mode (national/jail_bookings.py's _to_listing
    # takes only (rec, state, county), never the ROSTERS target string, so a county missing
    # its own elif branch there silently gets source_url="" via the catch-all) recurred for
    # Chesterfield after this sync -- caught 2026-12-02 by the Georgetown build flagging it
    # as a sibling risk, fixed by adding Chesterfield's own branch. Pin it so it can't regress.
    listing = scraper._to_listing(_cc_card(), "SC", "Chesterfield")
    assert listing.source_url == (
        f"{scraper.CITIZEN_CONNECT_BASE}/bookingsearch/index.php?AgencyID=ChesterfieldCoDetCtr"
    )
