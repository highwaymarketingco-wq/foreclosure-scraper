"""Newberry County SC -- jail research round 4 (2026-12-03) flagged this county as
"no source known" with its own interactive inmate search down ("Due to technical
difficulties the inmate search is temporary unavailable"). The county's own
detention-center page instead links a periodically-republished bulletin PDF via a
"View the latest bookings" button -- same family as Orange NC's "orange_pdf_viewer"
pattern (dynamic PDF-link discovery + a staleness gate), but a genuinely NEW vendor:
no vendor-product match, and a completely different PDF layout (flowing text, no
real column grid, so Orange's x0-bucketing code does not apply).

Independently live-verified 2026-12-03 (not just trusted from the research report):

  GET https://www.newberrycounty.gov/sheriffs-office/newberry-county-detention-
  center/inmate-search -> HTTP 200, plain server-rendered HTML with a literal
  anchor (no JS needed):
    <a class="btn btn-primary" href="/sites/default/files/uploads/departments/
    sheriff-s-office/11-09-2026-to-11-16-2026.pdf">View the latest bookings...

  That PDF (tests/fixtures/newberry_sc_jail_bulletin_11-09-to-11-16-2026.pdf, the
  REAL downloaded file, not a hand-built stand-in -- jail booking rosters are
  deliberately-published public records, same convention as every other county's
  real captured names/IDs already embedded in this file's sibling test files, e.g.
  test_jail_bookings_stanly_sync.py's HAYMAN/DOROTHY sample) is an 8-page, 35-record
  bulletin: "NAME - PREFIX-NNNNNNN - AGE CHARGE" records (prefixes NP-/SO-/HP-/GS-/
  SL-/PP-/WP- observed -- more than the research report's own NP-/SO-/HP-/GS-
  sample), 29 released (each with its own "Released MM/DD/YYYY - DISPOSITION"
  line) and 6 still in custody (no Released line at all -- e.g. EPPS, JEFFREY
  MARCUS - WP-0002890), settling the research memory's own open question about
  whether an in-custody record is distinguishable: it is, by the simple absence of
  a Released line.

No network in these tests -- the HTTP layer is a fake curl_cffi session serving
real captured HTML/PDF bytes (parser + link-discovery + staleness-gate tests), and
the vendor fetcher is monkeypatched at the name enrichment_jail_bookings imported
it under (end-to-end match test), same conventions as this file's sibling vendor
test files.
"""
from __future__ import annotations

import pathlib
from datetime import datetime

import pytest

from foreclosure_scraper import enrichment_jail_bookings as ej
from foreclosure_scraper.models import Listing
from foreclosure_scraper.scrapers.national import jail_bookings as scraper
from foreclosure_scraper.scrapers.national.jail_bookings import (
    _NEWBERRY_LATEST_LINK_RE,
    _NEWBERRY_SHERIFF_PDF_RE,
    _fetch_newberry_pdf_bulletin,
    _newberry_record_to_dict,
    _parse_newberry_pdf,
)

FIX = pathlib.Path(__file__).parent / "fixtures"
BULLETIN_PDF = (FIX / "newberry_sc_jail_bulletin_11-09-to-11-16-2026.pdf").read_bytes()

NEWBERRY_TARGET = ("https://www.newberrycounty.gov/sheriffs-office/"
                   "newberry-county-detention-center/inmate-search")
NEWBERRY = ("SC", "Newberry", "newberry_pdf_bulletin", NEWBERRY_TARGET)
PDF_URL = ("https://www.newberrycounty.gov/sites/default/files/uploads/departments/"
           "sheriff-s-office/11-09-2026-to-11-16-2026.pdf")

# Real excerpt captured live 2026-12-03 from the inmate-search page (trimmed to the
# relevant region, byte-for-byte the real markup otherwise).
REAL_PAGE_HTML = (
    '<p>Due to technical difficulties the inmate search is temporary unavailable. '
    '&nbsp;However, a PDF of our current information is available below:</p>'
    '<p>No pictures available at this time.</p>'
    '<p><a class="btn btn-primary" href="/sites/default/files/uploads/departments/'
    'sheriff-s-office/11-09-2026-to-11-16-2026.pdf">View the latest bookings'
    '<span class="file-size"> (PDF, 112.07 KB)</span></a></p>'
)

# Real excerpt of the SEPARATE, unrelated PDF link elsewhere on the same page (a
# site-wide nav menu "Fees" link) -- used to prove the main regex does not
# accidentally grab the wrong PDF just because it is also a PDF href.
UNRELATED_PDF_HTML = (
    '<li class="menu-item"><a href="/sites/default/files/uploads/departments/'
    'planning-zoning_fees.pdf" target="_blank" rel="noopener">Fees</a></li>'
)


