"""equity_pct_for_ranking() (valuation/grading.py) prefers the as-is equity pct over the
ARV-based one, and each of its three readers (grading._risk_score, distress_score._equity_info,
enrichment_strategy_fit._equity_pct) picks it up. docs/DPA_LEAD_RULES.md: value is as-is,
never after-repair -- the one remaining ARV-contaminated path, closed 2026-12-22."""
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from foreclosure_scraper.valuation.grading import equity_pct_for_ranking, grade
from foreclosure_scraper.valuation import calc as _calc
from foreclosure_scraper.distress_score import _equity_info
from foreclosure_scraper.enrichment_strategy_fit import _equity_pct
from foreclosure_scraper.enrichment_equity import as_is_value_implausible, enrich_equity


def _li(**kw):
    base = dict(source="s", source_url="x", listing_type=ListingType.TAX_LIEN,
                state="NC", county="Polk", property_kind=PropertyKind.SINGLE_FAMILY)
    base.update(kw)
    return Listing(**base)


def test_equity_pct_for_ranking_prefers_as_is():
    assert equity_pct_for_ranking({"pct": 0.60, "pct_as_is": 0.20}) == (0.20, True)


def test_equity_pct_for_ranking_falls_back_to_arv_when_no_as_is():
    assert equity_pct_for_ranking({"pct": 0.60}) == (0.60, False)


def test_equity_pct_for_ranking_handles_missing_or_bad_input():
    assert equity_pct_for_ranking({}) == (None, False)
    assert equity_pct_for_ranking(None) == (None, False)


def test_risk_score_uses_as_is_equity_not_arv():
    # ARV says high equity (0.60 -> +6); as-is says underwater (-0.10 -> -12, is_underwater).
    # The DPA rule (value is as-is) means the row must score as underwater, not high-equity.
    li = _li(tax_value=150_000.0)
    c = _calc.compute(li)
    li.raw["calc"] = _calc.to_dict(c)
    li.raw["equity"] = {"pct": 0.60, "pct_as_is": -0.10, "is_underwater": True}
    g = grade(li, c)
    assert any("underwater" in n for n in g.rationale)
    assert not any("high real equity" in n for n in g.rationale)


def test_distress_equity_info_bands_on_as_is_not_arv():
    li = _li(tax_value=150_000.0)
    c = _calc.compute(li)
    li.raw["calc"] = _calc.to_dict(c)
    # ARV pct would band "high" (0.50); as-is pct bands "low" (0.05).
    li.raw["equity"] = {"pct": 0.50, "pct_as_is": 0.05, "evidenced": False}
    band, evidenced, conflict = _equity_info(li)
    assert band == "low"
    assert conflict is False


def test_strategy_fit_equity_pct_reads_as_is():
    raw = {"equity": {"pct": 0.60, "pct_as_is": 0.10}}
    assert _equity_pct(raw) == 0.10


# ---- sanity guard (2026-12-22): as_is_value_implausible ----------------------------------

def test_implausible_under_quarter_of_assessed():
    # as_is 40,000 vs assessed 200,000 -> under a quarter of assessed.
    assert as_is_value_implausible(40_000, 0.5, 200_000) is not None


def test_implausible_worse_than_minus_100_pct():
    assert as_is_value_implausible(100_000, -1.5, None) is not None


def test_plausible_normal_case():
    assert as_is_value_implausible(150_000, 0.3, 160_000) is None
    assert as_is_value_implausible(150_000, -0.4, 160_000) is None  # underwater but not <-100%


def test_implausible_needs_a_positive_assessed_value():
    # no assessed_value on file -> the assessed-ratio check can't fire; only the -100% check can.
    assert as_is_value_implausible(40_000, 0.5, None) is None
    assert as_is_value_implausible(40_000, 0.5, 0) is None


def test_enrich_equity_suppresses_as_is_fields_on_conflict():
    li = _li(assessed_value=200_000.0)
    li.raw = {"calc": {"arv_expected": 300_000, "as_is_value": 40_000},  # under 1/4 of 200k
              "amount_owed": {"value": 120_000, "source": "judgment",
                               "is_actual_debt": True, "confidence": "high"}}
    enrich_equity([li])
    eq = li.raw["equity"]
    assert eq["as_is_conflict"] is True
    assert eq["value_as_is"] is None and eq["pct_as_is"] is None
    assert eq["pct"] == 0.6  # the ARV figure is still published, just not promoted


def test_equity_pct_for_ranking_returns_nothing_on_conflict():
    # No fallback to the ARV pct either -- a conflict means "don't trust this row",
    # not "use the other number".
    assert equity_pct_for_ranking({"pct": 0.6, "as_is_conflict": True}) == (None, False)


def test_risk_score_reports_value_conflict_not_a_silent_arv_fallback():
    li = _li(tax_value=150_000.0)
    c = _calc.compute(li)
    li.raw["calc"] = _calc.to_dict(c)
    li.raw["equity"] = {"pct": 0.6, "as_is_conflict": True,
                         "as_is_conflict_reason": "pct_as_is worse than -100%"}
    g = grade(li, c)
    assert any("value conflict" in n for n in g.rationale)
    assert not any("high real equity" in n for n in g.rationale)


def test_distress_equity_info_publishes_no_band_on_conflict_not_even_roi():
    li = _li(tax_value=150_000.0)
    c = _calc.compute(li)
    li.raw["calc"] = _calc.to_dict(c)
    li.raw["calc"]["roi_pct"] = 80.0  # would band "high" via the ROI fallback if reached
    li.raw["equity"] = {"as_is_conflict": True}
    band, evidenced, conflict = _equity_info(li)
    assert band is None
    assert conflict is True
