"""enrichment_davie_tax_search.py's pure parsing against real captured responses (2026-12-03,
tests/fixtures/davie_tax_search_*.html). See that module's docstring for the live site shape."""
from __future__ import annotations

from pathlib import Path

from foreclosure_scraper import enrichment_davie_tax_search as m
from foreclosure_scraper.models import Listing, ListingType

FIXTURES = Path(__file__).parent / "fixtures"
MULTIYEAR_HTML = (FIXTURES / "davie_tax_search_multiyear.html").read_text()
NORESULTS_HTML = (FIXTURES / "davie_tax_search_noresults.html").read_text()
PAGER_HTML = (FIXTURES / "davie_tax_search_pager.html").read_text()


def test_parses_a_real_multiparcel_result():
    rows = m._parse_rows(MULTIYEAR_HTML)
    by_year = {r["year"]: r for r in rows}
    assert set(by_year) == {2021, 2022, 2023, 2024, 2025, 2026}
    # every row is the SAME one parcel (FREEMAN MICHAEL's only parcel in this fixture) --
    # the <br/>-joined Property ID cell must split into exactly these two tokens, not one
    # smashed-together string.
    for r in rows:
        assert r["property_id_tokens"] == {"L600000064", "5766077390"}
        assert r["property_id_raw"] == "L600000064 5766077390"
    assert by_year[2021]["status"] == "paid" and by_year[2021]["total_due"] is None
    assert by_year[2023]["status"] == "unpaid" and by_year[2023]["total_due"] == 5.62
    assert by_year[2024]["total_due"] == 210.80
    assert by_year[2025]["total_due"] == 265.16
    assert by_year[2026]["total_due"] == 231.77


def test_parses_no_records_found_as_empty():
    assert m._parse_rows(NORESULTS_HTML) == []


def test_has_next_page_true_only_with_a_real_pager_link():
    assert m.has_next_page(PAGER_HTML)
    assert not m.has_next_page(MULTIYEAR_HTML)   # 6 rows, one page -- no pager markup at all
    assert not m.has_next_page(NORESULTS_HTML)
    assert not m.has_next_page("")


def test_rows_for_parcel_matches_by_exact_normalized_token_not_substring():
    rows = m._parse_rows(MULTIYEAR_HTML)
    assert len(m.rows_for_parcel(rows, "L600000064")) == 6
    assert len(m.rows_for_parcel(rows, "5766077390")) == 6
    # a dash/case variant of the SAME id still matches (_norm_id)
    assert len(m.rows_for_parcel(rows, "l-600000064")) == 6
    # a DIFFERENT, merely-similar id must never match (no prefix/substring leakage)
    assert m.rows_for_parcel(rows, "L60000006") == []
    assert m.rows_for_parcel(rows, "576607739") == []
    assert m.rows_for_parcel(rows, "") == []


def test_split_owner_name_requires_two_tokens():
    assert m.split_owner_name("FREEMAN MICHAEL") == ("FREEMAN", "MICHAEL")
    assert m.split_owner_name("WEST WILLIE MAY SCOTT") == ("WEST", "WILLIE")
    assert m.split_owner_name("FREEMAN") is None
    assert m.split_owner_name("") is None
    assert m.split_owner_name(None) is None


def test_parcel_shape_ok_accepts_both_live_confirmed_schemes():
    assert m.parcel_shape_ok("L600000064")          # alpha Map/Sub/Blk/Lot scheme
    assert m.parcel_shape_ok("I5-000-00-024")        # same scheme, with dashes
    assert m.parcel_shape_ok("5872806772")           # bare 10-digit NCPIN-local scheme
    assert not m.parcel_shape_ok("123456")           # too short for either shape
    assert not m.parcel_shape_ok("")
    assert not m.parcel_shape_ok(None)


def test_eligible_requires_nc_davie_with_shape_matched_parcel_and_two_token_owner():
    good = Listing.model_construct(state="NC", county="Davie", parcel_id="L600000064",
                                   owner_name="FREEMAN MICHAEL", raw={})
    assert m._eligible(good)

    wrong_state = Listing.model_construct(state="SC", county="Davie", parcel_id="L600000064",
                                          owner_name="FREEMAN MICHAEL", raw={})
    assert not m._eligible(wrong_state)

    wrong_county = Listing.model_construct(state="NC", county="Yadkin", parcel_id="L600000064",
                                            owner_name="FREEMAN MICHAEL", raw={})
    assert not m._eligible(wrong_county)

    no_parcel = Listing.model_construct(state="NC", county="Davie", parcel_id=None,
                                        owner_name="FREEMAN MICHAEL", raw={})
    assert not m._eligible(no_parcel)

    one_token_owner = Listing.model_construct(state="NC", county="Davie", parcel_id="L600000064",
                                              owner_name="WS BROTHERS CONSTRUCTION LLC", raw={})
    # three tokens, but this is a company name, not "LAST FIRST" -- still splittable by this
    # module's own rule (first two tokens), so it DOES pass; a genuinely one-token name would not
    assert m._eligible(one_token_owner)
    single_token_owner = Listing.model_construct(state="NC", county="Davie",
                                                  parcel_id="L600000064", owner_name="FREEMAN",
                                                  raw={})
    assert not m._eligible(single_token_owner)

    already_done = Listing.model_construct(
        state="NC", county="Davie", parcel_id="L600000064", owner_name="FREEMAN MICHAEL",
        raw={"davie_delinquent_tax": {"bills": []}})
    assert not m._eligible(already_done)


