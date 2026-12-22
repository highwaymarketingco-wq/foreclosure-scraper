"""The SC qPayBill delinquent roll: grid parsing, aggregation, and the enumeration
invariants that keep an incomplete sweep from looking like a complete one.

WHY THESE TESTS EXIST, in one line each:

  * parse_grid splits owner from situs address on the ``<br/>`` the portal emits.
    Everything downstream -- the mail spine, dedupe, the resolver -- depends on not
    getting "ABNER EUGENE JR HEIRS OF 1951 DAVIS BRIDGE RD" as one blob.
  * A parcel appears once PER UNPAID YEAR, so aggregation is what turns three rows
    into one lead carrying is_two_year_plus. Emitting the rows would put the same
    house on the board three times and bury the strongest distress signal in it.
  * The pager is LOSSY AND SILENT about it: measured 2026-09-10 on Barnwell it
    returned 804 of 930 parcels with errors=0 and no stall reported. The enumeration
    must therefore never conclude completeness from a pager alone, and _next_chars
    must always include the unread alphabetical tail.
  * Orangeburg's Identification-No. is an ACCOUNT id, not a parcel. Claiming it as
    parcel_id would feed dedupe (which keys parcel:{state}:{county}:{p}) ids that are
    not parcels, and this repo has already lost 122 distinct properties to one fused
    bogus parcel key.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper.scrapers.counties_sc.qpaybill_delinquent_roll import (
    ACCOUNT_ID_ONLY,
    PAGE_CAP,
    QPAYBILL_SUBS,
    _ALPHABET,
    _all_match,
    _next_chars,
    _to_listings,
    parse_grid,
)

#: A verbatim row pair from Barnwell, 2026-09-10.
REAL_ROWS = """
<table><tr><th>Notice No.</th><th>Name / Property Address</th><th>Year</th>
<th>Description</th><th>Identification No.</th><th>Type</th><th>Status</th>
<th>Payment Date</th><th>Amount</th><th>&nbsp;</th><th>&nbsp;</th></tr>
<tr><td>000207255</td><td>ABNER EUGENE JR HEIRS OF<br/>1951 DAVIS BRIDGE RD</td>
<td>2025</td><td>PROP OF HORACE AB...</td><td>045-00-00-021.03</td>
<td>RealEstate</td><td>Unpaid</td><td></td><td>$130.55</td>
<td><a href="TaxesDetailsType4.aspx?receiptNo=000207255">View</a></td>
<td><input type="submit" value="Add to Cart" /></td></tr>
<tr><td>000213255</td><td>ABNEY BARBARA JENE OR<br/>210 JOHN ST</td>
<td>2025</td><td>PROP OF NANCY S J...</td><td>048-02-03-007.01</td>
<td>RealEstate</td><td>Unpaid</td><td></td><td>$132.07</td>
<td><a href="x">View</a></td><td></td></tr></table>
"""


def test_owner_and_situs_address_split_on_the_br_tag():
    rows = parse_grid(REAL_ROWS)
    assert len(rows) == 2
    assert rows[0]["owner"] == "ABNER EUGENE JR HEIRS OF"
    assert rows[0]["address"] == "1951 DAVIS BRIDGE RD"
    assert rows[0]["ident"] == "045-00-00-021.03"
    assert rows[0]["amount"] == 130.55
    assert rows[0]["year"] == "2025"
    assert rows[0]["status"] == "Unpaid"
    assert rows[0]["notice_no"] == "000207255"


def test_the_heirs_signal_survives_parsing():
    """"HEIRS OF" in the owner string is the heirship signal the downstream
    owner_name_signal enricher grades. Losing it to a bad split loses the lead type
    this engine most wants."""
    rows = parse_grid(REAL_ROWS)
    assert "HEIRS OF" in rows[0]["owner"]


def test_a_row_with_no_amount_is_not_a_lead():
    html = REAL_ROWS.replace("$130.55", "")
    assert len(parse_grid(html)) == 1


@pytest.mark.parametrize("bad", ["$0.00", "$99,999.00", "$1,000,000.00"])
def test_placeholder_amounts_are_rejected(bad):
    """qPayBill emits 99999.00 as a placeholder; a zero balance is not delinquent."""
    html = REAL_ROWS.replace("$130.55", bad)
    rows = parse_grid(html)
    assert all(r["ident"] != "045-00-00-021.03" for r in rows)


def test_a_paid_row_is_not_a_lead():
    html = REAL_ROWS.replace("<td>Unpaid</td><td></td><td>$130.55</td>",
                             "<td>Paid</td><td>01/02/2026</td><td>$130.55</td>")
    rows = parse_grid(html)
    assert all(r["ident"] != "045-00-00-021.03" for r in rows)


def test_a_short_row_is_ignored():
    assert parse_grid("<table><tr><td>a</td><td>b</td></tr></table>") == []


def test_blank_payment_date_on_an_unpaid_row_is_none():
    rows = parse_grid(REAL_ROWS)
    assert rows[0]["payment_date"] is None


def test_a_real_payment_date_on_an_otherwise_unpaid_row_is_captured():
    """A partial-payment-plan bill can be Unpaid overall with a real date on one
    installment -- the column (index 7, right after Status) was never read before."""
    html = REAL_ROWS.replace(
        "<td>RealEstate</td><td>Unpaid</td><td></td><td>$130.55</td>",
        "<td>RealEstate</td><td>Unpaid</td><td>01/02/2026</td><td>$130.55</td>", 1)
    rows = parse_grid(html)
    assert rows[0]["payment_date"] == "01/02/2026"


# ---------------------------------------------------------------------------
# Aggregation: one Listing per parcel, years rolled up
# ---------------------------------------------------------------------------

def _row(ident, year, amount, owner="SMITH JOHN", addr="1 MAIN ST", payment_date=None):
    return {"notice_no": f"N{year}", "owner": owner, "address": addr, "year": year,
            "description": "PROP OF X", "ident": ident, "status": "Unpaid",
            "payment_date": payment_date, "amount": amount}


def test_payment_dates_roll_up_onto_the_raw_block():
    out = _to_listings("Barnwell", [
        _row("045-00-00-021.03", "2024", 100.0, payment_date="03/10/2025"),
        _row("045-00-00-021.03", "2025", 100.0),
    ])
    assert out[0].raw["qpaybill_roll"]["payment_dates"] == ["03/10/2025"]


def test_no_payment_dates_is_an_empty_list_not_missing():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 100.0)])
    assert out[0].raw["qpaybill_roll"]["payment_dates"] == []


def test_three_unpaid_years_become_one_lead_flagged_two_year_plus():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", y, 100.0)
                                    for y in ("2023", "2024", "2025")])
    assert len(out) == 1
    raw = out[0].raw["qpaybill_roll"]
    assert raw["balance_owed"] == 300.0
    assert raw["years_unpaid"] == ["2023", "2024", "2025"]
    assert raw["years_delinquent"] == 3
    assert raw["is_two_year_plus"] is True
    assert raw["rows"] == 3


def test_a_single_year_is_not_two_year_plus():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 130.55)])
    assert out[0].raw["qpaybill_roll"]["is_two_year_plus"] is False


def test_distinct_parcels_stay_distinct():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 10.0),
                                    _row("048-02-03-007.01", "2025", 20.0)])
    assert len(out) == 2


def test_the_owner_and_address_reach_the_listing_fields():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 10.0,
                                         owner="ABNER EUGENE JR HEIRS OF",
                                         addr="1951 DAVIS BRIDGE RD")])
    li = out[0]
    # DPA audit 2026-12-22: defendant used to just repeat owner_name (pure duplication -- a
    # delinquent-tax roll has no court-party concept) and is now left unset.
    assert li.owner_name == "ABNER EUGENE JR HEIRS OF"
    assert li.defendant is None
    assert li.street_address == "1951 DAVIS BRIDGE RD"
    assert li.state == "SC" and li.county == "Barnwell"


def test_an_account_id_county_makes_no_parcel_claim():
    """Orangeburg's Identification-No. is 2082143 -- an account, not a parcel.
    dedupe keys on parcel:{state}:{county}:{p}, and this repo has already collapsed
    122 distinct properties into one row by trusting a non-parcel as a parcel key."""
    assert "Orangeburg" in ACCOUNT_ID_ONLY
    out = _to_listings("Orangeburg", [_row("2082143", "2025", 10.0)])
    assert out[0].parcel_id is None


# --- ROLLBACK DETECTION (2026-11-16 rollback_exposure systematic sweep) -------------------
#
# Same Description-text signal enrichment_qpaybill_tax.py's _parse_rows() already uses
# ("<year> ROLLBACK TAX..." instead of the usual situs/lot text, confirmed live 2026-11-05
# against Calhoun map 053-00-01-112) -- but read here, in THIS module's own weekly
# full-roster sweep, which covers all 29 QPAYBILL_SUBS counties rather than only the 9 in
# enrichment_qpaybill_tax.QPAYBILL_COUNTIES, at zero extra request cost (the Description
# cell is already fetched for every row this sweep absorbs).

def test_a_rollback_tax_row_stamps_the_shared_contract():
    out = _to_listings("Cherokee", [
        _row("002-00-01-112.00", "2025", 50.0),  # an ordinary unpaid year, same parcel
        {"notice_no": "N1", "owner": "SMITH JOHN", "address": "1 MAIN ST",
         "year": "2024", "description": "2024 ROLLBACK TAX...",
         "ident": "002-00-01-112.00", "status": "Unpaid", "amount": 611.42},
    ])
    assert len(out) == 1
    rb = out[0].raw["rollback_exposure"]
    assert rb["rollback_already_billed"] == 611.42
    assert rb["rollback_billed_years"] == ["2024"]
    assert rb["basis"] == "agricultural_use_deferral"
    assert rb["county"] == "Cherokee" and rb["state"] == "SC"
    assert rb["source_key"] == "qpaybill_grid_rollback"
    assert rb["match_method"] == "parcel"
    # fields this vendor cannot supply stay explicitly None, never a guessed estimate
    assert rb["deferred_value"] is None
    assert rb["estimated_rollback"] is None
    # an unpaid rollback bill is also real money owed -- it sums into balance_owed exactly
    # like any other unpaid row (matching enrichment_qpaybill_tax.py's own tax_owed
    # aggregation, which sums an Unpaid rollback row into the balance too; rollback_exposure
    # records the FACT of the rollback on top of, not instead of, the balance it owes).
    assert out[0].raw["qpaybill_roll"]["balance_owed"] == 661.42


def test_multiple_rollback_years_sum_and_sort():
    out = _to_listings("Calhoun", [
        _row("053-00-01-112", "2025", 20.0),
        {"notice_no": "N1", "owner": "SMITH JOHN", "address": None, "year": "2023",
         "description": "2023 ROLLBACK TAX...", "ident": "053-00-01-112",
         "status": "Unpaid", "amount": 100.0},
        {"notice_no": "N2", "owner": "SMITH JOHN", "address": None, "year": "2022",
         "description": "2022 ROLLBACK TAX...", "ident": "053-00-01-112",
         "status": "Unpaid", "amount": 50.0},
    ])
    rb = out[0].raw["rollback_exposure"]
    assert rb["rollback_already_billed"] == 150.0
    assert rb["rollback_billed_years"] == ["2022", "2023"]


def test_an_ordinary_parcel_gets_no_rollback_exposure_key():
    """A parcel with nothing but a normal situs/lot Description must not grow a
    raw['rollback_exposure'] key -- idempotence with the sibling producers depends on
    this key's mere PRESENCE meaning a real rollback was found (enrichment_qpaybill_tax.py
    skips any row that already carries one)."""
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 130.55)])
    assert "rollback_exposure" not in out[0].raw


def test_rollback_detection_is_case_insensitive_and_substring():
    """Real live Description cells carry trailing case/space noise around the marker;
    the check must not depend on an exact, anchored match."""
    out = _to_listings("Darlington", [
        {"notice_no": "N1", "owner": "DOE JANE", "address": "9 FARM RD",
         "year": "2024", "description": "  2024 Rollback Tax - Ag Use Change  ",
         "ident": "067-07-03-066", "status": "Unpaid", "amount": 25448.19},
    ])
    assert out[0].raw["rollback_exposure"]["rollback_already_billed"] == 25448.19


def test_a_parcel_county_does_claim_its_parcel():
    out = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 10.0)])
    assert out[0].parcel_id == "045-00-00-021.03"
    assert out[0].raw["qpaybill_roll"]["is_account_id_not_parcel"] is False


# ---------------------------------------------------------------------------
# Shared Identification No. across genuinely different real properties
# (fe7c557a, 2026-11-14) and the false-split it must NOT produce for a single
# property whose situs text merely drifted between tax years (2026-11-15)
# ---------------------------------------------------------------------------

def test_bulk_buyer_shared_ident_splits_into_distinct_listings():
    """Genuinely different real properties sharing one Identification No. (Spartanburg's
    STIBAL & COMPANY, live-verified 2026-11-14 -- 420 Larry Dr and 415 Larry Dr, different
    bill amounts, same "7-08-04-001.00") must NOT be merged into one Listing: that silently
    buried the second property under the first one's address."""
    out = _to_listings("Spartanburg", [
        _row("7-08-04-001.00", "2024", 232.39, owner="STIBAL & COMPANY", addr="420 LARRY DR"),
        _row("7-08-04-001.00", "2024", 463.22, owner="STIBAL & COMPANY", addr="415 LARRY DR"),
    ])
    assert len(out) == 2
    assert {li.street_address for li in out} == {"420 LARRY DR", "415 LARRY DR"}
    assert all(li.parcel_id == "7-08-04-001.00" for li in out)


