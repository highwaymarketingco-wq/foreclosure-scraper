"""The three owner decisions of 2026-12-22 (docs/DPA_LEAD_RULES.md 2.1, 2.8, Part 4; Part 7 items
1, 2, 12, 14):

  TAX      a tax lead needs 2 or more COMPLETED delinquent years; one year is a watch-list row
           (tax_one_year_late) with no tax-lead score; 5 or more scores the same as 2 to 4 and
           carries a caution; an unknown year count keeps its score.
  PRISON   a prison or jail name match scores only when the record's county is the property's
           county or the county of the owner's mailing address; no stored county = held.
  DIVORCE  counts only when filed after the owner acquired the property, within 5 years, and
           never qualifies a parcel that has no tax or title story.
"""
from __future__ import annotations

from datetime import date

import pytest

from foreclosure_scraper import tax_ingest_guard as guard
from foreclosure_scraper.call_ready import tax_fact
from foreclosure_scraper.distress_score import (
    DIVORCE_HELD_BEFORE_ACQUISITION, DIVORCE_HELD_NO_ACQUISITION, DIVORCE_HELD_NO_STORY,
    TAX_CAUTION_TEXT, TAX_HELD_ONE_YEAR, _score_group, _signals_for, acquisition_date,
    tax_years_standing,
)
from foreclosure_scraper.enrichment_amount_owed import promote_tax_owed_amount_owed
from foreclosure_scraper.enrichment_lead_signals import _facet_signals
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.signal_freshness import (
    INCARCERATION_HELD_NO_COUNTY, INCARCERATION_HELD_OTHER_COUNTY, incarceration_held_reason,
)
from foreclosure_scraper.tax_calendar import TAX_LEAD_MIN_COMPLETED_YEARS

TODAY = date(2026, 12, 22)          # NC levy 2025 went late 2026-01-06 and completed 2026-06-30
ROLL = "counties_nc.nc_its_public_tax"             # a county roll: lists every unpaid year (NC)
SC_ROLL = "counties_sc.qpaybill_delinquent_roll"
ADS = "counties_nc.nc_tax_lien_ads"                # a yearly newspaper list: one levy only


def tax_row(years, source=ROLL, state="NC", county="Onslow", balance=2400.0, **raw):
    # the same hand-made roll row tests/test_tax_not_yet_late.py uses, enriched the same way
    r = {"qpaybill_roll": {"identification_no": "000-00-00-001", "balance_owed": balance,
                           "years_unpaid": [str(y) for y in years], "all_unpaid_years": [str(y) for y in years]}}
    r.update(raw)
    li = Listing(source=source, source_url="http://x", listing_type=ListingType.TAX_LIEN,
                 state=state, county=county, parcel_id="000-00-00-001", street_address="1 Main St",
                 owner_name="DOE JOHN Q", judgment_amount=balance, raw=r)
    enrich_tax_owed([li], today=TODAY)
    promote_tax_owed_amount_owed([li])
    return li


def names(li):
    return {n for n, _c, _w in _signals_for(li, today=TODAY)}


# ---------------------------------------------------------------- tax
def test_the_threshold_is_two_completed_years():
    assert TAX_LEAD_MIN_COMPLETED_YEARS == 2


@pytest.mark.parametrize("years,standing", [
    ([2025], "one_year_late"), ([2024, 2025], "2_to_4_years"), ([2022, 2023, 2024, 2025], "2_to_4_years"),
    ([2021, 2022, 2023, 2024, 2025], "5_plus_years"),
])
def test_standing_counts_completed_years(years, standing):
    assert tax_years_standing(tax_row(years), TODAY)[0] == standing


def test_the_current_levy_does_not_count_as_a_year():
    # 2025 is late, 2026 is billed but not late: one completed year, not two
    assert tax_years_standing(tax_row([2025, 2026]), TODAY) == ("one_year_late", 1)
    assert tax_years_standing(tax_row([2026]), TODAY)[0] == "not_due"


