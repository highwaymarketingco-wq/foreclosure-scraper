"""Two lanes, two scores, no summed rank (lane_scores.py, burndown R11)."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import lane_scores
from foreclosure_scraper.distress_score import RELATIONSHIP_HELD_NO_PROPERTY, score_board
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
    score_board(rows, today=TODAY, whole_board=True)
    assert "lane_scores" not in rows[0].raw


def test_flag_on_stores_beside_the_current_score_on_a_whole_board_call_only(monkeypatch):
    monkeypatch.setenv(lane_scores.FLAG, "1")
    rows = [_li(1)]
    score_board(rows, today=TODAY, whole_board=True)
    assert rows[0].raw["distress_stack"]["score"] > 0
    assert rows[0].raw["lane_scores"]["dpa"]["shortlist"] is True
    batch = [_li(2)]                 # a scoped scraper run or a watchlist add: no opt-in
    score_board(batch, today=TODAY)
    assert "lane_scores" not in batch[0].raw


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


def test_no_parcel_and_no_address_is_never_in_the_dpa_lane():
    li = _li(1, lt=ListingType.PROBATE_NOTICE, owner="ESTATE OF PAT SAMPLE",
             ds={"signals": [], "held_signals": [RELATIONSHIP_HELD_NO_PROPERTY]})
    li.parcel_id = li.street_address = None
    assert _lanes(li) == {}
    li.raw["distress_stack"] = {"signals": ["tax_lien", "judgment_lien"]}
    assert _lanes(li) == {}
    li.street_address = "1 Sample St"
    assert set(_lanes(li)) == {"dpa"}


def test_a_life_event_tag_or_the_bare_word_estate_is_not_proof_of_death():
    li = _li(1, lt=ListingType.TAX_LIEN, owner="SAMPLE ESTATE", ds={"signals": ["tax_lien"]})
    li.raw["life_events"] = ["estate_probate", "multiple_heirs"]
    assert _lanes(li)["dpa"]["facts"]["title_fact"] == "none"
    assert _lanes(_li(2, owner="SAMPLE ESTATE"))["dpa"]["facts"]["title_fact"] == "inferred"
    assert _lanes(_li(3, owner="ESTATE OF PAT SAMPLE"))["dpa"]["facts"]["title_fact"] == "record"


def test_a_row_the_scorer_calls_not_a_lead_is_in_neither_lane():
    li = _li(1)
    li.raw["not_a_lead_reason"] = "minor party"
    assert lane_scores.row_facts(li, TODAY) is None


def test_ties_at_the_cut_do_not_depend_on_row_order_or_object_identity():
    def shortlisted(order):
        rows = [_li(n) for n in order]
        for li in rows:              # ungrouped rows: the group key is id()
            li.parcel_id, li.street_address = None, f"{li.source_url[-1]} Sample St"
        lane_scores.attach(rows, TODAY)
        return sorted(li.source_url for li in rows if li.raw["lane_scores"]["dpa"]["shortlist"])

    assert shortlisted([1, 2, 3, 4, 5, 6, 7]) == shortlisted([7, 6, 5, 4, 3, 2, 1]) == [
        "http://x/1", "http://x/2"]


def test_a_tax_balance_scored_as_recorded_debt_is_a_tax_fact():
    def row(n, balance):
        li = _li(n, lt=ListingType.DISTRESSED, owner="SAMPLE OWNER", ds={"signals": ["recorded_debt"]})
        if balance:
            li.raw["tax_owed"] = {"balance": balance, "delinquent_years": [2022, 2023], "years_delinquent": 2}
        return lane_scores.row_facts(li, TODAY)

    assert row(1, 2400.0)["tax"] is True
    one_year = _li(3, lt=ListingType.DISTRESSED, owner="SAMPLE OWNER", ds={"signals": ["recorded_debt"]})
    one_year.raw["tax_owed"] = {"balance": 2400.0, "delinquent_years": [2026], "years_delinquent": 1}
    assert lane_scores.row_facts(one_year, TODAY)["tax"] is False
    dew = row(4, 2400.0)
    assert dew["tax"] is True
    lien = _li(5, lt=ListingType.DISTRESSED, owner="SAMPLE OWNER", ds={"signals": ["recorded_debt"]})
    lien.source = "counties_sc.sc_dew_lien_registry"
    lien.raw["tax_owed"] = {"balance": 2400.0, "delinquent_years": [2022, 2023], "years_delinquent": 2}
    assert lane_scores.row_facts(lien, TODAY)["tax"] is False
    assert row(2, None)["tax"] is False      # a judgment or opening bid alone is not a tax fact

