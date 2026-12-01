"""Horry County SC -- bespoke React SPA + JSON REST API (2026-12-01).

Found after 4 prior rounds (8/12/13/15) concluded "no source" by checking the
now-dead sheriff.horrycounty.org domain; the real tool lives on
horrycountysc.gov behind a client-side-only API. See jail_bookings.py's
own _fetch_horry docstring for the full story. No network in these tests --
a fake curl_cffi session serves a hand-built response matching the real
vendor's live JSON shape (captured 2026-12-01)."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_horry,
    _fetch_roster,
    _to_listing,
)


class _FakeResp:
    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d


class _FakeSession:
    def __init__(self, post_data):
        self._post_data = post_data
        self.posts: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        return _FakeResp(self._post_data)


def _patch(monkeypatch, data):
    import curl_cffi.requests as ccr
    fake = _FakeSession(data)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _rec(**overrides) -> dict:
    base = {
        "id": 63679, "bookingNumber": "260700042", "bookingDate": "2026-07-25T18:10:00",
        "releaseDate": None, "gender": "MALE", "name": "ARTHUR, JASPER DEVON", "age": 36,
        "ethnicity": "UNKNOWN", "arrestingAgency": "HORRY COUNTY PD", "homeDetention": False,
        "mugshotToken": "eaeaf87f",
        "charges": [
            {"chargeNumber": "1004", "description": "16-17-0725(A) - False information",
             "bailAmount": "$250.00", "disposition": "Pending", "counts": 1,
             "warrantNumber": "2020A2610500287"},
        ],
    }
    base.update(overrides)
    return base


def test_rosters_carries_a_horry_entry():
    entries = [r for r in ROSTERS if r[1] == "Horry"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "SC" and vendor == "horry_bookings"
    assert target.startswith("https://www.horrycountysc.gov")


def test_fetches_and_parses_a_current_inmate(monkeypatch):
    fake = _patch(monkeypatch, [_rec()])
    out = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "ARTHUR" and rec["first"] == "JASPER"
    assert rec["middle"] == "DEVON"
    assert rec["age"] == 36 and rec["dob"] is None    # this vendor never publishes DOB
    assert rec["sex"] == "MALE" and rec["race"] == "UNKNOWN"
    assert rec["book_id"] == "260700042"              # real vendor id, not a synthesized hash
    assert rec["agency"] == "HORRY COUNTY PD"
    assert "False information" in rec["charge"]
    assert rec["release_status"] == "in_custody" and rec["release_date"] is None
    assert rec["home_detention"] is False
    # the real POST body shape, live-confirmed 2026-12-01 -- an empty-string date 400s
    url, body = fake.posts[0]
    assert url.endswith("/api/bookings/search")
    assert body == {"lastName": "", "options": {}}


def test_a_released_inmate_is_excluded_current_roster_scope_only(monkeypatch):
    """This fetcher's scope is the CURRENT roster (matches every other vendor in this
    module) -- a record with a releaseDate must never appear in its output, even though the
    live vendor's own API returns both current and historical rows in one response."""
    _patch(monkeypatch, [_rec(releaseDate="2026-07-27T14:30:42")])
    out = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    assert out == []


def test_multiple_charges_join_with_semicolons_and_keep_the_rest_as_other_charges(monkeypatch):
    rec = _rec(charges=[
        {"description": "Charge one"}, {"description": "Charge two"}, {"description": "Charge three"},
    ])
    _patch(monkeypatch, [rec])
    out = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    assert out[0]["charge"] == "Charge one; Charge two; Charge three"
    assert out[0]["other_charges"] == "Charge two; Charge three"


def test_a_name_with_no_comma_is_skipped_not_crashed(monkeypatch):
    _patch(monkeypatch, [_rec(name="MALFORMED NAME NO COMMA")])
    out = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    assert out == []


def test_a_non_list_response_is_handled_gracefully_not_a_crash(monkeypatch):
    _patch(monkeypatch, {"error": "something went wrong"})
    out = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    assert out == []


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    _patch(monkeypatch, [_rec()])
    out = asyncio.run(_fetch_roster("SC", "Horry", "horry_bookings",
                                    "https://www.horrycountysc.gov/apps/bookings"))
    assert len(out) == 1 and out[0]["book_id"] == "260700042"


def test_to_listing_builds_a_real_source_url_and_stable_case_number(monkeypatch):
    fake = _patch(monkeypatch, [_rec()])
    recs = asyncio.run(_fetch_horry("https://www.horrycountysc.gov/apps/bookings"))
    listing = _to_listing(recs[0], "SC", "Horry")
    assert listing.source_url == "https://www.horrycountysc.gov/apps/bookings"
    assert listing.case_number == "260700042"
    assert listing.defendant == "ARTHUR, JASPER"
    assert listing.raw["jail_booking"]["home_detention"] is False
    assert listing.raw["jail_booking"]["age"] == 36