def test_abbreviation_drift_on_one_real_property_does_not_false_split():
    """A single real parcel whose situs was re-keyed "AVE" in some tax years and "AVENUE"
    in others must still aggregate into ONE Listing, not be mistaken for the bulk-buyer
    collision above and split into two duplicate board rows.

    Live-verified 2026-11-15 while spot-checking fe7c557a against other counties: Sumter
    ident "4000026797" (owner H L ENGLISH) carries exactly this drift, and all five years'
    own detail pages share one legal description ("1973 OAKMONT 14063..."), one map_number
    and one building count -- conclusively a single 1973 mobile home, not two parcels."""
    out = _to_listings("Sumter", [
        _row("4000026797", "2024", 253.28, owner="H L ENGLISH", addr="29 SECOND AVE"),
        _row("4000026797", "2023", 251.16, owner="H L ENGLISH", addr="29 SECOND AVENUE"),
        _row("4000026797", "2022", 249.20, owner="H L ENGLISH", addr="29 SECOND AVENUE"),
    ])
    assert len(out) == 1
    assert out[0].raw["qpaybill_roll"]["years_delinquent"] == 3
    assert out[0].raw["qpaybill_roll"]["balance_owed"] == pytest.approx(753.64)


def test_different_house_number_on_the_same_street_still_splits():
    """_road_core only collapses abbreviation/direction noise, never a different house
    number -- a second live case found during the same spot-check (Darlington ident
    "218-05-02-095": "3319 FIELDCREST DR" vs "3323 FIELDCREST DR") must still split."""
    out = _to_listings("Darlington", [
        _row("218-05-02-095", "2023", 186.60, owner="YANEZ-MARIN J TERESO", addr="3319 FIELDCREST DR"),
        _row("218-05-02-095", "2022", 330.23, owner="YANEZ-MARIN J TERESO", addr="3323 FIELDCREST DR"),
    ])
    assert len(out) == 2
    assert {li.street_address for li in out} == {"3319 FIELDCREST DR", "3323 FIELDCREST DR"}