def test_one_completed_year_earns_no_tax_score_and_says_why():
    li = tax_row([2025])
    assert "tax_lien" not in names(li)
    ds = _score_group([li], {}, TODAY)
    assert TAX_HELD_ONE_YEAR in ds["held_signals"] and ds["tier"] == "COLD"
    assert "recorded_debt" not in _facet_signals(li, TODAY)      # the tagger agrees with the scorer


def test_two_years_scores_and_five_scores_the_same_with_a_caution():
    two, five = tax_row([2024, 2025]), tax_row([2021, 2022, 2023, 2024, 2025], balance=30000.0,
                                               calc={"as_is_value": 100000})
    d2, d5 = _score_group([two], {}, TODAY), _score_group([five], {}, TODAY)
    assert "tax_lien" in d2["signals"] and "tax_lien" in d5["signals"]
    assert d5["score"] == d2["score"]                            # never above 2 to 4 for the extra years
    assert d2["tax_years_late"] == 2 and "tax_caution" not in d2
    assert d5["tax_years_late"] == 5
    assert d5["tax_caution"] == {"text": TAX_CAUTION_TEXT, "arrears": 30000.0, "as_is_value": 100000,
                                 "arrears_pct_of_value": 30.0, "debt_vs_value": "large"}


def test_the_caution_has_no_ratio_when_a_figure_is_missing():
    ds = _score_group([tax_row([2020, 2021, 2022, 2023, 2024, 2025])], {}, TODAY)
    assert ds["tax_caution"] == {"text": TAX_CAUTION_TEXT}


def test_an_unknown_year_count_is_held():
    """Changed by the 2026-12-27 second set: it used to keep its score."""
    no_year = tax_row([])
    assert tax_years_standing(no_year, TODAY) == ("years_unknown", None) and "tax_lien" not in names(no_year)
    # one year from a list that publishes one levy at a time: the row may owe more, so it is unknown
    ad = tax_row([2025], source=ADS)
    assert tax_years_standing(ad, TODAY) == ("years_unknown", None) and "tax_lien" not in names(ad)


def test_a_single_old_unpaid_year_is_not_called_one_year_late():
    old = tax_row([2021])
    assert tax_years_standing(old, TODAY) == ("years_unknown", None) and "tax_lien" not in names(old)


def test_a_county_site_reading_counts_for_any_source():
    li = tax_row([2025], source=ADS)
    li.raw["tax_owed"].update(basis="county_site_verified", years_delinquent=1, delinquent_years=[2025])
    assert tax_years_standing(li, TODAY) == ("one_year_late", 1)


def test_label_for_and_the_intake_guard():
    assert guard.label_for(tax_row([2025]), TODAY) == ("tax_one_year_late", 1)
    assert guard.label_for(tax_row([2026]), TODAY) == ("tax_bill_not_due", 0)
    assert guard.label_for(tax_row([2024, 2025]), TODAY) is None
    assert guard.label_for(tax_row([]), TODAY) is None
    paid = tax_row([2025], verification=[{"signal": "tax_lien", "verdict": "stale"}])
    assert guard.label_for(paid, TODAY) is None                  # found paid: not a watch-list row
    rows = [tax_row([2025]).model_dump(mode="json"), tax_row([2024, 2025]).model_dump(mode="json")]
    kept, info = guard.withhold(rows, TODAY, where="test")
    assert [r["listing_type"] for r in kept] == ["tax_one_year_late", "tax_lien"]
    assert kept[0]["raw"]["tax_label"]["was_type"] == "tax_lien" and info["one_year"] == {ROLL: 1}


def test_a_relabelled_row_scores_nothing_and_comes_back_when_a_second_year_lands():
    li = tax_row([2025])
    li.raw["tax_label"] = guard.mark_block("tax_one_year_late", "tax_lien", 1, TODAY)
    li.listing_type = ListingType.TAX_ONE_YEAR_LATE
    assert names(li) == set() or "tax_lien" not in names(li)
    assert guard.label_for(li, TODAY) == ("tax_one_year_late", 1)          # still right
    li.raw["qpaybill_roll"].update(years_unpaid=["2024", "2025"], all_unpaid_years=["2024", "2025"])
    enrich_tax_owed([li], today=TODAY)
    assert guard.label_for(li, TODAY) is None                              # sync puts tax_lien back


