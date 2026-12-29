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
    row = {"state": "NC", "county": "Rutherford", "market_value": 26400, "tax_value": 19500, "raw": {}}
    assert F.fix_value(row, row["raw"], {"market_value": 26400}, TODAY)
    assert row["tax_value"] == 26400
    for state, layer in (("SC", 26400), ("NC", 100)):
        other = {"state": state, "county": "Rutherford", "market_value": 26400, "tax_value": 19500, "raw": {}}
        assert not F.fix_value(other, other["raw"], {"market_value": layer}, TODAY)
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