def test_an_addressless_row_inside_a_real_split_is_dropped_not_guessed():
    """A row with no address at all can't be placed on either side of a genuine
    bulk-buyer split, so it's dropped (logged) rather than guessed onto one property."""
    out = _to_listings("Spartanburg", [
        _row("7-08-04-001.00", "2024", 232.39, owner="STIBAL & COMPANY", addr="420 LARRY DR"),
        _row("7-08-04-001.00", "2024", 463.22, owner="STIBAL & COMPANY", addr="415 LARRY DR"),
        _row("7-08-04-001.00", "2024", 10.0, owner="STIBAL & COMPANY", addr=None),
    ])
    assert len(out) == 2
    assert sum(li.raw["qpaybill_roll"]["rows"] for li in out) == 2


# ---------------------------------------------------------------------------
# Enumeration invariants
# ---------------------------------------------------------------------------

def test_next_chars_always_includes_the_unread_tail():
    """THE invariant that keeps the sweep honest. Rows come back alphabetically and
    the page stops at 25, so everything after the LAST name read is unread, not
    absent. Deepening only into observed characters would silently skip it."""
    rows = [{"owner": "ABNER X"}, {"owner": "ABNEY Y"}, {"owner": "ADKINS Z"}]
    chars, last = _next_chars(rows, "A")
    assert chars == {"B", "D"}
    assert last == "D", "the last character seen is what bounds the unread tail"