def _lead(state, county, owner):
    return Listing(source="test", source_url="http://x", state=state, county=county,
                   raw={"owner_mailing": {"owner": owner}})


# ---------------------------------------------------------------------------
# Registration / wiring
# ---------------------------------------------------------------------------

def test_newberry_is_registered_in_national_scraper():
    assert NEWBERRY in scraper.ROSTERS


def test_newberry_is_also_registered_in_enrichment():
    assert NEWBERRY in ej.ROSTERS


def test_newberry_uses_a_brand_new_vendor_slug_not_a_reused_one():
    # Unlike Stanly (reused Florence's sheriffapp_ocv vendor with zero new fetcher
    # code), Newberry's bulletin shape has no vendor-product match anywhere else in
    # this file -- confirm the slug is unique to this one county in both ROSTERS.
    newberry_entries = [(s, c) for s, c, v, _t in scraper.ROSTERS if v == "newberry_pdf_bulletin"]
    assert newberry_entries == [("SC", "Newberry")]
    assert [(s, c) for s, c, v, _t in ej.ROSTERS if v == "newberry_pdf_bulletin"] == [("SC", "Newberry")]


def test_newberry_has_its_own_source_url_branch_not_the_empty_catchall():
    # Regression guard for the exact gap this file's own "ROUND 16 FIX" / Chesterfield
    # /Stanly comments warn about: a county wired into ROSTERS but never given a
    # _to_listing source_url branch silently lands every booking with source_url="".
    rec = {"book_id": "NP-9999", "last": "X", "first": "Y", "middle": None, "age": "40",
           "arrest_date": None, "charge": "", "other_charges": None,
           "release_status": "in_custody", "release_date": None}
    listing = scraper._to_listing(rec, "SC", "Newberry")
    assert listing.source_url == NEWBERRY_TARGET


# ---------------------------------------------------------------------------
# Dynamic PDF-link discovery regexes
# ---------------------------------------------------------------------------

def test_latest_bookings_link_regex_matches_real_page_markup():
    m = _NEWBERRY_LATEST_LINK_RE.search(REAL_PAGE_HTML)
    assert m is not None
    assert m.group(1) == "/sites/default/files/uploads/departments/sheriff-s-office/11-09-2026-to-11-16-2026.pdf"


def test_latest_bookings_regex_ignores_the_unrelated_fees_pdf():
    # The page also links a totally unrelated PDF (a nav-menu "Fees" link) -- the
    # primary regex must not fire on it just because it is also a .pdf href.
    assert _NEWBERRY_LATEST_LINK_RE.search(UNRELATED_PDF_HTML) is None


def test_sheriff_pdf_fallback_regex_still_finds_the_real_link():
    # If the page is ever restructured and the exact "View the latest bookings"
    # text changes, the fallback (any PDF under this department's upload path)
    # must still find the real bulletin.
    m = _NEWBERRY_SHERIFF_PDF_RE.search(REAL_PAGE_HTML)
    assert m is not None
    assert "sheriff-s-office" in m.group(1)


def test_sheriff_pdf_fallback_regex_does_not_match_the_unrelated_fees_pdf():
    # The fallback is scoped to this department's own path ("sheriff" in the url),
    # not just any PDF on the page -- the Fees link has neither "sheriff" in its
    # path.
    assert _NEWBERRY_SHERIFF_PDF_RE.search(UNRELATED_PDF_HTML) is None


# ---------------------------------------------------------------------------
# Parser: _parse_newberry_pdf against the REAL captured fixture PDF
# ---------------------------------------------------------------------------

def test_parses_every_real_record_from_the_fixture():
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    assert len(records) == 35


def test_report_timestamp_parsed_from_page_one_banner():
    _records, report_ts = _parse_newberry_pdf(BULLETIN_PDF)
    assert report_ts == datetime(2026, 11, 20)


def test_in_custody_records_have_no_release_line():
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    in_custody = {r["book_id"]: r for r in records if r["release_status"] == "in_custody"}
    # Live-confirmed exact set of the 6 in-custody book_ids in this real bulletin.
    assert set(in_custody) == {
        "NP-0019711", "WP-0002890", "NP-0019715", "HP-0005915", "SO-0024429", "NP-0019718",
    }
    epps = in_custody["WP-0002890"]
    assert epps["raw_name"] == "EPPS, JEFFREY MARCUS"
    assert epps["release_date"] is None


