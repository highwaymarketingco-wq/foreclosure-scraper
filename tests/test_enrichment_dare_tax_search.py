"""enrichment_dare_tax_search.py's pure parsing against real captured responses (2026-11-28,
tests/fixtures/dare_taxcert_*.html) plus the 2026-12-02 PIN -> 9-digit tax-parcel-number
crosswalk (crosswalk_url/parse_crosswalk_response/crosswalk_pin). See that module's docstring
for the live site shape and the crosswalk's own live-verification evidence."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from foreclosure_scraper import enrichment_dare_tax_search as m
from foreclosure_scraper.models import Listing, ListingType

FIXTURES = Path(__file__).parent / "fixtures"


def test_parses_an_all_paid_result():
    html = (FIXTURES / "dare_taxcert_allpaid.html").read_text()
    bills = m._parse_bills(html)
    assert len(bills) == 10
    assert all(b["status"] == "paid" and b["total_due"] is None for b in bills)
    assert {b["year"] for b in bills} == set(range(2017, 2027))


def test_parses_one_delinquent_year_among_several_paid():
    html = (FIXTURES / "dare_taxcert_onedelinquent.html").read_text()
    bills = m._parse_bills(html)
    by_year = {b["year"]: b for b in bills}
    assert by_year[2026] == {"year": 2026, "status": "unpaid", "total_due": 1651.87}
    for y in (2019, 2020, 2021, 2022, 2023, 2024, 2025):
        assert by_year[y]["status"] == "paid"


def test_parses_no_record_sentinel_as_empty():
    html = (FIXTURES / "dare_taxcert_norecord.html").read_text()
    assert m._parse_bills(html) == []


def test_eligible_accepts_both_the_9digit_and_the_12digit_pin_shape():
    """2026-12-02: the 12-digit board PIN shape is now eligible too -- it gets crosswalked to a
    9-digit tax-parcel-number inside enrich_dare_tax_search() before any fetch, rather than
    being excluded at the door the way it was before the crosswalk existed."""
    nine_digit = Listing.model_construct(state="NC", county="Dare", parcel_id="014822090",
                                         raw={})
    assert m._eligible(nine_digit)

    twelve_digit_pin = Listing.model_construct(state="NC", county="Dare",
                                               parcel_id="987309166326", raw={})
    assert m._eligible(twelve_digit_pin), (
        "the board's 12-digit PIN shape is now eligible -- it is crosswalked to the 9-digit "
        "tax-parcel-number shape inside enrich_dare_tax_search() (see that function's own "
        "docstring, THE PIN CROSSWALK)")

    wrong_shape = Listing.model_construct(state="NC", county="Dare", parcel_id="12345", raw={})
    assert not m._eligible(wrong_shape)

    wrong_state = Listing.model_construct(state="SC", county="Dare", parcel_id="014822090",
                                          raw={})
    assert not m._eligible(wrong_state)

    wrong_county = Listing.model_construct(state="NC", county="Currituck",
                                            parcel_id="014822090", raw={})
    assert not m._eligible(wrong_county)

    already_done = Listing.model_construct(
        state="NC", county="Dare", parcel_id="014822090",
        raw={"dare_delinquent_tax": {"bills": []}})
    assert not m._eligible(already_done)


def test_bills_url_builds_the_exact_live_query_string():
    assert m.bills_url("014822090") == "https://tax.darecountync.gov/taxcert.php?parcel=014822090"


def test_crosswalk_url_builds_a_wfs_getfeature_query_on_altid():
    """Decoded via parse_qs rather than a literal string match -- robust to urlencode()'s own
    percent-encoding choices, which this test must not have to guess."""
    url = m.crosswalk_url("054913144650")
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == m._WFS_CFG["url"]
    qs = parse_qs(parts.query)
    assert qs["service"] == ["WFS"]
    assert qs["version"] == ["2.0.0"]
    assert qs["request"] == ["GetFeature"]
    assert qs["typeNames"] == ["Production:tax_polygons24"]
    assert qs["outputFormat"] == ["application/json"]
    assert qs["CQL_FILTER"] == ["altid = '054913144650'"]
    assert qs["count"] == ["2"]


def test_crosswalk_url_escapes_a_single_quote_in_the_pin_defensively():
    """The pin is always digit-only by the time either real caller reaches this (module
    docstring), but the CQL literal is still escaped so a malformed value can never break out of
    the quoted string -- same defensiveness enrichment_arcgis._cql_escape itself documents."""
    url = m.crosswalk_url("abc'; DROP")
    qs = parse_qs(urlsplit(url).query)
    assert qs["CQL_FILTER"] == ["altid = 'abc''; DROP'"]


def test_parse_crosswalk_response_reads_the_single_matching_parid():
    body = '{"features": [{"properties": {"parid": "014822090", "altid": "054913144650"}}]}'
    assert m.parse_crosswalk_response(body) == "014822090"


def test_parse_crosswalk_response_is_none_on_no_match():
    assert m.parse_crosswalk_response('{"features": []}') is None


def test_parse_crosswalk_response_is_none_on_an_ambiguous_match():
    """A 2+ match (e.g. a condo base PIN shared by several units) must never guess which one is
    the row's own parid -- module docstring, KNOWN LIMITATION."""
    body = ('{"features": [{"properties": {"parid": "014822090"}}, '
            '{"properties": {"parid": "014822091"}}]}')
    assert m.parse_crosswalk_response(body) is None


def test_parse_crosswalk_response_is_none_on_malformed_or_empty_body():
    assert m.parse_crosswalk_response("not json") is None
    assert m.parse_crosswalk_response("") is None
    assert m.parse_crosswalk_response('{"no_features_key": true}') is None


