"""counties_nc.nc_rowan_cott -- Rowan County NC Cott eSearch.

2026-10-13 source-completeness audit (Pattern C, Register-of-Deeds family):
the previous version of this scraper never actually reached the real site.
rod.rowancountync.gov/external redirects straight to a login page
(``Login.aspx``), which the old code's WAF-sniff (looking for "challenge"/
"turnstile"/"aws-waf" text) never matched, so it fell through to generic
date-input selectors against a page with no search form at all -- a silent,
permanent zero.

Live-verified 2026-10-13: the login page's "Sign in as a Guest" button grants
full, free, anonymous access (no CAPTCHA, no credentials) to the Date Range
search, a real results grid (ASP.NET GridView, NOT the generic ``table tr``
the old code guessed at), and a per-document "Document Details" page with the
richer grantor/grantee/returned-to/property-description fields the audit's
Cherokee finding was named for. These tests pin the new HTML parsing against
real, structurally-accurate fragments captured live from the real site
(trimmed for fixture size; field values/IDs are real).
"""
from __future__ import annotations

from foreclosure_scraper.scrapers.counties_nc import nc_rowan_cott as mod

# Trimmed but structurally real fragment of a Date Range search result grid
# (live-captured 2026-10-13, table id
# "ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments").
# Real column order: #, Date Filed, Index, Kind, Grantor, Grantee,
# Description, License Number (link), Book/Page (link), Ref, Amount, Images.
_RESULTS_HTML = """
<html><body>
<table id="ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments">
<tbody>
<tr class="cottPagedGridViewHeaderStyle">
<th>&nbsp;</th><th>Date Filed</th><th>Index</th><th>Kind</th><th>Grantor</th>
<th>Grantee</th><th>Description</th><th>License Number</th><th>Book/Page</th>
<th>Ref</th><th>Amount</th><th>Images</th><th></th>
</tr>
<tr tabindex="-1" class="cottPagedGridViewRowStyle">
<td>1</td><td align="center">09/14/2026</td><td>CRP</td><td>D/T</td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">ROWELL, SCOTT E.</td></tr>
<tr><td colspan="2">ROWELL, CAROLYN H</td></tr>
</tbody></table></div></td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">TRUIST BANK</td></tr>
</tbody></table></div></td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">EAST ALEXANDER HGTS CH GR Blk:C Lot:6</td></tr>
<tr><td colspan="2">PART IV</td></tr>
</tbody></table></div></td>
<td align="center"><a id="ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments_ctl02_lbDocument_FileNumberWithSuffix" href="javascript:void(0)"></a></td>
<td align="center"><a id="ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments_ctl02_lbDocument_BookPageSuffix" href="javascript:void(0)"> 1490 / 741</a></td>
<td align="center"><div><table width="100%"><tbody><tr><td colspan="2">&nbsp;</td></tr></tbody></table></div></td>
<td align="center">&nbsp;</td>
<td align="center">6</td>
</tr>
<tr tabindex="-1" class="cottPagedGridViewAltRowStyle">
<td>18</td><td align="center">09/14/2026</td><td>CRP</td><td>DEED</td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">NVR, INC.</td></tr>
</tbody></table></div></td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">DEADWILEY, JAYLAN D.</td></tr>
</tbody></table></div></td>
<td><div><table width="100%"><tbody>
<tr><td colspan="2">Parcel ID: 124-B-187-</td></tr>
<tr><td colspan="2">LIBERTY GROVE Lot:187</td></tr>
</tbody></table></div></td>
<td align="center"><a id="ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments_ctl19_lbDocument_FileNumberWithSuffix" href="javascript:void(0)"></a></td>
<td align="center"><a id="ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments_ctl19_lbDocument_BookPageSuffix" href="javascript:void(0)"> 1490 / 758</a></td>
<td align="center"><div><table width="100%"><tbody><tr><td colspan="2">&nbsp;</td></tr></tbody></table></div></td>
<td align="center">&nbsp;</td>
<td align="center">2</td>
</tr>
</tbody>
</table>
</body></html>
"""

# A page with NO results table at all (e.g. the login page the old code got
# stuck on, or an empty search) -- must parse to [], not raise.
_LOGIN_PAGE_HTML = """
<html><head><title>eSearch | Account Sign In</title></head><body>
<form><input type="text" name="UserID" /><input type="password" name="Password" />
<button type="submit">Sign in as a Guest</button></form>
</body></html>
"""