class _FakeSession:
    """Returns the multi-year fixture for the GET, and the same fixture again for the POST --
    enough to exercise enrich_davie_tax_search() end to end without a real network call."""

    def __init__(self, html: str):
        self._html = html

    def get(self, *a, **k):
        return _FakeResp(self._html)

    def post(self, *a, **k):
        return _FakeResp(self._html)


class _FakeResp:
    def __init__(self, text: str):
        self.text = text


def test_enrich_writes_davie_delinquent_tax_and_qualifies_multi_year():
    """This fixture's parcel has exactly TWO matured delinquent years on file (2024 $210.80,
    2025 $265.16; 2023's $5.62 and 2026's $231.77 are present too but 2026 is not yet matured --
    tax_calendar handles that distinction, not this module) -- enough for build_block()'s
    MIN_YEARS=2 gate to qualify it as multi-year delinquent."""
    li = Listing.model_construct(state="NC", county="Davie", parcel_id="L600000064",
                                 owner_name="FREEMAN MICHAEL", raw={},
                                 listing_type=ListingType.UNKNOWN)
    stats = m.enrich_davie_tax_search([li], session=_FakeSession(MULTIYEAR_HTML))
    assert stats["eligible"] == 1 and stats["fetched"] == 1 and stats["fetch_errors"] == 0
    assert stats["qualified"] == 1 and stats["two_year_written"] == 1 and stats["no_match"] == 0
    assert len(li.raw[m.SRC_KEY]["bills"]) == 6
    assert li.raw[m.RAW_KEY]["years_delinquent"] >= 2
    assert li.raw[m.TWO_YEAR_KEY]["is_two_year_plus"] is True


def test_enrich_skips_a_different_parcel_of_the_same_owner_not_mismatches_it():
    """FREEMAN MICHAEL's own fixture only ever shows ONE parcel (L600000064) -- a row that
    claims a DIFFERENT parcel for that same owner name must find no match, not silently borrow
    the wrong parcel's bills. This fixture has no pager at all (has_next_page() is False), so
    the read is a confident, complete one -- the row IS written, as a genuine empty result,
    never a multi_year_delinquent_tax block."""
    li = Listing.model_construct(state="NC", county="Davie", parcel_id="9999999999",
                                 owner_name="FREEMAN MICHAEL", raw={},
                                 listing_type=ListingType.UNKNOWN)
    stats = m.enrich_davie_tax_search([li], session=_FakeSession(MULTIYEAR_HTML))
    assert stats["no_match"] == 1 and stats["possibly_truncated"] == 0
    assert li.raw[m.SRC_KEY]["bills"] == []
    assert m.RAW_KEY not in li.raw


def test_enrich_never_writes_a_possibly_truncated_absence():
    """A fixture whose owner search found rows for OTHER parcels and ALSO shows a next-page
    pager must be skipped entirely for a row whose own parcel isn't among them -- writing even
    an empty SRC_KEY block here would look like a confident "not found" the module cannot
    actually back up (module doc, PAGINATION)."""
    paged_html = MULTIYEAR_HTML.replace("</table>", PAGER_HTML.strip() + "</table>")
    li = Listing.model_construct(state="NC", county="Davie", parcel_id="9999999999",
                                 owner_name="FREEMAN MICHAEL", raw={},
                                 listing_type=ListingType.UNKNOWN)
    stats = m.enrich_davie_tax_search([li], session=_FakeSession(paged_html))
    assert stats["no_match"] == 1 and stats["possibly_truncated"] == 1
    assert m.SRC_KEY not in li.raw
    assert m.RAW_KEY not in li.raw
    assert m.TWO_YEAR_KEY not in li.raw


def test_enrich_respects_max_rows():
    rows = [Listing.model_construct(state="NC", county="Davie", parcel_id="L600000064",
                                    owner_name="FREEMAN MICHAEL", raw={},
                                    listing_type=ListingType.UNKNOWN) for _ in range(5)]
    stats = m.enrich_davie_tax_search(rows, session=_FakeSession(MULTIYEAR_HTML), max_rows=2)
    assert stats["fetched"] == 2
    assert stats["eligible"] == 3  # the loop still counts eligibility before the max_rows cutoff
