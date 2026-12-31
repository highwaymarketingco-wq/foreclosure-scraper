import importlib.util
from datetime import date
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "scripts" / "fix_hot_county_check.py"
_spec = importlib.util.spec_from_file_location("fix_hot_t", _P)
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)
TODAY = date(2026, 12, 29)


def heir(**kw):
    base = {"source": "counties_nc.nc_heir_estate_parcels", "listing_type": "estate_lead", "state": "NC",
            "county": "Rutherford", "parcel_id": "1", "judgment_amount": 40.0,
            "raw": {"amount_owed": {"value": 40.0, "source": "judgment"},
                    "tax_owed": {"balance": 300.0, "basis": "county_site_verified",
                                 "delinquent_years": [2024, 2025]}}}
    return dict(base, **kw)


def test_amount_owed_follows_the_balance_and_a_paid_one_goes():
    row = heir()
    assert F.fix_owed(row, row["raw"])
    assert row["raw"]["amount_owed"]["value"] == 300.0 and row["judgment_amount"] == 300.0
    paid = heir()
    paid["raw"]["verification"] = [{"signal": "tax_lien", "verdict": "stale",
                                    "evidence": {"reason": "paid_since_snapshot"}}]
    assert F.fix_owed(paid, paid["raw"])
    assert "amount_owed" not in paid["raw"] and paid["judgment_amount"] is None
    court = heir(listing_type="foreclosure_sale")
    assert not F.fix_owed(court, court["raw"])


def test_value_follows_the_county_in_nc_only_and_ignores_placeholders():
    none_put_off = {"1": {"total": 26400, "deferred": 0}}
    row = {"state": "NC", "county": "Rutherford", "parcel_id": "1", "market_value": 26400, "tax_value": 19500, "raw": {}}
    assert F.fix_value(row, row["raw"], {"market_value": 26400}, TODAY, none_put_off)
    assert row["tax_value"] == 26400
    for state, layer in (("SC", 26400), ("NC", 100)):
        other = {"state": state, "county": "Rutherford", "parcel_id": "1", "market_value": 26400, "tax_value": 19500, "raw": {}}
        assert not F.fix_value(other, other["raw"], {"market_value": layer}, TODAY, none_put_off)
        assert other["tax_value"] == 19500


def test_vacant_parcel_loses_only_a_footprint_estimate():
    row = {"property_kind": "single_family", "living_sqft": 1360,
           "raw": {"footprint": {"estimated": True, "est_living_sqft": 1360}}}
    assert F.fix_vacant(row, row["raw"], {"land_use": "Vacant"}, TODAY)
    assert row["property_kind"] == "land" and row["living_sqft"] is None
    real = {"property_kind": "single_family", "living_sqft": 2000,
            "raw": {"footprint": {"estimated": True, "est_living_sqft": 1360}}}
    assert not F.fix_vacant(real, real["raw"], {"land_use": "Vacant"}, TODAY)


def test_change_has_an_exact_undo():
    row = heir()
    patch, old, why = F.change_for(row, {"owed"}, {}, 1, TODAY)
    assert patch["judgment_amount"] == 300.0 and old["judgment_amount"] == 40.0
    assert old["raw"]["amount_owed"]["value"] == 40.0 and why


def test_rutherford_value_adds_the_deferred_part_and_waits_without_it():
    row = {"state": "NC", "county": "Rutherford", "parcel_id": "1", "market_value": 260900.0}
    cache = {"market_value": 30900.0}
    assert F.fix_value(dict(row), {}, cache, date(2026, 12, 29), {}) == ""
    r = dict(row, tax_value=1.0)
    F.fix_value(r, {}, cache, date(2026, 12, 29), {"1": {"total": 30900.0, "deferred": 230000.0}})
    assert r["market_value"] == 260900.0 and r["tax_value"] == 1.0


def test_a_different_house_number_holds_value_and_vacant():
    assert F.other_house({"street_address": "189 A ST"}, {"address": "143 A ST"})
    assert not F.other_house({"street_address": "189 A ST"}, {"address": "0 A ST"})


def test_a_road_of_filler_is_never_published():
    for text in ("0", "0&nbsp;&nbsp;"):
        raw = {}
        assert F.fix_road({}, raw, {"address": text}) == "" and not raw
    raw = {}
    F.fix_road({}, raw, {"address": "0&nbsp;EXAMPLE&nbsp;RD"})
    assert raw["situs_road_only"]["road"] == "EXAMPLE RD"


def test_owed_leaves_out_the_bill_not_late_and_respects_the_county_total():
    def row(total):
        r = heir()
        r["raw"]["tax_owed"] = {"balance": 3098.7, "not_yet_late_amount": 695.72, "not_yet_late_years": [2026],
                                "years_delinquent": 3}
        r["raw"]["verification"] = [{"signal": "tax_lien", "verdict": "confirmed",
                                     "evidence": {"total_late_balance": total}}]
        return r
    r = row(2402.98)
    assert F.fix_owed(r, r["raw"]) and r["raw"]["amount_owed"]["value"] == 2402.98
    r = row(19.64)
    assert F.fix_owed(r, r["raw"]) == ""


def test_a_vacant_zero_lot_does_not_revalue_a_house():
    row = {"state": "NC", "county": "Buncombe", "street_address": "12 A ST", "market_value": 400000}
    cache = {"address": "0 A ST", "land_use": "VACANT", "market_value": 10000}
    assert F.vacant_lot_beside(row, cache) and F.fix_value(row, {}, cache, TODAY) == ""


def test_a_bill_far_above_its_own_original_is_not_copied():
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location(
        "fhcc", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "fix_hot_county_check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    bad = {"feed": {"years_detail": [{"year": 2025, "amount_due": 1026.27, "original_due": 59.51, "bills": ["a"]}]}}
    good = {"feed": {"years_detail": [{"year": 2022, "amount_due": 90.0, "original_due": 59.51, "bills": ["b"]}]}}
    assert m.corrupt_bill(bad) and not m.corrupt_bill(good)
