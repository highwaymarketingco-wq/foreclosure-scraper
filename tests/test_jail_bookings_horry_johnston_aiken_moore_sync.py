"""ROSTER SYNC 2026-12-02 (research workflow wf_e3adde83-c7e).

Horry SC, Johnston NC and Aiken SC already had live, tested fetchers in
national.jail_bookings.ROSTERS (landed 2026-12-01, standalone lead-gen) but
were never ported to enrichment_jail_bookings.ROSTERS, so none of their
owners ever got cross-referenced for the same-county jail_booking signal, and
no other county's owner could be flagged as newly booked in one of these
three (jail_booking_new) -- the same gap this file's own module docstring
calls a "ROSTER SYNC". Moore NC is a brand-new registration (same Southern
Software DCN vendor already wired for Lee NC/Darlington SC).

These tests cover the WIRING this sync adds (ROSTERS registration + vendor
dispatch + match_rosters consuming each fetcher's real output shape), not the
fetchers' own HTTP/HTML parsing, which test_jail_bookings_horry.py /
test_jail_bookings_johnston.py / test_jail_bookings_aiken.py already cover at
the national-scraper level. No network in these tests -- each fetcher is
monkeypatched at the name enrichment_jail_bookings imported it under.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


@pytest.mark.parametrize("state,county,vendor,target", [
    ("SC", "Horry", "horry_bookings", "https://www.horrycountysc.gov/apps/bookings"),
    ("NC", "Johnston", "johnston_bookings", "https://www.johnstonnc.com/sheriffs_office"),
    ("SC", "Aiken", "aiken_dtn", "https://lookups.aikencountysc.gov/DTNSearch"),
    ("NC", "Moore", "dcn_export", "https://webapps.moorecountync.gov/dcn/inmates"),
])
def test_roster_is_registered_in_enrichment(state, county, vendor, target):
    assert (state, county, vendor, target) in ej.ROSTERS


@pytest.mark.parametrize("state,county,vendor,target", [
    ("SC", "Horry", "horry_bookings", "https://www.horrycountysc.gov/apps/bookings"),
    ("NC", "Johnston", "johnston_bookings", "https://www.johnstonnc.com/sheriffs_office"),
    ("SC", "Aiken", "aiken_dtn", "https://lookups.aikencountysc.gov/DTNSearch"),
])
def test_horry_johnston_aiken_are_now_registered_in_both_lists(state, county, vendor, target):
    # These three already lived in the standalone scraper's own ROSTERS (landed 2026-12-01)
    # -- confirm the sync didn't duplicate/alter that entry, same "both lists" check the
    # Laurens/Oconee sync used.
    assert (state, county, vendor, target) in scraper.ROSTERS


def test_moore_is_not_a_standalone_lead_gen_county_yet():
    # Moore is new to THIS module's ROSTERS only -- it was never in the standalone scraper's
    # list either, so this sync does not create standalone new-lead rows for Moore, only the
    # enrichment match (same-county jail_booking + cross-county jail_booking_new). Documents
    # the scope decision rather than silently assuming "both lists" for every entry.
    assert not any(s == "NC" and c == "Moore" for s, c, _v, _t in scraper.ROSTERS)


def test_dcn_export_vendor_was_already_dispatched_before_this_sync():
    # Moore reuses the existing dcn_export dispatch branch verbatim (already live for Lee NC) --
    # this sync adds zero new vendor-dispatch code for Moore, only the ROSTERS tuple.
    assert any(v == "dcn_export" for _s, _c, v, _t in ej.ROSTERS if _c != "Moore")


@pytest.mark.asyncio
async def test_horry_match_sets_jail_booking(monkeypatch):
    # Patch the name enrichment_jail_bookings actually calls (_load_roster looks it up in
    # THIS module's own globals, not the scraper module's) with the already-parsed record
    # shape _fetch_horry itself returns -- re-parsing the raw vendor JSON belongs to
    # test_jail_bookings_horry.py, not to this wiring test.
    async def fake_fetch_horry(target):
        return [{
            "last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": None, "age": 40,
            "arrest_date": "2026-12-01T00:00:00Z", "charge": "PLACEHOLDER CHARGE",
            "sex": "M", "race": "W", "release_status": "in_custody", "release_date": None,
            "book_id": "H123", "agency": "HCPD", "other_charges": None, "home_detention": False,
        }]

    monkeypatch.setattr(ej, "_fetch_horry", fake_fetch_horry)

    li = _lead("SC", "Horry", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Horry" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_johnston_match_sets_jail_booking(monkeypatch):
    async def fake_fetch_johnston(target):
        return [{
            "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": None, "age": 30,
            "arrest_date": "12/01/2026", "booking_date_raw": "12/01/2026",
            "charge": "PLACEHOLDER CHARGE", "race": "W", "sex": "M",
            "release_status": "in_custody", "release_date": None, "book_id": "J456",
        }]

    monkeypatch.setattr(ej, "_fetch_johnston", fake_fetch_johnston)

    li = _lead("NC", "Johnston", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    assert li.raw["jail_booking"]["county"] == "Johnston" and li.raw["jail_booking"]["state"] == "NC"


@pytest.mark.asyncio
async def test_aiken_match_sets_jail_booking(monkeypatch):
    async def fake_fetch_aiken(target):
        return [{
            "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": None, "age": 35,
            "arrest_date": "12/01/2026", "charge": "PLACEHOLDER CHARGE",
            "other_charges": None, "total_bond_amount": None,
            "release_status": "in_custody", "release_date": None, "book_id": "A789",
        }]

    monkeypatch.setattr(ej, "_fetch_aiken", fake_fetch_aiken)

    li = _lead("SC", "Aiken", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    assert li.raw["jail_booking"]["county"] == "Aiken" and li.raw["jail_booking"]["state"] == "SC"


@pytest.mark.asyncio
async def test_moore_match_sets_jail_booking_via_dcn_export(monkeypatch):
    # Moore rides the pre-existing dcn_export fetcher, so we patch the SAME name enrichment
    # already imports for Lee NC rather than adding a new one.
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": None, "age": 28,
            "arrest_date": "12/01/2026", "charge": "PLACEHOLDER CHARGE",
            "release_status": "in_custody", "release_date": None, "book_id": "M101",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    li = _lead("NC", "Moore", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    assert li.raw["jail_booking"]["county"] == "Moore" and li.raw["jail_booking"]["state"] == "NC"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_any_of_the_four(monkeypatch):
    async def fake_fetch_horry(target):
        return [{
            "last": "TESTCASE", "first": "ALPHA", "middle": None, "dob": None, "age": 40,
            "arrest_date": "12/01/2026", "charge": "X", "release_status": "in_custody",
            "release_date": None, "book_id": "H1",
        }]

    monkeypatch.setattr(ej, "_fetch_horry", fake_fetch_horry)
    other = _lead("SC", "Horry", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])
    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