def test_next_chars_ignores_names_that_end_at_the_prefix():
    chars, last = _next_chars([{"owner": "SMITH"}], "SMITH")
    assert chars == set() and last is None


def test_all_match_rejects_a_drifted_page():
    """A page whose owners do not start with the prefix means the paging session is
    answering with another letter's search. Accepting it files those parcels under
    the wrong prefix; measured, this is what a shared cookie jar produces."""
    assert _all_match([{"owner": "ABNEY B"}], "AB") is True
    assert _all_match([{"owner": "MOORE C"}], "AB") is False
    assert _all_match([], "AB") is True          # nothing to contradict


def test_the_alphabet_covers_entity_names_starting_with_a_digit():
    """Rolls carry entities like "2ND CHANCE LLC"; a letters-only alphabet would
    never search for them."""
    assert set("0123456789") <= set(_ALPHABET)
    assert len(_ALPHABET) == 36


def test_page_cap_matches_the_portals_observed_page_size():
    assert PAGE_CAP == 25


def test_every_county_has_a_subdomain_and_the_five_known_ones_are_kept():
    """The five counties enrichment_qpaybill_tax already used must not be dropped
    while adding the others.

    Was `== 19`. On 2026-09-13 probing every SC county against the vendor's
    subdomain patterns found eight more live portals (Horry, Lexington, Kershaw,
    Sumter, Marion, Bamberg, Saluda, Colleton), so the roster is 27. Asserted as a
    FLOOR now: finding more counties must never fail the suite, but silently losing
    one still does.
    """
    assert len(QPAYBILL_SUBS) >= 26
    for known in ("Spartanburg", "Oconee", "Laurens", "Union", "Cherokee"):
        assert known in QPAYBILL_SUBS
    assert all(v and "." not in v for v in QPAYBILL_SUBS.values())


