"""ROSTER SYNC 2026-12-15: NC Chowan, a county named as a real held_for_agency value on the
shared "pasquotank-911-nc" Zuercher jail portal (already wired for Pasquotank/Perquimans/
Craven/Martin NC in both national.jail_bookings.ROSTERS and enrichment_jail_bookings.ROSTERS)
ever since this portal was first explored, but never actually registered.

Live-reconfirmed by fetching the real portal directly (not via _fetch_zuercher, which
discards this field) and inspecting the raw held_for_agency value on every record: the exact
string is "Chowan County Sheriff's Office", with 26 current records at verification time --
the largest agency on this portal besides Pasquotank itself, well above Craven's (2) or
Martin's (5). Same acceptable-imprecision tradeoff the pre-existing Pasquotank/Perquimans/
Craven/Martin entries already make (no zuercher ROSTERS entry in this codebase filters by
true county). Zero new fetcher or dispatch code -- one ROSTERS tuple in each file, same
subdomain Pasquotank/Craven/Martin already use.

The same live pull also showed three more unregistered agencies on this portal (Camden 12
records, Gates 2, and a previously-undocumented Tyrrell 2) -- flagged in the jail_bookings.py
ROSTERS comment for a future pass, not registered here, since this sync was scoped to Chowan
specifically.

These tests cover the WIRING (ROSTERS registration in both files + the already-generic
zuercher dispatch + match_rosters consuming the real _fetch_zuercher/_split_zuercher_name
dict shape), not the vendor's own HTTP/JSON parsing, which Pasquotank's live use already
exercises. No network in these tests -- the fetcher is monkeypatched at the name
enrichment_jail_bookings imported it under, same convention as test_jail_bookings_martin_sync.py.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

PASQUOTANK_SUBDOMAIN = "pasquotank-911-nc"
CHOWAN = ("NC", "Chowan", "zuercher", PASQUOTANK_SUBDOMAIN)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_chowan_is_registered_in_enrichment():
    assert CHOWAN in ej.ROSTERS


def test_chowan_is_also_registered_in_national_scraper():
    assert CHOWAN in scraper.ROSTERS


def test_chowan_shares_the_exact_pasquotank_subdomain_not_a_different_guess():
    zuercher_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "zuercher"}
    assert zuercher_entries[("NC", "Pasquotank")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Craven")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Martin")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Chowan")] == PASQUOTANK_SUBDOMAIN


def test_camden_gates_tyrrell_were_flagged_but_not_registered_this_round():
    # The same live pull that confirmed Chowan also showed Camden (12 records), Gates (2) and
    # Tyrrell (2) as real, unregistered agencies on this same portal -- left for a future pass
    # (this sync was scoped to Chowan specifically), so none of them should have a ROSTERS
    # entry yet. If a later round registers one, update/remove the relevant assertion here
    # rather than treating this test as a reason not to.
    for county in ("Camden", "Gates", "Tyrrell"):
        entry = ("NC", county, "zuercher", PASQUOTANK_SUBDOMAIN)
        assert entry not in ej.ROSTERS
        assert entry not in scraper.ROSTERS


def _zuercher_rec(**overrides):
    # This is _fetch_zuercher's OWN already-parsed return shape (last/first/middle/dob/
    # arrest_date/charge), not the raw vendor JSON -- _fetch_zuercher does the
    # "Last, First Middle" split and discards held_for_agency itself, same for every
    # existing zuercher county; match_rosters never sees the raw portal record.
    rec = {"last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": "01/02/1990",
           "arrest_date": "12/03/2026", "charge": "PLACEHOLDER CHARGE"}
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_chowan_match_sets_jail_booking_via_shared_pasquotank_portal(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_zuercher(subdomain):
        calls.append(subdomain)
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    li = _lead("NC", "Chowan", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [PASQUOTANK_SUBDOMAIN]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Chowan" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_chowan(monkeypatch):
    async def fake_fetch_zuercher(subdomain):
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    other = _lead("NC", "Chowan", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