def test_released_records_carry_their_release_date():
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    byrd = next(r for r in records if r["book_id"] == "NP-0019710")
    assert byrd["raw_name"] == "BYRD, ZACKARY JACOB"
    assert byrd["arrest_date"] == "11/09/2026"
    assert byrd["release_status"] == "released"
    assert byrd["release_date"] == "11/10/2026"


def test_booking_date_context_carries_across_records_until_the_next_date_header():
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    # GANTT is the 2nd record on page 1, still under the 11/09/2026 date header.
    gantt = next(r for r in records if r["book_id"] == "NP-0019709")
    assert gantt["arrest_date"] == "11/09/2026"
    # ABRAMS is the 1st record on page 2, under the new 11/10/2026 date header.
    abrams = next(r for r in records if r["book_id"] == "SO-0024428")
    assert abrams["arrest_date"] == "11/10/2026"


def test_multi_charge_continuation_lines_fold_into_the_same_record():
    # ABRAMS has 3 charges spread across a booking line, a "Released ... -
    # DISPOSITION <charge>" line, and a bare continuation line -- all 3 must land
    # on the ONE record, not split into separate bookings.
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    abrams = next(r for r in records if r["book_id"] == "SO-0024428")
    assert abrams["charges"] == [
        "TRAFFIC / FAILURE TO OBEY TRAFFIC-CONTROL DEVICE",
        "POSTED BOND TRAFFIC / FAILURE TO STOP FOR A BLUE LIGHT, NO INJ",
        "DUS / DRIVING UNDER SUSPENSION, LICENSE NOT SUSPEN",
    ]
    assert abrams["release_status"] == "released"
    assert abrams["release_date"] == "11/11/2026"


def test_compound_and_hyphenated_surnames_parse_correctly():
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    borraz = next(r for r in records if r["book_id"] == "SL-0000104")
    assert borraz["raw_name"] == "BORRAZ GONZALEZ, LUZ MARIA"
    garcia = next(r for r in records if r["book_id"] == "SL-0000102")
    assert garcia["raw_name"] == "GARCIA-CRISANTO, TRINIDAD"


def test_last_record_in_the_document_is_captured():
    # Regression guard: the final `current` record (no trailing booking-start line
    # to flush it) must still be appended, same end-of-document handling Orange's
    # own parser needs.
    records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
    assert records[-1]["book_id"] == "NP-0019718"
    assert records[-1]["raw_name"] == "MAYERS, REGINALD WADE"
    assert records[-1]["release_status"] == "in_custody"


# ---------------------------------------------------------------------------
# _newberry_record_to_dict
# ---------------------------------------------------------------------------

def test_record_to_dict_splits_name_and_middle():
    rec = {"raw_name": "BYRD, ZACKARY JACOB", "book_id": "NP-0019710", "age": "22",
           "arrest_date": "11/09/2026",
           "charges": ["TRAFFIC / UNINSURED MOTOR VEHICLE FEE VIOLATION, 1", "PR BOND"],
           "release_status": "released", "release_date": "11/10/2026"}
    d = _newberry_record_to_dict(rec)
    assert d["last"] == "BYRD" and d["first"] == "ZACKARY" and d["middle"] == "JACOB"
    assert d["charge"] == "TRAFFIC / UNINSURED MOTOR VEHICLE FEE VIOLATION, 1"
    assert d["other_charges"] == "PR BOND"
    assert d["release_status"] == "released"
    assert d["release_date"] == "11/10/2026"


def test_record_to_dict_single_charge_has_no_other_charges():
    rec = {"raw_name": "DOE, JANE", "book_id": "NP-1", "age": "30",
           "arrest_date": "11/09/2026", "charges": ["SOME CHARGE"],
           "release_status": "in_custody", "release_date": None}
    d = _newberry_record_to_dict(rec)
    assert d["other_charges"] is None


def test_record_to_dict_returns_none_when_name_has_no_comma():
    # _split_comma_name's own contract: a raw_name with no comma can't be split
    # into (last, first) -- defensive, shouldn't happen on a well-formed bulletin
    # line (the booking regex itself requires a comma), but the converter must not
    # crash if it ever does.
    rec = {"raw_name": "NOCOMMA NAME", "book_id": "NP-2", "age": "30",
           "arrest_date": None, "charges": [], "release_status": "in_custody",
           "release_date": None}
    assert _newberry_record_to_dict(rec) is None


# ---------------------------------------------------------------------------
# Full fetch handshake + staleness gate (fake curl_cffi session, frozen time)
# ---------------------------------------------------------------------------

