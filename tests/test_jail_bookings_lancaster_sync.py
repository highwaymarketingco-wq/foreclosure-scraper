"""ROSTER SYNC 2026-12-02: SC Lancaster, ported into enrichment_jail_bookings.ROSTERS.

Lancaster SC already had a live, tested fetcher in national.jail_bookings.ROSTERS
(landed 2026-12-01 -- test_jail_bookings_lancaster.py covers that entry and the
_to_listing source_url shape at the standalone-scraper level) but was never ported
to enrichment_jail_bookings.ROSTERS, so its own property owners never got
cross-referenced against the county's own jail roster (same-county jail_booking)
and no other county's owner could be flagged as newly booked there
(jail_booking_new) -- the same gap this file's own "ROSTER SYNC" comments
document for Horry/Johnston/Aiken/Moore/York/Stokes/Scotland/etc.

Unlike Horry/Johnston/Aiken (which needed a brand-new import + dispatch branch)
Lancaster rides the SAME tyler_inmate_inquiry vendor already wired here for
Gaston NC: _fetch_tyler_inmate_inquiry and _fetch_tyler_detail are already
imported and already dispatched, so this sync is the Moore sub-case -- one
ROSTERS tuple, zero new fetcher or dispatch code.

These tests cover the WIRING this sync adds (ROSTERS registration + the shared
vendor dispatch + _hydrate_tyler_hits' generic per-county `bases` lookup +
match_rosters consuming the real _parse_tyler_rows() dict shape), not the
fetcher's own HTTP/HTML parsing, which test_jail_bookings_lancaster.py and
test_jail_bookings_new_counties.py (Gaston, same vendor) already cover at the
national-scraper level. No network in these tests -- each fetcher is
monkeypatched at the name enrichment_jail_bookings imported it under, same
convention as test_jail_bookings_horry_johnston_aiken_moore_sync.py.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

LANCASTER = ("SC", "Lancaster", "tyler_inmate_inquiry",
             "https://inmate.lancastercountysc.net/NewWorld.InmateInquiry/SC0290000")
GASTON_BASE = "https://tepsweb.cityofgastonia.com/NewWorld.InmateInquiry/GastonCounty"


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_lancaster_is_registered_in_enrichment():
    assert LANCASTER in ej.ROSTERS


def test_lancaster_matches_national_scrapers_own_entry():
    # Lancaster already lived in the standalone scraper's own ROSTERS (landed
    # 2026-12-01) -- confirm the sync ported it verbatim rather than drifting the
    # vendor slug or target URL, same "both lists" check the Horry/Johnston/Aiken
    # sync used.
    assert LANCASTER in scraper.ROSTERS


def test_tyler_inmate_inquiry_vendor_was_already_dispatched_before_this_sync():
    # Lancaster reuses the pre-existing tyler_inmate_inquiry dispatch branch
    # verbatim (already live for Gaston NC) -- this sync adds zero new
    # vendor-dispatch code, only the ROSTERS tuple.
    assert any(v == "tyler_inmate_inquiry" and c != "Lancaster"
               for _s, c, v, _t in ej.ROSTERS)


def test_lancaster_does_not_duplicate_or_disturb_gaston():
    tyler_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "tyler_inmate_inquiry"}
    assert tyler_entries[("NC", "Gaston")] == GASTON_BASE
    assert tyler_entries[("SC", "Lancaster")] == LANCASTER[3]
    assert len(tyler_entries) == 2  # exactly Gaston + Lancaster, no accidental dupes


def test_hydrate_tyler_hits_bases_dict_now_covers_lancaster():
    # Direct check of the exact expression _hydrate_tyler_hits builds internally
    # (enrichment_jail_bookings.py ~line 1063) -- confirms it is generic over
    # ROSTERS and needed no code change to pick up a second tyler_inmate_inquiry
    # county, not just a claim in the ROSTERS comment.
    bases = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "tyler_inmate_inquiry"}
    assert bases[("SC", "Lancaster")] == LANCASTER[3]


def _tnw_grid_row(**overrides):
    # Real _parse_tyler_rows() output shape (scrapers/national/jail_bookings.py):
    # booking date + charge are blank on the grid and only hydrated per match.
    rec = {
        "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": "01/02/1980",
        "mugshot_url": None, "arrest_date": None, "charge": "",
        "release_status": "in_custody", "scheduled_release": None,
        "facility": "Lancaster County Jail", "detail_id": "L4242",
        "cells": {},
    }
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_lancaster_match_sets_jail_booking_and_hydrates_via_shared_vendor(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_tyler_inmate_inquiry(target):
        calls.append(target)
        return [_tnw_grid_row()]

    async def fake_fetch_tyler_detail(base, detail_id):
        assert base == LANCASTER[3]
        assert detail_id == "L4242"
        return {"arrest_date": "12/01/2026 9:00 AM", "charge": "PLACEHOLDER CHARGE"}

    monkeypatch.setattr(ej, "_fetch_tyler_inmate_inquiry", fake_fetch_tyler_inmate_inquiry)
    monkeypatch.setattr(ej, "_fetch_tyler_detail", fake_fetch_tyler_detail)

    li = _lead("SC", "Lancaster", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    # Only Lancaster's row was fetched -- Gaston has no listing in this run, so
    # the per-roster county gate (bulk_needed in enrich_jail_bookings) never
    # calls the shared fetcher a second time for Gaston's target.
    assert calls == [LANCASTER[3]]

    assert res["matched"] == 1
    assert res["hydrated"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Lancaster" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"
    assert jbk["roster_dob"] == "01/02/1980"
    # Booking date + charge were absent from the grid and hydrated per match,
    # same as the existing Gaston end-to-end test.
    assert jbk["arrest_date"] == "12/01/2026 9:00 AM"
    assert jbk["charge"] == "PLACEHOLDER CHARGE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_lancaster(monkeypatch):
    async def fake_fetch_tyler_inmate_inquiry(target):
        return [_tnw_grid_row()]

    monkeypatch.setattr(ej, "_fetch_tyler_inmate_inquiry", fake_fetch_tyler_inmate_inquiry)

    other = _lead("SC", "Lancaster", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
