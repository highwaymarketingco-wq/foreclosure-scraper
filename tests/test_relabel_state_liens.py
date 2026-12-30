"""An SC DEW lien is a lien, not back property tax (2026-12-30). Invented data."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import relabel_state_liens as R  # noqa: E402
from foreclosure_scraper import distress_score as D  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed, property_tax_balance  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


def _li(listing_type, kind):
    return Listing(source=R.DEW, source_url="https://x/y", state="SC", county="Greenville",
                   listing_type=listing_type, street_address="9 OTHER PL", judgment_amount=900.0,
                   raw={"tax_owed": {"balance": 900.0, "kind": kind, "source": R.DEW}})


def test_the_row_is_retyped_and_the_balance_relabelled():
    row = _li(ListingType.TAX_LIEN, "delinquent_tax").model_dump(mode="json")
    new, old = R.change(row)
    assert new["listing_type"] == "state_lien" and new["raw"]["tax_owed"]["kind"] == "state_tax_lien"
    assert new["raw"]["tax_owed"]["balance"] == 900.0 and old["listing_type"] == "tax_lien"
    row["listing_type"], row["raw"]["tax_owed"] = "state_lien", new["raw"]["tax_owed"]
    assert R.change(row) == ({}, {})


def test_it_scores_as_a_lien_and_not_as_tax():
    got = D._score_group([_li(ListingType.STATE_LIEN, "state_tax_lien")], {}, date(2026, 12, 30))
    assert "state_lien" in got["signals"] and "tax_lien" not in got["signals"]


def test_a_later_pass_keeps_the_balance_off_property_tax():
    li = _li(ListingType.STATE_LIEN, "delinquent_tax")
    enrich_tax_owed([li], date(2026, 12, 30))
    to = li.raw["tax_owed"]
    assert to["kind"] == "state_tax_lien" and property_tax_balance(li.raw, li.source) is None


def _merged_row():
    li = _li(ListingType.TAX_LIEN, "delinquent_tax")
    li.raw["also_seen_in"] = [{"source": "counties_sc.qpaybill_delinquent_roll", "url": "u"}]
    li.raw["qpaybill_roll"] = {"balance_owed": 900.0, "years_unpaid": ["2024", "2025"]}
    return li


def test_a_row_merged_with_a_county_roll_is_left_alone():
    li = _merged_row()
    assert R.change(li.model_dump(mode="json")) == ({}, {})
    enrich_tax_owed([li], date(2026, 12, 30))
    assert li.raw["tax_owed"]["kind"] == "delinquent_tax" and li.listing_type is ListingType.TAX_LIEN


def test_a_new_lien_pull_cannot_take_the_county_row_s_tax_type():
    old, new = _merged_row(), _li(ListingType.STATE_LIEN, "state_tax_lien")
    for got in (old.merge(new), new.merge(old)):
        assert got.listing_type is ListingType.TAX_LIEN


def test_department_of_revenue_balances_are_not_property_tax():
    for src in ("counties_sc.sc_dor_tax_lien", "counties_sc.sc_state_tax_lien"):
        raw = {"tax_owed": {"balance": 5.0, "kind": "delinquent_tax", "source": src}}
        assert property_tax_balance(raw, src) is None


def test_a_merged_row_whose_balance_is_the_lien_s_is_renamed_and_keeps_its_type():
    li = _li(ListingType.TAX_LIEN, "delinquent_tax")
    li.raw["also_seen_in"] = [{"source": "counties_sc.qpaybill_delinquent_roll", "url": "u"}]
    new, _old = R.change(li.model_dump(mode="json"))
    assert "listing_type" not in new
    assert new["raw"]["tax_owed"]["kind"] == "state_tax_lien" and new["raw"]["tax_owed"]["balance"] == 900.0
    enrich_tax_owed([li], date(2026, 12, 30))
    assert li.raw["tax_owed"]["kind"] == "state_tax_lien" and li.raw["tax_owed"]["balance"] == 900.0
    # and when the lien's own block still states the figure, a later pass reads it as the lien's
    li.raw["sc_state_tax_lien"] = {"balance": 900.0, "source": R.DEW}
    li.raw["tax_owed"]["basis"] = "own_record"
    enrich_tax_owed([li], date(2026, 12, 30))
    assert li.raw["tax_owed"]["kind"] == "state_tax_lien"
