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
