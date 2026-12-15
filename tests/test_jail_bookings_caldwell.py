"""Caldwell County NC -- jail research round, batch incl. Caldwell/Franklin/Chatham/
Dare (2026-12-15). A stable CivicPlus DocumentCenter link ("Current Inmates -- List
of Current Inmates (PDF)") sits right on the county's own Detention page
(caldwellcountync.org/280/Detention) and serves the SAME "Daily In Custody Report by
Facility" report software Orange NC uses -- confirmed by more than a similar-looking
layout: identical report title, identical "User: ... MM/DD/YYYY HH:MM:SS" banner
shape, and the identical internal template code "jincst3" printed in the page footer.

Unlike Orange's Wix flipbook widget or Newberry's changing "View the latest
bookings" button, this county's own DocumentCenter URL
(caldwellcountync.org/DocumentCenter/View/1696/List-of-Current-Inmates-PDF) IS the
stable, permanent link -- no live-URL-discovery handshake needed, just a direct GET.
Genuinely new vendor ("caldwell_pdf"): this county's own column x0 pixel bounds
don't carry over from Orange's (different page margins), derived fresh from the
real fixture.

Independently live-verified 2026-12-15 (not just trusted from the research report):
GET -> HTTP 200, 16-page PDF (tests/fixtures/caldwell_nc_jail_daily_in_custody_12-
14-2026.pdf, the REAL downloaded file, same convention as every other county's real
captured fixture in this test suite, e.g. test_jail_bookings_newberry.py's bulletin),
175 total bk#-anchored records, report_ts 12/14/2026 06:03:43. First record:
Abernathy, Gerald Lee Jr, Bk# 75112, A/race/sex "A W M", booked 10/13/2026 07:28,
6 total charges (1 primary "Fail To Appear" + 5 folded into other_charges), docket
22CR375596-130.

No network in these tests -- the HTTP layer is a fake curl_cffi session serving the
real fixture bytes directly (this vendor needs no HTML-page handshake, unlike
Newberry/Orange, so only one URL is ever faked), and the vendor fetcher is
monkeypatched at the name enrichment_jail_bookings imported it under (end-to-end
match test), same conventions as this file's sibling vendor test files.
"""
from __future__ import annotations

import pathlib
from datetime import datetime

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper
from foreclosure_scraper.scrapers.national.jail_bookings import (
    _caldwell_record_to_dict,
    _fetch_caldwell_pdf,
    _parse_caldwell_pdf,
)

FIX = pathlib.Path(__file__).parent / "fixtures"
REPORT_PDF = (FIX / "caldwell_nc_jail_daily_in_custody_12-14-2026.pdf").read_bytes()

PDF_URL = "https://caldwellcountync.org/DocumentCenter/View/1696/List-of-Current-Inmates-PDF"
CALDWELL = ("NC", "Caldwell", "caldwell_pdf", PDF_URL)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_caldwell_is_registered_in_national_scraper():
    assert CALDWELL in scraper.ROSTERS


def test_caldwell_is_also_registered_in_enrichment():
    assert CALDWELL in ej.ROSTERS


def test_caldwell_uses_a_brand_new_vendor_slug_not_a_reused_one():
    # Unlike Chowan/Camden/Gates/Tyrrell (zero new fetcher code, reused the existing
    # Zuercher vendor), Caldwell's report software has no vendor-product match
    # anywhere else in this file -- a genuinely new vendor slug, confirm it's unique
    # to this one county in both ROSTERS.
    entries = [(s, c) for s, c, v, _t in scraper.ROSTERS if v == "caldwell_pdf"]
    assert entries == [("NC", "Caldwell")]
    assert [(s, c) for s, c, v, _t in ej.ROSTERS if v == "caldwell_pdf"] == [("NC", "Caldwell")]


def test_caldwell_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield
    # /Newberry comments warn about: a county wired into ROSTERS but never given a
    # _to_listing source_url branch silently lands every booking with source_url="".
    rec = {"book_id": "99999", "last": "X", "first": "Y", "middle": None,
           "arrest_date": None, "charge": "", "other_charges": None,
           "release_status": "in_custody"}
    listing = scraper._to_listing(rec, "NC", "Caldwell")
    assert listing.source_url == "https://caldwellcountync.org/280/Detention"


# ---------------------------------------------------------------------------
# Parser: _parse_caldwell_pdf against the REAL captured fixture PDF
# ---------------------------------------------------------------------------

def test_parses_every_real_record_from_the_fixture():
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    assert len(records) == 175


def test_report_timestamp_parsed_from_page_one_banner():
    _records, report_ts = _parse_caldwell_pdf(REPORT_PDF)
    assert report_ts == datetime(2026, 12, 14, 6, 3, 43)


