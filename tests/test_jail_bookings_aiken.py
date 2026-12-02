"""Aiken County SC -- plain server-rendered HTML form POST + per-inmate detail page, no JS/
session/CAPTCHA (2026-12-01). The same research cycle wrongly flagged Georgetown SC as
reCAPTCHA-gated/unbuildable -- corrected and built 2026-12-02 (see test_jail_bookings_georgetown.py).
LNAME is a required, prefix-matched field with no "show all" mode, so the real fetcher sweeps A-Z (26
POSTs); these tests fake just a couple of letters to keep the fixture small while still
exercising the full sweep/dedupe/detail-hydration path. No network -- a fake curl_cffi session
serves hand-built HTML matching the real vendor's live markup (captured 2026-12-01)."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.national.jail_bookings import (
    ROSTERS,
    _fetch_aiken,
    _fetch_roster,
    _to_listing,
)


class _FakeResp:
    def __init__(self, text):
        self.text = text


class _FakeSession:
    def __init__(self, list_by_letter, detail_by_so_no):
        self._list_by_letter = list_by_letter
        self._detail_by_so_no = detail_by_so_no
        self.posts: list[dict] = []
        self.gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, data=None, timeout=None):
        self.posts.append(data)
        letter = (data or {}).get("LNAME", "")
        return _FakeResp(self._list_by_letter.get(letter, _list_page()))

    async def get(self, url, timeout=None):
        self.gets.append(url)
        so_no = url.rsplit("qSO_NO=", 1)[-1]
        return _FakeResp(self._detail_by_so_no.get(so_no, ""))


def _patch(monkeypatch, list_by_letter, detail_by_so_no):
    import curl_cffi.requests as ccr
    fake = _FakeSession(list_by_letter, detail_by_so_no)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _row_html(so_no, last, first, arrest_date, age, sex, race):
    return (
        f"<tr><td><a style='font-weight:600;' href='DtnDspPerDtlPublicFlex.php?qSO_NO={so_no}'>"
        f"<i class='fa fa-search'></i> {last}</a></td><td>{first}</td>"
        f"<td>   \r\n {arrest_date}        </td><td>     \r\n   {age}        </td>"
        f"<td>{sex}</td><td>{race}</td><tr>"
    )


def _list_page(*rows_html):
    return (
        "<h3 style='text-align:center;'>Found: <b style='color:#dc0023;'>"
        f"{len(rows_html)}</b> Records</h3>"
        "<table><tr><th>Last</th><th>First</th><th>Arrest Date</th><th>Age</th>"
        "<th>Sex</th><th>Race</th></tr>" + "".join(rows_html) + "</table>"
    )


def _detail_page(home_city, dl_state, agency, status, arrest_date, arrest_time,
                  charges, mugshot="26120114384200.jpg"):
    charge_html = "".join(
        f"<tr><td><b>Charge:</b> {c}<BR><b>Case #:</b> {cs}&nbsp;&nbsp;"
        f"<b>Disposition:</b> {disp}&nbsp;&nbsp;<b>Bond:</b> ${bond}</tr></td>"
        for c, cs, disp, bond in charges
    )
    img = (f"<div><a href='/FlexImages/51/94651/{mugshot}'>"
           f"<img src='/FlexImages/51/94651/{mugshot}'></a></div>" if mugshot else "")
    return (
        f"<b>Home Address City:</b> {home_city}<br><b>Drivers Lic State:</b> {dl_state}<br>"
        "<table><tr><td><b>Sex:</b> M &nbsp;&nbsp;<b>Race:</b> W &nbsp;&nbsp;"
        "<b>Build:</b> RTND</td></tr></table>"
        "<table width='100%' border='1'><tr style='background:#eeeeed;'>"
        "<th>Agency</th><th>Status</th><th>Arrest Date</th><tr>"
        f"<td align='center'>{agency}</td>"
        f"<td align='center'><font color='009900'>{status}</font></td>"
        f"<td align='center'>{arrest_date}<br>{arrest_time}</td></td></tr>"
        f"<table>{charge_html}</table>{img}"
    )


def test_rosters_carries_an_aiken_entry():
    entries = [r for r in ROSTERS if r[1] == "Aiken"]
    assert len(entries) == 1
    state, county, vendor, target = entries[0]
    assert state == "SC" and vendor == "aiken_dtn"
    assert target == "https://lookups.aikencountysc.gov/DTNSearch"


def test_fetches_and_hydrates_a_current_detainee_with_one_charge(monkeypatch):
    list_by_letter = {"A": _list_page(_row_html("1016270", "SMITH", "CADEN",
                                                 "10-22-2026", "24", "M", "W"))}
    detail_by_so_no = {"1016270": _detail_page(
        "Aiken", "FL", "ACSO", "OPEN", "10-22-2026", "01:15",
        [("Domestic / Domestic Violence, 1st degree", "26-060901", "OPEN", "5,000.00")],
    )}
    fake = _patch(monkeypatch, list_by_letter, detail_by_so_no)
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    # only "A" has a seeded page; every other letter falls back to an empty list, so this
    # test's result is exactly the one row from "A" regardless of sweep order.
    assert len(out) == 1
    rec = out[0]
    assert rec["last"] == "SMITH" and rec["first"] == "CADEN"
    assert rec["book_id"] == "1016270"
    assert rec["age"] == 24 and rec["sex"] == "M" and rec["race"] == "W"
    assert rec["arrest_date"] == "10-22-2026"
    assert rec["charge"] == "Domestic / Domestic Violence, 1st degree"
    assert rec["other_charges"] == [{
        "charge": "Domestic / Domestic Violence, 1st degree",
        "case_number": "26-060901", "disposition": "OPEN", "bond": "5,000.00",
    }]
    assert rec["total_bond_amount"] == "5,000.00"
    assert rec["agency"] == "ACSO"
    assert rec["home_address"] == "Aiken"
    assert rec["mugshot_url"] == (
        "https://lookups.aikencountysc.gov/FlexImages/51/94651/26120114384200.jpg")
    assert rec["release_status"] == "in_custody"
    assert len(fake.posts) == 26  # full A-Z sweep, no "show all" mode on this vendor


def test_a_detainee_with_multiple_charges_joins_them_and_takes_the_first_bond(monkeypatch):
    list_by_letter = {"B": _list_page(_row_html("1002067", "BROWN", "TERRY",
                                                 "04-30-2026", "38", "M", "B"))}
    detail_by_so_no = {"1002067": _detail_page(
        "North Augusta", "SC", "ACSO", "OPEN", "04-30-2026", "14:02",
        [
            ("Domestic / Domestic Violence, 1st degree", "26-040501", "OPEN", "5,000.00"),
            ("Kidnapping / Kidnapping", "26-040501", "OPEN", "5,000.00"),
        ],
    )}
    _patch(monkeypatch, list_by_letter, detail_by_so_no)
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    assert len(out) == 1
    rec = out[0]
    assert rec["charge"] == (
        "Domestic / Domestic Violence, 1st degree; Kidnapping / Kidnapping")
    assert len(rec["other_charges"]) == 2
    assert rec["total_bond_amount"] == "5,000.00"


def test_a_name_appearing_under_two_letters_is_deduped_by_so_no(monkeypatch):
    # Not a real vendor behavior (LNAME is a prefix match, so one name shouldn't appear twice
    # across letters) -- this guards the dedupe logic itself against a vendor quirk or retry
    # artifact rather than asserting real-world duplication.
    row = _row_html("5551212", "JONES", "PAT", "01-01-2026", "40", "F", "W")
    list_by_letter = {"J": _list_page(row), "P": _list_page(row)}
    detail_by_so_no = {"5551212": _detail_page(
        "Aiken", "SC", "ACSO", "OPEN", "01-01-2026", "08:00", [])}
    _patch(monkeypatch, list_by_letter, detail_by_so_no)
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    assert len(out) == 1


def test_a_detainee_with_no_charges_yet_entered_degrades_gracefully(monkeypatch):
    list_by_letter = {"N": _list_page(_row_html("999999", "NOBODY", "PERSON",
                                                 "01-01-2026", "30", "M", "W"))}
    detail_by_so_no = {"999999": _detail_page(
        "Aiken", "SC", "ACSO", "OPEN", "01-01-2026", "09:00", [], mugshot=None)}
    _patch(monkeypatch, list_by_letter, detail_by_so_no)
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    assert len(out) == 1
    rec = out[0]
    assert rec["charge"] == ""
    assert rec["other_charges"] is None
    assert rec["total_bond_amount"] is None
    assert rec["mugshot_url"] is None


def test_a_missing_detail_page_degrades_gracefully_not_a_crash(monkeypatch):
    list_by_letter = {"M": _list_page(_row_html("1", "MISSING", "DETAIL",
                                                 "01-01-2026", "20", "M", "W"))}
    _patch(monkeypatch, list_by_letter, {})  # no detail page served for this id at all
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    assert len(out) == 1
    rec = out[0]
    assert rec["agency"] is None and rec["mugshot_url"] is None
    assert rec["last"] == "MISSING" and rec["first"] == "DETAIL"


def test_an_empty_sweep_returns_no_rows(monkeypatch):
    _patch(monkeypatch, {}, {})  # every letter falls back to a real "0 records" page
    out = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    assert out == []


def test_dispatcher_routes_the_new_vendor_string(monkeypatch):
    list_by_letter = {"S": _list_page(_row_html("1016270", "SMITH", "CADEN",
                                                 "10-22-2026", "24", "M", "W"))}
    detail_by_so_no = {"1016270": _detail_page(
        "Aiken", "FL", "ACSO", "OPEN", "10-22-2026", "01:15", [])}
    _patch(monkeypatch, list_by_letter, detail_by_so_no)
    out = asyncio.run(_fetch_roster("SC", "Aiken", "aiken_dtn",
                                    "https://lookups.aikencountysc.gov/DTNSearch"))
    assert len(out) == 1 and out[0]["book_id"] == "1016270"


def test_to_listing_builds_a_real_source_url_and_carries_bond_and_mugshot(monkeypatch):
    list_by_letter = {"S": _list_page(_row_html("1016270", "SMITH", "CADEN",
                                                 "10-22-2026", "24", "M", "W"))}
    detail_by_so_no = {"1016270": _detail_page(
        "Aiken", "FL", "ACSO", "OPEN", "10-22-2026", "01:15",
        [("Domestic / Domestic Violence, 1st degree", "26-060901", "OPEN", "5,000.00")],
    )}
    _patch(monkeypatch, list_by_letter, detail_by_so_no)
    recs = asyncio.run(_fetch_aiken("https://lookups.aikencountysc.gov/DTNSearch"))
    listing = _to_listing(recs[0], "SC", "Aiken")
    assert listing.source_url == (
        "https://lookups.aikencountysc.gov/DTNSearch/dtnSchInmSchPublicFlex.php")
    assert listing.case_number == "1016270"
    assert listing.defendant == "SMITH, CADEN"
    assert listing.raw["jail_booking"]["total_bond_amount"] == "5,000.00"
    assert listing.raw["jail_booking"]["agency"] == "ACSO"
    assert listing.raw["jail_booking"]["home_address"] == "Aiken"
