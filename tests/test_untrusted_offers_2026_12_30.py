"""No offer figures without a trusted value; building-only last-sale amounts. Made-up rows."""
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fix_untrusted_offers as F  # noqa: E402
from foreclosure_scraper.valuation import grading as G  # noqa: E402


def _calc(**kw):
    return {"arv_expected": 100000.0, "as_is_value": 90000.0, "offer_low": 9000.0, "offer_target": 27000.0,
            "offer_max": 45000.0, "est_resale_as_is": 76500.0, "est_gross_margin": 40000.0,
            "deal_status": "OK", **kw}


def test_a_trusted_value_keeps_its_offers():
    calc = _calc()
    G.gate_calc_dict(calc)
    assert calc["offer_max"] == 45000.0 and F.offer_block({"calc": _calc()}) is None


def test_no_offer_without_an_arv():
    calc = _calc(arv_expected=None)
    G.gate_calc_dict(calc)
    assert not set(F.FIELDS) & set(calc) and calc["as_is_value"] == 90000.0
    assert G.OFFER_NOTE in calc["notes"]


def test_a_contradicted_comp_arv_alone_keeps_offers_and_verdict():
    calc = _calc(arv_flags=["arv_above_anchor"])
    G.gate_calc_dict(calc)
    assert calc["offer_max"] == 45000.0 and calc["deal_status"] == "OK"
    assert F.offer_block({"calc": calc, "equity": {"withheld": True}}) is None


def test_the_script_drops_offers_without_an_arv_once():
    out = F.offer_block({"calc": _calc(arv_expected=None)})
    assert out and not set(F.FIELDS) & set(out) and out["as_is_value"] == 90000.0
    assert F.offer_block({"calc": out}) is None


def test_last_sale_holding_the_building_alone():
    raw = {"last_sale": {"date": "2001-01-01", "amount": 40000.0, "basis": "assessor_value"},
           "value_split": {"building_value": 40000.0, "land_value": 60000.0}}
    assert F.last_sale_block(raw, 100000)["amount"] == 100000
    assert F.last_sale_block(raw, None) == {"date": "2001-01-01", "amount": None, "basis": "date_only"}
    assert F.last_sale_block(raw, 40000)["basis"] == "date_only"
    raw["last_sale"]["amount"] = 100000.0
    assert F.last_sale_block(raw, 100000) is None


def test_the_write_call_matches_the_board_writer():
    inspect.signature(F.patch_rows_by_id).bind({}, {}, docs_dir=Path("docs"))


def test_no_offer_on_a_county_figure_that_is_itself_contradicted():
    for extra in ({"arv_flags": ["floor_raise_large_anchor_disputed"]},
                  {"arv_flags": ["county_values_disagree", "floor_rejected_extreme"], "as_is_value": 900000.0}):
        calc = _calc(**extra)
        assert F.offer_block({"calc": calc}) is not None
        G.gate_calc_dict(calc)
        assert not set(F.FIELDS) & set(calc)


def test_one_weak_sign_alone_does_not_doubt_the_county_figure():
    for extra in ({"arv_flags": ["county_values_disagree"], "as_is_value": 900000.0},
                  {"arv_flags": ["floor_rejected_extreme"]},
                  {"arv_flags": ["county_values_disagree", "floor_rejected_extreme"]}):
        assert F.offer_block({"calc": _calc(**extra)}) is None


def test_a_county_figure_far_above_the_refused_floor_is_doubtful_on_its_own():
    calc = _calc(arv_flags=["floor_rejected_extreme"], as_is_value=900000.0)
    assert F.offer_block({"calc": calc}) is not None


def test_the_grade_no_longer_quotes_the_removed_verdict():
    calc = _calc(arv_expected=None)
    row = {"source": "counties_nc.example", "source_url": "https://example.org", "state": "NC", "county": "Example",
           "listing_type": "tax_lien", "property_kind": "unknown", "market_value": 90000.0, "opening_bid": 2000.0,
           "raw": {"calc": calc, "grade": {"financial": "A", "rationale": ["Bid is at/under DPA's low offer"]}}}
    new, old = F.plan_row(row, lambda r: None)
    assert "offer" not in " ".join(new["grade"]["rationale"]).lower() and old["grade"]["financial"] == "A"
    assert "offer_max" in row["raw"]["calc"]   # the row passed in is not changed