def test_every_book_id_is_unique():
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    book_ids = [r["book_id"] for r in records]
    assert len(set(book_ids)) == len(book_ids) == 175


def test_first_record_matches_the_real_fixture_exactly():
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    abernathy = records[0]
    assert abernathy["raw_name"] == "Abernathy, Gerald Lee Jr"
    assert abernathy["book_id"] == "75112"
    assert abernathy["race"] == "W" and abernathy["sex"] == "M"
    assert abernathy["booked_date"] == "10/13/2026"
    assert abernathy["booked_time"] == "0728"
    assert abernathy["facility"] == "DETENTION CENTER"
    # 1 primary + 5 continuation charges, all folded onto this one record even
    # though they span multiple physical PDF lines.
    assert len(abernathy["charges"]) == 6
    assert abernathy["charges"][0] == "Fail To Appear / CCSO / SENT / 22CR375596-130 / / ACTI / SENT"


def test_a_record_with_a_dollar_bond_amount_in_its_charge():
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    barber = next(r for r in records if r["book_id"] == "75482")
    assert barber["raw_name"] == "Barber, Jacoby Wasuan"
    assert "$5,000" in barber["charges"][0]
    assert barber["booked_date"] == "12/09/2026" and barber["booked_time"] == "0526"


def test_a_record_spanning_a_page_break_is_not_split_or_duplicated():
    # Live-confirmed while building this fetcher: with 175 records across 16 pages
    # (~11/page), several records' continuation charge lines land on the NEXT page.
    # The zero-collision unique-book_id check above already proves none got merged
    # or duplicated; this test additionally confirms a specific known multi-page
    # case keeps all its charges on the one record.
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    adams_ronald = next(r for r in records if r["book_id"] == "75419")
    assert len(adams_ronald["charges"]) >= 4


def test_last_record_in_the_document_is_captured():
    # Regression guard: the final `current` record (no trailing booking-start line
    # to flush it) must still be appended, same end-of-document handling Orange's
    # own parser needs.
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    assert len(records) == 175
    assert records[-1]["book_id"] is not None


def test_no_record_has_an_empty_name_or_charge():
    records, _ts = _parse_caldwell_pdf(REPORT_PDF)
    for r in records:
        assert r["raw_name"].strip()
        assert r["charges"] and r["charges"][0].strip()


# ---------------------------------------------------------------------------
# _caldwell_record_to_dict
# ---------------------------------------------------------------------------

def test_record_to_dict_splits_name_and_middle_and_drops_suffix():
    rec = {"raw_name": "Abernathy, Gerald Lee Jr", "book_id": "75112",
           "race": "W", "sex": "M", "aj": "A", "facility": "DETENTION CENTER",
           "booked_date": "10/13/2026", "booked_time": "0728",
           "charges": ["Fail To Appear / CCSO / SENT / 22CR375596-130 / / ACTI / SENT",
                       "Resist Delay Obstruct Public Officer / CCSO / SENT / 26CR428904-130"]}
    d = _caldwell_record_to_dict(rec)
    assert d["last"] == "ABERNATHY" and d["first"] == "GERALD" and d["middle"] == "LEE"
    assert d["book_id"] == "75112"
    assert d["arrest_date"] == "10/13/2026 07:28"
    assert d["charge"] == "Fail To Appear / CCSO / SENT / 22CR375596-130 / / ACTI / SENT"
    assert d["other_charges"] == "Resist Delay Obstruct Public Officer / CCSO / SENT / 26CR428904-130"
    assert d["docket_number"] == "22CR375596-130"
    assert d["race"] == "W" and d["sex"] == "M"
    assert d["is_juvenile"] is False
    assert d["release_status"] == "in_custody"


def test_record_to_dict_extracts_bond_amount_from_any_charge_line():
    rec = {"raw_name": "Barber, Jacoby Wasuan", "book_id": "75482",
           "race": "B", "sex": "M", "aj": "A", "facility": "DETENTION CENTER",
           "booked_date": "12/09/2026", "booked_time": "0526",
           "charges": ["Possess Drug Paraphernalia / LPD / PRET / 26CR470533-130 / $5,000 / ACTI / SECU"]}
    d = _caldwell_record_to_dict(rec)
    assert d["total_bond_amount"] == "$5,000"


def test_record_to_dict_single_charge_has_no_other_charges():
    rec = {"raw_name": "Doe, Jane", "book_id": "1", "race": None, "sex": None,
           "aj": "A", "facility": "DETENTION CENTER", "booked_date": "01/01/2026",
           "booked_time": "0000", "charges": ["SOME CHARGE"]}
    d = _caldwell_record_to_dict(rec)
    assert d["other_charges"] is None


