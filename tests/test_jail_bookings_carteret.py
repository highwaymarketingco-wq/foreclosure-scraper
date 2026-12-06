"""Carteret County NC -- DevExpress ASPxGridView, server-side GET pagination (no WebForms
postback needed), per-inmate detail page with a full charge list (2026-12-01). Unblocked by
explicit user authorization to click through the county site's "I Agree" disclaimer -- the real
tool (inmateinfo.carteretcountync.gov) needs no disclaimer acknowledgment of its own, it's a
separate subdomain the disclaimer page merely links to. No network -- a fake curl_cffi session
serves hand-built HTML matching the real vendor's live markup (captured 2026-12-01), including
the real multi-page (150 inmates, 100/page) and multi-charge (up to 7 on one person) shapes."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_carteret,
    _fetch_roster,
    _to_listing,
)


class _FakeResp:
    def __init__(self, text):
        self.text = text


class _FakeSession:
    def __init__(self, pages_by_url, detail_by_key):
        self._pages = pages_by_url
        self._detail = detail_by_key
        self.gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, timeout=None):
        self.gets.append(url)
        if "inmate-details" in url:
            key = url.split("?", 1)[-1]
            return _FakeResp(self._detail.get(key, ""))
        page = "1" if "gvInmates-page" not in url else url.rsplit("=", 1)[-1]
        return _FakeResp(self._pages.get(page, _list_page()))


def _patch(monkeypatch, pages_by_url, detail_by_key):
    import curl_cffi.requests as ccr
    fake = _FakeSession(pages_by_url, detail_by_key)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _row_html(id_, bid, name, age, race, sex, admit_date):
    return (
        f"<a href='/inmate-details?id={id_}&bid={bid}'>\r\n\t\t\t\t\t{name}\r\n\t\t\t\t</a>\r\n"
        f"\t\t\t</td><td class=\"dxgv dx-ar\">{age}</td><td class=\"dxgv\">{race}</td>"
        f"<td class=\"dxgv\">{sex}</td><td class=\"dxgv\">{admit_date}</td>"
    )


def _list_page(*rows_html):
    return "<table id=\"gvInmates\">" + "".join(rows_html) + "</table>"


def _charge_row(charge, offense_date, court_type, court_date, bond, bond_type, agency):
    return (
        f"<a href='/inmates?s=true&c=XYZ'>\r\n\t\t\t{charge}\r\n\t\t</a>\r\n\t\t</td>"
        f"<td class=\"dxgv\" style=\"x\">{offense_date}</td>"
        f"<td class=\"dxgv\" style=\"x\">{court_type}</td>"
        f"<td class=\"dxgv\" style=\"x\">{court_date}</td>"
        f"<td class=\"dxgv dx-ar\" style=\"x\">{bond}</td>"
        f"<td class=\"dxgv\" style=\"x\">{bond_type}</td>"
        f"<td class=\"dxgv\" style=\"x\">{agency}</td>"
    )


def _detail_page(name_id, race, sex, admit_date, admit_time, agency, *charge_rows):
    return (
        "<table id=\"dvDetail\">"
        f"<tr><td style=\"font-weight:bold;\">Name ID</td><td style=\"x\">{name_id}</td></tr>"
        f"<tr><td style=\"font-weight:bold;\">Race</td><td style=\"x\">{race}</td></tr>"
        f"<tr><td style=\"font-weight:bold;\">Sex</td><td style=\"x\">{sex}</td></tr>"
        f"<tr><td style=\"font-weight:bold;\">Admit Date</td><td style=\"x\">{admit_date}</td></tr>"
        f"<tr><td style=\"font-weight:bold;\">Admit Time</td><td style=\"x\">{admit_time}</td></tr>"
        f"<tr><td style=\"font-weight:bold;\">Confining Agency</td><td style=\"x\">{agency}</td></tr>"
        "</table><table id=\"ChargeGrid\">" + "".join(charge_rows) + "</table>"
    )


def test_rosters_carries_a_carteret_entry():
    entries = [r for r in ROSTERS if r[1] == "Carteret"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "NC" and vendor == "carteret_dxgrid"
    assert target == "https://inmateinfo.carteretcountync.gov"


def test_fetches_and_hydrates_a_current_inmate_with_one_charge(monkeypatch):
    pages = {"1": _list_page(_row_html(
        "FO0OeYg4H8c%253d", "5AHCrTIu7jwayEnR3B2%252bhQ%253d%253d",
        "RANKIN, DENNIS ALLEN", "48", "W", "M", "9/21/2026"))}
    detail = {"id=FO0OeYg4H8c%253d&bid=5AHCrTIu7jwayEnR3B2%252bhQ%253d%253d": _detail_page(
        "61723", "W", "M", "09-21-2026", "4:12 PM", "Carteret",
        _charge_row("LITTERING NOT GREATER THAN 10 LBS", "09-21-2026", "District",
                    "01-13-2027", "$2,500.00", "Secured Bond", "MOREHEAD CITY - NC0160200"),
    )}
    fake = _patch(monkeypatch, pages, detail)
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "RANKIN" and rec["first"] == "DENNIS"
    assert rec["middle"] == "ALLEN"
    assert rec["age"] == 48 and rec["race"] == "W" and rec["sex"] == "M"
    assert rec["arrest_date"] == "9/21/2026"
    assert rec["charge"] == "LITTERING NOT GREATER THAN 10 LBS"
    assert rec["other_charges"][0]["arresting_agency"] == "MOREHEAD CITY - NC0160200"
    assert rec["total_bond_amount"] == "$2,500.00"
    assert rec["agency"] == "Carteret"
    assert rec["book_id"] == "61723"
    assert rec["release_status"] == "in_custody"
    # only page "1" was seeded with rows; page 2 falls back to an empty grid, which is what
    # stops the walk -- so page 2 is genuinely fetched (and found empty), not skipped
    assert len(fake.gets) == 3  # list page 1 + 1 detail page + list page 2 (empty, stops here)


def test_a_person_with_multiple_charges_joins_them_and_takes_the_first_bond(monkeypatch):
    pages = {"1": _list_page(_row_html(
        "IfO64nZOFHY%253d", "Rtb7lIE9%252fhVLfZRD59aqHw%253d%253d",
        "GARNER, DEVAN ALLEN", "", "W", "M", "7/1/2026"))}
    detail = {"id=IfO64nZOFHY%253d&bid=Rtb7lIE9%252fhVLfZRD59aqHw%253d%253d": _detail_page(
        "61724", "W", "M", "07-01-2026", "2:57 PM", "Carteret",
        _charge_row("LITTERING NOT GREATER THAN 10 LBS", "07-01-2026", "District",
                    "01-13-2027", "$2,500.00", "Secured Bond", "MOREHEAD CITY - NC0160200"),
        _charge_row("MISDEMEANOR LARCENY", "07-01-2026", "District", "01-13-2027",
                    "", "Incl In Other", "MOREHEAD CITY - NC0160200"),
        _charge_row("PWIMSD SCH ll CS", "07-07-2026", "District", "12-09-2026",
                    "$40,000.00", "Secured Bond", "CARTERET - NC0160000"),
    )}
    _patch(monkeypatch, pages, detail)
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert len(out) == 1
    rec = out[0]
    assert rec["age"] is None  # blank age cell on the list row -- a real, not-yet-entered value
    assert rec["charge"] == (
        "LITTERING NOT GREATER THAN 10 LBS; MISDEMEANOR LARCENY; PWIMSD SCH ll CS")
    assert len(rec["other_charges"]) == 3
    assert rec["total_bond_amount"] == "$2,500.00"  # first charge carrying a bond, not summed


def test_walks_a_second_page_until_a_page_returns_no_rows(monkeypatch):
    pages = {
        "1": _list_page(_row_html("id1", "bid1", "AARON, JOHN", "30", "B", "M", "1/1/2026")),
        "2": _list_page(_row_html("id2", "bid2", "ZIMMER, JANE", "25", "W", "F", "1/2/2026")),
    }
    detail = {
        "id=id1&bid=bid1": _detail_page("1", "B", "M", "01-01-2026", "1:00 AM", "Carteret"),
        "id=id2&bid=bid2": _detail_page("2", "W", "F", "01-02-2026", "2:00 AM", "Carteret"),
    }
    fake = _patch(monkeypatch, pages, detail)
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert len(out) == 2
    assert {r["last"] for r in out} == {"AARON", "ZIMMER"}
    # page 1 + page 2 (gvInmates-page=2) + page 3 (empty, stops the walk) = 3 list fetches,
    # plus 2 detail fetches
    list_fetches = [g for g in fake.gets if "inmate-details" not in g]
    assert len(list_fetches) == 3
    assert any("gvInmates-page=2" in g for g in list_fetches)
    assert any("gvInmates-page=3" in g for g in list_fetches)


def test_a_missing_detail_page_degrades_gracefully_not_a_crash(monkeypatch):
    pages = {"1": _list_page(_row_html("idX", "bidX", "MISSING, DETAIL",
                                       "40", "W", "M", "1/1/2026"))}
    _patch(monkeypatch, pages, {})  # no detail page served at all
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert len(out) == 1
    rec = out[0]
    assert rec["agency"] is None and rec["other_charges"] is None
    assert rec["book_id"] == "idX"  # falls back to the list-page id when no Name ID on detail
    assert rec["last"] == "MISSING" and rec["first"] == "DETAIL"


def test_a_name_with_no_comma_is_skipped_not_crashed(monkeypatch):
    pages = {"1": _list_page(_row_html("id1", "bid1", "MALFORMED NAME",
                                       "20", "W", "M", "1/1/2026"))}
    _patch(monkeypatch, pages, {})
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert out == []


def test_an_empty_roster_returns_no_rows(monkeypatch):
    _patch(monkeypatch, {}, {})  # page "1" falls back to an empty grid
    out = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    assert out == []


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    pages = {"1": _list_page(_row_html("id1", "bid1", "RANKIN, DENNIS ALLEN",
                                       "48", "W", "M", "9/21/2026"))}
    detail = {"id=id1&bid=bid1": _detail_page("61723", "W", "M", "09-21-2026",
                                              "4:12 PM", "Carteret")}
    _patch(monkeypatch, pages, detail)
    out = asyncio.run(_fetch_roster("NC", "Carteret", "carteret_dxgrid",
                                    "https://inmateinfo.carteretcountync.gov"))
    assert len(out) == 1 and out[0]["book_id"] == "61723"


def test_to_listing_builds_a_real_source_url_pointing_at_the_disclaimer_page(monkeypatch):
    pages = {"1": _list_page(_row_html("id1", "bid1", "RANKIN, DENNIS ALLEN",
                                       "48", "W", "M", "9/21/2026"))}
    detail = {"id=id1&bid=bid1": _detail_page(
        "61723", "W", "M", "09-21-2026", "4:12 PM", "Carteret",
        _charge_row("LITTERING", "09-21-2026", "District", "01-13-2027",
                    "$2,500.00", "Secured Bond", "MOREHEAD CITY - NC0160200"),
    )}
    _patch(monkeypatch, pages, detail)
    recs = asyncio.run(_fetch_carteret("https://inmateinfo.carteretcountync.gov"))
    listing = _to_listing(recs[0], "NC", "Carteret")
    assert listing.source_url == "https://www.carteretcountync.gov/874/Inmate-Search"
    assert listing.case_number == "61723"
    # defendant is last+first only (shared convention across every vendor in this file);
    # the middle name lives separately in raw['jail_booking']['middle_name']
    assert listing.defendant == "RANKIN, DENNIS"
    assert listing.raw["jail_booking"]["middle_name"] == "ALLEN"
    assert listing.raw["jail_booking"]["total_bond_amount"] == "$2,500.00"
    assert listing.raw["jail_booking"]["agency"] == "Carteret"
