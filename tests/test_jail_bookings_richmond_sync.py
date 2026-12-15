"""Richmond County NC -- jail research round, batch incl. Richmond/Saluda/Jackson/Chester
(2026-12-15). Same Southern Software DCN product as Lee NC -- a true zero-new-code reuse
of the EXISTING dcn_export fetcher, confirmed by running the UNMODIFIED function live
against this tenant's real URL (http://webapp01.richmondnc.com/dcn/inmates): HTTP 200, a
genuine .xlsx export ("ConfinedInmates-2026-12-15.xlsx", PK-magic-byte confirmed), 160/160
in-custody records parsed correctly, e.g. AGUILAR, EDUARDO SANCHEZ (26/O/M), admitted
12/03/2026, "STAT RAPE OF CHILD BY ADULT X2". This tenant's export has only 10 columns
(A-J, no "Arresting Agency" column Darlington's 11-column export has) -- handled with zero
code changes since _xlsx_rows() maps columns by HEADER TEXT via _DCN_HEADER_MAP, not
position, so every row here comes back with docket_number=None (this tenant's charge text
style doesn't embed one -- a known per-tenant variation _fetch_dcn_export's own docstring
already documents), which is safe because arrest_date is populated on 100% of rows for
_booking_identity's hash fallback.

Unlike the Chowan/Camden/Gates/Tyrrell Zuercher registrations (also zero-new-code reuses),
Richmond is registered in BOTH scraper.ROSTERS and enrichment_jail_bookings.ROSTERS, same
as every other dual registration this session -- see test_jail_bookings_horry_johnston_
aiken_moore_sync.py for a case (Moore NC) where a dcn_export reuse went into enrichment's
list ONLY, a different, narrower scope decision from a prior round, not the shape of this
one.

These tests cover the WIRING (ROSTERS registration in both lists + the already-existing
dcn_export dispatch + the _to_listing source_url branch + match_rosters consuming the
real output shape) -- not _fetch_dcn_export's or _xlsx_rows()'s own HTTP/XLSX parsing,
which this file's registration comment and the live verification above already cover; no
dedicated Lee NC test file exists to extend, so this file stands alone for the vendor's
wiring-level coverage. No network in these tests -- the fetcher is monkeypatched at the
name enrichment_jail_bookings imported it under, same convention as every sibling vendor
test file.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper

RICHMOND_TARGET = "http://webapp01.richmondnc.com/dcn/inmates"
RICHMOND = ("NC", "Richmond", "dcn_export", RICHMOND_TARGET)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_richmond_is_registered_in_national_scraper():
    assert RICHMOND in scraper.ROSTERS


def test_richmond_is_also_registered_in_enrichment():
    assert RICHMOND in ej.ROSTERS


def test_dcn_export_vendor_was_already_dispatched_before_this_registration():
    # Richmond reuses the existing dcn_export dispatch branch verbatim (already live for
    # Lee NC) -- this round adds zero new vendor-dispatch code, only the ROSTERS tuples.
    assert any(v == "dcn_export" for _s, c, v, _t in scraper.ROSTERS if c != "Richmond")
    assert any(v == "dcn_export" for _s, c, v, _t in ej.ROSTERS if c != "Richmond")


def test_richmond_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield /
    # Newberry / Caldwell comments warn about: a county wired into ROSTERS but never given
    # a _to_listing source_url branch silently lands every booking with source_url="".
    rec = {"last": "X", "first": "Y", "middle": None, "arrest_date": None, "charge": "",
           "docket_number": None, "booking_agency": None, "release_status": "in_custody"}
    listing = scraper._to_listing(rec, "NC", "Richmond")
    assert listing.source_url == RICHMOND_TARGET


# ---------------------------------------------------------------------------
# End-to-end enrichment match (mocked fetcher, real _fetch_dcn_export output shape)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_richmond_match_sets_jail_booking_via_dcn_export(monkeypatch):
    # Richmond rides the pre-existing dcn_export fetcher, so we patch the SAME name
    # enrichment already imports for Lee NC rather than adding a new one. Shape matches
    # the real live-verified output of _fetch_dcn_export against Richmond's own tenant.
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "AGUILAR", "first": "EDUARDO", "middle": "SANCHEZ",
            "age": "26", "race": "O", "sex": "M", "arrest_date": "12/03/2026",
            "charge": "STAT RAPE OF CHILD BY ADULT X2", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    li = _lead("NC", "Richmond", "AGUILAR EDUARDO")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Richmond" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "EDUARDO AGUILAR"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_richmond(monkeypatch):
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "AGUILAR", "first": "EDUARDO", "middle": "SANCHEZ",
            "age": "26", "race": "O", "sex": "M", "arrest_date": "12/03/2026",
            "charge": "STAT RAPE OF CHILD BY ADULT X2", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    other = _lead("NC", "Richmond", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw


@pytest.mark.asyncio
async def test_richmond_booking_with_no_docket_number_still_matches(monkeypatch):
    # Live-verified real-world shape: 0/160 Richmond records carried a docket_number
    # (this tenant's charge text style doesn't embed one) -- confirm that a record missing
    # it entirely still matches cleanly via the name+arrest_date fallback identity, same as
    # any other docket-less DCN-vendor row.
    async def fake_fetch_dcn_export(target):
        return [{
            "last": "YORK", "first": "XAVIER", "middle": "MALIK",
            "age": "28", "race": "B", "sex": "M", "arrest_date": "12/14/2026",
            "charge": "RESISTING PUBLIC OFFICER", "docket_number": None,
            "booking_agency": None, "release_status": "in_custody",
        }]

    monkeypatch.setattr(ej, "_fetch_dcn_export", fake_fetch_dcn_export)

    li = _lead("NC", "Richmond", "YORK XAVIER")
    res = await ej.enrich_jail_bookings([li])

    assert res["matched"] == 1
    assert li.raw["jail_booking"]["matched_name"] == "XAVIER YORK"