def test_call_ready_wants_two_completed_years():
    def row(years):
        by_year = {str(y): 900.0 for y in years}
        return {"state": "NC", "county": "Burke", "parcel_id": "123-45", "listing_type": "tax_lien",
                "source": ROLL, "raw": {"verification": [{
                    "signal": "tax_lien", "verdict": "confirmed", "checked_at": "2026-12-20T00:00:00+00:00",
                    "verifier": "x", "evidence": {"delinquent_by_year": by_year, "years_delinquent": len(years),
                                                  "total_delinquent": 900.0 * len(years)}}]}}
    one, two = tax_fact(row([2025]), TODAY), tax_fact(row([2024, 2025]), TODAY)
    assert one["status"] in ("tax_under_two_years", "tax_check_other_parcel", "tax_check_outdated_verifier")
    assert two["status"] != "tax_under_two_years"
    assert one["years"] == 1 and two["years"] == 2


# ---------------------------------------------------------------- prison / jail
# Afternoon decision, 2026-12-22 (docs/DPA_LEAD_RULES.md 1.0 item 3): never a scoring signal, in
# either lane. The county test only says whether the match is more than "name only".
DAC = {"state": "NC", "source": "NC DAC offender search", "matched_name": "JOHN DOE",
       "facility_type": "prison", "confidence": "name_only_low"}


def inc_row(inc, county="Burke", mailing=None, **raw):
    r = {"incarceration": inc}
    if mailing:
        r["owner_mailing"] = {"mailing": mailing, "mail_state": "NC"}
    r.update(raw)
    return Listing(source="test", source_url="http://x", state="NC", county=county, owner_name="DOE JOHN", raw=r)


@pytest.mark.parametrize("inc", [dict(DAC), dict(DAC, county="Burke"), dict(DAC, county="Wake"),
                                 dict(DAC, confidence="middle_corroborated")])
def test_a_prison_or_jail_match_never_scores(inc):
    li = inc_row(inc)
    assert "incarceration" not in names(li)         # the display tag (_facet_signals) is not a score
    ds = _score_group([li], {}, TODAY)
    assert "incarceration" not in ds["signals"] and ds["score"] == 0
    assert any(h.startswith("incarceration:") for h in ds["held_signals"])


def test_the_county_test_still_says_how_good_the_match_is():
    assert incarceration_held_reason(DAC, None, "Burke", "NC", None) == INCARCERATION_HELD_NO_COUNTY
    assert incarceration_held_reason(dict(DAC, county="BURKE"), None, "Burke", "NC", None) is None
    assert incarceration_held_reason(dict(DAC, county="Wake"), None, "Burke", "NC", None) == INCARCERATION_HELD_OTHER_COUNTY
    assert incarceration_held_reason(dict(DAC, county="Wake", counties=["Wake", "Burke"]), None, "Burke", "NC", None) is None
    # 28607 lies in Watauga (_zip_to_county): the owner's mailing county counts too
    om = {"mailing": "12 OAK ST BOONE NC 28607", "mail_state": "NC"}
    assert incarceration_held_reason(dict(DAC, county="Watauga"), None, "Burke", "NC", om) is None
    jail = {"state": "NC", "source": "Burke County jail roster", "confidence": "name_only_low"}
    assert incarceration_held_reason(jail, {"county": "Burke"}, "Burke", "NC", None) is None
    assert incarceration_held_reason(jail, {"county": "Burke"}, "Wake", "NC", None) == INCARCERATION_HELD_OTHER_COUNTY
    bop = {"source": "BOP inmate locator", "state": "FEDERAL", "confidence": "name_only_low"}
    assert incarceration_held_reason(bop, None, "Burke", "NC", None) == INCARCERATION_HELD_NO_COUNTY