# Trimmed but structurally real fragment of a Document Details page
# (live-captured 2026-10-13 for book/page 1490/758, the NVR -> Deadwiley DEED
# above): Returned To filer address, Grantors/Grantees party tables, Property
# Information (parcel + legal description).
_DETAIL_HTML = """
<html><body>
<div id="ctl00_cphMain_divReturnToInformation">
<table id="ctl00_cphMain_gvReturnToInformation">
<tr class="GridView_Header"><th>Returned To</th><th>Address</th><th>Address (2)</th><th>City</th><th>State</th><th>ZIP</th></tr>
<tr class="GridView_Row"><td>NELSON &amp; GALBREATH LLC</td><td>131 FALLS STREET</td><td>SUITE 101</td><td>GREENVILLE</td><td>SC</td><td>29601</td></tr>
</table>
</div>
<div>
<table id="ctl00_cphMain_gvParties1" class="detailsGrid">
<tr class="GridView_Header"><th>GRANTORS</th></tr>
<tr class="GridView_Row"><td>NVR, INC.</td></tr>
</table>
</div>
<div>
<table id="ctl00_cphMain_gvParties2" class="detailsGrid">
<tr class="GridView_Header"><th>GRANTEES</th></tr>
<tr class="GridView_Row"><td>DEADWILEY, JAYLAN D.</td></tr>
</table>
</div>
<div id="ctl00_cphMain_divPropertyInformation">
<table id="ctl00_cphMain_gvProperty" class="detailsGrid">
<tr class="GridView_Header"><th>Property Information</th></tr>
<tr class="GridView_Row"><td><b>Parcel ID:</b> 124-B-187-<br />LIBERTY GROVE Lot:187 <br />PH1A MAP1<br /></td></tr>
</table>
</div>
</body></html>
"""


def test_parse_results_reads_real_grid_rows():
    rows = mod._parse_results(_RESULTS_HTML)
    assert len(rows) == 2

    r0 = rows[0]
    assert r0["date_filed"] == "09/14/2026"
    assert r0["index_type"] == "CRP"
    assert r0["kind"] == "D/T"
    assert r0["grantors"] == ["ROWELL, SCOTT E.", "ROWELL, CAROLYN H"]
    assert r0["grantees"] == ["TRUIST BANK"]
    assert "EAST ALEXANDER HGTS CH GR Blk:C Lot:6" in r0["description"]
    assert r0["book_page"] == "1490 / 741"
    assert r0["images_count"] == 6
    assert r0["detail_link_id"] == (
        "ctl00_cphMain_tcMain_tpInstruments_ucInstrumentsGridV2_cpgvInstruments_ctl02_lbDocument_BookPageSuffix"
    )

    r1 = rows[1]
    assert r1["kind"] == "DEED"
    assert r1["book_page"] == "1490 / 758"
    assert r1["images_count"] == 2


def test_parse_results_on_login_page_returns_empty():
    """Regression pin: the old scraper got stuck on exactly this page (a
    login screen, not a WAF challenge) and silently "succeeded" with 0 rows
    forever. The new parser must recognize there's no results grid here."""
    assert mod._parse_results(_LOGIN_PAGE_HTML) == []


def test_parse_detail_reads_returned_to_parties_and_property():
    detail = mod._parse_detail(_DETAIL_HTML)
    assert detail["returned_to"]["returned_to"] == "NELSON & GALBREATH LLC"
    assert detail["returned_to"]["city"] == "GREENVILLE"
    assert detail["returned_to"]["state"] == "SC"
    assert detail["grantors"] == ["NVR, INC."]
    assert detail["grantees"] == ["DEADWILEY, JAYLAN D."]
    assert "124-B-187" in detail["property_info"]
    assert "LIBERTY GROVE" in detail["property_info"]


def test_to_listing_without_detail_falls_back_to_grid_values():
    rows = mod._parse_results(_RESULTS_HTML)
    li = mod._to_listing("counties_nc.nc_rowan_cott", rows[0])
    assert li.county == "Rowan"
    assert li.state == "NC"
    assert li.case_number == "1490 / 741"
    assert li.owner_name == "TRUIST BANK"
    assert li.plaintiff == "ROWELL, SCOTT E.; ROWELL, CAROLYN H"
    assert li.raw["doc_type"] == "D/T"
    assert li.raw["book_page"] == "1490 / 741"
    assert li.raw["rowan_detail"]["images_count"] == 6
    # No detail fetched for this row -- detail-only sub-keys stay None, not crashed.
    assert li.raw["rowan_detail"]["returned_to"] is None


def test_to_listing_with_detail_prefers_document_details_fields():
    rows = mod._parse_results(_RESULTS_HTML)
    row = rows[1]
    row["detail"] = mod._parse_detail(_DETAIL_HTML)
    row["detail_url"] = (
        "https://rod.rowancountync.gov/external/LandRecords/protected/"
        "DocumentDetails.aspx?BaseFileNumb=qCmKiJCTK2Y%3d&ImageID=NNczUE5tLNg%3d"
    )
    li = mod._to_listing("counties_nc.nc_rowan_cott", row)
    assert li.owner_name == "DEADWILEY, JAYLAN D."
    assert li.plaintiff == "NVR, INC."
    assert li.legal_description is not None and "124-B-187" in li.legal_description
    assert li.raw["rowan_detail"]["returned_to"]["returned_to"] == "NELSON & GALBREATH LLC"
    assert li.raw["rowan_detail"]["detail_url"] == row["detail_url"]
    assert li.source_url == row["detail_url"]


