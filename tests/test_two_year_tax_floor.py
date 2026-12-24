"""Owner decision 2026-12-24 ("D"): an approved NC row two or more completed years behind on its
property tax, with an unpaid 2025 bill showing, is at least WARM. Kept by later passes, taken back
when the row stops qualifying, never given to a row that was not approved."""
from datetime import date

import pytest

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 24)
SRC = "counties_nc.nc_ptscloud_delinquent_tax"


def tax_row(years=("2023", "2024", "2025"), approved=True, owner="TESTOWNER ALPHA", state="NC", **raw):
    blk = {"tenant": "Testcounty", "parcel_raw": "237", "tax_year": years[-1], "principal_tax_due": 900.0,
           "years_unpaid": list(years), "years_delinquent": len(years), "unpaid_bill_years": len(years),
           "oldest_year": years[0]}
    r = {"nc_ptscloud_delinquent_tax": blk}
    if approved:
        r[D.TWO_YEAR_TAX_STAMP] = {"approved": "2026-12-24"}
    r.update(raw)
    return Listing(source=SRC, source_url="https://example.test/", listing_type="tax_lien", state=state,
                   county="Testcounty", owner_name=owner, street_address="12 TEST ST", parcel_id="237", raw=r)


def tier(li):
    D.score_board([li], today=TODAY)
    return li.raw["distress_stack"]


def test_the_fixture_is_cold_without_the_approval_and_warm_with_it():
    assert D.two_year_tax_hold(tax_row(), TODAY) is None
    ds = tier(tax_row())
    assert ds["tier"] == "WARM" and ds["tier_floor"] == "tax_two_year" and ds[D.TWO_YEAR_TAX_STAMP] == "approved"
    cold = tier(tax_row(approved=False))
    assert cold["tier"] == "COLD" and "tier_floor" not in cold and D.TWO_YEAR_TAX_STAMP not in cold
    assert D.two_year_tax_hold(tax_row(approved=False), TODAY) == "not_approved"


def test_a_second_pass_keeps_it():
    li = tax_row()
    tier(li)
    assert tier(li)["tier"] == "WARM"


@pytest.mark.parametrize("why,kw", [
    ("no_unpaid_latest_bill", dict(years=("2022", "2023", "2024"))),
    ("under_two_completed_years", dict(years=("2025",))),
    ("owner_not_a_seller", dict(owner="FIRST BAPTIST CHURCH OF TESTVILLE")),
    ("owner_not_a_seller", dict(owner="TESTVILLE HOMEOWNERS ASSOCIATION INC")),
    ("not_nc", dict(state="SC")),
    ("county_check_says_paid", dict(verification=[{"signal": "tax_lien", "verdict": "stale", "verifier": "v",
                                                   "checked_at": "2026-10-01T00:00:00Z", "evidence": {}}])),
    ("county_check_taken_back", dict(tax_check_cleared={"at": "2026-12-24", "why": "x"})),
    # a check made earlier on the day of the take-back is not a re-check
    ("county_check_taken_back", dict(tax_check_cleared={"at": "2026-12-24"},
                                     verification=[{"signal": "tax_lien", "verdict": "confirmed", "verifier": "v",
                                                    "checked_at": "2026-12-24T03:00:00Z", "evidence": {}}])),
    # an older "paid" answer is not outvoted by another record, whatever the list order
    ("county_check_says_paid", dict(verification=[
        {"signal": "tax_lien", "verdict": "stale", "checked_at": "2026-10-01T00:00:00Z", "evidence": {}},
        {"signal": "tax_sale", "verdict": "confirmed", "checked_at": "2026-09-01T00:00:00Z", "evidence": {}}])),
    ("owner_not_a_seller", dict(owner="TESTVILLE AME ZION")),
    ("owner_not_a_seller", dict(owner="TESTVILLE CEMETARY")),
    ("owner_not_a_seller", dict(owner="TEST COVE HUNTING CLUB")),
    ("owner_not_a_seller", dict(owner="TESTVILLE VOL FIRE DEPT")),
    ("no_owner_name", dict(owner="")),
    ("removed_at_list_check", dict(tax_two_year_excluded={"reason": "extra_copy"})),
    ("county_shows_another_owner", dict(verification=[{"signal": "tax_lien", "verdict": "confirmed",
        "checked_at": "2026-12-01T00:00:00Z", "evidence": {"owner_match": "different"}}])),
    ("county_check_contradicts", dict(verification=[{"signal": "tax_lien", "verdict": "confirmed",
        "checked_at": "2026-12-01T00:00:00Z", "evidence": {"delinquent_by_year": {"2023": 10.0, "2024": 12.0}}}])),
    ("county_check_contradicts", dict(verification=[{"signal": "tax_lien", "verdict": "confirmed",
        "checked_at": "2026-12-01T00:00:00Z", "evidence": {"delinquent_by_year": {"2025": 10.0}}}])),
    ("owner_not_a_seller", dict(owner="TEST RIVER EMC")),
    ("owner_not_a_seller", dict(owner="TESTVILLE LODGE NO 12")),
    ("possible_sale", dict(gis={"owner": "SOMEBODY ELSE BUYER", "last_sale": {"date": "03/15/2025"}})),
    ("possible_sale", dict(deed_latest={"bound_on": "2025-06-01", "grantees": ["SOMEBODY ELSE BUYER"]})),
])
def test_each_exclusion_holds_the_row_at_cold(why, kw):
    li = tax_row(**kw)
    assert D.two_year_tax_hold(li, TODAY) == why
    ds = tier(li)
    assert ds["tier"] == "COLD" and ds.get("tier_floor") != "tax_two_year"