# ---------------------------------------------------------------- divorce
OWNER = "BYRD SANDRA D"


def dv_row(filed, acquired=None, tax_years=None, **raw):
    r = {"divorce": {"case_count": 1, "cases": [{"filed_date": filed, "role": "Defendant",
                                                  "parties": "SANDRA D BYRD vs. ROBERT BYRD"}]}}
    if acquired:
        r["county_deed_ref"] = {"date": acquired}
    if tax_years is not None:
        r["qpaybill_roll"] = {"identification_no": "000-00-00-001", "balance_owed": 2400.0,
                              "years_unpaid": [str(y) for y in tax_years],
                              "all_unpaid_years": [str(y) for y in tax_years]}
    r.update(raw)
    li = Listing(source=ROLL if tax_years is not None else "test", source_url="http://x",
                 listing_type=ListingType.TAX_LIEN if tax_years is not None else ListingType.DISTRESSED,
                 state="NC", county="Onslow", parcel_id="000-00-00-001", owner_name=OWNER,
                 judgment_amount=2400.0 if tax_years is not None else None, raw=r)
    if tax_years is not None:
        enrich_tax_owed([li], today=TODAY)
        promote_tax_owed_amount_owed([li])
    return li


def test_acquisition_date_is_the_newest_deed_or_sale_date():
    r = {"gis": {"last_sale": {"date": "2010-05-01"}}, "county_deed_ref": {"date": "2015-03-02"},
         "deed_chain": {"transfers": [{"date": "2001-01-01"}, {"date": "03/04/2018"}]}}
    assert acquisition_date(r) == date(2018, 3, 4)
    assert acquisition_date({}) is None


def test_a_divorce_with_no_acquisition_date_is_held_not_guessed():
    li = dv_row("2025-06-01", tax_years=[2024, 2025])
    ds = _score_group([li], {}, TODAY)
    assert "divorce" not in ds["signals"] and DIVORCE_HELD_NO_ACQUISITION in ds["held_signals"]


def test_a_divorce_filed_before_the_owner_acquired_the_property_does_not_count():
    ds = _score_group([dv_row("2025-06-01", acquired="2026-02-01", tax_years=[2024, 2025])], {}, TODAY)
    assert "divorce" not in ds["signals"] and DIVORCE_HELD_BEFORE_ACQUISITION in ds["held_signals"]


def test_a_divorce_after_acquisition_within_five_years_counts_beside_a_tax_story():
    ds = _score_group([dv_row("2025-06-01", acquired="2012-02-01", tax_years=[2024, 2025])], {}, TODAY)
    assert {"divorce", "tax_lien"} <= set(ds["signals"])
    old = _score_group([dv_row("2021-06-01", acquired="2012-02-01", tax_years=[2024, 2025])], {}, TODAY)
    assert "divorce" not in old["signals"]                       # 5.5 years: outside the window


def test_a_divorce_alone_never_qualifies_a_parcel():
    ds = _score_group([dv_row("2025-06-01", acquired="2012-02-01")], {}, TODAY)
    assert "divorce" not in ds["signals"] and ds["tier"] == "COLD"
    assert DIVORCE_HELD_NO_STORY in ds["held_signals"]
    # a one-year tax row is not a story either
    ds = _score_group([dv_row("2025-06-01", acquired="2012-02-01", tax_years=[2025])], {}, TODAY)
    assert "divorce" not in ds["signals"] and DIVORCE_HELD_NO_STORY in ds["held_signals"]


