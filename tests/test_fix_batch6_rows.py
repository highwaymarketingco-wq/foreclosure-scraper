"""R2 and R25 stored values (2026-12-30)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_batch6_rows as F  # noqa: E402

from foreclosure_scraper import board_db, enrichment_address_final as E  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


def test_the_cents_and_a_name_are_not_a_street():
    assert F.bogus_street({"street_address": "12 owed by EXAMPLE WAY"})
    assert not F.bogus_street({"street_address": "12 Example Way"})
    li = Listing.model_validate({"source": "s", "source_url": "https://example.invalid/", "state": "SC",
                                 "county": "Dillon", "listing_type": "tax_lien"})
    desc = "Delinquent tax of $1,023.12 owed by EXAMPLE PAT WAY"
    assert E._property_address_in(li, desc, {}) is None
    assert E._property_address_in(li, "property at 9 Example Way", {}) == "9 Example Way"


def test_street_is_an_identity_field_so_the_rekey_writer_is_needed():
    assert "street_address" in board_db.IDENTITY_FIELDS
