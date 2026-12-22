"""equity_pct_for_ranking() (valuation/grading.py) prefers the as-is equity pct over the
ARV-based one, and each of its three readers (grading._risk_score, distress_score._equity_info,
enrichment_strategy_fit._equity_pct) picks it up. docs/DPA_LEAD_RULES.md: value is as-is,
never after-repair -- the one remaining ARV-contaminated path, closed 2026-12-22."""
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from foreclosure_scraper.valuation.grading import equity_pct_for_ranking, grade
from foreclosure_scraper.valuation import calc as _calc
from foreclosure_scraper.distress_score import _equity_info
from foreclosure_scraper.enrichment_strategy_fit import _equity_pct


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
    band, evidenced = _equity_info(li)
    assert band == "low"


def test_strategy_fit_equity_pct_reads_as_is():
    raw = {"equity": {"pct": 0.60, "pct_as_is": 0.10}}
    assert _equity_pct(raw) == 0.10
