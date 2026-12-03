"""Beaufort County SC -- bespoke county-built DataTables app, its ENTIRE dataset embedded
server-side as JSON in one inline <script> tag (`window.beaufortMugshotsData = [...]`), no
AJAX call needed (2026-12-02). Found by a dedicated jail research pass after confirming no
existing ROSTERS entry reaches this county under any guise (the one plausible angle, Jasper
SC's joint-tenancy ArcGIS portal, was checked and ruled out directly). See
_fetch_beaufort_mugshots' own docstring in jail_bookings.py for the full field shape and live
UA-sniff/robots.txt evidence.

Fixture records below are reproductions of REAL live records captured 2026-12-02 (independently
re-verified, not just trusted from the research report): PEDRO ADAME - CARBAJAL from the
`current-name` feed, and ANDREW MICHAEL AHLERS from the `released-15d` feed -- same field
values, same multi-agency/multi-charge shape. No network in these tests -- a fake curl_cffi
session serves this captured JSON embedded in hand-built HTML.
"""
from __future__ import annotations

import asyncio
import json

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_beaufort_mugshots,
    _fetch_roster,
    _to_listing,
)

TARGET = "https://apps.beaufortcountysc.gov/inmate-inquiry/"


class _FakeResp:
    def __init__(self, text):
        self.text = text


class _FakeSession:
    def __init__(self, html):
        self._html = html
        self.gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, timeout=None):
        self.gets.append(url)
        return _FakeResp(self._html)


def _patch(monkeypatch, html):
    import curl_cffi.requests as ccr
    fake = _FakeSession(html)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _page(records):
    """Wrap a list of record dicts in the real vendor's own inline-<script> shape."""
    return (
        "<html><body><table id='mugshotsTable'></table>"
        "<script>\nwindow.beaufortMugshotsData = "
        + json.dumps(records)
        + ";\n</script></body></html>"
    )


# Real live record, captured 2026-12-02 from ?source=current-name (in custody).
_ADAME_RECORD = {
    "lastName": "ADAME - CARBAJAL", "firstName": "PEDRO", "middleName": "", "suffix": "",
    "dateOfBirth": "06/21/90", "race": "L", "sex": "M",
    "bookingDate": "12/01/26", "bookingTime": "17:45",
    "releaseDate": "Confined", "releaseTime": "0",
    "street": "1464 COLEMAN LOOP", "cityStateZip": "Hardeeville, SC 29927",
    "raceGender": "H-White/Latin, Hispanic / Male",
    "height": "5'09\"", "weight": "180",
    "bookingNumber": "62640", "inmateNumber": "439401",
    "imageUrl": "https://s3.us-east-1.wasabisys.com/mugshots/images/01/439401/26120117565700.jpeg",
    "savinUrl": "https://www.vinelink.com/vinelink/servlet/SubjectSearch?siteID=41000&agency=10&offenderID=439401",
    "arrests": [{
        "agency": "South Carolina Highway Patrol", "officer": "HERNADEZ , C",
        "charges": [{"statute": "ICE", "warrant": "", "offense": "ICE Hold",
                     "bond": "0.00", "court": ""}],
    }],
    "sources": ["current-name"],
}

