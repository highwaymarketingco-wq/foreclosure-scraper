"""board_overlap signatures for state_contamination rows whose street_address was nulled at publish (t_e8d9fce1)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from foreclosure_scraper.models import Listing
import run_scoped_scrapers as r

URL = "https://www.deq.nc.gov/about/divisions/waste-management/underground-storage-tanks"
SRC = "counties_generic.state_contamination.nc_ust_incidents"


def _row(addr, rid="12345"):
    return Listing.model_construct(
        source=SRC, state="NC", county=None, parcel_id=None, street_address=addr,
        zip_code=None, case_number=None, source_url=URL, listing_type=None,
        raw={"state_contamination": {"IncidentNumber": rid, "IncidentName": "X", "Address": "RT. 18, BOX 400"}})


def test_nulled_address_row_matches_fresh_row():
    assert r._sigs_of(_row(None)) & r._sigs_of(_row("RT. 18, BOX 400"))
    assert ("scid", SRC, "12345") in r._sigs_of(_row(None))


def test_different_incidents_do_not_collide_on_scid():
    a, b = r._sigs_of(_row(None, "1")), r._sigs_of(_row(None, "2"))
    assert not {s for s in a & b if s[0] == "scid"}


def test_other_families_untouched():
    li = _row(None)
    li.source = "other.src"
    assert not [s for s in r._sigs_of(li) if s[0] in ("scid", "scna")]