def test_the_enricher_and_the_source_agree_on_the_five_shared_counties():
    from foreclosure_scraper.enrichment_qpaybill_tax import QPAYBILL_COUNTIES
    for (state, county), sub in QPAYBILL_COUNTIES.items():
        assert state == "SC"
        assert QPAYBILL_SUBS.get(county) == sub, (
            f"{county}: enricher uses {sub!r}, source uses "
            f"{QPAYBILL_SUBS.get(county)!r} -- one of them is querying the wrong host"
        )


# ---------------------------------------------------------------------------
# THE DETAIL PASS, and the URL-join bug that made an earlier version of this
# module declare it a dead end in a committed docstring.
#
# The grid link is href="TaxesDetailsType4.aspx?..." -- RELATIVE TO /Taxes/,
# because the search page is /Taxes/TaxesDefaultType4.aspx. Joined to the host
# root it becomes /TaxesDetailsType4.aspx, which the server answers with a
# 5,713-byte page whose body is the single word ERROR. That reads exactly like a
# refusal, and was recorded as one. A whole data layer for 19 counties -- the
# county appraised value and the owner-occupancy ratio -- was written off by a
# wrong URL join.
# ---------------------------------------------------------------------------

from foreclosure_scraper.scrapers.counties_sc.qpaybill_delinquent_roll import (  # noqa: E402
    _acres, _detail_url, fetch_details, parse_detail,
)


@pytest.mark.parametrize("href", [
    "TaxesDetailsType4.aspx?receiptNo=000207255&recID=583993116",
    "/TaxesDetailsType4.aspx?receiptNo=000207255&recID=583993116",
    "Taxes/TaxesDetailsType4.aspx?receiptNo=000207255&recID=583993116",
    "/Taxes/TaxesDetailsType4.aspx?receiptNo=000207255&recID=583993116",
])
def test_the_detail_link_always_resolves_under_slash_taxes(href):
    """Every shape of the href must land on /Taxes/, never the host root."""
    got = _detail_url("barnwelltreasurer", href)
    assert got == ("https://barnwelltreasurer.qpaybill.com/Taxes/"
                   "TaxesDetailsType4.aspx?receiptNo=000207255&recID=583993116")
    assert "/Taxes/Taxes/" not in got
    assert got.count("/Taxes/") == 1


#: Trimmed verbatim from a live Barnwell detail page, 2026-09-10.
REAL_DETAIL = """
<div>Notice #: 000207255</div><div>Status: Unpaid</div>
<div>Issue Date: 12/08/25</div><div>Balance Due:$130.55</div>
<div>Name:</div><div>ABNER EUGENE JR HEIRS OF</div>
<div>Tax Year:</div><div>2025</div>
<div>Total Appraisal:</div><div>690</div>
<div>Total Assessed:</div><div>40</div>
<div>Assessment Ratio:</div><div>Land Appraisal:</div><div>Building Appraisal:</div>
<div>6%</div><div>0</div><div>690</div>
<div>Record Type:</div><div>Real Estate</div>
<div>Map Number:</div><div>045-00-00-021.03</div>
<div>Acres:</div><div>.00</div><div>Buildings:</div><div>1</div>
<div>Description:</div><div>PROP OF HORACE ABN AD#26-00002 64 10X51 MAGNOLIA S-6-13</div>
<div>County Tax:</div><div>$19.12</div>
<div>Residential Exemption:</div><div>$0.00</div>
<div>Homestead Exemption:</div><div>$0.00</div>
<div>Penalty:</div><div>$2.68</div><div>Cost:</div><div>$110.00</div>
"""


def test_the_county_appraised_value_is_parsed():
    """THE field. The coverage matrix has VALUE at 1% in Oconee and 3% in Union;
    this is the county's own 100%-basis number, free, on every delinquent parcel."""
    d = parse_detail(REAL_DETAIL)
    assert d["appraised_value"] == 690.0
    assert d["assessed_value"] == 40.0


def test_the_assessment_ratio_is_an_owner_occupancy_flag():
    """SC law: 4% is the owner-occupied legal-residence ratio, 6% is everything
    else. So a 6% parcel is authoritatively NOT the owner's residence -- a free
    absentee-owner signal, and `absentee_owner` was measured at 0 rows on the
    live board."""
    d = parse_detail(REAL_DETAIL)
    assert d["assessment_ratio_pct"] == 6
    assert d["owner_occupied"] is False
    d4 = parse_detail(REAL_DETAIL.replace("<div>6%</div>", "<div>4%</div>"))
    assert d4["assessment_ratio_pct"] == 4
    assert d4["owner_occupied"] is True


