"""Owner decisions 2026-12-27 (second set) and the board rules fixed with them (11, 20, 21, 43,
60, 73, 81, 82, 85, 99). Invented names and places only."""
from datetime import date, timedelta
from pathlib import Path

from foreclosure_scraper import distress_score as S
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 27)
NOPE = Path("/nonexistent/listings.json")
ADS = "counties_nc.nc_tax_lien_ads"
ROLL = "counties_sc.qpaybill_delinquent_roll"


def li(lt=ListingType.TAX_LIEN, source=ADS, state="NC", raw=None, **kw):
    base = dict(source=source, source_url="u", listing_type=lt, state=state, county="Gaston",
                parcel_id="P1", street_address="1 Test Rd", raw=raw if raw is not None else {})
    base.update(kw)
    return Listing(**base)


def tax(balance=2500.0, **extra):
    return {"tax_owed": {"balance": balance}, **extra}


def stack(*rows):
    return S._score_group(list(rows), {}, TODAY)


def score(row):
    S.score_board([row], previous_path=NOPE, today=TODAY)
    return row.raw["distress_stack"]


def test_nc_unknown_years_are_held_with_their_balance():
    ds = stack(li(raw=tax()))
    assert not {"tax_lien", "recorded_debt"} & set(ds["signals"])
    assert S.TAX_HELD_UNKNOWN_YEARS in ds["held_signals"]


def test_unknown_years_on_a_non_tax_row_type_are_held_too():
    ds = stack(li(ListingType.UNKNOWN, raw=tax()))
    assert "recorded_debt" not in ds["signals"] and S.TAX_HELD_UNKNOWN_YEARS in ds["held_signals"]


def test_a_death_fact_or_sale_stage_keeps_the_row_and_says_so():
    for other in (li(ListingType.ESTATE_LEAD, source="s", raw={}), li(ListingType.LIS_PENDENS, source="s", raw={})):
        ds = stack(li(raw=tax()), other)
        assert "tax_lien" in ds["signals"] and S.TAX_UNKNOWN_EXEMPT_LABEL in ds["labels"]
    firm = stack(li(ListingType.TAX_SALE, source="law_firms.example", raw={}))
    assert "tax_sale" in firm["signals"]


def test_south_carolina_is_outside_the_year_rule():
    assert "tax_lien" in stack(li(state="SC", raw=tax()))["signals"]


def test_a_vacant_lot_keeps_warm_beside_late_taxes_or_heirs():
    lot = {"land_use": "VACANT"}
    taxed = score(li(state="SC", raw=tax(vacant_lot=lot)))
    assert taxed["tier"] == "WARM" and "lot_alone_no_warm" not in taxed
    assert S.LABEL_VACANT_LOT in taxed["labels"]
    heirs = stack(li(ListingType.ESTATE_LEAD, state="SC", source="s", raw={"vacant_lot": lot}))
    assert "without_lot" not in heirs


def test_a_vacant_lot_alone_does_not_lift_to_warm():
    ds = score(li(ListingType.UNKNOWN, state="SC", raw={"vacant_lot": {"land_use": "VACANT"}}))
    assert ds["tier"] == "COLD"


def test_the_vacant_lot_rule_leaves_heir_estate_parcels_alone():
    ds = stack(li(ListingType.ESTATE_LEAD, source="counties_nc.nc_heir_estate_parcels",
                  raw={"vacant_lot": {"land_use": "VACANT"}, "heir_estate": {"owner_of_record": "X HEIRS"}}))
    assert "without_lot" not in ds


def test_a_recent_entity_buyer_is_labelled_not_removed():
    row = li(state="SC", raw=tax(gis={"last_sale": {"date": "2026-01-15"}}, entity_type="entity"),
             owner_name="EXAMPLE HOLDINGS LLC")
    ds = stack(row)
    assert S.LABEL_ENTITY_RECENT in ds["labels"] and "tax_lien" in ds["signals"]


def test_registry_liens_are_their_own_category():
    row = li(state="SC", source="counties_sc.sc_dew_lien_registry", raw={})
    ds = score(row)
    assert ds["lien_category"] == "registry_lien" and row.raw["board_category"] == "registry_lien"
    assert S.CAUTION_GOV_LIEN in ds["cautions"]


def test_surplus_rows_are_not_scored_even_after_a_retraction():
    row = li(ListingType.TAX_SALE_OVERAGE, source="s", state="SC", raw={})
    ds = score(row)
    assert ds["tier"] == "COLD"
    held = dict(ds, unscored_category="surplus", equity_band="high", stack=3, contactable=True)
    assert S._derive_tier(held, False, False) == "COLD"


def test_cautions_owner_count_estate_and_life_estate():
    heirs = {"owner_of_record": "X HEIRS", "heir_names": [f"HEIR {i}" for i in range(11)]}
    ds = stack(li(ListingType.ESTATE_LEAD, source="s", raw={"heir_estate": heirs,
                                                            "life_events": ["life_estate"]}))
    text = " | ".join(ds["cautions"])
    assert "11 owners or heirs named: strong caution" in text
    assert S.CAUTION_ESTATE in ds["cautions"] and S.CAUTION_LIFE_ESTATE in ds["cautions"]
    assert "life_estate" not in ds["signals"]


def test_a_sale_within_14_days_is_flagged():
    near = stack(li(ListingType.FORECLOSURE_SALE, source="s", sale_date=TODAY + timedelta(days=9)))
    assert near["sale_near"] == {"days": 9, "sale_date": "2027-01-05"}
    far = stack(li(ListingType.FORECLOSURE_SALE, source="s", sale_date=TODAY + timedelta(days=40)))
    assert "sale_near" not in far


def test_county_roll_heir_wording_is_a_record():
    ds = stack(li(ListingType.ESTATE_LEAD, source="s", raw={"heir_estate": {"owner_of_record": "X HEIRS"}}))
    assert "estate_lead" not in (ds.get("evidence") or {})


def test_name_based_matches_are_labelled_and_not_demoted():
    pr = {"decedent": "PAT EXAMPLE", "case_number": "26ES1", "match_confidence": "full"}
    plain = stack(li(ListingType.UNKNOWN, source="s", raw={"probate": {"decedent": "PAT EXAMPLE",
                                                                      "case_number": "26ES1"}}))
    for raw in ({"probate": pr}, {"probate": {**pr, "match_confidence": None, "case_count": 1}},
                {"probate": dict(plain_pr := {"decedent": "PAT EXAMPLE", "case_number": "26ES1"}),
                 "obituary": {"decedent": "PAT EXAMPLE"}},
                {"probate": plain_pr, "resolved_from_name": {"confidence": "exact"}},
                {"probate": plain_pr, "lis_pendens_resolution": {"matched_owner": "EXAMPLE PAT"}}):
        ds = stack(li(ListingType.UNKNOWN, source="s", raw=raw))
        assert ds["evidence"]["probate"] == "name_joined" and ds["name_matched_by"]
        assert (ds["stack"], ds["tier"], ds["score"]) == (plain["stack"], plain["tier"], plain["score"])
        assert "uncounted_categories" not in ds
    assert "evidence" not in plain
