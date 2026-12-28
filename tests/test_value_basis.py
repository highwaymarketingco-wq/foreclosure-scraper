"""Owner decision 2026-12-27: the foreclosure lane prices equity and ranking on the after-repair
value (ARV); the distressed lane on as-is value only. See value_basis.py."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from foreclosure_scraper import value_basis as vb
from foreclosure_scraper.distress_score import (
    UNSCORED_CATEGORIES, _equity_info, retract_equity_rank, score_board)
from foreclosure_scraper.enrichment_derived_signals import enrich_derived_signals
from foreclosure_scraper.enrichment_equity import enrich_equity, withhold_equity
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from foreclosure_scraper.valuation import calc
from foreclosure_scraper.valuation.grading import equity_pct_for_ranking, grade

@pytest.fixture(autouse=True)
def _before_unknown_years_hold(monkeypatch):
    """These rows carry a bare tax balance to stand for "a tax signal"; the 2026-12-27 hold on
    unestablished years is tested in test_owner_rules_2026_12_27.py."""
    monkeypatch.setenv("TAX_UNKNOWN_YEARS_HOLD", "0")


TODAY = date(2026, 12, 27)


def _li(listing_type=ListingType.LIS_PENDENS, **kw):
    base = dict(source="s", source_url="x", listing_type=listing_type, state="NC", county="Polk",
                property_kind=PropertyKind.SINGLE_FAMILY, parcel_id="P100", street_address="1 Test Rd")
    base.update(kw)
    return Listing(**base)


def _eq_raw(**eq):
    """ARV says high equity (0.60), as-is says low (0.05)."""
    block = {"pct": 0.60, "arv_source": "calc_arv", "payoff_estimate": 95_000, "senior_liens": 0,
             "payoff_source": "recorded_deed_of_trust", "confidence": "high", "evidenced": True}
    block.update(eq)
    return {"calc": {"arv_expected": 250_000, "as_is_value": 100_000}, "equity": block}


def test_lane_predicates():
    assert vb.value_basis(_li(raw={}), today=TODAY) == "arv"                        # pre-foreclosure
    assert vb.value_basis(_li(ListingType.TAX_LIEN, raw={}), today=TODAY) == "as_is"
    roll = _li(ListingType.TAX_SALE, raw={})
    assert not vb.foreclosure_stage(roll, today=TODAY)                              # standing roll
    dated = _li(ListingType.TAX_SALE, sale_date=TODAY + timedelta(days=60), raw={})
    assert vb.value_basis(dated, today=TODAY) == "arv"
    both = _li(owner_name="SMITH JOHN HEIRS", raw={})
    assert vb.foreclosure_stage(both, today=TODAY) and vb.value_basis(both, today=TODAY) == "as_is"
    for cat in UNSCORED_CATEGORIES:
        assert not vb.foreclosure_stage(_li(raw={"board_category": cat}), today=TODAY)
    lien = _li(raw={"nc_ecourts": {"signal": "judgment_lien"}})
    assert not vb.foreclosure_stage(lien, today=TODAY)
    assert vb.NO_LANE_CATEGORIES == UNSCORED_CATEGORIES


def test_distressed_never_ranks_on_arv():
    eq = {"pct": 0.6, "arv_source": "calc_arv"}
    assert equity_pct_for_ranking(eq) == (None, False)                              # no as-is: nothing
    assert equity_pct_for_ranking({"pct": 0.6}, calc={"arv_expected": 1}) == (None, False)
    # derived from stored fields
    assert equity_pct_for_ranking({**eq, "payoff_estimate": 95_000},
                                  calc={"as_is_value": 100_000}) == (0.05, True)
    assert equity_pct_for_ranking(eq, "arv") == (0.6, False)
    # a county-value first term is not an after-repair value
    assert equity_pct_for_ranking({"pct": 0.3, "arv_source": "market_value"}) == (0.3, False)


def test_band_follows_the_lane():
    assert _equity_info(_li(raw=_eq_raw()))[0] == "high"
    assert _equity_info(_li(ListingType.TAX_LIEN, raw=_eq_raw()))[0] == "low"


def test_bad_arv_does_not_remove_as_is_band():
    raw = _eq_raw()
    raw["calc"]["arv_flags"] = ["bid_proxy_arv"]
    li = _li(ListingType.TAX_LIEN, raw=raw,
             judgment_amount=50_000.0)
    enrich_equity([li])
    eq = li.raw["equity"]
    assert eq["withheld"] and "value" not in eq and "pct" not in eq
    assert eq["pct_as_is"] is not None
    assert _equity_info(li)[0] is not None
    assert _equity_info(li, "arv")[0] is None


def test_score_board_both_lanes_keeps_two_bands():
    fc = _li(raw=_eq_raw())
    score_board([fc], today=TODAY)
    ds = fc.raw["distress_stack"]
    assert ds["equity_band"] == "high" and ds["value_basis"] == "arv" and "equity_band_fc" not in ds

    both = _li(owner_name="SMITH JOHN HEIRS", raw=_eq_raw())
    score_board([both], today=TODAY)
    ds = both.raw["distress_stack"]
    assert ds["equity_band"] == "low" and ds["equity_band_fc"] == "high" and ds["value_basis"] == "both"


def test_derived_discount_to_arv_is_foreclosure_only():
    raw = {"calc": {"arv_expected": 200_000, "arv_confidence": "HIGH", "as_is_value": 90_000}}
    fc = _li(ListingType.FORECLOSURE_SALE, opening_bid=80_000.0, raw=json.loads(json.dumps(raw)))
    dpa = _li(ListingType.TAX_LIEN, opening_bid=80_000.0, raw=json.loads(json.dumps(raw)))
    enrich_derived_signals([fc, dpa])
    assert "discount_to_arv" in fc.raw["derived_signals"]
    assert "discount_to_arv" not in (dpa.raw.get("derived_signals") or {})


def test_basis_is_row_facts_only():
    stale = {"distress_stack": {"lane": "foreclosure", "signals": ["foreclosure_sale"],
                                "sc_sold": {"status": "redeemable"}, "value_basis": "arv"}}
    roll = _li(ListingType.TAX_LIEN, raw=stale)
    assert not vb.foreclosure_stage(roll, today=TODAY)
    assert vb.value_basis(roll, today=TODAY) == "as_is"
    assert vb.reader_basis(roll, today=TODAY) == "as_is"
    both = _li(raw={"distress_stack": {"value_basis": "both"}})
    assert vb.value_basis(both, today=TODAY) == "arv"          # this row's own facts
    assert vb.reader_basis(both, today=TODAY) == "as_is"       # the parcel's stamp moves it to as-is


def test_as_is_payoff_is_picked_against_as_is_value():
    """A last sale the ARV bounds accept and the as-is bounds refuse."""
    raw = {"calc": {"arv_expected": 400_000, "as_is_value": 60_000},
           "gis": {"last_sale": {"amount": 300_000, "date": "2024-01-01"}}}
    li = _li(ListingType.TAX_LIEN, raw=raw)
    enrich_equity([li])
    eq = li.raw["equity"]
    assert eq["payoff_source"] == "last_sale_amortized"
    assert eq["payoff_estimate_as_is"] is None and eq["pct_as_is"] is None
    assert equity_pct_for_ranking(eq, calc=li.raw["calc"]) == (None, False)
    # the same refusal on a block written before the as-is payoff was stored
    old = {"payoff_estimate": 250_000, "payoff_source": "last_sale_amortized", "arv_source": "calc_arv"}
    assert equity_pct_for_ranking(old, calc={"as_is_value": 60_000}) == (None, False)


@pytest.mark.parametrize("source", ["judgment", "tax_owed"])
def test_a_tax_balance_is_never_evidence(source):
    raw = {"calc": {"arv_expected": 60_000, "as_is_value": 60_000},
           "tax_owed": {"balance": 194.53},
           "amount_owed": {"value": 194.53, "source": source, "is_actual_debt": True,
                           "confidence": "high"}}
    li = _li(ListingType.ESTATE_LEAD, judgment_amount=194.53, raw=raw)
    enrich_equity([li])
    eq = li.raw["equity"]
    assert eq["evidenced"] is False and eq["evidenced_as_is"] is False
    assert _equity_info(li)[:2] == ("high", False)
    # a stale stored flag does not survive the scorer either
    eq["evidenced"] = eq["evidenced_as_is"] = True
    assert _equity_info(li)[:2] == ("high", False)


def test_a_court_judgment_stays_evidence():
    raw = {"calc": {"arv_expected": 200_000, "as_is_value": 150_000},
           "tax_owed": {"balance": 900.0},
           "amount_owed": {"value": 80_000, "source": "judgment", "is_actual_debt": True,
                           "confidence": "high"}}
    li = _li(judgment_amount=80_000.0, raw=raw)
    enrich_equity([li])
    assert li.raw["equity"]["evidenced_as_is"] is True
    assert _equity_info(li)[:2] == ("high", True)


def _fixture():
    """One parcel per fact the lane and the band read: each must reach both scorer paths."""
    est = json.loads(json.dumps(_eq_raw()))
    past = TODAY + timedelta(days=60)

    def li(n, lt=ListingType.LIS_PENDENS, extra=None, **kw):
        kw.setdefault("source", "s")
        raw = json.loads(json.dumps(est))
        raw.update(extra or {})
        return _li(lt, parcel_id=f"P10{n:02d}", source_url=f"u{n}", street_address=f"{n} Test Rd",
                   raw=raw, **kw)

    return [
        li(1),
        li(2, extra={"heir_estate": {"x": 1}}),
        li(3, extra={"nc_ecourts": {"signal": "judgment_lien"}}),
        li(4, extra={"not_a_lead_reason": "criminal case"}),
        li(5, ListingType.TAX_LIEN, assessed_value=900_000.0),
        li(6, ListingType.TAX_SALE, sale_date=past),
        li(7, ListingType.ESTATE_LEAD, judgment_amount=194.53,
           extra={"tax_owed": {"balance": 194.53},
                  "amount_owed": {"value": 194.53, "source": "judgment", "is_actual_debt": True}}),
        li(8, ListingType.FORECLOSURE_SALE, judgment_amount=900.0,
           extra={"tax_owed_removed": {"removed_balance": 900.0},
                  "amount_owed": {"value": 900.0, "source": "judgment", "is_actual_debt": True}}),
        li(9, ListingType.TAX_SALE, state="SC", county="Pickens",
           extra={"tax_sale_overage": {"tax_sale_date": "2025-11-01"}}),
        li(10, ListingType.TAX_LIEN, extra={"vacant_lot": {"land_use": "VACANT"},
                                            "tax_owed": {"balance": 1770.17},
                                            "qpaybill_roll": {"years_unpaid": [2023, 2024]}}),
        # a standing heir-estate stack that score_board leaves alone must be left alone by both
        li(11, ListingType.ESTATE_LEAD, source="counties_nc.nc_heir_estate_parcels",
           extra={"distress_stack": {"tier": "WARM", "stack": 2}}),
        # helene and demolition facts read off the description and the parcel attributes
        li(12, ListingType.DISTRESSED, description="Helene damage: unsafe placard, demolition",
           extra={"gis_attrs": {"placard": "UNSAFE"}, "demolition_permit": {"status": "Issued"}}),
    ]


def test_streaming_rescore_equals_the_full_scorer():
    from foreclosure_scraper.board_dedupe_stream import _light_listing_for_scoring

    full = _fixture()
    light = [_light_listing_for_scoring(json.loads(li.model_dump_json())) for li in _fixture()]
    missing = Path("/nonexistent/listings.json")
    score_board(full, previous_path=missing, today=TODAY)
    score_board(light, previous_path=missing, today=TODAY)
    for a, b in zip(full, light):
        assert a.raw.get("distress_stack") == b.raw.get("distress_stack"), a.parcel_id
    # and a second pass over the scored rows changes nothing
    first = [json.loads(json.dumps(li.raw.get("distress_stack"), default=str)) for li in full]
    score_board(full, previous_path=missing, today=TODAY)
    assert [json.loads(json.dumps(li.raw.get("distress_stack"), default=str)) for li in full] == first


@pytest.mark.parametrize("calc, extra", [
    ({"as_is_value": 100_000}, {}),                         # no ARV and nothing to stand in for it
    ({"arv_expected": 10_000, "as_is_value": 100_000},      # ARV refuses the payoff, as-is takes it
     {"judgment_amount": 90_000.0}),
])
def test_no_arv_figure_keeps_the_as_is_fields(calc, extra):
    li = _li(raw={"calc": dict(calc), "equity": {"value": 5.0, "pct": 0.5}}, **extra)
    if not extra:
        li.raw["amount_owed"] = {"value": 40_000, "source": "judgment", "is_actual_debt": True}
    enrich_equity([li])
    eq = li.raw["equity"]
    assert "value" not in eq and "pct" not in eq
    assert eq["pct_as_is"] is not None and eq["payoff_estimate_as_is"] is not None


def test_withhold_keeps_as_is_unless_the_county_anchor_is_bad():
    li = _li(ListingType.TAX_LIEN, raw=_eq_raw(), judgment_amount=50_000.0)
    enrich_equity([li])
    score_board([li], today=TODAY)
    band = li.raw["distress_stack"]["equity_band"]
    assert withhold_equity(li, "contradicted", ["arv_outlier"])
    eq = li.raw["equity"]
    assert eq["withheld"] and "value" not in eq and eq["pct_as_is"] is not None
    assert not retract_equity_rank(li) and li.raw["distress_stack"]["equity_band"] == band
    assert not withhold_equity(li, "contradicted", ["arv_outlier"])      # idempotent
    assert withhold_equity(li, "contradicted", ["anchor_shared_across_parcels"])
    assert "pct_as_is" not in li.raw["equity"]
    assert retract_equity_rank(li) and li.raw["distress_stack"]["equity_band"] is None


@pytest.mark.parametrize("listing_type, unrated", [
    (ListingType.TAX_LIEN, False), (ListingType.FORECLOSURE_SALE, True)])
def test_arv_only_anomaly_unrates_the_letter_on_the_arv_basis_only(listing_type, unrated):
    li = _li(listing_type, opening_bid=50_000.0, raw={})
    c = calc.compute(li)
    c.as_is_value, c.arv_flags = 100_000, ["bid_proxy_arv"]
    assert (grade(li, c).overall is None) is unrated