def test_a_relabelled_not_due_row_gets_no_credit_for_its_tax_balance():
    """Found on the first apply (2026-12-22): once a Greenville unpaid-tax row was retyped
    tax_bill_not_due, the guard no longer read it as a tax row, so its 2026 bill was counted as a
    recorded debt and 89,595 such rows came out WARM."""
    def row(lt):
        return Listing(source="counties_generic.arcgis_distress.greenville_unpaid_tax_parcels",
                       source_url="http://x", listing_type=lt, state="SC", county="Greenville",
                       parcel_id="0123000100100", street_address="1 Main St",
                       raw={"arcgis_distress": {"ACCTNO": "202600011919477001"},
                            "tax_owed": {"balance": 3420.47, "basis": "own_record"},
                            "amount_owed": {"value": 3420.47, "source": "tax_owed"},
                            "owner_mailing": {"mailing": "9 Far St, Elsewhere TX", "absentee": True}})
    for lt in (ListingType.TAX_LIEN, ListingType.TAX_BILL_NOT_DUE):
        li = row(lt)
        assert names(li) & {"tax_lien", "recorded_debt"} == set(), lt
        assert "recorded_debt" not in _facet_signals(li, TODAY)
        assert _score_group([li], {}, TODAY)["tier"] == "COLD"


# ---------------------------------------------------------------- afternoon decisions
def test_south_carolina_is_outside_the_year_rule():
    """SC sells a parcel for one unpaid year that autumn: stages, not years (rules 1.0 item 1)."""
    li = tax_row([2025], source=SC_ROLL, state="SC", county="Oconee")
    assert tax_years_standing(li, TODAY)[0] == "stage_rule_state"
    assert "tax_lien" in names(li) and guard.label_for(li, TODAY) is None
    assert "held_signals" not in _score_group([li], {}, TODAY)


def test_an_sc_row_labelled_one_year_late_goes_back_to_its_own_type():
    li = tax_row([2025], source=SC_ROLL, state="SC", county="Oconee")
    li.raw["tax_label"] = guard.mark_block("tax_one_year_late", "tax_sale", 1, TODAY)
    li.listing_type = ListingType.TAX_ONE_YEAR_LATE
    assert guard.label_for(li, TODAY) is None          # tax_label_sync restores raw.tax_label.was_type


def test_nc_counts_a_year_as_completed_only_after_30_june():
    from foreclosure_scraper.tax_calendar import NC_COMPLETED_YEAR_AFTER, year_is_completed
    assert NC_COMPLETED_YEAR_AFTER == (6, 30)
    assert not year_is_completed(2025, "NC", date(2026, 6, 30)) and year_is_completed(2025, "NC", date(2026, 7, 1))
    # in March 2027 the 2026 bill is late (since 6 January) but not a completed year: 2025+2026 is one
    assert tax_years_standing(tax_row([2025, 2026]), date(2027, 3, 1))[0] in ("one_year_late", "years_unknown")
    assert tax_years_standing(tax_row([2025, 2026]), date(2027, 7, 1))[0] == "2_to_4_years"


def test_scope_guard_a_death_or_a_foreclosure_stage_keeps_the_one_year_tax_signal():
    plain = _score_group([tax_row([2025])], {}, TODAY)
    assert "tax_lien" not in plain["signals"] and TAX_HELD_ONE_YEAR in plain["held_signals"]
    dead = tax_row([2025])
    dead.owner_name = "DOE JOHN Q HEIRS"
    d = _score_group([dead], {}, TODAY)
    assert "tax_lien" in d["signals"] and TAX_HELD_ONE_YEAR not in d.get("held_signals", [])
    suit = Listing(source="counties_nc.test", source_url="u", listing_type=ListingType.LIS_PENDENS,
                   state="NC", county="Onslow", parcel_id="000-00-00-001", raw={})
    both = _score_group([tax_row([2025]), suit], {}, TODAY)
    assert {"tax_lien", "lis_pendens"} <= set(both["signals"])


def test_the_gate_does_not_move_with_the_balance_and_six_years_ranks_as_before():
    assert _score_group([tax_row([2025], balance=90000.0)], {}, TODAY)["signals"] == \
        _score_group([tax_row([2025], balance=300.0)], {}, TODAY)["signals"]
    six, three = tax_row([2020, 2021, 2022, 2023, 2024, 2025]), tax_row([2023, 2024, 2025])
    assert _score_group([six], {}, TODAY)["score"] == _score_group([three], {}, TODAY)["score"]


