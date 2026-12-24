"""Owner decision 2026-12-24: a pass through score_board does not re-score a heir-estate parcel."""
from datetime import datetime

from foreclosure_scraper import distress_score as ds
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

HEIR = "counties_nc.nc_heir_estate_parcels"


def _li(source, parcel, raw=None, lt=ListingType.ESTATE_LEAD):
    now = datetime.utcnow()
    return Listing(source=source, source_url="https://x/" + parcel, listing_type=lt, property_kind=PropertyKind.UNKNOWN,
                   county="Wake", state="NC", parcel_id=parcel, first_seen=now, last_seen=now, raw=raw or {})


def _stack(tier):
    return {"distress_stack": {"tier": tier, "stack": 9, "score": 99, "signals": ["kept"], "categories": []}}


def test_a_scored_heir_parcel_and_its_parcel_mates_keep_their_score():
    heir, mate = _li(HEIR, "1111111111", _stack("WARM")), _li("counties_nc.x_tax", "1111111111", _stack("WARM"), ListingType.TAX_LIEN)
    other = _li("counties_nc.x_tax", "2222222222", _stack("WARM"), ListingType.TAX_LIEN)
    ds.score_board([heir, mate, other], today=datetime(2026, 12, 24).date())
    assert heir.raw["distress_stack"]["signals"] == ["kept"] and mate.raw["distress_stack"]["signals"] == ["kept"]
    assert other.raw["distress_stack"].get("signals") != ["kept"]            # everything else is scored as before
    assert ds.LAST_STATS["score_left_standing"] == 2


def test_a_new_heir_row_with_no_score_is_scored():
    heir = _li(HEIR, "3333333333")
    ds.score_board([heir], today=datetime(2026, 12, 24).date())
    assert heir.raw["distress_stack"]["tier"] in ("HOT", "WARM", "COLD")


def test_an_explicit_empty_set_scores_them_again():
    heir = _li(HEIR, "4444444444", _stack("WARM"))
    ds.score_board([heir], today=datetime(2026, 12, 24).date(), leave_scored_sources=frozenset())
    assert heir.raw["distress_stack"].get("signals") != ["kept"]
