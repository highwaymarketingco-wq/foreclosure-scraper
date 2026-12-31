"""The error-rate audit's classes and sample draw (made-up rows)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import error_rate_audit as E  # noqa: E402


def _row(**kw):
    d = {"state": "NC", "county": "Example", "parcel_id": "1234", "owner_name": "DOE JANE",
         "street_address": "12 Oak St", "market_value": 100000,
         "raw": {"distress_stack": {"signals": ["tax_lien", "vacant_lot"]}, "tax_owed": {"balance": 500, "years_delinquent": 2}}}
    d.update(kw)
    return {"id": 1, "draws": ["warm"], "doc": d}


def _rec(**kw):
    r = {"owner": "DOE JANE", "address": "12 OAK STREET", "value": 101000, "building": 0}
    r.update(kw)
    return r


def test_matching_row_has_no_errors():
    res = E.compare(_row(), {"live": [_rec()]}, {}, {}, "2026-12-30")
    assert (res["parcel"], res["owner"], res["address"], res["value"], res["vacant_lot"]) == \
        ("on_county_record", "match", "match", "match", "no_building")
    assert res["tax_stored"] == "unverified" and res["signal_refuted_but_kept"] == "none"


def test_wrong_fields_are_named():
    rec = _rec(owner="ROE RICHARD", address="99 ELM RD", value=300000, building=50000)
    ans = {"tax_lien": {"verdict": "confirmed", "evidence": {"total_delinquent": 900, "years_delinquent": 2}}}
    res = E.compare(_row(), {"live": [rec]}, ans, {}, "2026-12-30")
    assert (res["owner"], res["address"], res["value"], res["vacant_lot"]) == \
        ("different", "different", "off_over_25pct", "building_10k_or_more")
    assert (res["tax_live"], res["tax_live_balance"], res["tax_live_years"]) == ("confirmed", "wrong", "ok")


def test_the_record_naming_the_owner_is_used():
    recs = [_rec(owner="ROE RICHARD", value=1), _rec()]
    assert E.compare(_row(), {"cache": recs}, {}, {}, "2026-12-30")["value"] == "match"


def test_unreadable_and_missing_parcels_are_not_the_same():
    assert E.compare(_row(), {"cache": None}, {}, {}, "2026-12-30")["parcel"] == "not_checkable"
    assert E.compare(_row(), {"cache": []}, {}, {}, "2026-12-30")["parcel"] == "not_on_county_record"


def test_refuted_signal_still_in_the_stack_is_reported_until_it_expires():
    led = {"tax_lien": {"verdict": "stale", "governs": ["tax_lien"], "expires_at": "2027-01-30", "evidence": {"reason": "paid"}}}
    res = E.compare(_row(), {}, {}, led, "2026-12-30")
    assert res["signal_refuted_but_kept"] == "tax_lien" and res["tax_stored"] == "wrong"
    led["tax_lien"]["expires_at"] = "2026-12-01"
    assert E.compare(_row(), {}, {}, led, "2026-12-30")["signal_refuted_but_kept"] == "none"


def test_draw_takes_every_hot_and_a_row_and_caps_each_group():
    pop = [(1, "HOT", "C", "NC", "X", ["tax_lien"]), (2, "COLD", "A", "NC", "X", [])]
    pop += [(i, "WARM", "C", "NC", "Y", ["vacant_lot"]) for i in range(10, 60)]
    p = E.draw(pop, per_signal=5, per_county=3, overall=7)
    assert p[1] == ["hot"] and p[2] == ["ab"]
    names = [n for v in p.values() for n in v]
    assert (names.count("sig:vacant_lot"), names.count("co:NC:Y"), names.count("warm")) == (5, 3, 7)


def test_rate_counts_only_checked_rows():
    assert E.rate({"match": 6, "different": 2, "not_checkable": 5, "partial": 2}, "owner") == (2, 10)


def test_the_closest_of_several_records_of_one_owner_prices_the_row():
    recs = [_rec(value=1435), _rec(value=100500)]
    assert E.compare(_row(), {"live": recs}, {}, {}, "2026-12-30")["value"] == "match"