# Real live record, captured 2026-12-02 from ?source=released-15d: 2 arrests (Bluffton PD +
# Beaufort County Sheriff's Ofc), the Sheriff's Ofc arrest carrying 2 charges -- the exact
# sample the research report's own narrative describes.
_AHLERS_RECORD = {
    "lastName": "AHLERS", "firstName": "ANDREW", "middleName": "MICHAEL", "suffix": "",
    "dateOfBirth": "01/14/78", "race": "W", "sex": "M",
    "bookingDate": "11/19/26", "bookingTime": "13:42",
    "releaseDate": "11/23/26", "releaseTime": "15:44",
    "street": "70 STINGRAY DR", "cityStateZip": "Hilton Head Isl, SC 29926",
    "raceGender": "N-White, Non-Hisp / Male",
    "height": "6'01\"", "weight": "260",
    "bookingNumber": "62475", "inmateNumber": "13410",
    "imageUrl": "https://s3.us-east-1.wasabisys.com/mugshots/images/10/13410/26111913573000.jpeg",
    "savinUrl": "https://www.vinelink.com/vinelink/servlet/SubjectSearch?siteID=41000&agency=10&offenderID=13410",
    "arrests": [
        {
            "agency": "Bluffton PD", "officer": "Young, A",
            "charges": [{
                "statute": "56-01-1100", "warrant": "20260271103498",
                "offense": "HABITUAL TRAFFIC OFFENDERS; DUS AS PER HABITUAL TRAFFIC OFFENDER STATUS",
                "bond": "0.00", "court": "General Sessions Court",
            }],
        },
        {
            "agency": "Beaufort County Sheriff's Ofc", "officer": "Prusinowski,Jas",
            "charges": [
                {"statute": "16-25-0020(D)", "warrant": "2026A0710300052",
                 "offense": "DOMESTIC VIOLENCE 3RD DEGREE", "bond": "0.00",
                 "court": "General Sessions Court"},
                {"statute": "16-11-0510(A)", "warrant": "2026A071030071",
                 "offense": "MALICIOUS INJURY TO ANIMALS", "bond": "250.00",
                 "court": "Beaufort County Magistrate"},
            ],
        },
    ],
    "sources": ["current-name"],
}


