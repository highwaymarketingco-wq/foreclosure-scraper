"""2026-12-22 case-type mislabel fix: criminal and minor-party SC Public Index
cases are never written as board rows, and Common Pleas listing_type is driven
by subtype rather than a blanket lis_pendens for every case."""
from __future__ import annotations

from foreclosure_scraper.models import ListingType
from foreclosure_scraper.scrapers.counties_sc.sc_public_index import (
    _names_a_minor as _names_a_minor_counties,
    _parse_results,
)
from foreclosure_scraper.scrapers.national.sc_public_index import (
    SCPublicIndexScraper,
    _names_a_minor as _names_a_minor_national,
)

_GRID_HEAD = """
  <tr><th>Case Number</th><th>Filed Date</th><th>Case Status</th>
      <th>Type</th><th>Subtype</th><th>Party Type</th><th>Name</th></tr>
"""


def _row(case_no: str, defendant: str, subtype: str, case_type: str = "Common Pleas",
         plaintiff: str = "Lender LLC") -> str:
    return f"""
      <tr class="standardRow">
        <td title="{plaintiff} VS {defendant}"><a>{case_no}</a></td>
        <td>05/01/2026</td>
        <td>Active</td>
        <td>{case_type}</td>
        <td>{subtype}</td>
        <td>Defendant</td>
        <td>{defendant}</td>
      </tr>
    """


def test_criminal_case_never_becomes_a_board_row():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2024A4210203108", "John Lankford Minor Jr", "180 Day Track",
             case_type="Criminal-Clerk") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Criminal-Clerk")
    assert listings == []


def test_minor_settlement_subtype_never_becomes_a_board_row():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200001", "Smith John", "Minor Settlement 730") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert listings == []


def test_minor_name_token_never_becomes_a_board_row():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200002", "A Minor, Tg", "Debt Collection 110") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert listings == []


def test_lankford_minor_surname_is_not_a_false_positive():
    """A real surname containing the word Minor must not trip the name-redaction
    token check -- only the court's own "<single initial> Minor" form should."""
    assert not _names_a_minor_counties("John Lankford Minor Jr")
    assert not _names_a_minor_national("John Lankford Minor Jr")
    assert _names_a_minor_counties("A Minor, Tg")
    assert _names_a_minor_counties("H Minor, C")
    assert _names_a_minor_national("A Minor Under Eighteen, N.J.")


def test_foreclosure_subtype_enters_foreclosure_lane_as_suit_filed():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200003", "Smith John", "Foreclosure 420") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.LIS_PENDENS
    assert li.raw["court"]["foreclosure_stage"] == "suit filed"


def test_other_foreclosure_relevant_subtype_stays_lis_pendens_without_stage():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200004", "Smith John", "Transcript Judg 740") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.LIS_PENDENS
    assert "foreclosure_stage" not in li.raw["court"]


def test_civil_non_foreclosure_subtype_becomes_lien_claim_not_lis_pendens():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200005", "Smith John", "Debt Collection 110") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.LIEN_CLAIM
    # The real subtype is kept as a typed fact even though it's not a lead signal.
    assert li.raw["court"]["subtype"] == "Debt Collection 110"


def test_national_lane_drops_minor_named_case_before_to_listings():
    cases = [{
        "name": "A Minor, Tg", "role": "Defendant", "case_number": "2026CP4200006",
        "date_filed": "05/01/2026", "status": "Active", "date_disposed": "",
    }]
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert listings == []


def test_national_lane_keeps_a_normal_name():
    cases = [{
        "name": "Smith John", "role": "Defendant", "case_number": "2026CP4200007",
        "date_filed": "05/01/2026", "status": "Active", "date_disposed": "",
    }]
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert len(listings) == 1
