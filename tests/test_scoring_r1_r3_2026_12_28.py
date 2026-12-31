"""Burndown items R1 to R3 (2026-12-28). Hand-made rows only; every name and number is invented.

R1  a late single-year or not-yet-due balance is not a lead (NC: 2+ completed years)
R2  bank-owned, listed, registry-site and surplus rows have no score, and REO rows are labelled
R3  HOT does not require two stacked problems (owner, 2026-12-27)
"""
from datetime import date, datetime

import pytest

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 28)


def row(lt="tax_lien", state="NC", raw=None, source="counties_nc.nc_ptscloud_delinquent_tax", **kw):
    kw.setdefault("owner_name", "TESTOWNER ALPHA")
    kw.setdefault("parcel_id", "237001")
    return Listing(source=source, source_url="https://example.test/", listing_type=lt, state=state,
                   county="Testcounty", street_address="12 TEST ST", raw=raw or {}, **kw)


def years_block(*years, amount=900.0):
    return {"nc_ptscloud_delinquent_tax": {"tenant": "Testcounty", "tax_year": str(years[-1]),
            "principal_tax_due": amount, "years_unpaid": [str(y) for y in years],
            "years_delinquent": len(years), "unpaid_bill_years": len(years), "oldest_year": str(years[0])},
            "tax_owed": {"balance": amount, "source": "test"},
            "amount_owed": {"value": amount, "source": "tax_owed"},
            "owner_mailing": {"mailing": "99 OTHER RD TESTVILLE NC 28000"}}


def score(li):
    D.score_board([li], today=TODAY, leave_scored_sources=())
    return li.raw["distress_stack"]


def equity(band="high"):
    return {"equity": {"pct": 0.8, "pct_as_is": 0.8, "evidenced": True, "evidenced_as_is": True}}


# --- R1 ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("years", [(2025,), (2026,)])
def test_one_late_year_or_a_bill_not_due_scores_neither_the_tax_nor_the_balance(years):
    ds = score(row(raw=years_block(*years)))
    assert not {"tax_lien", "recorded_debt"} & set(ds["signals"])
    assert ds["tier"] == "COLD" and ds["score"] == 0


def test_two_completed_years_score_and_an_estate_fact_exempts_one_year():
    assert {"tax_lien", "recorded_debt"} <= set(score(row(raw=years_block(2023, 2024, 2025)))["signals"])
    assert "tax_lien" in score(row(raw=years_block(2025), owner_name="TESTOWNER ALPHA HEIRS"))["signals"]


# --- R2 ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("cat", sorted(D.UNSCORED_CATEGORIES))
def test_an_unscored_category_has_no_score_and_keeps_its_facts(cat):
    raw = years_block(2023, 2024, 2025)
    raw["board_category"] = cat
    ds = score(row(raw=raw))
    assert (ds["tier"], ds["score"], ds["stack"]) == ("COLD", 0, 0)
    assert ds["unscored_category"] == cat and "tax_lien" in ds["signals"]


def test_a_cold_reo_row_is_labelled_and_scored_zero():
    li = row(lt="reo", source="national.fannie_homepath")
    ds = score(li)
    assert li.raw["board_category"] == "bank_owned"
    assert ds["score"] == 0 and ds["tier"] == "COLD"


def test_a_surplus_row_has_no_score():
    ds = score(row(lt="tax_sale_overage", source="counties_nc.test_overage"))
    assert ds["score"] == 0 and ds["unscored_category"] == "surplus"


def test_a_registry_lien_and_an_unlabelled_registry_row_are_not_zeroed():
    # rule 99 and 1.0 item 8: registry LIENS are still scored; only verified registry sites are not
    raw = {"board_category": "registry_lien"}
    assert D.unscored_category(row(raw=raw)) is None


# --- R3 ----------------------------------------------------------------------------------------

def hot_row(**kw):
    raw = {**years_block(2023, 2024, 2025), **equity()}
    return row(raw=raw, **kw)


def test_one_problem_with_equity_and_mail_is_hot():
    ds = score(hot_row())
    assert ds["stack"] == 1 and ds["equity_band"] in ("high", "med") and ds["tier"] == "HOT"


def test_the_rule_is_the_switch(monkeypatch):
    monkeypatch.setattr(D, "RULE_HOT_ONE_PROBLEM", False)
    assert score(hot_row())["tier"] != "HOT"


def _t(sigs, **kw):
    return D._tier(1, 20, True, True, False, False, eq_evidenced=True,
                   hot_problem=D.hot_problem_on_record(sigs), **kw)


@pytest.mark.parametrize("sig", [
    ("vacant_lot", "PROPERTY", 10, D.REC),
    ("senior_exemption", "LIFE_EVENT", 8, D.REC),
    ("probate", "LIFE_EVENT", 20, D.NJ),          # a name match
    ("divorce", "LIFE_EVENT", 15, D.REC),         # never a qualifier alone
    ("recorded_debt", "FINANCIAL", 12, D.REC),    # a figure alone (an asking price) is not a problem
])
def test_an_attribute_a_name_match_or_a_divorce_alone_is_not_hot(sig):
    assert _t([sig]) != "HOT"