class _FakeResp:
    def __init__(self, text=None, content=None, status_code=200):
        self.text = text
        self.content = content if content is not None else (text or "").encode()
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
    # Frozen 5 days after the fixture's own 11/20/2026 generation stamp -- well
    # inside _NEWBERRY_MAX_STALE_DAYS (21).
    _freeze(monkeypatch, datetime(2026, 11, 25))
    fake = _patch_session(monkeypatch, {
        NEWBERRY_TARGET: _FakeResp(text=REAL_PAGE_HTML),
        PDF_URL: _FakeResp(content=BULLETIN_PDF),
    })

    out = await _fetch_newberry_pdf_bulletin(NEWBERRY_TARGET)

    assert fake.gets == [NEWBERRY_TARGET, PDF_URL]
    assert len(out) == 35
    byrd = next(d for d in out if d["book_id"] == "NP-0019710")
    assert byrd["last"] == "BYRD" and byrd["first"] == "ZACKARY"


@pytest.mark.asyncio
async def test_fetch_fails_closed_once_past_the_staleness_gate(monkeypatch):
    # Frozen 30 days after generation -- past _NEWBERRY_MAX_STALE_DAYS (21). Must
    # report empty rather than silently serve a long-abandoned bulletin as current.
    _freeze(monkeypatch, datetime(2026, 12, 20))
    _patch_session(monkeypatch, {
        NEWBERRY_TARGET: _FakeResp(text=REAL_PAGE_HTML),
        PDF_URL: _FakeResp(content=BULLETIN_PDF),
    })

    out = await _fetch_newberry_pdf_bulletin(NEWBERRY_TARGET)

    assert out == []


@pytest.mark.asyncio
async def test_fetch_falls_back_when_the_exact_link_text_is_gone(monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 25))
    page_without_link_text = (
        '<p><a href="/sites/default/files/uploads/departments/sheriff-s-office/'
        '11-09-2026-to-11-16-2026.pdf">Download</a></p>'
    )
    _patch_session(monkeypatch, {
        NEWBERRY_TARGET: _FakeResp(text=page_without_link_text),
        PDF_URL: _FakeResp(content=BULLETIN_PDF),
    })

    out = await _fetch_newberry_pdf_bulletin(NEWBERRY_TARGET)

    assert len(out) == 35


@pytest.mark.asyncio
async def test_fetch_returns_empty_when_no_pdf_link_found_at_all(monkeypatch):
    _patch_session(monkeypatch, {
        NEWBERRY_TARGET: _FakeResp(text="<p>no pdf link here</p>"),
    })

    out = await _fetch_newberry_pdf_bulletin(NEWBERRY_TARGET)

    assert out == []


@pytest.mark.asyncio
async def test_fetch_returns_empty_on_pdf_fetch_failure(monkeypatch):
    _patch_session(monkeypatch, {
        NEWBERRY_TARGET: _FakeResp(text=REAL_PAGE_HTML),
        PDF_URL: _FakeResp(content=b"", status_code=404),
    })

    out = await _fetch_newberry_pdf_bulletin(NEWBERRY_TARGET)

    assert out == []


# ---------------------------------------------------------------------------
# End-to-end enrichment match (mocked fetcher, no network)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_newberry_match_sets_jail_booking_via_enrichment(monkeypatch):
    calls: list[str] = []

    async def fake_fetch(target):
        calls.append(target)
        records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
        return [d for d in (_newberry_record_to_dict(r) for r in records) if d]

    monkeypatch.setattr(ej, "_fetch_newberry_pdf_bulletin", fake_fetch)

    li = _lead("SC", "Newberry", "BYRD ZACKARY")
    res = await ej.enrich_jail_bookings([li])

    assert calls == [NEWBERRY_TARGET]
    assert res["matched"] == 1
    jbk = li.raw["jail_booking"]
    assert jbk["county"] == "Newberry" and jbk["state"] == "SC"
    assert jbk["matched_name"] == "ZACKARY BYRD"


@pytest.mark.asyncio
async def test_a_different_name_does_not_match_newberry(monkeypatch):
    async def fake_fetch(target):
        records, _ts = _parse_newberry_pdf(BULLETIN_PDF)
        return [d for d in (_newberry_record_to_dict(r) for r in records) if d]

    monkeypatch.setattr(ej, "_fetch_newberry_pdf_bulletin", fake_fetch)

    other = _lead("SC", "Newberry", "SOMEBODY ELSE")
    res = await ej.enrich_jail_bookings([other])

    assert res["matched"] == 0
    assert "jail_booking" not in other.raw
