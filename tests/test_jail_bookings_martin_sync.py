"""ROSTER SYNC 2026-12-03: NC Martin, a registration flagged by a research pass on the
shared "pasquotank-911-nc" Zuercher jail portal (already wired for Pasquotank/Perquimans/
Craven NC in both national.jail_bookings.ROSTERS and enrichment_jail_bookings.ROSTERS).

The same research pass also flagged a second value, "Wak - Wake County Sheriff", on the
same portal -- that one was independently re-verified and REJECTED, not registered (see
this file's own module docstring note below and the ROSTERS comments at the Martin entry
in both files). Wake's one-and-only record's primary hold is a federal ICE/INS detainer,
with Wake only a secondary/ancillary entry ("State for Wak - Wake County Sheriff"); the
label itself carries an odd truncated-code prefix unlike the clean "Martin County" string
or the six genuine "... County Sheriff's Office" neighbors. Since _fetch_zuercher discards
held_for_agency and match_rosters matches name-only against the full ~177-name roster
(overwhelmingly Pasquotank/Chowan/Perquimans/Camden locals), a Wake ROSTERS entry would be
a false-positive generator against NC's 2nd-most-populous county's property-owner names --
not the same acceptable-imprecision tradeoff the small rural neighbor counties make. No
("NC", "Wake", "zuercher", "pasquotank-911-nc") tuple exists in this codebase, and these
tests do not add one -- Wake's REAL jail source is a pre-existing, separate, different-
vendor entry in enrichment_jail_bookings.ROSTERS (p2c_centralsquare, Wake's own detention
system), confirming point-for-point that Wake has no business routing through this small
NE-NC regional portal.

Martin, by contrast, is real: live-reconfirmed by fetching the real portal directly (not
via _fetch_zuercher, which discards this field) and inspecting the raw held_for_agency
value on every record -- the exact string is a clean "Martin County" (no prefix, unlike
Craven's "CRA Craven County"), with 5 current records at verification time, every one a
genuine NC state hold/charge as the PRIMARY (not secondary/ancillary) reason, e.g. "Pre
Release Hold for Martin County", "State for Martin County", trafficking/larceny charges,
sentencing entries. Same acceptable-imprecision tradeoff the pre-existing Pasquotank/
Perquimans/Craven entries already make (no zuercher ROSTERS entry in this codebase filters
by true county). Zero new fetcher or dispatch code -- one ROSTERS tuple in each file, same
subdomain Pasquotank/Craven already use.

These tests cover the WIRING (ROSTERS registration in both files + the already-generic
zuercher dispatch + match_rosters consuming the real _fetch_zuercher/_split_zuercher_name
dict shape), not the vendor's own HTTP/JSON parsing, which Pasquotank's live use already
exercises. No network in these tests -- the fetcher is monkeypatched at the name
enrichment_jail_bookings imported it under, same convention as the other ROSTER SYNC test
files (see test_jail_bookings_craven_sync.py).
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

PASQUOTANK_SUBDOMAIN = "pasquotank-911-nc"
MARTIN = ("NC", "Martin", "zuercher", PASQUOTANK_SUBDOMAIN)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


def test_martin_is_registered_in_enrichment():
    assert MARTIN in ej.ROSTERS


def test_martin_is_also_registered_in_national_scraper():
    assert MARTIN in scraper.ROSTERS


def test_martin_shares_the_exact_pasquotank_subdomain_not_a_different_guess():
    zuercher_entries = {(s, c): t for s, c, v, t in ej.ROSTERS if v == "zuercher"}
    assert zuercher_entries[("NC", "Pasquotank")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Craven")] == PASQUOTANK_SUBDOMAIN
    assert zuercher_entries[("NC", "Martin")] == PASQUOTANK_SUBDOMAIN


def test_wake_was_rejected_and_has_no_pasquotank_zuercher_entry():
    # The same research pass that found Martin also flagged "Wak - Wake County Sheriff" on
    # this portal. It was independently re-verified and rejected as noise (a federal ICE
    # detainer with Wake only secondary, on a single record, ever) -- confirm neither
    # ROSTERS list grew a ("NC", "Wake", "zuercher", "pasquotank-911-nc") entry alongside
    # Martin's. enrichment_jail_bookings.ROSTERS already carries a SEPARATE, legitimate,
    # different-vendor Wake entry (its own real jail system, p2c_centralsquare) -- that one
    # is untouched and expected; this test only guards against the specific bogus tuple a
    # careless accept of the research's raw finding would have added.
    wake_zuercher = ("NC", "Wake", "zuercher", PASQUOTANK_SUBDOMAIN)
    assert wake_zuercher not in ej.ROSTERS
    assert wake_zuercher not in scraper.ROSTERS


def test_zuercher_vendor_was_already_dispatched_before_this_sync():
    assert any(v == "zuercher" and c != "Martin" for _s, c, v, _t in ej.ROSTERS)
    assert any(v == "zuercher" and c != "Martin" for _s, c, v, _t in scraper.ROSTERS)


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
async def test_martin_match_sets_jail_booking_via_shared_pasquotank_portal(monkeypatch):
    calls: list[str] = []

    async def fake_fetch_zuercher(subdomain):
        calls.append(subdomain)
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    li = _lead("NC", "Martin", "TESTCASE ALPHA")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [PASQUOTANK_SUBDOMAIN]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Martin" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ALPHA TESTCASE"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_martin(monkeypatch):
    async def fake_fetch_zuercher(subdomain):
        return [_zuercher_rec()]

    monkeypatch.setattr(ej, "_fetch_zuercher", fake_fetch_zuercher)

    other = _lead("NC", "Martin", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