def test_the_other_hot_gates_still_hold():
    tax = [("tax_lien", "FINANCIAL", 20, D.REC)]
    assert _t(tax) == "HOT"
    assert _t(tax, record_linked=False) != "HOT"
    p = D.hot_problem_on_record(tax)
    assert D._tier(1, 20, False, True, False, False, hot_problem=p) != "HOT"       # no equity
    assert D._tier(1, 20, True, False, False, False, hot_problem=p) != "HOT"       # no mail
    assert D._tier(1, 20, True, True, False, True, hot_problem=p) != "HOT"         # senior lien survives
    assert D._tier(0, 0, True, True, False, False) != "HOT"                        # no problem at all


# --- blockers: non-lead siblings, SC stage, asking price ------------------------------------------

@pytest.mark.parametrize("cat", sorted(D.UNSCORED_CATEGORIES))
def test_a_non_lead_row_never_makes_a_sibling_hot(cat):
    lead = row(lt="distressed", source="counties_nc.test_code", raw={})
    other = row(raw={**years_block(2023, 2024, 2025), **equity(), "board_category": cat,
                     "code_enforcement": {"has_open": True}})
    D.score_board([lead, other], today=TODAY, leave_scored_sources=())
    ds = lead.raw["distress_stack"]
    assert ds["tier"] == "COLD" and not ds["contactable"] and ds["equity_band"] is None
    assert not {"tax_lien", "recorded_debt", "code_enforcement"} & set(ds["signals"])
    assert other.raw["distress_stack"]["score"] == 0


def test_a_senior_lien_on_a_non_lead_row_still_holds_the_sibling():
    lead = hot_row()
    other = row(lt="reo", source="national.fannie_homepath",
                raw={"title_risk": {"surviving_senior_debt_risk": True}})
    D.score_board([lead, other], today=TODAY, leave_scored_sources=())
    assert lead.raw["distress_stack"]["tier"] != "HOT"


def sc_row(*years, **kw):
    raw = {**equity(), "tax_owed": {"balance": 900.0, "year": years[0], "years": list(years),
                                    "basis": "own_record"},
           "qpaybill_roll": {"years_unpaid": [str(y) for y in years]},
           "owner_mailing": {"mailing": "99 OTHER RD TESTVILLE SC 29000"}}
    # still on the roll when read after the January due date (R6: a bill read before it was due
    # is no delinquency)
    kw.setdefault("last_seen", datetime(2027, 2, 1))
    return row(state="SC", raw=raw, source="counties_sc.qpaybill_delinquent_roll", **kw)


def score_on(li, day):
    D.score_board([li], today=day, leave_scored_sources=())
    return li.raw["distress_stack"]


def test_an_sc_tax_only_row_is_not_hot_before_execution_february_2027():
    ds = score_on(sc_row(2026), date(2027, 2, 15))
    assert "tax_lien" in ds["signals"] and ds["tier"] == "WARM"
    assert ds["hot_blocked"] == D.SC_BEFORE_EXECUTION


@pytest.mark.parametrize("years,day", [((2026,), date(2027, 3, 18)), ((2025, 2026), date(2027, 2, 15))])
def test_an_sc_tax_row_in_execution_can_be_hot(years, day):
    assert score_on(sc_row(*years), day)["tier"] == "HOT"


@pytest.mark.parametrize("source", ["national.realtor_foreclosures", "national.zillow_foreclosures",
                                    "national.homeharvest"])
def test_an_asking_price_is_never_recorded_debt(source):
    raw = {"amount_owed": {"value": 150000.0, "source": "opening_bid", "is_actual_debt": False}}
    li = row(lt="foreclosure_sale", source=source, raw=raw, opening_bid=150000.0)
    assert "recorded_debt" not in {n for n, _c, _w in D._signals_for(li, today=TODAY)}


def test_a_list_price_merged_onto_another_record_is_not_debt_and_a_real_bid_is():
    ao = {"value": 150000.0, "source": "opening_bid"}
    merged = row(lt="lis_pendens", source="law_firms.test", raw={"amount_owed": ao, "list_price": 150000})
    real = row(lt="foreclosure_sale", source="law_firms.test", raw={"amount_owed": ao})
    assert "recorded_debt" not in {n for n, _c, _w in D._signals_for(merged, today=TODAY)}
    assert "recorded_debt" in {n for n, _c, _w in D._signals_for(real, today=TODAY)}


def test_streamed_rows_keep_the_list_price_keys():
    from foreclosure_scraper.board_dedupe_stream import SCORE_RAW_KEYS
    assert {"list_price", "craigslist"} <= SCORE_RAW_KEYS


def test_a_redemption_does_not_lift_the_before_execution_cap():
    from datetime import date
    from foreclosure_scraper import distress_score as ds
    li = sc_row(2026)
    sigs = [("tax_lien", "tax", ds._HOT_PROBLEM_MIN_WEIGHT, None)]
    day = date(2027, 2, 15)
    assert ds.sc_tax_only_before_execution([li], sigs, {"status": "redeemed"}, day)
    assert not ds.sc_tax_only_before_execution([li], sigs, {"status": "sold"}, day)
