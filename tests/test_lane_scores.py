"""Two lanes, two scores, no summed rank (lane_scores.py, burndown R11)."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import lane_scores
from foreclosure_scraper.distress_score import score_board
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.publish_internal import scrub_raw

TODAY = date(2026, 12, 29)


def _li(n: int, lt=ListingType.ESTATE_LEAD, owner="SAMPLE HEIRS", value=200_000, ds=None, **kw):
    return Listing(source="test.source", source_url=f"http://x/{n}", listing_type=lt, state="NC",
                   county="Wake", parcel_id=f"1234{n:04d}", owner_name=owner,
                   raw={"calc": {"as_is_value": value}, "distress_stack": ds or {"signals": ["estate_lead"]}},
                   **kw)


def _lanes(li):
    return lane_scores.parcel_lanes([lane_scores.row_facts(li, TODAY)])


def test_flag_off_writes_nothing(monkeypatch):
    monkeypatch.delenv(lane_scores.FLAG, raising=False)
    rows = [_li(1)]
    score_board(rows, today=TODAY)
    assert "lane_scores" not in rows[0].raw


def test_flag_on_stores_beside_the_current_score_on_a_whole_board_call_only(monkeypatch):
    monkeypatch.setenv(lane_scores.FLAG, "1")
    rows = [_li(1)]
    score_board(rows, today=TODAY)
    assert rows[0].raw["distress_stack"]["score"] > 0
    assert rows[0].raw["lane_scores"]["dpa"]["shortlist"] is True
    part = [_li(2)]
    score_board(part, today=TODAY, suspicious_keys=frozenset())
    assert "lane_scores" not in part[0].raw


def test_lane_scores_are_not_published():
    public, kept = scrub_raw({"lane_scores": {"v": 1}, "calc": {}}, internal=True)
    assert "lane_scores" not in public and "lane_scores" in kept


def test_title_fact_orders_before_equity_and_floor_only_sorts_lower():
    heirs = _lanes(_li(1, value=120_000))["dpa"]["key"]
    plain = _lanes(_li(2, lt=ListingType.TAX_LIEN, owner="PAT SAMPLE", value=900_000,
                       ds={"signals": ["tax_lien"]}))["dpa"]["key"]
    low = _lanes(_li(3, value=50_000))["dpa"]["key"]
    assert heirs > plain > low


def test_supporting_signals_alone_are_in_neither_lane():
    li = _li(1, lt=ListingType.DISTRESSED, owner="PAT SAMPLE",
             ds={"signals": ["code_enforcement", "vacant_lot"]})
    assert _lanes(li) == {}


def test_sale_date_goes_to_the_foreclosure_lane_and_a_passed_one_gets_no_rank():
    near = _li(1, lt=ListingType.FORECLOSURE_SALE, owner="PAT SAMPLE", sale_date=date(2027, 1, 8),
               ds={"signals": ["foreclosure_sale"]})
    past = _li(2, lt=ListingType.FORECLOSURE_SALE, owner="PAT SAMPLE", sale_date=date(2026, 11, 2),
               ds={"signals": [], "stale_reason": "sale date passed"})
    assert set(_lanes(near)) == {"foreclosure"}
    assert _lanes(past)["foreclosure"]["key"] is None


def test_shortlist_is_a_share_of_each_lane_and_county():
    parcels = [(f"p{i}", "NC:wake", {"dpa": {"key": (i,), "exit": None, "facts": {}}}) for i in range(20)]
    parcels.append(("q", "NC:ashe", {"dpa": {"key": (0,), "exit": None, "facts": {}}}))
    out = lane_scores.rank(parcels, 0.15)
    assert [p for p, v in out.items() if v["dpa"]["shortlist"]] == ["p19", "p18", "p17", "q"]
    assert out["p19"]["dpa"]["score"] == 100.0 and out["p0"]["dpa"]["score"] == 5.0
