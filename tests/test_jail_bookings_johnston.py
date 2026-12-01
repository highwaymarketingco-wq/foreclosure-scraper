"""Johnston County NC -- plain ColdFusion-rendered HTML table + per-inmate detail page
(2026-12-01). Found the same cycle and method as Horry (project memory's
jail_booking_bigger_county_hypothesis_confirmed note) -- another of the already-4x-checked
top-10 "no source" counties, cracked by a fresh targeted web search that surfaced the county's
own real domain. See jail_bookings.py's own _fetch_johnston docstring for the full story. No
network in these tests -- a fake curl_cffi session serves hand-built HTML matching the real
vendor's live markup (captured 2026-12-01), including the real `<=` un-escaped-charge edge case
that broke the first version of this parser."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_johnston,
    _fetch_roster,
    _parse_date,
    _to_listing,
)


class _FakeResp:
    def __init__(self, text):
        self.text = text


class _FakeSession:
    def __init__(self, list_html, detail_by_id):
        self._list_html = list_html
        self._detail_by_id = detail_by_id
        self.gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, timeout=None):
        self.gets.append(url)
        if "b_jailsearch2s" in url:
            return _FakeResp(self._list_html)
        nameid = url.rsplit("nameid=", 1)[-1]
        return _FakeResp(self._detail_by_id.get(nameid, ""))


def _patch(monkeypatch, list_html, detail_by_id):
    import curl_cffi.requests as ccr
    fake = _FakeSession(list_html, detail_by_id)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _row_html(nameid, name, charge, arrest_date):
    return (
        f'\t<TR>\n\t<td><A HREF="https://www.johnstonnc.com/sheriffs_office/b_jailsearch3.cfm'
        f'?nameid={nameid}"><font size="-1"><b>{name}</b></font></a></td>\n'
        f'\t<td><font size="-1">{charge}</font></td>\n'
        f'\t<td><font size="-1">{arrest_date}</font></td>\n\t</tr>\n'
    )


def _list_page(*rows_html):
    return (
        '<html><body><h1>Johnston County Inmate Inquiry</h1>'
        '<table><tr><td>Name</td><td>Primary Charge</td><td>Arrest Date</td></tr>'
        + "".join(rows_html) + "</table></body></html>"
    )


def _detail_page(age, race, sex, booking_date, mugshot=True):
    img = (f'<img class="i2" src="https://www.johnstonnc.com/files/sheriffs_dept/'
           f'arrest_data/610942.jpg" width="200">' if mugshot else "")
    return (
        f'<html><body><p><b>Age:</b>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{age}</p>'
        f'<p><b>Race:</b>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{race} </p>'
        f'<p><b>Sex:</b>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{sex}</p>'
        f'<p><b>Booking Date:</b>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{booking_date}</p>'
        f'{img}</body></html>'
    )


def test_rosters_carries_a_johnston_entry():
    entries = [r for r in ROSTERS if r[1] == "Johnston"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "NC" and vendor == "johnston_bookings"
    assert target == "https://www.johnstonnc.com/sheriffs_office"


def test_fetches_and_hydrates_a_current_inmate(monkeypatch):
    list_html = _list_page(_row_html("610942", "RODRIGUEZ, EDWIN", "", "December 01, 2026"))
    _patch(monkeypatch, list_html, {
        "610942": _detail_page(22, "W", "M", "December 01, 2026"),
    })
    out = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "RODRIGUEZ" and rec["first"] == "EDWIN"
    assert rec["book_id"] == "610942"
    assert rec["age"] == 22 and rec["dob"] is None  # no DOB on this vendor, Age only
    assert rec["race"] == "W" and rec["sex"] == "M"
    assert rec["charge"] == ""  # a genuinely blank charge, not a parse failure
    assert rec["booking_date_raw"] == "December 01, 2026"
    assert rec["mugshot_url"] == "https://www.johnstonnc.com/files/sheriffs_dept/arrest_data/610942.jpg"
    assert rec["release_status"] == "in_custody"


def test_a_charge_with_an_unescaped_less_than_sign_still_parses(monkeypatch):
    """The real 2026-12-01 bug: 'STAT SEX OFF WITH CHILD<=15' broke a naive [^<]* class --
    confirmed live, 1 of 276 real rows silently dropped before this fix."""
    list_html = _list_page(
        _row_html("416379", "BOWSER, MARCUS", "STAT SEX OFF WITH CHILD<=15", "April 15, 2026"))
    _patch(monkeypatch, list_html, {"416379": _detail_page(30, "B", "M", "April 15, 2026")})
    out = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    assert len(out) == 1
    assert out[0]["charge"] == "STAT SEX OFF WITH CHILD<=15"


def test_a_missing_detail_page_degrades_gracefully_not_a_crash(monkeypatch):
    list_html = _list_page(_row_html("999999", "NOBODY, PERSON", "LARCENY", "January 01, 2026"))
    _patch(monkeypatch, list_html, {})  # no detail page served for this id at all
    out = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    assert len(out) == 1
    assert out[0]["age"] is None and out[0]["race"] is None and out[0]["mugshot_url"] is None
    assert out[0]["charge"] == "LARCENY"  # the list page's own fields still land


def test_a_name_with_no_comma_is_skipped_not_crashed(monkeypatch):
    list_html = _list_page(_row_html("1", "MALFORMED NAME", "X", "January 01, 2026"))
    _patch(monkeypatch, list_html, {"1": _detail_page(1, "W", "M", "January 01, 2026")})
    out = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    assert out == []


def test_an_empty_roster_page_is_handled_gracefully(monkeypatch):
    _patch(monkeypatch, "<html><body>no inmates found</body></html>", {})
    out = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    assert out == []


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    list_html = _list_page(_row_html("610942", "RODRIGUEZ, EDWIN", "", "December 01, 2026"))
    _patch(monkeypatch, list_html, {"610942": _detail_page(22, "W", "M", "December 01, 2026")})
    out = asyncio.run(_fetch_roster("NC", "Johnston", "johnston_bookings",
                                    "https://www.johnstonnc.com/sheriffs_office"))
    assert len(out) == 1 and out[0]["book_id"] == "610942"


def test_long_month_us_dates_parse(monkeypatch=None):
    assert _parse_date("December 01, 2026").isoformat()[:10] == "2026-12-01"
    assert _parse_date("April 15, 2026").isoformat()[:10] == "2026-04-15"
    assert _parse_date(None) is None
    assert _parse_date("not a date") is None


def test_to_listing_builds_a_real_source_url_and_carries_the_mugshot(monkeypatch):
    list_html = _list_page(_row_html("610942", "RODRIGUEZ, EDWIN", "ASSAULT", "December 01, 2026"))
    _patch(monkeypatch, list_html, {"610942": _detail_page(22, "W", "M", "December 01, 2026")})
    recs = asyncio.run(_fetch_johnston("https://www.johnstonnc.com/sheriffs_office"))
    listing = _to_listing(recs[0], "NC", "Johnston")
    assert listing.source_url == "https://www.johnstonnc.com/sheriffs_office/b_jailsearch2s.cfm?sb=cd"
    assert listing.case_number == "610942"
    assert listing.defendant == "RODRIGUEZ, EDWIN"
    assert listing.raw["jail_booking"]["mugshot"] == \
        "https://www.johnstonnc.com/files/sheriffs_dept/arrest_data/610942.jpg"
    assert listing.raw["jail_booking"]["booking_date_raw"] == "December 01, 2026"
