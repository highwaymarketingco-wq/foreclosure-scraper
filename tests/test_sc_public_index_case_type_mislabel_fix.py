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
    JUDGMENT_LIEN_SOURCE,
    SCPublicIndexScraper,
    _names_a_minor as _names_a_minor_national,
    _parse_search_results,
    charleston_lane,
)

_NATIONAL_GRID_HEAD = """
  <tr><th>Name</th><th>Party Type</th><th>Case Number</th><th>Filed Date</th>
      <th>Case Status</th><th>Disposition Date</th><th>Type</th><th>Subtype</th></tr>
"""


def _national_row(case_no: str, defendant: str, subtype: str = "",
                   case_type: str = "Common Pleas") -> str:
    return f"""
      <tr>
        <td>{defendant}</td><td>Defendant</td><td>{case_no}</td>
        <td>05/01/2026</td><td>Active</td><td></td>
        <td>{case_type}</td><td>{subtype}</td>
      </tr>
    """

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
    """2026-12-22 lien_claim correction: a judgment subtype is lien evidence --
    the same JUDGMENT_LIEN_SOURCE/DISTRESSED path the national parser's
    Charleston judgment lane uses -- not a plain LIS_PENDENS entry."""
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200004", "Smith John", "Transcript Judg 740") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.DISTRESSED
    assert li.source == JUDGMENT_LIEN_SOURCE
    assert "foreclosure_stage" not in li.raw["court"]


def test_civil_non_foreclosure_subtype_becomes_unknown_not_lien_claim():
    """2026-12-22 operator correction: a pending debt suit (or accident, contract,
    injury case) is real court activity against the defendant, but it is not a
    claim of any kind on the property -- LIEN_CLAIM is reserved for an actual
    lien on the property (mechanic's/contractor's/supplier's/HOA). The generic
    bucket is UNKNOWN, unscored, with the real subtype preserved as a fact."""
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200005", "Smith John", "Debt Collection 110") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.UNKNOWN
    assert li.raw["court"]["civil_case_subtype"] == "Debt Collection 110"
    assert li.raw["court"]["not_a_lead_reason"] == "civil case, not a property matter"
    # The real subtype is still kept verbatim too, same as before this change.
    assert li.raw["court"]["subtype"] == "Debt Collection 110"


def test_mechanics_lien_subtype_stays_lien_claim():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200020", "Smith John", "Mechanic's Lien 460") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    assert listings[0].listing_type == ListingType.LIEN_CLAIM


def test_condemnation_subtype_gets_caution_flag():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200021", "Smith John", "Condemnation 490") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.UNKNOWN
    assert li.raw["court"]["caution_flag"] is True


def test_forfeiture_subtype_unscored_with_its_own_reason():
    html = f"<table id='ContentPlaceHolder1_SearchResults'>{_GRID_HEAD}" + \
        _row("2026CP4200022", "Smith John", "Forfeiture 480") + "</table>"
    listings = _parse_results(html, "Spartanburg", "Common Pleas")
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.UNKNOWN
    assert li.raw["court"]["not_a_lead_reason"] == "forfeiture case, not a property matter"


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


# --------------------------------------------------------------------------- #
# 2026-12-22 Hermes case-type capture: the 44-county nodriver lane's own grid
# already exposes Type/Subtype headers (confirmed live in 5 counties), so
# _parse_search_results now reads them by header, same shape Charleston already
# returns, and _to_listings drives listing_type from them -- narrower than the
# county scraper's own mapping: only a literal Foreclosure 420 subtype is a
# scored foreclosure lead; a judgment subtype is lien evidence via the same
# JUDGMENT_LIEN_SOURCE/DISTRESSED path Charleston's own judgment lane uses;
# every other civil subtype is unscored lien_claim.
# --------------------------------------------------------------------------- #


def test_parse_search_results_reads_type_and_subtype_headers_when_present():
    html = f"<table>{_NATIONAL_GRID_HEAD}<tr><td>pad</td></tr>" + \
        _national_row("2026CP4200010", "Smith John", "Foreclosure 420") + "</table>"
    cases = _parse_search_results(html)
    assert len(cases) == 1
    assert cases[0]["case_type"] == "Common Pleas"
    assert cases[0]["subtype"] == "Foreclosure 420"