def test_parse_crosswalk_response_rejects_a_parid_not_shaped_like_9_digits():
    body = '{"features": [{"properties": {"parid": "abc123"}}]}'
    assert m.parse_crosswalk_response(body) is None


class _FakeSession:
    """Serves canned response(s) by the literal URL asked. A plain string `response` answers
    EVERY call (the existing single-endpoint tests below, which only ever fetch bills); a dict
    of {url_substring: text} answers each call by matching the first key that is a substring of
    the url asked, so one fake session can serve both the crosswalk WFS call (contains
    "geoserver") and the taxcert.php call (contains "taxcert.php") across a single test's
    12-digit-PIN row."""
    def __init__(self, response):
        self._response = response

    def get(self, url, *a, **k):
        if isinstance(self._response, str):
            return _FakeResp(self._response)
        for key, text in self._response.items():
            if key in url:
                return _FakeResp(text)
        raise LookupError(f"no fake response configured for {url}")


class _FakeResp:
    def __init__(self, text: str):
        self.text = text


def test_crosswalk_pin_live_round_trip_against_a_fake_session():
    body = '{"features": [{"properties": {"parid": "014822090"}}]}'
    assert m.crosswalk_pin(_FakeSession(body), "054913144650") == "014822090"


def test_enrich_writes_dare_delinquent_tax_and_two_year_always():
    """Same shape as enrichment_watauga_tax_search.py's own test: this fixture's parcel has
    exactly ONE delinquent year, so build_block()'s MIN_YEARS=2 gate correctly declines it --
    qualified stays 0, multi_year_delinquent_tax stays absent, but the fetch itself and the
    unconditional two_year_delinquent write both still happen. A 9-digit row never crosswalks."""
    li = Listing.model_construct(state="NC", county="Dare", parcel_id="004213001", raw={},
                                 listing_type=ListingType.UNKNOWN)
    html = (FIXTURES / "dare_taxcert_onedelinquent.html").read_text()
    stats = m.enrich_dare_tax_search([li], session=_FakeSession(html))
    assert stats == {"eligible": 1, "fetched": 1, "qualified": 0, "two_year_written": 1,
                     "fetch_errors": 0, "crosswalked": 0, "crosswalk_misses": 0}
    assert li.raw[m.SRC_KEY]["bills"]
    assert "tax_parcel" not in li.raw[m.SRC_KEY]
    assert m.RAW_KEY not in li.raw
    assert li.raw[m.TWO_YEAR_KEY]["is_two_year_plus"] is False


def test_enrich_crosswalks_a_12digit_pin_row_then_fetches_its_bills():
    """2026-12-02: the end-to-end replacement for the old "skips 12-digit rows entirely"
    behavior -- a PIN row that crosswalks successfully gets the SAME treatment a native 9-digit
    row always got, plus a `tax_parcel` breadcrumb recording the resolved value."""
    wfs_json = ('{"features": [{"properties": {"altid": "054913144650", '
                '"parid": "014822090", "own1": "OT ENTERPRISES, LLC"}}]}')
    bills_html = (FIXTURES / "dare_taxcert_onedelinquent.html").read_text()
    li = Listing.model_construct(state="NC", county="Dare", parcel_id="054913144650", raw={},
                                 listing_type=ListingType.UNKNOWN)
    sess = _FakeSession({"geoserver": wfs_json, "taxcert.php": bills_html})
    stats = m.enrich_dare_tax_search([li], session=sess)
    assert stats == {"eligible": 1, "fetched": 1, "qualified": 0, "two_year_written": 1,
                     "fetch_errors": 0, "crosswalked": 1, "crosswalk_misses": 0}
    assert li.raw[m.SRC_KEY]["bills"]
    assert li.raw[m.SRC_KEY]["tax_parcel"] == "014822090"
    # build_block()'s identity arg stays the row's OWN parcel_id (the PIN) -- module docstring of
    # enrich_dare_tax_search(): the 9-digit value is only ever used for the live fetch itself.
    assert li.raw[m.TWO_YEAR_KEY]["is_two_year_plus"] is False


def test_enrich_skips_a_12digit_pin_that_fails_to_crosswalk():
    """A PIN with no single matching WFS feature (no match, or an ambiguous 2+ match) is left
    exactly alone -- counted in crosswalk_misses, never fetched, raw left untouched. Replaces
    the pre-crosswalk "skip every 12-digit row" test for the one 12-digit case still skipped."""
    no_match_json = '{"features": []}'
    li = Listing.model_construct(state="NC", county="Dare", parcel_id="999999999999", raw={},
                                 listing_type=ListingType.UNKNOWN)
    stats = m.enrich_dare_tax_search([li], session=_FakeSession({"geoserver": no_match_json}))
    assert stats == {"eligible": 1, "fetched": 0, "qualified": 0, "two_year_written": 0,
                     "fetch_errors": 0, "crosswalked": 0, "crosswalk_misses": 1}
    assert m.SRC_KEY not in li.raw


def test_enrich_counts_a_crosswalk_network_failure_as_a_fetch_error_not_a_crash():
    class _RaisingSession:
        def get(self, *a, **k):
            raise RuntimeError("connection reset")

    li = Listing.model_construct(state="NC", county="Dare", parcel_id="987309166326", raw={},
                                 listing_type=ListingType.UNKNOWN)
    stats = m.enrich_dare_tax_search([li], session=_RaisingSession())
    assert stats["eligible"] == 1
    assert stats["fetch_errors"] == 1
    assert stats["crosswalked"] == 0
    assert stats["fetched"] == 0
    assert m.SRC_KEY not in li.raw
