"""Owner rule 2026-12-31: a sold property is not a lead. All names are made up."""
from types import SimpleNamespace as NS

from foreclosure_scraper import distress_score as D
from foreclosure_scraper import land_labels as L

STRONG = {"status": "yes", "basis": L.RECORD_BASES[0], "proof": "strong",
          "instrument": {"date": "2026-11-02"}}


def li(owner, block=None):
    return NS(owner_name=owner, raw={"deed_out": block} if block else {})


def test_a_strong_yes_takes_the_parcel_off():
    assert D.owner_sold([li("OLDFIELD JAMIE", STRONG)]) == {"deed_date": "2026-11-02"}
    assert D.owner_sold([li("OLDFIELD JAMIE", STRONG), li("JAMIE OLDFIELD"), li(None)])
    ds = {"owner_sold": {"deed_date": "2026-11-02"}}
    assert D._sold_cap(ds, "WARM") == "COLD" and ds["tier_withheld"] == "WARM"


def test_weak_proof_the_buyers_own_problem_and_the_foreclosure_lane_stay():
    assert D.owner_sold([li("OLDFIELD JAMIE", {**STRONG, "proof": "review"})]) is None
    assert D.owner_sold([li("OLDFIELD JAMIE")]) is None
    assert D.owner_sold([li("OLDFIELD JAMIE", STRONG), li("NEWMAN PAT")]) is None
    assert D._sold_cap({"owner_sold": {}, "lane": "foreclosure"}, "HOT") == "HOT"
    assert D._sold_cap({"owner_sold": {"deed_date": "x"}, "lane": "foreclosure"}, "HOT") == "HOT"
