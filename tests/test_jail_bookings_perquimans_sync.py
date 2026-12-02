"""ROSTER SYNC 2026-12-02: NC Perquimans, a brand-new registration (found by jail
research round 2) riding the SAME Zuercher portal subdomain already wired for
Pasquotank NC in both national.jail_bookings.ROSTERS and
enrichment_jail_bookings.ROSTERS.

Perquimans has no standalone jail -- inmates are held at the joint Albemarle
District Jail in Elizabeth City, the same facility Pasquotank's existing
"pasquotank-911-nc" Zuercher entry already serves. Live-reconfirmed
2026-12-02 by fetching the real portal directly (not `_fetch_zuercher`,
which discards this field) and inspecting the raw `held_for_agency` value
on every record: "Perquimans County Sheriff's Office" IS a real
`held_for_agency` value in this portal's live data (177 total records),
alongside Pasquotank/Camden/Chowan/Gates/Currituck/Craven/Martin/Wake -- a
broader joint-coverage set than the portal's own page title names. This
means match_rosters cannot actually distinguish a Perquimans booking from
one held at the same facility for a different county -- the SAME
acceptable-imprecision tradeoff the pre-existing Pasquotank entry already
makes (no zuercher ROSTERS entry in this codebase filters by true county).
Zero new fetcher or dispatch code -- one ROSTERS tuple in each file, same
subdomain Pasquotank already uses.

These tests cover the WIRING (ROSTERS registration in both files + the
already-generic zuercher dispatch + match_rosters consuming the real
_fetch_zuercher/_split_zuercher_name dict shape), not the vendor's own
HTTP/JSON parsing, which Pasquotank's live use already exercises. No network
in these tests -- the fetcher is monkeypatched at the name
enrichment_jail_bookings imported it under, same convention as the other
ROSTER SYNC test files.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

PASQUOTANK_SUBDOMAIN = "pasquotank-911-nc"
PERQUIMANS = ("NC", "Perquimans", "zuercher", PASQUOTANK_SUBDOMAIN)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_perquimans_is_registered_in_enrichment():
    assert PERQUIMANS in ej.ROSTERS


def test_perquimans_is_also_registered_in_national_scraper():
    assert PERQUIMANS in scraper.ROSTERS


def test_perquimans_shares_the_exact_pasquotank_subdomain_not_a_different_guess():
    zuercher_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "zuercher"}
    assert zuercher_entries[("NC", "Pasquotank")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Perquimans")] == PASQUOTANK_SUBDOMAIN


def test_zuercher_vendor_was_already_dispatched_before_this_sync():
    assert any(v == "zuercher" and c != "Perquimans" for _s, c, v, _t in ej.ROSTERS)
    assert any(v == "zuercher" and c != "Perquimans" for _s, c, v, _t in scraper.ROSTERS)


def _zuercher_rec(**overrides):
    # This is _fetch_zuercher's OWN already-parsed return shape (last/first/middle/dob/
    # arrest_date/charge), not the raw vendor JSON -- _fetch_zuercher does the
    # "Last, First Middle" split and discards held_for_agency itself, same for every
    # existing zuercher county; match_rosters never sees the raw portal record.
    rec = {"last": "TESTCASE", "first": "ALPHA", "middle": "BETA", "dob": "01/02/1990",
           "arrest_date": "12/01/2026", "charge": "PLACEHOLDER CHARGE"}
    rec.update(overrides)
    return rec


@pytest.mark.asyncio
async def test_perquimans_match_sets_jail_booking_via_shared_pasquotank_portal(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_zuercher(subdomain):
        calls.append(subdomain)
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    li = _lead("NC", "Perquimans", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [PASQUOTANK_SUBDOMAIN]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Perquimans" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_perquimans(monkeypatch):
    async def fake_fetch_zuercher(subdomain):
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    other = _lead("NC", "Perquimans", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