def test_years_before_2017_do_not_count_toward_the_two():
    assert D.two_year_tax_hold(tax_row(years=("2014", "2015", "2025")), TODAY) == "under_two_counted_years"
    assert D.two_year_tax_hold(tax_row(years=("2015", "2024", "2025")), TODAY) is None


def test_a_check_made_after_the_take_back_lets_the_row_qualify_again():
    li = tax_row(tax_check_cleared={"at": "2026-12-24", "why": "x"},
                 verification=[{"signal": "tax_lien", "verdict": "confirmed", "verifier": "v",
                                "checked_at": "2026-12-26T00:00:00Z", "evidence": {}}])
    assert D.two_year_tax_hold(li, TODAY) != "county_check_taken_back"


def test_a_deed_to_the_same_owner_or_an_older_deed_is_not_a_sale():
    assert D.two_year_tax_hold(tax_row(deed_latest={"bound_on": "2025-06-01", "grantees": ["ALPHA TESTOWNER"]}), TODAY) is None
    assert D.two_year_tax_hold(tax_row(deed_latest={"bound_on": "2019-06-01", "grantees": ["SOMEBODY ELSE BUYER"]}), TODAY) is None


def test_the_floor_never_lowers_or_replaces_a_higher_tier():
    ds = {"tier": "HOT", D.TWO_YEAR_TAX_STAMP: "approved", "signals": ["tax_lien"]}
    assert D._tier_floor(ds, "HOT") == "HOT" and "tier_floor" not in ds
    assert D._tier_floor({D.TWO_YEAR_TAX_STAMP: "approved", "signals": ["tax_lien"], "stale_reason": "x"}, "COLD") == "COLD"
    assert D._tier_floor({D.TWO_YEAR_TAX_STAMP: "approved", "signals": []}, "COLD") == "COLD"


@pytest.mark.parametrize("owner", ["TESTOWNER POWERS", "WATERS TESTOWNER", "TESTOWNER CHURCHILL", "HOANG TESTOWNER",
                                   "LODGE, TESTOWNER", "TESTOWNER LODGE", "BAPTISTE TESTOWNER", "DEPTULA TESTOWNER",
                                   "JESUS TESTOWNER"])
def test_a_surname_that_starts_like_an_organisation_word_is_a_person(owner):
    assert D.two_year_tax_hold(tax_row(owner=owner), TODAY) is None


