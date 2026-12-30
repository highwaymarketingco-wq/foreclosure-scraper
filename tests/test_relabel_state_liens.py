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