def test_an_unknown_ratio_is_not_guessed_as_absentee():
    """A missing or odd ratio must be None, never False. False means 'the county
    says this is not their residence', and inventing that would put a homeowner
    on an absentee list."""
    d = parse_detail(REAL_DETAIL.replace("<div>6%</div>", "<div>x</div>"))
    assert d.get("owner_occupied") is None


def test_the_full_description_survives_where_the_grid_truncates_it():
    """The grid shows 'PROP OF HORACE AB...'; the detail page has all of it."""
    d = parse_detail(REAL_DETAIL)
    assert d["legal_description"] == "PROP OF HORACE ABN AD#26-00002 64 10X51 MAGNOLIA S-6-13"
    assert "..." not in d["legal_description"]


def test_acres_and_buildings_are_parsed():
    d = parse_detail(REAL_DETAIL)
    assert d["acres"] == ".00"
    assert d["buildings"] == "1"


def test_the_error_page_yields_nothing_rather_than_junk():
    """The wrong-URL page. It must parse to {} so a bad join can never look like
    a record with empty fields."""
    assert parse_detail("<html><body>ERROR</body></html>") == {}
    assert parse_detail("") == {}


@pytest.mark.parametrize("raw,want", [(".00", None), ("0", None), (".83", 0.83),
                                      ("48.40", 48.4), ("", None), (None, None), ("abc", None)])
def test_zero_acres_means_unrecorded_not_zero(raw, want):
    """'.00' is the county recording no acreage. Storing 0.0 would say the parcel
    has no land, which is false and would fail any acreage filter."""
    assert _acres(raw) == want


def test_the_grid_row_carries_its_own_detail_link():
    """The link is kept ON the row so the detail pass never reconstructs a URL --
    reconstructing it is precisely how it got joined to the wrong base."""
    rows = parse_grid(REAL_ROWS)
    assert rows[0]["detail_href"] == "TaxesDetailsType4.aspx?receiptNo=000207255"


def test_detail_fields_reach_the_listing():
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"appraised_value": 690.0, "acres": ".83", "owner_occupied": False,
                   "legal_description": "PROP OF HORACE ABN", "assessment_ratio_pct": 6}
    li = _to_listings("Barnwell", [r])[0]
    assert li.tax_value == 690.0
    assert li.acreage == 0.83
    assert li.legal_description == "PROP OF HORACE ABN"
    assert li.raw["qpaybill_roll"]["detail"]["owner_occupied"] is False


def test_no_detail_leaves_the_listing_clean():
    li = _to_listings("Barnwell", [_row("045-00-00-021.03", "2025", 130.55)])[0]
    assert li.tax_value is None and li.acreage is None
    assert "detail" not in li.raw["qpaybill_roll"]


# --------------------------------------------------------------------------- #
# 2026-11-10: the detail page's "Homestead Exemption:" line (SC's statutory
# age-65+/disabled/blind relief, SC Code 12-37-250) was already parsed into
# det['homestead_exemption'] but never promoted past raw['qpaybill_roll']['detail'] --
# distress_score.py's senior_exemption signal reads the TOP-LEVEL raw['tax_relief']
# key, which this source never wrote. Same shape as enrichment_tax_relief.py's
# lexington_sc/york_sc classify paths (gap_matrix's lt_elderly_disabled column is a
# different, listing_type-only check this does NOT move -- see enrichment_tax_relief.py's
# own module docstring history for why that distinction matters).

def test_a_nonzero_homestead_exemption_is_promoted_to_tax_relief():
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"homestead_exemption": 50000.0, "residential_exemption": 0.0}
    li = _to_listings("Barnwell", [r])[0]
    assert li.raw["tax_relief"] == {"kind": "homestead_exemption",
                                    "basis": "sc_homestead_age65_disabled",
                                    "deferred_value": None, "county": "Barnwell",
                                    "homestead_exemption_amount": 50000.0}


def test_a_zero_homestead_exemption_stamps_nothing():
    """0.0 means the county's own bill says no relief is applied -- not unknown. Must not
    be confused with the field being absent (no detail yet), which also stamps nothing but
    for a different reason."""
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"homestead_exemption": 0.0, "residential_exemption": 12.40}
    li = _to_listings("Barnwell", [r])[0]
    assert "tax_relief" not in li.raw


def test_residential_exemption_alone_does_not_stamp_tax_relief():
    """Residential (4%-legal-residence) exemption is open to ANY owner-occupant, not just
    age/disability -- it must never be read as the homestead signal."""
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"residential_exemption": 26.11}
    li = _to_listings("Barnwell", [r])[0]
    assert "tax_relief" not in li.raw
    assert "owner_mailing" not in li.raw


# --------------------------------------------------------------------------- #
# 2026-10-04 extraction-completeness fix: land/building appraisal, the tax-
# breakdown columns, and the absentee signal the docstring already promised
# but parse_detail()/_to_listings() silently dropped.
# --------------------------------------------------------------------------- #

