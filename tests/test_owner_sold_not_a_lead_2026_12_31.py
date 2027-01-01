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


def _record_row(block):
    return {"owner_name": "OLDFIELD JAMIE", "source": "x.county_delinquent_tax", "parcel_id": "1",
            "county": "York", "state": "SC",
            "raw": {"distress_stack": {"tier": "WARM"}, "deed_out": block}}


def _patch(row, hit, sales=()):
    from datetime import date
    return L.row_patch(row, bands={}, cutoffs={}, today=date(2026, 12, 31), county=(hit, "exact"),
                       sales=sales).get("deed_out")


def test_a_newer_county_sale_does_not_reset_a_strong_yes():
    row = _record_row(STRONG)
    for hit in ({"owner": "THIRDMAN LEE", "sale_date": "2026-12-20", "sale_price": 90000},
                {"owner": "THIRDMAN LEE", "sale_date": "2026-12-20", "sale_price": 0}):
        assert _patch(row, hit) is None
    # the county names the row's owner again: the county-record proof no longer holds
    assert _patch(row, {"owner": "OLDFIELD JAMIE", "sale_date": "2015-01-01"})["status"] == "unknown"


def test_a_sales_record_mark_survives_a_partial_sales_index():
    held = {**STRONG, "basis": L.RECORD_BASES[1]}
    lagging = {"owner": "OLDFIELD JAMIE", "sale_date": "2015-01-01"}     # county roll not caught up
    assert _patch(_record_row(held), lagging) is None                    # the sale is not in this index
    caught_up = {"owner": "OLDFIELD JAMIE", "sale_date": "2026-12-01"}   # the row's owner bought it
    assert _patch(_record_row(held), caught_up)["status"] == "unknown"


def test_call_ready_leaves_the_foreclosure_lane_alone():
    from datetime import date
    from foreclosure_scraper import call_ready as C
    today = date(2026, 12, 31)
    upset = {"state": "NC", "county": "Buncombe", "owner_name": "OLDFIELD JAMIE", "parcel_id": "1",
             "listing_type": "foreclosure_sale", "sale_date": "2026-12-28", "source": "x.sale",
             "raw": {"upset_bid": {"deadline_iso": "2027-01-08"}}}
    before = C.call_ready(upset, today)
    upset["raw"]["deed_out"] = STRONG
    after = C.call_ready(upset, today)
    assert after["lane"] == "D" and after == before and "owner_sold" not in after["unmet"]
    sold = {**upset, "listing_type": "tax_lien", "sale_date": None,
            "raw": {"deed_out": STRONG, "distress_stack": {"tier": "COLD"}}}
    assert "owner_sold" in C.call_ready(sold, today)["unmet"]


def test_what_still_revokes_or_replaces_a_rated_yes():
    third = {"owner": "THIRDMAN LEE", "sale_date": "2026-12-20", "sale_price": 90000}
    searched = _record_row(STRONG)
    searched["raw"]["rod_chain"] = {"status": "ok", "conveyed_out_since": [], "fetched_at": "2026-12-28",
                                    "owner_searched": "OLDFIELD JAMIE", "binding": {"status": "book_page"}}
    assert _patch(searched, third)["status"] == "no"          # a later "none found" outranks it
    weak = _record_row({**STRONG, "proof": "review", "review": "price under $1,000"})
    assert _patch(weak, third)["instrument"] == {"date": "2026-12-20"}        # looked at again
    namesake = {"owner": "OLDFIELD SAM", "sale_date": "2026-12-20", "sale_price": 90000}
    assert _patch(_record_row(STRONG), namesake) is None      # a shared surname is not the owner