def test_record_to_dict_returns_none_when_name_has_no_comma():
    rec = {"raw_name": "NOCOMMA NAME", "book_id": "2", "race": None, "sex": None,
           "aj": "A", "facility": None, "booked_date": "", "booked_time": "",
           "charges": []}
    assert _caldwell_record_to_dict(rec) is None


def test_record_to_dict_marks_juvenile_flag_from_aj_column():
    rec = {"raw_name": "Minor, Sample", "book_id": "3", "race": "W", "sex": "M",
           "aj": "J", "facility": "DETENTION CENTER", "booked_date": "01/01/2026",
           "booked_time": "1200", "charges": ["SOME CHARGE"]}
    d = _caldwell_record_to_dict(rec)
    assert d["is_juvenile"] is True


# ---------------------------------------------------------------------------
# Full fetch handshake + staleness gate (fake curl_cffi session, frozen time)
# ---------------------------------------------------------------------------

class _FakeResp:
    def __init__(self, content=b"", status_code=200):
        self.content = content
        self.status_code = status_code


class _FakeSession:
    def __init__(self, responses: dict):
        self._responses = responses
        self.gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, timeout=None):
        self.gets.append(url)
        return self._responses[url]


def _patch_session(monkeypatch, responses):
    import curl_cffi.requests as ccr
    fake = _FakeSession(responses)
    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: fake)
    return fake


def _freeze(monkeypatch, when: datetime):
    monkeypatch.setattr(
        scraper, "datetime", type("D", (datetime,), {"utcnow": staticmethod(lambda: when)}))


@pytest.mark.asyncio
async def test_fetch_returns_real_records_when_within_the_staleness_gate(monkeypatch):
    # Frozen 1 day after the fixture's own 12/14/2026 06:03:43 generation stamp --
    # well inside _CALDWELL_MAX_STALE_DAYS (3), matching the real verification run.
    _freeze(monkeypatch, datetime(2026, 12, 15))
    fake = _patch_session(monkeypatch, {PDF_URL: _FakeResp(content=REPORT_PDF)})

    out = await _fetch_caldwell_pdf(PDF_URL)

    # Unlike Newberry/Orange, no HTML-page handshake -- `target` IS the PDF, so
    # exactly one GET, straight to the stable DocumentCenter link.
    assert fake.gets == [PDF_URL]
    assert len(out) == 175
    abernathy = next(d for d in out if d["book_id"] == "75112")
    assert abernathy["last"] == "ABERNATHY" and abernathy["first"] == "GERALD"


@pytest.mark.asyncio
async def test_fetch_fails_closed_once_past_the_staleness_gate(monkeypatch):
    # Frozen 10 days after generation -- past _CALDWELL_MAX_STALE_DAYS (3). Must
    # report empty rather than silently serve a long-stale report as current.
    _freeze(monkeypatch, datetime(2026, 12, 24))
    _patch_session(monkeypatch, {PDF_URL: _FakeResp(content=REPORT_PDF)})

    out = await _fetch_caldwell_pdf(PDF_URL)

    assert out == []


@pytest.mark.asyncio
async def test_fetch_returns_empty_on_pdf_fetch_failure(monkeypatch):
    _patch_session(monkeypatch, {PDF_URL: _FakeResp(content=b"", status_code=404)})

    out = await _fetch_caldwell_pdf(PDF_URL)

    assert out == []


@pytest.mark.asyncio
async def test_fetch_returns_empty_on_network_exception(monkeypatch):
    import curl_cffi.requests as ccr

    class _BoomSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(ccr, "AsyncSession", lambda *a, **k: _BoomSession())

    out = await _fetch_caldwell_pdf(PDF_URL)

    assert out == []


# ---------------------------------------------------------------------------
# End-to-end enrichment match (mocked fetcher, no network)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_caldwell_match_sets_jail_booking_via_enrichment(monkeypatch):
    calls: list[str] = []

    async def fake_fetch(target):
        calls.append(target)
        records, _ts = _parse_caldwell_pdf(REPORT_PDF)
        return [d for d in (_caldwell_record_to_dict(r) for r in records) if d]

    monkeypatch.setattr(ej, "_fetch_caldwell_pdf", fake_fetch)

    li = _lead("NC", "Caldwell", "ABERNATHY GERALD")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [PDF_URL]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Caldwell" and jbk["state"] == "NC"
    assert jbk["matched_name"] == "GERALD ABERNATHY"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_caldwell(monkeypatch):
    async def fake_fetch(target):
        records, _ts = _parse_caldwell_pdf(REPORT_PDF)
        return [d for d in (_caldwell_record_to_dict(r) for r in records) if d]

    monkeypatch.setattr(ej, "_fetch_caldwell_pdf", fake_fetch)

    other = _lead("NC", "Caldwell", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