def test_a_one_year_row_naming_an_estate_is_never_relabelled():
    li = tax_row([2025])
    assert guard.label_for(li, TODAY) == ("tax_one_year_late", 1)
    li.owner_name = "DOE JOHN Q HEIRS"
    assert guard.label_for(li, TODAY) is None


def test_a_vacant_lot_beside_tax_signals_alone_cannot_be_hot_but_keeps_its_stack():
    from foreclosure_scraper.distress_score import VACANT_LOT_BESIDE_TAX_ONLY, _derive_base_tier
    lot = _score_group([tax_row([2023, 2024, 2025], vacant_lot={"is_vacant": True})], {}, TODAY)
    assert "vacant_lot" in lot["signals"]
    assert lot["stack"] == 2 and "uncounted_categories" not in lot        # the WARM test is unchanged
    assert lot["hot_blocked"] == VACANT_LOT_BESIDE_TAX_ONLY
    # 2026-12-27: the vacant lot alone does not lift it to WARM; without the lot field it is WARM
    full = dict(lot, contactable=True, record_linked=True)
    assert _derive_base_tier(full, True, True) == "COLD"
    bare = {k: v for k, v in full.items() if k != "without_lot"}
    assert _derive_base_tier(bare, True, True) == "WARM"
    assert _derive_base_tier({k: v for k, v in bare.items() if k != "hot_blocked"}, True, True) == "HOT"
    code = _score_group([tax_row([2023, 2024, 2025], code_enforcement={"has_open": True})], {}, TODAY)
    assert code["stack"] == 2 and "hot_blocked" not in code                # a code case still counts


def test_a_broadcast_tax_record_earns_no_tax_credit_years_or_debt():
    from foreclosure_scraper.distress_score import TAX_HELD_FOREIGN_RECORD, tax_record_is_foreign
    block = {"tenant": "Guilford", "parcel": "179688", "principal_tax_due": "1105.95", "tax_year": "2025"}
    li = tax_row([2023, 2024, 2025], balance=1105.95)
    li.raw["nc_ptscloud_delinquent_tax"] = dict(block)         # as the board holds it (patched on later)
    assert tax_record_is_foreign(li)
    ds_ = _score_group([li], {}, TODAY)
    assert not {"tax_lien", "recorded_debt"} & set(ds_["signals"]) and "tax_years_late" not in ds_
    assert TAX_HELD_FOREIGN_RECORD in ds_["held_signals"]
    assert guard.label_for(li, TODAY) is None
    own = tax_row([2023, 2024, 2025], county="Guilford")
    own.raw["nc_ptscloud_delinquent_tax"] = dict(block)
    own.parcel_id = "179688"                                   # the parcel the record really is for
    assert not tax_record_is_foreign(own) and "tax_lien" in _score_group([own], {}, TODAY)["signals"]


def test_a_tax_record_for_another_county_is_foreign_and_call_ready_shows_the_reason():
    from foreclosure_scraper.call_ready import tax_fact
    from foreclosure_scraper.distress_score import TAX_HELD_FOREIGN_RECORD, tax_record_is_foreign
    li = tax_row([2023, 2024, 2025])
    li.raw["nc_ptscloud_delinquent_tax"] = {"tenant": "Pitt", "parcel": "4455", "tax_year": "2025"}
    assert tax_record_is_foreign(li)                          # the row is in Onslow
    li.raw["nc_ptscloud_delinquent_tax"]["tenant"] = "Onslow County"
    assert not tax_record_is_foreign(li)                      # same county, another owner name: not held
    li.raw["nc_ptscloud_delinquent_tax"]["tenant"] = "Pitt"
    li.raw["distress_stack"] = _score_group([li], {}, TODAY)
    fact = tax_fact(li, TODAY)
    assert fact == {"status": "tax_record_foreign", "reason": TAX_HELD_FOREIGN_RECORD}
