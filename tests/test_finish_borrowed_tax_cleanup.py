"""scripts/finish_borrowed_tax_cleanup.py: the borrowed balance leaves the fields computed from it."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "finish_borrowed_tax_cleanup", Path(__file__).resolve().parents[1] / "scripts/finish_borrowed_tax_cleanup.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

FM = {"rank": 63, "why": {"cad_mid": 10, "delinq_early": 6, "arrears_stated": 4, "some_owners": 8, "absentee": 8,
                          "liquidity_major": 12, "margin_strong": 15},
      "flags": ["delinquent_1yr_early", "tax_arrears_known", "absentee_owner"], "years_delinquent": 1.0,
      "tax_arrears": 99.73, "owner_count": 2}


def test_fullmer_loses_exactly_the_balance_points():
    out, why = M.fix_fullmer(FM, 99.73)
    assert why is None and out["rank"] == 53 and out["tax_arrears"] is None and out["years_delinquent"] is None
    assert out["flags"] == ["absentee_owner"] and "arrears_stated" not in out["why"] and out["why"]["cad_mid"] == 10
    assert FM["rank"] == 63


def test_fullmer_with_another_balance_or_an_odd_rank_is_left():
    assert M.fix_fullmer(FM, 284.86) == (None, None)
    assert M.fix_fullmer(dict(FM, rank=70), 99.73)[1]
    assert M.fix_fullmer(None, 99.73) == (None, None)


def test_call_ready_rank_drops_by_the_points_the_balance_gave():
    cr = {"rank": 40, "facts": {}}
    assert M.fix_call_ready(cr, {"tax_arrears": 99.73, "years_delinquent": 1.0}, "NC")["rank"] == 32
    assert M.fix_call_ready(cr, {"tax_arrears": 4013.41, "years_delinquent": None}, "SC")["rank"] == 34
    assert M.fix_call_ready(cr, {"tax_arrears": 99.73, "years_delinquent": None}, "NC") is None
    assert M.fix_call_ready({"rank": 40, "facts": {"tax_verdict": "confirmed"}}, FM, "NC") is None


def test_signal_stack_follows_the_score():
    ss = {"count": 1, "signals": ["absentee_owner", "recorded_debt"], "categories": ["FINANCIAL"]}
    out = M.fix_signal_stack(ss, {"signals": []})
    assert out == {"count": 0, "signals": ["absentee_owner"], "categories": []}
    assert M.fix_signal_stack(ss, {"signals": ["recorded_debt"]}) is None
    keep = M.fix_signal_stack({"count": 1, "signals": ["lien_claim", "recorded_debt"], "categories": ["FINANCIAL"]},
                              {"signals": ["lien_claim"]})
    assert keep["signals"] == ["lien_claim"] and keep["count"] == len(keep["categories"])


def test_ripe_points_and_the_cap_at_100():
    fm = {"rank": 100, "why": {"cad_strong": 25, "delinq_ripe": 33, "arrears_stated": 4, "some_owners": 8,
                               "absentee": 8, "liquidity_major": 12, "margin_strong": 15},
          "flags": ["delinquent_2yr_plus", "tax_arrears_known", "absentee_owner"], "years_delinquent": 10.0,
          "two_year_plus": True, "tax_arrears": 4150.31}
    out, why = M.fix_fullmer(fm, 4150.31)
    assert why is None and out["rank"] == 68 and out["two_year_plus"] is False and out["flags"] == ["absentee_owner"]


def test_leftover_ripe_points_go_unless_the_row_has_its_own_record():
    fm = {"rank": 41, "why": {"delinq_ripe": 33, "some_owners": 8}, "flags": ["delinquent_2yr_plus"],
          "years_delinquent": None, "two_year_plus": True, "tax_arrears": None}
    out, why = M.fix_fullmer_residual(fm, {})
    assert out["rank"] == 8 and out["two_year_plus"] is False and out["flags"] == []
    assert M.fix_fullmer_residual(fm, {"two_year_delinquent": {"is_two_year_plus": True}})[0] is None
    assert M.fix_fullmer_residual({"rank": 8, "why": {"some_owners": 8}, "tax_arrears": None, "years_delinquent": None}, {}) == (None, None)


def test_the_removal_note_is_never_read_back_as_the_rows_own_tax():
    import types
    from foreclosure_scraper import enrichment_tax_owed as E
    old = {"date": "2026-12-24", "balance": 110.44, "year": 2025, "keys": ["tax_owed"], "why": "another parcel's bill"}
    for source in ("counties_generic.liensnc", "counties_nc.nc_ecourts_lis_pendens"):
        li = types.SimpleNamespace(raw={"tax_owed_removed": dict(old)}, source=source, state="NC", county="New Hanover", parcel_id="1")
        assert E._extract_passes(li)[0] == 110.44          # the defect: the note states a balance
        li.raw["tax_owed_removed"] = M.fix_roll_note(old)
        assert E._extract_passes(li) == (None, None, None)
        # the first pass's note sits inside another block and was never read
        li.raw = {"parcel_withdrawn_fallback_point": {"parcel_id": "9", "tax_removed": dict(old)}}
        assert E._extract_passes(li) == (None, None, None)
    new = M.fix_roll_note(old)
    assert new["removed_balance"] == 110.44 and new["removed_year"] == 2025 and new["why"] == old["why"]
    assert M.fix_roll_note(new) is None