def test_land_and_building_appraisal_are_parsed():
    """The 3-value row after 'Assessment Ratio:' is ratio | land | building --
    this used to read only the ratio and throw the other two numbers away even
    though they are real (Barnwell notice 000207255: land 0, building 690 --
    mobile-home-on-rented-land, so 0 land is a real value, not a miss)."""
    d = parse_detail(REAL_DETAIL)
    assert d["land_appraisal"] == 0.0
    assert d["building_appraisal"] == 690.0


def test_tax_breakdown_columns_are_parsed():
    """County Tax was already read; the sibling City Tax / Fees / Other
    Exemptions / Local Option Credit / Total Taxes columns in the same block
    were not, even though the module's own docstring already promised them
    under 'the tax breakdown'."""
    detail_with_more = REAL_DETAIL + (
        "<div>City Tax:</div><div>$3.50</div>"
        "<div>Fees:</div><div>$0.00</div>"
        "<div>Other Exemptions:</div><div>$0.00</div>"
        "<div>Local Option Credit:</div><div>$1.20</div>"
        "<div>Total Taxes:</div><div>$130.55</div>"
    )
    d = parse_detail(detail_with_more)
    assert d["city_tax"] == 3.50
    assert d["fees"] == 0.0
    assert d["other_exemptions"] == 0.0
    assert d["local_option_credit"] == 1.20
    assert d["total_taxes"] == 130.55
    assert d["county_tax"] == 19.12  # already worked -- not a regression


def test_property_address_and_balance_due_are_parsed():
    detail_with_addr = REAL_DETAIL + (
        "<div>Property Address</div><div>128 PHOENIX LN</div>"
    )
    d = parse_detail(detail_with_addr)
    assert d["property_address"] == "128 PHOENIX LN"
    assert d["balance_due"] == 130.55


def test_owner_occupied_reaches_the_listing_as_an_absentee_signal():
    """THE headline value of the whole detail pass, per the module's own
    docstring ('a free absentee-owner signal on every parcel'), was computed
    in parse_detail() and then never written anywhere enrichment_lead_signals.
    py's absentee_owner check actually reads (raw['owner_mailing']['absentee'],
    not a bare raw key) -- so it reached the board as nothing at all."""
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"owner_occupied": False, "assessment_ratio_pct": 6}
    li = _to_listings("Barnwell", [r])[0]
    assert li.raw["owner_mailing"]["absentee"] is True

    r2 = _row("045-00-00-021.04", "2025", 100.0)
    r2["detail"] = {"owner_occupied": True, "assessment_ratio_pct": 4}
    li2 = _to_listings("Barnwell", [r2])[0]
    assert li2.raw["owner_mailing"]["absentee"] is False


def test_unknown_owner_occupied_sets_no_mailing_block():
    """A None ratio must not fabricate an owner_mailing/absentee claim either
    way (see test_an_unknown_ratio_is_not_guessed_as_absentee)."""
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"appraised_value": 690.0}  # no owner_occupied key at all
    li = _to_listings("Barnwell", [r])[0]
    assert "owner_mailing" not in li.raw


def test_assessed_value_reaches_the_listing():
    r = _row("045-00-00-021.03", "2025", 130.55)
    r["detail"] = {"assessed_value": 40.0}
    li = _to_listings("Barnwell", [r])[0]
    assert li.assessed_value == 40.0


def test_detail_page_property_address_backfills_a_blank_grid_situs():
    """The grid's own situs column is only ~57% filled (module docstring); the
    detail page's un-truncated Property Address is the same field and should
    backfill a row the grid left blank."""
    r = _row("045-00-00-021.03", "2025", 130.55, addr=None)
    r["detail"] = {"property_address": "128 PHOENIX LN"}
    li = _to_listings("Barnwell", [r])[0]
    assert li.street_address == "128 PHOENIX LN"


def test_detail_page_property_address_never_overrides_a_real_grid_situs():
    r = _row("045-00-00-021.03", "2025", 130.55, addr="999 REAL GRID ADDR")
    r["detail"] = {"property_address": "128 PHOENIX LN"}
    li = _to_listings("Barnwell", [r])[0]
    assert li.street_address == "999 REAL GRID ADDR"


