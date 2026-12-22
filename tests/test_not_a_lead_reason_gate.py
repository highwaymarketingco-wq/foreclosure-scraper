"""2026-12-22 case-type mislabel fix: raw['not_a_lead_reason'] (criminal case,
minor party -- SC Public Index relabel) holds a row out of BOTH scores: the
distress-tier scorer (distress_score._collect/_score_group) and the equity
engine (enrichment_equity.enrich_equity)."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper.distress_score import _collect, _score_group
from foreclosure_scraper.enrichment_equity import enrich_equity
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 22)


def _criminal_relabeled_listing() -> Listing:
    return Listing(
        source="counties_sc.sc_public_index", source_url="u",
        listing_type=ListingType.UNKNOWN, state="SC", county="Spartanburg",
        owner_name="John Lankford Minor Jr",
        raw={"not_a_lead_reason": "criminal case",
             "court": {"case_type": "Criminal-Clerk"},
             "calc": {"arv_expected": 245000}},
    )


def test_collect_holds_everything_for_a_not_a_lead_row():
    li = _criminal_relabeled_listing()
    c = _collect(li, None, TODAY)
    assert c.signals == []
    assert any("not_a_lead" in h for h in c.held)


def test_score_group_never_scores_a_not_a_lead_only_group():
    li = _criminal_relabeled_listing()
    result = _score_group([li], {}, TODAY)
    assert result["tier"] == "COLD"


def test_enrich_equity_never_writes_equity_for_a_not_a_lead_row():
    li = _criminal_relabeled_listing()
    li.raw["opening_bid"] = 50000  # even with real debt-shaped data present
    enrich_equity([li])
    assert "equity" not in li.raw


def test_enrich_equity_clears_a_stale_equity_block_on_relabel():
    """A row relabeled AFTER an earlier run already wrote an equity figure must
    not keep publishing it."""
    li = _criminal_relabeled_listing()
    li.raw["equity"] = {"value": 50000, "pct": 0.2, "payoff_source": "opening_bid",
                         "confidence": "low"}
    enrich_equity([li])
    assert "equity" not in li.raw
