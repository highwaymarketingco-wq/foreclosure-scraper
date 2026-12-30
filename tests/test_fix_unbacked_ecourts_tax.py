"""An eCourts row keeps a tax balance only when something backs it (2026-12-30). Invented values."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_unbacked_ecourts_tax as F  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


def _li(extra):
    return Listing.model_validate({"source": "nc_ecourts_judgments", "source_url": "https://x/y", "state": "NC",
                                   "county": "Testcounty", "listing_type": "lien_claim", "raw": {
                                       "tax_owed": {"balance": 100.0, "year": 2025},
                                       "amount_owed": {"value": 100.0, "source": "tax_owed"}, **extra}})


def test_unbacked_goes_and_a_block_or_confirmed_check_keeps_it():
    patch, old = F.change(_li({}))
    assert {"tax_owed", "amount_owed"} <= set(patch) and old["tax_owed"]["balance"] == 100.0
    assert F.change(_li({"nc_ptscloud_delinquent_tax": {"principal_tax_due": 100.0}})) == ({}, {})
    assert F.change(_li({"verification": [{"signal": "tax_lien", "verdict": "confirmed"}]})) == ({}, {})
