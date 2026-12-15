"""ROSTER SYNC 2026-12-15: NC Camden, Gates and Tyrrell -- three more counties on the shared
"pasquotank-911-nc" Zuercher jail portal (already wired for Pasquotank/Perquimans/Craven/
Martin/Chowan NC in both national.jail_bookings.ROSTERS and enrichment_jail_bookings.ROSTERS).

Camden and Gates were both named as real held_for_agency values on this portal in its very
first exploration comments (Camden in the Pasquotank entry -- "this portal is joint, so it
likely also covers Camden County NC bookings if that's ever useful"; Gates in the Perquimans
entry, alongside Chowan) but neither was ever actually registered until now. Tyrrell is a
genuinely new find with no prior mention anywhere in this codebase, surfaced by the same
2026-12-15 live pull that led to Chowan's registration (see test_jail_bookings_chowan_sync.py).

All three were fresh-reconfirmed independently THIS round (not reused from the Chowan pull, in
case portal data shifted) by POSTing the real API directly (same body shape production
_fetch_zuercher uses): Camden = "Camden County Sheriff's Office" (12 records), Gates = "Gates
County Sheriff's Office" (2 records), Tyrrell = "Tyrrell County Sheriff's Office" (2 records).
Same acceptable-imprecision tradeoff the pre-existing Pasquotank/Perquimans/Craven/Martin/
Chowan entries already make (no zuercher ROSTERS entry in this codebase filters by true
county). Zero new fetcher or dispatch code for any of the three -- one ROSTERS tuple each in
both files, same subdomain the others already use.

These tests cover the WIRING (ROSTERS registration in both files + the already-generic
zuercher dispatch + match_rosters consuming the real _fetch_zuercher/_split_zuercher_name dict
shape) for all three counties at once, not the vendor's own HTTP/JSON parsing, which
Pasquotank's live use already exercises. No network in these tests -- the fetcher is
monkeypatched at the name enrichment_jail_bookings imported it under, same convention as
test_jail_bookings_martin_sync.py / test_jail_bookings_chowan_sync.py.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

PASQUOTANK_SUBDOMAIN = "pasquotank-911-nc"
NEW_COUNTIES = ("Camden", "Gates", "Tyrrell")


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


@pytest.mark.parametrize("county", NEW_COUNTIES)
def test_county_is_registered_in_enrichment(county):
    entry = ("NC", county, "zuercher", PASQUOTANK_SUBDOMAIN)
    assert entry in ej.ROSTERS


@pytest.mark.parametrize("county", NEW_COUNTIES)
def test_county_is_also_registered_in_national_scraper(county):
    entry = ("NC", county, "zuercher", PASQUOTANK_SUBDOMAIN)
    assert entry in scraper.ROSTERS


def test_all_three_share_the_exact_pasquotank_subdomain_not_a_different_guess():
    zuercher_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "zuercher"}
    for county in NEW_COUNTIES:
        assert zuercher_entries[("NC", county)] == PASQUOTANK_SUBDOMAIN
    # and the pre-existing neighbors are still there, untouched
    for county in ("Pasquotank", "Perquimans", "Craven", "Martin", "Chowan"):
        assert zuercher_entries[("NC", county)] == PASQUOTANK_SUBDOMAIN


def _zuercher_rec(**overrides):
    # This is _fetch_zuercher's OWN already-parsed return shape (last/first/middle/dob/
    # arrest_date/charge), not the raw vendor JSON -- _fetch_zuercher does the
    # "Last, First Middle" split and discards held_for_agency itself, same for every existing
    # zuercher county; match_rosters never sees the raw portal record.
    rec = {"last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": "01/02/1990",
           "arrest_date": "12/03/2026", "charge": "PLACEHOLDER CHARGE"}
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
@pytest.mark.parametrize("county", NEW_COUNTIES)
async def test_match_sets_jail_booking_via_shared_pasquotank_portal(monkeypatch, county):
    calls: list[str] = []

    async def fake_fetch_zuercher(subdomain):
        calls.append(subdomain)
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    li = _lead("NC", county, "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [PASQUOTANK_SUBDOMAIN]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == county and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_any_of_the_three(monkeypatch):
    async def fake_fetch_zuercher(subdomain):
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    for county in NEW_COUNTIES:
        other = _lead("NC", county, "SOMEBODY ELSE")
        res = await ej.enrich_jail_bookings([other])
        assert res["matched"] == 0
        assert "jail_booking" not in other.raw
