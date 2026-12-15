"""Halifax County NC -- jail research round, batch incl. McCormick/Alleghany/Halifax/Hampton
(2026-12-15). ANOTHER zero-new-code reuse of the existing dcn_export fetcher (same product
already wired for Lee NC and, this same night, Richmond NC) -- found via the Sheriff's own
site's own embedded iframe (hcso-detention-center-inmate-search.html, whose iframe src is
inmates.halifaxncsheriff.com/dcn/), not a guess. Confirmed by running the UNMODIFIED
_fetch_dcn_export live against the real tenant (https://inmates.halifaxncsheriff.com/dcn/
Inmates): HTTP 200, 170/170 in-custody records parsed correctly, e.g. ALSTON, ANDREW QUMALO
(36/B/M), admitted 12/08/2026, "PROBATION VIOLATION". Same per-tenant docket_number=None
variation already seen with Richmond (0/170 here too, out of 170) -- safe for the same reason,
arrest_date is populated on 170/170 rows for _booking_identity's hash fallback.

Registered in both scraper.ROSTERS and enrichment_jail_bookings.ROSTERS, same as Richmond and
every other dual registration this session (see test_jail_bookings_richmond_sync.py's own
docstring for the contrasting Moore NC precedent, an enrichment-only registration from an
earlier round -- not repeated here either).

These tests cover the WIRING (ROSTERS registration in both lists + the already-existing
dcn_export dispatch + the _to_listing source_url branch + match_rosters consuming the real
output shape) -- not _fetch_dcn_export's or _xlsx_rows()'s own HTTP/XLSX parsing, which this
file's registration comment and the live verification above already cover. No network in
these tests -- the fetcher is monkeypatched at the name enrichment_jail_bookings imported it
under, same convention as every sibling vendor test file.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

HALIFAX_TARGET = "https://inmates.halifaxncsheriff.com/dcn/Inmates"
HALIFAX = ("NC", "Halifax", "dcn_export", HALIFAX_TARGET)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_halifax_is_registered_in_national_scraper():
    assert HALIFAX in scraper.ROSTERS


def test_halifax_is_also_registered_in_enrichment():
    assert HALIFAX in ej.ROSTERS


def test_dcn_export_vendor_was_already_dispatched_before_this_registration():
    # Halifax reuses the existing dcn_export dispatch branch verbatim (already live for Lee NC
    # and Richmond NC) -- this round adds zero new vendor-dispatch code, only the ROSTERS
    # tuples.
    assert any(v == "dcn_export" for _s, c, v, _t in scraper.ROSTERS if c != "Halifax")
    assert any(v == "dcn_export" for _s, c, v, _t in ej.ROSTERS if c != "Halifax")


def test_halifax_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield /
    # Newberry / Caldwell / Richmond comments warn about: a county wired into ROSTERS but
    # never given a _to_listing source_url branch silently lands every booking with
    # source_url="".
    rec = {"last": "X", "first": "Y", "middle": None, "arrest_date": None, "charge": "",
           "docket_number": None, "booking_agency": None, "release_status": "in_custody"}
    listing = scraper._to_listing(rec, "NC", "Halifax")
    assert listing.source_url == HALIFAX_TARGET


# ---------------------------------------------------------------------------
# End-to-end enrichment match (mocked fetcher, real _fetch_dcn_export output shape)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_halifax_match_sets_jail_booking_via_dcn_export(monkeypatch):
    # Halifax rides the pre-existing dcn_export fetcher, so we patch the SAME name enrichment
    # already imports for Lee/Richmond rather than adding a new one. Shape matches the real
    # live-verified output of _fetch_dcn_export against Halifax's own tenant.
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "ALSTON", "first": "ANDREW", "middle": "QUMALO",
            "age": "36", "race": "B", "sex": "M", "arrest_date": "12/08/2026",
            "charge": "PROBATION VIOLATION", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    li = _lead("NC", "Halifax", "ALSTON ANDREW")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Halifax" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "ANDREW ALSTON"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_halifax(monkeypatch):
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "ALSTON", "first": "ANDREW", "middle": "QUMALO",
            "age": "36", "race": "B", "sex": "M", "arrest_date": "12/08/2026",
            "charge": "PROBATION VIOLATION", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    other = _lead("NC", "Halifax", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


@pytest.mark.asyncio
async def test_halifax_booking_with_no_docket_number_still_matches(monkeypatch):
    # Live-verified real-world shape: 0/170 Halifax records carried a docket_number (same
    # per-tenant variation as Richmond) -- confirm a record missing it entirely still matches
    # cleanly via the name+arrest_date fallback identity.
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "WOOLFOLK", "first": "SANJAY", "middle": None,
            "age": "19", "race": "B", "sex": "M", "arrest_date": "10/19/2025",
            "charge": "MURDER", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    li = _lead("NC", "Halifax", "WOOLFOLK SANJAY")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    assert li.raw["jail_booking"]["matched_name"] == "SANJAY WOOLFOLK"
