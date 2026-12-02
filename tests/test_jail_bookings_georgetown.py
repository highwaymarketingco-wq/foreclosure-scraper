"""Georgetown County SC -- plain server-rendered HTML, the FULL current+historical roster
pre-embedded in one page, no JS/session/pagination (2026-12-02). A 2026-12-01 pass wrongly
flagged this as reCAPTCHA-gated/unbuildable -- corrected the same day its real shape was
re-verified live (plain curl, no curl_cffi impersonation even needed, HTTP 200, 5,001 real
"Booking date:" matches; the page's own "captcha" substrings all belong to an unrelated sitewide
shopping-cart form handler, confirmed by reading the surrounding JS). See jail_bookings.py's own
_fetch_georgetown docstring for the full story. No network in these tests -- a fake curl_cffi
session serves hand-built HTML matching the real vendor's live markup (captured 2026-12-02)."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_georgetown,
    _fetch_roster,
    _to_listing,
)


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


_PAGE_HEAD = (
    '<div class="content-block-with-sidebar"><h1>Booking and Release</h1>'
    '<div class="sheriffWrap"><form id="sheriffForm"></form>'
)
_PAGE_TAIL = "</div></div>"


def _item_html(
    name="Hernadez Ramos, Juan",
    sex="MALE",
    age="30 years old",
    dob="1996-09-18",
    booking="2026-12-02 08:03",
    release=None,
    agency="Georgetown City Police",
    charges=(("Traffic / Driving without a license - 1st offense", "232.50"),),
    mugshot="https://gcso-pub-website.s3-us-gov-west-1.amazonaws.com/gcsosc/names/"
            "e4c6be0f-7605-412a-8fcc-02a74254d277-hernandezj.png",
    meta_release="",
):
    release_line = f"Release date: {release}<br/>" if release else ""
    agency_line = f"Arresting agency: {agency}<br/>" if agency else ""
    li_html = "".join(
        f"<li>{charge}" + (f"<br/>Bond: &dollar;{bond}</li>" if bond else "</li>")
        for charge, bond in charges
    )
    return (
        f'<div class="initshow sheriffItem" data-meta-name="{name.lower()}" '
        f'data-meta-release="{meta_release}" data-meta-booking="2026-12-02">'
        f'<div class="sheriffPic"><div class="bpe_image"><img srclazy="{mugshot}"/></div>'
        f'<h2>{name}</h2></div>'
        f'<div class="sheriffText"><p class="sheriffRight">{sex}<br/>{age}<br/></p>'
        f'<p>Date of Birth: {dob}<br/>{release_line}Booking date: {booking}<br/>{agency_line}</p>'
        f"</div><ul>{li_html}</ul></div>"
    )


def _page(*items):
    return _PAGE_HEAD + "".join(items) + _PAGE_TAIL


def test_rosters_carries_a_georgetown_entry():
    entries = [r for r in ROSTERS if r[1] == "Georgetown"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "SC" and vendor == "georgetown_bookings"
    assert target == "https://www.gcsheriff.org/enforcement-division/booking-and-release/"


def test_fetches_and_parses_an_in_custody_inmate(monkeypatch):
    fake = _patch(monkeypatch, _page(_item_html()))
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert len(out) == 1
    rec = out[0]
    # _split_comma_name uppercases both parts, same as every other fetcher in this file
    assert rec["last"] == "HERNADEZ RAMOS" and rec["first"] == "JUAN"
    assert rec["sex"] == "MALE" and rec["age"] == 30
    assert rec["dob"] == "1996-09-18"
    assert rec["arrest_date"] == "2026-12-02 08:03"
    assert rec["agency"] == "Georgetown City Police"
    assert "Driving without a license" in rec["charge"]
    assert rec["total_bond_amount"] == "232.50"
    assert rec["release_status"] == "in_custody" and rec["release_date"] is None
    assert rec["book_id"] == "e4c6be0f-7605-412a-8fcc-02a74254d277"
    # a single plain GET, no pagination/session request of any kind
    assert len(fake.gets) == 1


def test_a_released_inmate_keeps_its_release_date_not_discarded(monkeypatch):
    """Unlike Horry/Johnston (current-roster-only vendors), this fetcher is historical-inclusive
    by design -- a released record must be KEPT, with release_status/release_date populated,
    not dropped."""
    item = _item_html(
        name="Plasse, Matthew Alex", age="26 years old", dob="1998-11-04",
        booking="2025-05-31 02:47", release="2025-05-31 14:46",
        agency=None, charges=(), meta_release="2025-05-31",
    )
    _patch(monkeypatch, _page(item))
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert len(out) == 1
    rec = out[0]
    assert rec["release_status"] == "released"
    assert rec["release_date"] == "2025-05-31 14:46"
    assert rec["agency"] is None
    assert rec["charge"] is None


def test_multiple_charges_join_with_semicolons_and_keep_the_rest_as_other_charges(monkeypatch):
    item = _item_html(charges=(
        ("Charge one", None), ("Charge two", "100.00"), ("Charge three", None),
    ))
    _patch(monkeypatch, _page(item))
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    rec = out[0]
    assert rec["charge"] == "Charge one; Charge two; Charge three"
    assert rec["other_charges"] == ["Charge two", "Charge three"]
    assert rec["total_bond_amount"] == "100.00"


def test_a_record_with_no_name_heading_is_skipped_not_crashed(monkeypatch):
    broken = _PAGE_HEAD + '<div class="initshow sheriffItem"></div>' + _PAGE_TAIL
    _patch(monkeypatch, broken)
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert out == []


def test_a_name_with_no_comma_is_skipped_not_crashed(monkeypatch):
    item = _item_html(name="MALFORMED NAME NO COMMA")
    _patch(monkeypatch, _page(item))
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert out == []


def test_no_sheriff_items_on_the_page_is_handled_gracefully_not_a_crash(monkeypatch):
    _patch(monkeypatch, "<html><body>nothing here</body></html>")
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert out == []


def test_a_record_with_no_mugshot_gets_no_synthesized_book_id(monkeypatch):
    html = (
        _PAGE_HEAD
        + '<div class="initshow sheriffItem" data-meta-name="doe, jane" data-meta-release="" '
          'data-meta-booking="2026-12-02"><div class="sheriffPic"><h2>Doe, Jane</h2></div>'
          '<div class="sheriffText"><p class="sheriffRight">FEMALE<br/>40 years old<br/></p>'
          "<p>Date of Birth: 1985-01-01<br/>Booking date: 2026-12-02 10:00<br/></p></div>"
          "<ul></ul></div>"
        + _PAGE_TAIL
    )
    _patch(monkeypatch, html)
    out = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert len(out) == 1
    assert out[0]["book_id"] is None
    assert out[0]["mugshot_url"] is None


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    _patch(monkeypatch, _page(_item_html()))
    out = asyncio.run(_fetch_roster(
        "SC", "Georgetown", "georgetown_bookings",
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    assert len(out) == 1 and out[0]["last"] == "HERNADEZ RAMOS"


def test_to_listing_builds_a_real_source_url(monkeypatch):
    fake = _patch(monkeypatch, _page(_item_html()))
    recs = asyncio.run(_fetch_georgetown(
        "https://www.gcsheriff.org/enforcement-division/booking-and-release/"))
    listing = _to_listing(recs[0], "SC", "Georgetown")
    assert listing.source_url == "https://www.gcsheriff.org/enforcement-division/booking-and-release/"
    assert listing.defendant == "HERNADEZ RAMOS, JUAN"
    assert listing.raw["jail_booking"]["agency"] == "Georgetown City Police"