def test_rosters_carries_a_beaufort_entry():
    entries = [r for r in ROSTERS if r[1] == "Beaufort"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "SC" and vendor == "beaufort_mugshots"
    assert target == TARGET


def test_fetches_and_parses_an_in_custody_inmate(monkeypatch):
    fake = _patch(monkeypatch, _page([_ADAME_RECORD]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert len(out) == 1
    rec = out[0]
    # Vendor already splits last/first/middle -- no comma/space name-parsing needed here.
    assert rec["last"] == "ADAME - CARBAJAL" and rec["first"] == "PEDRO"
    assert rec["middle"] is None  # blank middleName -> None, not ""
    assert rec["dob"] == "06/21/90"  # kept raw, same convention as every other vendor
    assert rec["race"] == "L" and rec["sex"] == "M"
    assert rec["height"] == "5'09\"" and rec["weight"] == "180"
    # bookingDate/bookingTime combined into a string _parse_date already recognizes
    assert rec["arrest_date"] == "12/01/2026 17:45"
    assert rec["charge"] == "ICE Hold"
    assert rec["other_charges"] is None
    assert rec["agency"] == "South Carolina Highway Patrol"
    assert rec["total_bond_amount"] == 0.0
    assert rec["home_address"] == "1464 COLEMAN LOOP, Hardeeville, SC 29927"
    assert rec["release_status"] == "in_custody" and rec["release_date"] is None
    assert rec["mugshot_url"] == (
        "https://s3.us-east-1.wasabisys.com/mugshots/images/01/439401/26120117565700.jpeg")
    assert rec["book_id"] == "62640"  # bookingNumber preferred over inmateNumber
    # exactly one GET -- the whole roster is pre-embedded, no pagination/session request
    assert len(fake.gets) == 1
    assert fake.gets[0] == TARGET + "?source=current-name"


def test_the_literal_confined_marker_means_in_custody_not_a_real_release_date(monkeypatch):
    """This vendor's own "still held" marker is releaseDate="Confined"/releaseTime="0" -- must
    never be read as a real release event."""
    _patch(monkeypatch, _page([_ADAME_RECORD]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert out[0]["release_status"] == "in_custody"
    assert out[0]["release_date"] is None


def test_a_released_inmate_with_two_agencies_and_multiple_charges(monkeypatch):
    _patch(monkeypatch, _page([_AHLERS_RECORD]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "AHLERS" and rec["first"] == "ANDREW" and rec["middle"] == "MICHAEL"
    assert rec["release_status"] == "released"
    assert rec["release_date"] == "11/23/2026 15:44"
    # First arrest's agency wins (same single-agency-field convention every other vendor uses).
    assert rec["agency"] == "Bluffton PD"
    # All 3 charges across both arrests flatten into one "; "-joined charge string.
    assert rec["charge"] == (
        "HABITUAL TRAFFIC OFFENDERS; DUS AS PER HABITUAL TRAFFIC OFFENDER STATUS; "
        "DOMESTIC VIOLENCE 3RD DEGREE; MALICIOUS INJURY TO ANIMALS"
    )
    assert len(rec["other_charges"]) == 2
    assert rec["other_charges"][0]["offense"] == "DOMESTIC VIOLENCE 3RD DEGREE"
    assert rec["other_charges"][0]["agency"] == "Beaufort County Sheriff's Ofc"
    assert rec["other_charges"][1]["bond"] == "250.00"
    # Bond sums across every charge in every arrest: 0.00 + 0.00 + 250.00.
    assert rec["total_bond_amount"] == 250.0


def test_a_record_missing_a_first_or_last_name_is_skipped_not_crashed(monkeypatch):
    broken = dict(_ADAME_RECORD)
    broken["firstName"] = ""
    _patch(monkeypatch, _page([broken, _AHLERS_RECORD]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert len(out) == 1
    assert out[0]["last"] == "AHLERS"


def test_a_charge_with_no_offense_text_is_dropped_not_kept_as_an_empty_string(monkeypatch):
    rec = dict(_ADAME_RECORD)
    rec["arrests"] = [{"agency": "Test Agency", "officer": "X",
                        "charges": [{"statute": "", "warrant": "", "offense": "",
                                     "bond": "", "court": ""}]}]
    _patch(monkeypatch, _page([rec]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert out[0]["charge"] == ""
    assert out[0]["other_charges"] is None
    assert out[0]["total_bond_amount"] is None  # no bond actually parsed -> None, not 0.0
    assert out[0]["agency"] is None


def test_no_embedded_data_script_is_handled_gracefully_not_a_crash(monkeypatch):
    _patch(monkeypatch, "<html><body>nothing here, vendor page changed</body></html>")
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert out == []


def test_malformed_embedded_json_is_handled_gracefully_not_a_crash(monkeypatch):
    broken_page = ("<html><body><script>\nwindow.beaufortMugshotsData = "
                   "[{\"lastName\": \"BROKEN\", ];\n</script></body></html>")
    _patch(monkeypatch, broken_page)
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert out == []


def test_a_non_dict_record_in_the_array_is_skipped_not_crashed(monkeypatch):
    _patch(monkeypatch, _page([_ADAME_RECORD, "not a record", None, 42]))
    out = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    assert len(out) == 1
    assert out[0]["last"] == "ADAME - CARBAJAL"


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    _patch(monkeypatch, _page([_ADAME_RECORD]))
    out = asyncio.run(_fetch_roster("SC", "Beaufort", "beaufort_mugshots", TARGET))
    assert len(out) == 1 and out[0]["last"] == "ADAME - CARBAJAL"


def test_to_listing_builds_a_real_source_url_and_carries_the_rich_fields(monkeypatch):
    _patch(monkeypatch, _page([_ADAME_RECORD]))
    recs = asyncio.run(_fetch_beaufort_mugshots(TARGET))
    listing = _to_listing(recs[0], "SC", "Beaufort")
    assert listing.source_url == (
        "https://www.beaufortcountysc.gov/detention-center/inmate-inquiry-system.html")
    assert listing.defendant == "ADAME - CARBAJAL, PEDRO"
    assert listing.case_number == "62640"
    assert listing.sale_date is not None  # arrest_date parsed cleanly by _parse_date
    jbk = listing.raw["jail_booking"]
    assert jbk["mugshot"] == (
        "https://s3.us-east-1.wasabisys.com/mugshots/images/01/439401/26120117565700.jpeg")
    assert jbk["home_address"] == "1464 COLEMAN LOOP, Hardeeville, SC 29927"
    assert jbk["book_id"] == "62640"