def test_parse_search_results_degrades_gracefully_with_no_header_row():
    """A grid with no <th> row at all (today's shape, or a county that still
    lacks the columns) must keep converting exactly as before -- no case_type/
    subtype keys, not a crash or a dropped row."""
    html = """
      <table>
        <tr><td>pad</td></tr>
        <tr><td>pad</td></tr>
        <tr><td>Smith John</td><td>Defendant</td><td>2026CP4200011</td>
            <td>05/01/2026</td><td>Active</td><td></td></tr>
      </table>
    """
    cases = _parse_search_results(html)
    assert len(cases) == 1
    assert "case_type" not in cases[0]
    assert "subtype" not in cases[0]


def test_national_foreclosure_420_subtype_is_scored_lis_pendens_with_stage():
    html = f"<table>{_NATIONAL_GRID_HEAD}<tr><td>pad</td></tr>" + \
        _national_row("2026CP4200012", "Smith John", "Foreclosure 420") + "</table>"
    cases = _parse_search_results(html)
    for c in cases:
        c["_county"] = "richland"
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.LIS_PENDENS
    assert li.source == "national.sc_public_index"
    assert li.raw["sc_public_index"]["foreclosure_stage"] == "suit filed"


def test_national_judgment_subtype_becomes_lien_evidence_not_lis_pendens():
    """Narrower than the county scraper: a judgment subtype is lien evidence
    here, not a scored foreclosure-lane lead -- also exercises the abbreviated
    "Judg" form (Transcript Judg 740), which charleston_lane's old full-word
    "judgment" check missed."""
    html = f"<table>{_NATIONAL_GRID_HEAD}<tr><td>pad</td></tr>" + \
        _national_row("2026CP4200013", "Smith John", "Transcript Judg 740") + "</table>"
    cases = _parse_search_results(html)
    for c in cases:
        c["_county"] = "richland"
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.DISTRESSED
    assert li.source == JUDGMENT_LIEN_SOURCE


def test_national_other_civil_subtype_is_unscored_unknown():
    """Same correction as the county scraper's test above -- the two must map
    identically (classify_sc_subtype, shared)."""
    html = f"<table>{_NATIONAL_GRID_HEAD}<tr><td>pad</td></tr>" + \
        _national_row("2026CP4200014", "Smith John", "Debt Collection 110") + "</table>"
    cases = _parse_search_results(html)
    for c in cases:
        c["_county"] = "richland"
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert len(listings) == 1
    li = listings[0]
    assert li.listing_type == ListingType.UNKNOWN
    assert li.raw["sc_public_index"]["subtype"] == "Debt Collection 110"
    assert li.raw["sc_public_index"]["civil_case_subtype"] == "Debt Collection 110"
    assert li.raw["not_a_lead_reason"] == "civil case, not a property matter"


def test_national_minor_settlement_subtype_never_becomes_a_board_row():
    html = f"<table>{_NATIONAL_GRID_HEAD}<tr><td>pad</td></tr>" + \
        _national_row("2026CP4200015", "Smith John", "Minor Settlement 730") + "</table>"
    cases = _parse_search_results(html)
    for c in cases:
        c["_county"] = "richland"
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert listings == []


def test_national_row_with_no_subtype_falls_back_to_lis_pendens_unchanged():
    """No Subtype column (header missing, or county genuinely lacks it): keeps
    today's blanket behavior -- no regression for a row the new capture can't
    read yet."""
    cases = [{
        "name": "Smith John", "role": "Defendant", "case_number": "2026CP4200016",
        "date_filed": "05/01/2026", "status": "Active", "date_disposed": "",
        "_county": "richland",
    }]
    scraper = SCPublicIndexScraper()
    listings = scraper._to_listings(cases)
    assert len(listings) == 1
    assert listings[0].listing_type == ListingType.LIS_PENDENS


def test_charleston_lane_catches_abbreviated_judg_subtype():
    """"judgment" alone missed SC's own abbreviated subtypes (Transcript Judg
    740 / Magistrate Judg 720) -- "judg" catches both forms."""
    assert charleston_lane("Transcript Judg 740") == "judgment"
    assert charleston_lane("Magistrate Judg 720") == "judgment"
    assert charleston_lane("Conf Judgment 770") == "judgment"