# ---------------------------------------------------------------------- 2026-12-02 CORRECTION tests
#
# See the module docstring's 2026-12-02 CORRECTION: fetch() used to discard every non-deed row
# (mortgages, liens, judgments, satisfactions) before building a Listing from it, even though the
# search above it already fetched every one of those kinds on every run (Kind is left unselected
# at the search level -- see the module docstring's live-verification evidence). These tests pin
# that every row -- not just deed rows -- now gets a Listing with a raw['rod'] block, classified
# through the SAME shared rod/classify.classify_rod_docs() every other ROD county in this codebase
# (Gaston/CCHS/Aumentum/Spartanburg) uses, instead of being silently thrown away.

def test_is_deed_kind_still_distinguishes_deed_from_non_deed():
    """_is_deed_kind is no longer a Listing-building filter (see fetch()'s own 2026-12-02
    CORRECTION comment) but it still drives that log line's deed/non-deed split, so it must still
    correctly separate Rowan's real deed-conveyance Kind codes from everything else."""
    assert mod._is_deed_kind("DEED") is True
    assert mod._is_deed_kind("TRS/D") is True
    assert mod._is_deed_kind("EXR/ DEED") is True
    assert mod._is_deed_kind("D/T") is False       # Deed of Trust -- a mortgage, not a conveyance
    assert mod._is_deed_kind("LIEN") is False
    assert mod._is_deed_kind("SAT") is False
    assert mod._is_deed_kind(None) is False


def test_to_listing_stamps_raw_rod_for_a_deed_row():
    """A plain deed row's raw['rod'] correctly shows a checked, non-adverse instrument -- the same
    shape atty_rod_lien_checked/liens read, just correctly negative for a deed."""
    rows = mod._parse_results(_RESULTS_HTML)
    li = mod._to_listing("counties_nc.nc_rowan_cott", rows[1])      # kind == "DEED"
    rod = li.raw["rod"]
    assert rod["instrument_count"] == 1
    assert rod["kinds"] == {"DEED": 1}
    assert rod["has_adverse_lien"] is False
    assert rod["has_mortgage"] is False
    assert rod["source"] == "rowan_cott"


def test_to_listing_stamps_raw_rod_for_a_mortgage_row():
    """The REAL regression this fix closes: a D/T (Deed of Trust = mortgage) row -- previously
    discarded by fetch()'s _is_deed_kind filter before any Listing was ever built from it -- now
    gets a Listing whose raw['rod'] correctly flags has_mortgage."""
    rows = mod._parse_results(_RESULTS_HTML)
    li = mod._to_listing("counties_nc.nc_rowan_cott", rows[0])      # kind == "D/T"
    assert mod._is_deed_kind(rows[0]["kind"]) is False               # confirms this WAS being discarded
    rod = li.raw["rod"]
    assert rod["instrument_count"] == 1
    assert rod["has_mortgage"] is True
    assert rod["has_adverse_lien"] is False
    assert rod["mortgage_count"] == 1


def test_to_listing_stamps_raw_rod_adverse_for_lien_and_judgment_kinds():
    """A real lien/judgment Kind (this ROD office indexes both under CONSOLIDATED REAL PROPERTY,
    per the module docstring) classifies as has_adverse_lien -- the positive signal
    scripts/gap_matrix.py's checked_columns()/positive_columns() read for the "liens" column."""
    for kind in ("LIEN", "JUDGMENT", "TAX LIEN"):
        row = {"kind": kind, "date_filed": "09/14/2026", "grantors": ["SMITH, JOHN"],
               "grantees": ["ACME FINANCE"], "book_page": "100/200"}
        li = mod._to_listing("counties_nc.nc_rowan_cott", row)
        rod = li.raw["rod"]
        assert rod["has_adverse_lien"] is True, (kind, rod)
        assert rod["instrument_count"] == 1


def test_to_listing_stamps_raw_rod_satisfaction_count_for_sat_kind():
    """A satisfaction/release Kind is still a real, checked ROD instrument (instrument_count=1,
    satisfying atty_rod_lien_checked) even though it is not itself an adverse lien."""
    row = {"kind": "SAT", "date_filed": "09/14/2026", "grantors": ["BANK"],
           "grantees": ["SMITH, JOHN"], "book_page": "100/201"}
    li = mod._to_listing("counties_nc.nc_rowan_cott", row)
    rod = li.raw["rod"]
    assert rod["instrument_count"] == 1
    assert rod["satisfaction_count"] == 1
    assert rod["has_adverse_lien"] is False


def test_rod_doc_for_row_parses_the_filed_date():
    """_rod_doc_for_row parses date_filed ("MM/DD/YYYY", this grid's own format) into a real
    datetime so classify_rod_docs()'s newest-first sort and instruments[]["date"] both work;
    an unparseable or missing date degrades to None rather than raising."""
    doc = mod._rod_doc_for_row({"date_filed": "09/14/2026", "kind": "DEED"}, [], [])
    assert doc.recorded_date is not None
    assert doc.recorded_date.year == 2026 and doc.recorded_date.month == 9 and doc.recorded_date.day == 14

    bad = mod._rod_doc_for_row({"date_filed": "not-a-date", "kind": "DEED"}, [], [])
    assert bad.recorded_date is None

    missing = mod._rod_doc_for_row({"kind": "DEED"}, [], [])
    assert missing.recorded_date is None