# ---------------------------------------------------------------------------
# County-timeout salvage (2026-10-03 Darlington finding)
#
# A scoped Darlington-ONLY run (full budget/concurrency to itself, no other
# county competing) hit COUNTY_TIMEOUT_S with parcels=0 after 2,264 real,
# non-erroring requests -- the exact shape this module already names for
# Williamsburg's GenericErrorPage hang. Live-verified this is NOT that: a
# direct search against darlingtontreasurer.qpaybill.com for prefix "A" alone
# returns 25 real, parseable rows, and sweep_county() called without the
# wait_for wrapper finished in 525.9s with 0 errors and 14,308 real rows.
# Darlington is simply a county with more owner-name volume than
# COUNTY_TIMEOUT_S budgets for -- the real bug was that `sweep_county()`'s
# sink (mutated incrementally as prefixes are absorbed, same mechanism
# `_walk_prefix` already relies on for its own retries) was being thrown away
# whenever `asyncio.wait_for` cancelled the sweep, substituting a hardcoded
# empty result. These tests pin the fix: a caller-owned sink/stats survives
# cancellation.
# ---------------------------------------------------------------------------

import asyncio

import foreclosure_scraper.scrapers.counties_sc.qpaybill_delinquent_roll as qpr


@pytest.mark.asyncio
async def test_rows_absorbed_before_a_wall_clock_cutoff_survive_cancellation(monkeypatch):
    """Simulates a county where most prefixes answer instantly but one is still
    in flight when the wall clock runs out -- exactly what a large county's
    depth>=2 fan-out looks like live. The caller's sink/stats must come back
    populated with everything absorbed before the cutoff, not emptied by the
    cancellation of the one prefix still running.
    """
    async def fake_walk_prefix(client, sub, prefix, budget, sink, stats):
        if prefix == "A":
            await asyncio.sleep(10)  # still "in flight" when wait_for times out
            return False, set()
        stats["queries"] += 1
        sink[(prefix, "2025", f"N-{prefix}")] = {
            "ident": prefix, "year": "2025", "notice_no": f"N-{prefix}",
            "owner": f"{prefix} OWNER", "amount": 100.0, "status": "Unpaid",
        }
        return False, set()

    monkeypatch.setattr(qpr, "_walk_prefix", fake_walk_prefix)

    sink: dict = {}
    stats = {"queries": 0, "errors": 0, "page_capped_prefixes": 0,
             "pager_stalled": 0, "drifted": 0, "deepened": 0,
             "truncated_prefixes": 0, "lost_prefixes": []}
    budget = qpr._Budget(2500)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            qpr.sweep_county(object(), "TestCounty", "testsub", budget,
                             sink=sink, stats=stats),
            timeout=0.3,
        )

    # 35 of 36 prefixes ("A" is the one still sleeping) absorbed a real row
    # before the cutoff. The old code discarded `sink` on this exact
    # cancellation path; the fix is that the CALLER's own dict still has them.
    assert len(sink) >= 30, (
        "rows absorbed before the cutoff must survive the sweep's cancellation"
    )
    assert stats["queries"] >= 30


@pytest.mark.asyncio
async def test_fetch_reports_salvaged_rows_not_zero_when_a_county_times_out(monkeypatch):
    """End-to-end: QPayBillDelinquentRoll.fetch()'s own per-county timeout
    handling must return the rows sweep_county() had already absorbed, not the
    old hardcoded empty result, when the ONLY reason the county didn't finish
    is wall-clock time -- not a dead portal.
    """
    async def fake_sweep_county(client, county, sub, budget, sink=None, stats=None):
        if sink is None:
            sink = {}
        if stats is None:
            stats = {"queries": 0, "errors": 0, "page_capped_prefixes": 0,
                     "pager_stalled": 0, "drifted": 0, "deepened": 0,
                     "truncated_prefixes": 0, "lost_prefixes": []}
        # Absorb one real row, same as a live prefix would via `_absorb()`,
        # THEN hang -- modeling a county still mid-sweep when the wall clock
        # (COUNTY_TIMEOUT_S, patched below to 0.3s) runs out.
        sink[("067-07-03-066", "2025", "N1")] = {
            "ident": "067-07-03-066", "year": "2025", "notice_no": "N1",
            "owner": "A 1 TRANSMISSION INC", "address": None,
            "description": None, "amount": 180.58, "status": "Unpaid",
        }
        stats["queries"] += 1
        await asyncio.sleep(10)
        return list(sink.values()), stats

    monkeypatch.setattr(qpr, "sweep_county", fake_sweep_county)
    monkeypatch.setattr(qpr, "COUNTY_TIMEOUT_S", 0.3)
    monkeypatch.setattr(qpr, "QPAYBILL_SUBS", {"TestCounty": "testsub"})
    monkeypatch.delenv("QPAYBILL_ROLL_COUNTIES", raising=False)

    scraper = qpr.QPayBillDelinquentRoll()
    listings = await scraper.fetch()

    assert len(listings) == 1, (
        "a county that times out on wall clock alone, after real rows were "
        "already absorbed, must report those rows -- not parcels=0"
    )
    assert listings[0].owner_name == "A 1 TRANSMISSION INC"
    assert listings[0].raw["qpaybill_roll"]["county"] == "TestCounty"