def test_a_land_records_sale_to_the_same_owner_or_before_2025_is_not_a_sale():
    assert D.two_year_tax_hold(tax_row(gis={"owner": "ALPHA TESTOWNER", "last_sale": {"date": "2025-03-15"}}), TODAY) is None
    assert D.two_year_tax_hold(tax_row(gis={"owner": "SOMEBODY ELSE BUYER", "last_sale": {"year": 2019}}), TODAY) is None


def test_the_stamp_and_the_take_back_note_survive_publishing():
    from foreclosure_scraper import web_artifact as W
    assert W.RAW_KEEP.get(D.TWO_YEAR_TAX_STAMP) == "*" and W.RAW_KEEP.get("tax_check_cleared") == "*"
    slim = W._slim_raw({D.TWO_YEAR_TAX_STAMP: {"approved": "2026-12-24"}, "tax_check_cleared": {"at": "2026-12-24"}})
    assert slim[D.TWO_YEAR_TAX_STAMP] == {"approved": "2026-12-24"} and slim["tax_check_cleared"] == {"at": "2026-12-24"}


def test_the_other_rows_of_an_approved_rows_parcel_share_its_tier():
    a = tax_row()
    b = tax_row(approved=False)
    for li in (a, b):
        li.parcel_id = "1234567890"
    D.score_board([a, b], today=TODAY)
    assert a.raw["distress_stack"]["tier"] == b.raw["distress_stack"]["tier"] == "WARM"


def test_a_county_answer_that_agrees_does_not_hold_the_row():
    li = tax_row(verification=[{"signal": "tax_lien", "verdict": "confirmed", "checked_at": "2026-12-01T00:00:00Z",
                                "evidence": {"owner_match": "same", "delinquent_by_year": {"2024": 12.0, "2025": 10.0}}}])
    assert D.two_year_tax_hold(li, TODAY) is None


def test_a_removed_copy_on_an_approved_rows_parcel_stays_cold():
    a = tax_row()
    copy_ = tax_row(approved=False, tax_two_year_excluded={"reason": "extra_copy"})
    mate = tax_row(approved=False)
    for li in (a, copy_, mate):
        li.parcel_id = "1234567890"
    D.score_board([a, copy_, mate], today=TODAY)
    assert a.raw["distress_stack"]["tier"] == "WARM" and mate.raw["distress_stack"]["tier"] == "WARM"
    cs = copy_.raw["distress_stack"]
    assert cs["tier"] == "COLD" and "tier_floor" not in cs and cs["tier_floor_withheld"] == "tax_two_year"


def test_the_removal_mark_survives_publishing():
    from foreclosure_scraper import web_artifact as W
    assert W._slim_raw({D.TWO_YEAR_TAX_EXCLUDED: {"reason": "extra_copy"}})[D.TWO_YEAR_TAX_EXCLUDED] == {"reason": "extra_copy"}


# --- owner-decided unscored categories (DPA_LEAD_RULES 1.0 items 5, 6, 8) -----------------------

@pytest.mark.parametrize("cat", sorted(D.UNSCORED_CATEGORIES))
def test_a_row_in_an_unscored_category_never_sits_above_cold(cat):
    ds = tier(tax_row(board_category=cat))
    assert ds["tier"] == "COLD" and ds["tier_withheld"] == "WARM" and ds["unscored_category"] == cat
    assert "tier_floor" not in ds and ds["signals"]            # the facts stay on the row


def test_a_row_typed_reo_is_bank_owned_without_the_label_and_other_categories_score():
    li = tax_row()
    li.listing_type = "reo"
    assert D.unscored_category(li) == "bank_owned"
    assert D.unscored_category(tax_row(board_category="hud_record")) is None
    ds = tier(tax_row(board_category="hud_record"))
    assert ds["tier"] == "WARM" and "unscored_category" not in ds


def test_the_cap_is_per_row_so_a_parcel_mate_keeps_its_tier():
    a, b = tax_row(), tax_row(board_category="listed_for_sale")
    D.score_board([a, b], today=TODAY)
    assert a.raw["distress_stack"]["tier"] == "WARM" and b.raw["distress_stack"]["tier"] == "COLD"
