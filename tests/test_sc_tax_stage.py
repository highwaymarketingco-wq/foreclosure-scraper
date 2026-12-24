"""sc_tax_stage: South Carolina's stage model (not_due/penalty/in_execution/
sold_in_redemption/flc_held/past_redemption_unknown_sale_result), per the owner's 2026-12-22
decision in docs/DPA_LEAD_RULES.md section 1.0 -- SC tax rows use stages, not years."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import sc_tax_stage as s


def test_not_due_before_january_16():
    out = s.classify(2025, today=date(2026, 1, 10))
    assert out.stage == "not_due"
    assert out.tax_delinquent_from == date(2026, 3, 17)


def test_penalty_between_january_16_and_march_17():
    out = s.classify(2025, today=date(2026, 2, 1))
    assert out.stage == "penalty"


def test_in_execution_once_march_17_has_passed_with_no_sale_date():
    out = s.classify(2025, today=date(2026, 4, 1))
    assert out.stage == "in_execution"
    assert out.redemption_deadline is None


def test_sold_in_redemption_within_12_months_of_a_known_sale_date():
    out = s.classify(2025, today=date(2026, 12, 1), sale_date=date(2026, 10, 19), sale_confirmed=True)
    assert out.stage == "sold_in_redemption"
    assert out.redemption_deadline == date(2027, 10, 19)
    assert out.tax_deed_expected == date(2027, 11, 18)


def test_flc_held_overrides_sold_in_redemption_when_flagged():
    out = s.classify(2025, today=date(2026, 12, 1), sale_date=date(2026, 10, 19), flc_held=True)
    assert out.stage == "flc_held"
    assert out.redemption_deadline == date(2027, 10, 19)


def test_past_redemption_once_12_months_have_passed():
    out = s.classify(2023, today=date(2026, 1, 1), sale_date=date(2024, 10, 1))
    assert out.stage == "past_redemption_unknown_sale_result"
    assert out.redemption_deadline == date(2025, 10, 1)


def test_redemption_deadline_exactly_on_the_boundary_is_still_in_redemption():
    out = s.classify(2025, today=date(2027, 10, 19), sale_date=date(2026, 10, 19), sale_confirmed=True)
    assert out.stage == "sold_in_redemption"


def test_sale_date_known_but_no_tax_year_still_classifies_by_sale_date():
    out = s.classify(None, today=date(2026, 12, 1), sale_date=date(2026, 10, 19), sale_confirmed=True)
    assert out.stage == "sold_in_redemption"
    assert out.tax_delinquent_from is None


def test_neither_tax_year_nor_sale_date_returns_none():
    out = s.classify(None, today=date(2026, 12, 1))
    assert out.stage is None
    assert out.as_dict() == {
        "sc_tax_stage": None, "tax_delinquent_from": None,
        "redemption_deadline": None, "tax_deed_expected": None,
    }


def test_weekend_roll_on_the_january_16_deadline():
    # Jan 16 2027 is a Saturday -> rolls to Monday the 18th; the 15th (the due date) for levy
    # year 2026 lands on a Friday so the roll only affects the 3% penalty date itself.
    out = s.classify(2026, today=date(2027, 1, 17))
    assert out.stage == "not_due"
    out2 = s.classify(2026, today=date(2027, 1, 18))
    assert out2.stage == "penalty"


def test_as_dict_isoformats_every_date():
    out = s.classify(2025, today=date(2026, 12, 1), sale_date=date(2026, 10, 19), sale_confirmed=True)
    d = out.as_dict()
    assert d["sc_tax_stage"] == "sold_in_redemption"
    assert d["tax_delinquent_from"] == "2026-03-17"
    assert d["redemption_deadline"] == "2027-10-19"
    assert d["tax_deed_expected"] == "2027-11-18"


def test_on_a_sale_list_is_not_sold_until_a_result_is_on_record():
    """2026-12-23: Charleston's list for the 9 Nov 2026 sale; about half the re-read rows had
    been taken off a week before. Listed is not sold, and no redemption date is stated."""
    out = s.classify(2025, today=date(2026, 12, 23), sale_date=date(2026, 11, 9))
    assert out.stage == "on_sale_list_result_unknown"
    assert out.redemption_deadline is None and out.tax_deed_expected is None
    assert out.tax_delinquent_from == date(2026, 3, 17)
    sold = s.classify(2025, today=date(2026, 12, 23), sale_date=date(2026, 11, 9), sale_confirmed=True)
    assert sold.stage == "sold_in_redemption" and sold.redemption_deadline == date(2027, 11, 9)


def test_a_sale_date_still_ahead_is_scheduled_not_sold():
    out = s.classify(2025, today=date(2026, 10, 6), sale_date=date(2026, 11, 9))
    assert out.stage == "sale_scheduled" and out.redemption_deadline is None


def test_flc_and_the_past_redemption_stage_do_not_need_the_confirmed_flag():
    assert s.classify(2025, today=date(2026, 12, 1), sale_date=date(2026, 10, 19), flc_held=True).stage == "flc_held"
    assert s.classify(2023, today=date(2026, 1, 1), sale_date=date(2024, 10, 1)).stage == "past_redemption_unknown_sale_result"


# ---- stage_block: the stored block, one row at a time (scripts/stamp_sc_tax_stage.py) -------

D = date(2026, 12, 23)


def _row(**kw):
    base = {"state": "SC", "county": "Lexington", "listing_type": "tax_lien",
            "source": "counties_sc.qpaybill_delinquent_roll", "raw": {}}
    base.update(kw)
    return base


def test_block_from_the_rows_own_bill_year():
    blk, why = s.stage_block(_row(raw={"tax_owed": {"year": 2025, "balance": 10.0}}), D)
    assert why == "staged" and blk["stage"] == "in_execution" and blk["stage_for_bill"] == 2025
    assert "tax_year" not in blk          # the enrichment reads any block's tax_year as a source year


def test_greenville_layer_reads_the_year_from_the_account_number():
    r = _row(county="Greenville", listing_type="tax_bill_not_due",
             source="counties_generic.arcgis_distress.greenville_unpaid_tax_parcels",
             raw={"arcgis_distress": {"ACCTNO": "202600028178377001"}})
    blk, _ = s.stage_block(r, D)
    assert blk["stage"] == "not_due" and blk["stage_for_bill"] == 2026


def test_forfeited_land_commission_list_row_is_flc_held_without_a_year_or_sale_date():
    r = _row(county="Oconee", listing_type="tax_sale", source="counties_sc.oconee_forfeited_land",
             raw={"oconee_forfeited_land": {"layer": "Assignment", "year": None}})
    blk, _ = s.stage_block(r, D)
    assert blk["stage"] == "flc_held" and blk["redemption_deadline"] is None


def test_rows_that_get_no_stage():
    assert s.stage_block(_row(state="NC"), D)[0] is None
    assert s.stage_block(_row(listing_type="foreclosure"), D)[0] is None
    assert s.stage_block(_row(source="counties_sc.sc_dew_lien_registry", raw={"tax_owed": {"year": 2024}}), D)[0] is None
    assert s.stage_block(_row(), D) == (None, "no unpaid bill year and no sale date on the row")


def test_charleston_sale_list_rows():
    blk_raw = {"charleston_delinquent_tax": {"sale_date": "2026-11-09", "list_xlsx": "x"}, "tax_owed": {"year": 2025}}
    r = _row(county="Charleston", listing_type="tax_sale", source="counties_sc.charleston_tax_sale_xlsx",
             sale_date="2026-11-09T00:00:00", raw=blk_raw)
    blk, _ = s.stage_block(r, D)
    assert blk["stage"] == "on_sale_list_result_unknown" and blk["sale_date"] == "2026-11-09"
    assert s.stage_block(r, D, sale_list_verdict="stale") == (None, "sale-list row no longer listed by the county")
    old = _row(county="Charleston", listing_type="tax_sale", source="counties_sc.charleston_delinquent_tax",
               sale_date="2025-12-08T00:00:00", raw={"charleston_delinquent_tax": {"sale_date": "2025-12-08"}})
    assert s.stage_block(old, D) == (None, "row of last cycle's sale list")


def test_a_rerun_on_a_later_day_is_not_a_change():
    r = _row(raw={"tax_owed": {"year": 2025}})
    a, _ = s.stage_block(r, D)
    b, _ = s.stage_block(r, date(2026, 12, 30))
    assert a != b and s.same_stage(a, b) and not s.same_stage(None, b)
