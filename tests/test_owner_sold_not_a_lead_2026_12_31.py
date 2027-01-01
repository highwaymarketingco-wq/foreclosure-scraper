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


def test_a_labelling_pass_keeps_the_rating_and_never_rates_by_itself():
    from datetime import date
    today = date(2026, 12, 31)
    hit = {"owner": "NEWMAN PAT", "sale_date": "2026-11-02", "sale_price": 150000}
    row = {"owner_name": "OLDFIELD JAMIE", "source": "x.county_delinquent_tax", "parcel_id": "1",
           "county": "York", "state": "SC", "raw": {"distress_stack": {"tier": "WARM"}}}

    def patch():
        return L.row_patch(row, bands={}, cutoffs={}, today=today, county=(hit, "exact")).get("deed_out")

    fresh = patch()
    assert fresh["proof"] == "review" and not L.deed_out_sold(fresh)
    for rating in ({"proof": "strong"}, {"proof": "review", "review": "held by hand after review"}):
        held = {k: v for k, v in fresh.items() if k not in ("proof", "review")}
        row["raw"]["deed_out"] = {**held, **rating}
        assert patch() is None


def test_a_score_hold_does_not_keep_a_sold_row_warm():
    import sys
    from datetime import date
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import score_board_streaming as S
    old = {"tier": "WARM", "signals": ["price_cut"]}
    assert S.held_reason(old, {"tier": "COLD", "signals": []}, [], date(2026, 12, 31))
    gone = {"tier": "COLD", "signals": [], "owner_sold": {"deed_date": "2026-11-02"}}
    assert S.held_reason(old, gone, [], date(2026, 12, 31)) is None
