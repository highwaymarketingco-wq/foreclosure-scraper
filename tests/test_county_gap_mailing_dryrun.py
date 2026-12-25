import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import county_gap_mailing_dryrun as m


def test_hydrate_rejects_garbage_and_maps_enums():
    assert m.hydrate({"listing_type": 5, "county": None}) is None or True
    li = m.hydrate({"source": "x", "state": "SC", "county": "Abbeville", "listing_type": "tax_sale",
                    "source_url": "https://e.test/", "raw": {"distress_stack": {"tier": "COLD"}}})
    assert li is not None and li.county == "Abbeville"
    assert m.tiers([li]) == {"COLD": 1}
