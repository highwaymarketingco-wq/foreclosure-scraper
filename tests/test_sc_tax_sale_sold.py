"""Owner decision 2026-12-27: an SC parcel truly sold at tax sale is not a distressed lead."""
import copy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from foreclosure_scraper.distress_score import _derive_tier, score_board
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.sc_tax_stage import sc_tax_sale_status
from foreclosure_scraper.verification.core import VerificationResult
from foreclosure_scraper.verification.ledger import Ledger, is_due

TODAY = date(2026, 12, 27)


def ver(years=(), on=(), verdict="confirmed", **ev):
    ev.update({"sold_at_tax_sale_years": list(years), "sold_at_tax_sale_on": list(on)})
    return {"verification": [{"signal": "tax_lien", "verdict": verdict, "evidence": ev}]}


def status(*raws, deadline=None):
    out = sc_tax_sale_status([(r, deadline) for r in raws], TODAY)
    return out and out["status"]


@pytest.mark.parametrize("raws,want", [
    ([ver([2023], ["2024-11-04"])], "over"),
    ([ver([2024], ["2025-12-26"])], "over"),
    ([ver([2024], ["2025-12-27"])], "redeemable"),        # exactly 12 months: still open
    ([ver([2025], ["2026-12-07"])], "redeemable"),
    ([ver([2025, 2023], ["2024-11-04"])], "date_unknown"),  # a newer sold levy with no date
    ([ver([2023])], "date_unknown"),
    # billing for a levy year at or after the sale, paid or owed, blocks "over"
    ([ver([2023], ["2024-11-04"], latest_levy_year=2024)], "date_unknown"),
    ([ver([2023], ["2024-11-04"], latest_levy_year=2023)], "over"),
    ([ver([2023], ["2024-11-04"], delinquent_by_year={"2025": 10.0})], "date_unknown"),
    ([ver([2023], ["2024-11-04"], not_yet_delinquent_due={"2026": 10.0})], "date_unknown"),
    ([ver([2023], ["2024-11-04"], bills_checked=[{"year": 2025, "status": "Paid"}])], "date_unknown"),
    ([ver([2023], ["2024-11-04"]), {"tax_owed": {"year": 2025}}], "date_unknown"),
    ([ver([2023], ["2024-11-04"]), {"qpaybill_roll": {"statuses": ["Unpaid"], "years_unpaid": ["2024"]}}],
     "date_unknown"),
    ([ver([2023], ["2024-11-04"]), {"greenville_tax_history": {"bills": [{"year": 2025}]}}], "date_unknown"),
    # sales in several different years
    ([ver([2023], ["2019-11-04", "2024-11-04"])], "date_unknown"),
    ([ver([2023, 2018], ["2024-11-04"])], "date_unknown"),
    ([ver([2023], ["2024-11-04"]), {"tax_sale_overage": {"tax_sale_date": "11/04/2019"}}], "date_unknown"),
    # a parent account's sale is not this row's sale date
    ([ver(related_account={"sold_at_tax_sale_on": ["2024-11-04"]})], "date_unknown"),
    ([ver(related_account={"sold_at_tax_sale_on": ["2026-11-04"]}, reason="sold_at_tax_sale")],
     "date_unknown"),
    # a record that did not settle the account
    *[([ver([2023], [on], verdict="unconfirmed", reason=why)], "date_unknown")
      for why in ("address_not_found", "page_capped", "ambiguous_account", "identity_conflict",
                  "parcel_record_ended", "address_search_unavailable")
      for on in ("2024-11-04", "2026-11-02")],
    ([ver([2023], ["2024-11-04"], verdict="unconfirmed", reason="sold_at_tax_sale")], "over"),
    # redemption: twelve months, bills after a recent sale do not change it
    ([ver([2025], ["2026-11-02"], latest_levy_year=2026)], "redeemable"),
    ([ver([2023], ["2024-11-04", "2026-11-02"])], "redeemable"),
    ([ver([2025], ["2027-01-05"])], "date_unknown"),
    ([ver([2023], ["2024-11-04"], flags=["redeemed_from_tax_sale"])], "redeemed"),
    ([{"tax_sale_overage": {"tax_sale_date": "11/04/2024"}}], "over"),
    ([{"tax_sale_overage": {"tax_sale_date": "2024"}}], "date_unknown"),
    ([ver([2023], ["2024-11-04"]), {"tax_sale_overage": {"tax_sale_date": None}}], "date_unknown"),
    ([{"greenville_tax_history": {"bills": [{"year": 2024, "sold_at_tax_sale": True}]}}], "date_unknown"),
    ([ver([2023], ["2024-11-04"]),
      {"qpaybill_roll": {"statuses": ["Sold at Tax Sale", "Unpaid"], "years_unpaid": ["2025", "2023"]}}],
     "date_unknown"),
    ([{"qpaybill_roll": {"statuses": ["Unpaid"], "years_unpaid": ["2025"]}}], None),
    ([{"pickens_tax_sale": {"disposition": "redeemed_or_pulled"}}], None),
    ([{}], None),
])
def test_classification(raws, want):
    assert status(*raws) == want


def test_pickens_assumed_date_is_unknown():
    raw = {"pickens_tax_sale": {"disposition": None, "bidder": "12"}}
    assert status(raw, deadline=datetime(2026, 12, 31)) == "date_unknown"


def test_redeem_deadline_is_twelve_months_after_sale():
    out = sc_tax_sale_status([(ver([2025], ["2026-10-05"]), None)], TODAY)
    assert (out["label"], out["redeem_by"]) == ("sold, can still redeem", "2027-10-05")


def _row(raw, state="SC", years=(2021, 2022, 2023)):
    base = {"owner_mailing": {"mailing": "9 Oak Ave, Atlanta GA 30301", "absentee": True, "out_of_state": True},
            "tax_owed": {"balance": 4000.0, "years": list(years)}}
    base.update(raw)
    return Listing(source="counties_sc.test_roll", source_url="http://x", state=state, county="Cherokee",
                   listing_type=ListingType.TAX_LIEN, parcel_id="052-00-00-013", owner_name="ESTATE OF A B",
                   street_address="1 Elm St", raw=base)


def _score(li):
    score_board([li], today=TODAY)
    return li.raw["distress_stack"]


def _estate_row(raw, state="SC", **kw):
    estate = _row(raw, state, **kw)
    estate.raw["also_seen_in"] = [{"listing_type": "estate_lead", "source": "x.probate"}]
    return estate


def test_scorer_takes_truly_sold_row_out_of_distress_even_with_an_estate():
    control = _score(_estate_row({}))
    assert control["tier"] != "COLD" and "sc_sold" not in control
    ds = _score(_estate_row(ver([2023], ["2024-11-04"])))
    assert ds["sc_sold"]["status"] == "over"
    assert ds["tier"] == "COLD" and ds["tier_withheld"] == control["tier"]
    assert ds["distress_excluded"] == "sc_tax_sale_sold"
    assert _derive_tier(dict(ds), True, True) == "COLD"      # a later re-tier does not undo it


def test_scorer_keeps_tier_and_labels_a_row_that_can_still_redeem():
    control = _score(_estate_row({}))
    ds = _score(_estate_row(ver([2023], ["2026-11-02"])))
    assert ds["sc_sold"]["label"] == "sold, can still redeem"
    assert ds["tier"] == control["tier"] and "distress_excluded" not in ds


def test_scorer_keeps_tier_when_date_unknown():
    control = _score(_estate_row({}))
    ds = _score(_estate_row(ver([2024])))
    assert ds["sc_sold"]["label"] == "sold, date unknown"
    assert ds["tier"] == control["tier"] and "distress_excluded" not in ds


SALE = {"sold_at_tax_sale_years": [2023], "sold_at_tax_sale_on": ["2024-11-04"]}
NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


def _answer(verdict, days=0, **ev):
    return VerificationResult(signal="tax_lien", verdict=verdict, evidence=ev, verifier="v",
                              verifier_version="v1",
                              checked_at=(NOW + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"))


@pytest.mark.parametrize("verdict,reason", [("confirmed", None), ("unconfirmed", "sold_at_tax_sale")])
@pytest.mark.parametrize("failed", ["fetch_failed", "portal_unhealthy", "verifier_error"])
def test_a_later_failed_read_keeps_the_sale_facts(verdict, reason, failed):
    row, led = _row({}), Ledger("tax_lien")
    ev = dict(SALE, reason=reason) if reason else SALE
    led.record(row, _answer(verdict, -60, **ev), ttl_days=30, now=NOW - timedelta(days=60))
    old = Ledger("tax_lien", copy.deepcopy(led.rows))
    entry = led.record(row, _answer("unconfirmed", reason=failed), ttl_days=30, now=NOW)
    assert entry["latest"]["evidence"]["sold_at_tax_sale_on"] == ["2024-11-04"]
    assert entry["last_attempt"]["reason"] == failed
    v = SimpleNamespace(name="v", version="v1", ttl_days=30, retry_days=7)
    assert is_due(entry, v, NOW)[0] is False and is_due(entry, v, NOW + timedelta(days=8))[0]
    # another copy that only saw the failure cannot displace them on merge, either way round
    other = Ledger("tax_lien")
    other.record(row, _answer("unconfirmed", reason=failed), now=NOW)
    for a, b in ((old, other), (other, old)):
        merged = Ledger("tax_lien", copy.deepcopy(a.rows)).merge_from(b)
        assert [e["latest"]["evidence"]["sold_at_tax_sale_on"] for e in merged.rows.values()] == [["2024-11-04"]]


def test_a_real_later_answer_still_replaces_the_sale_record():
    row, led = _row({}), Ledger("tax_lien")
    led.record(row, _answer("confirmed", -60, **SALE), ttl_days=30, now=NOW - timedelta(days=60))
    entry = led.record(row, _answer("unconfirmed", reason="parcel_not_found"), ttl_days=30, now=NOW)
    assert entry["latest"]["evidence"] == {"reason": "parcel_not_found"}


def test_scorer_keeps_tier_when_billed_after_the_sale():
    ds = _score(_estate_row(ver([2023], ["2024-11-04"]), years=(2023, 2024, 2025)))
    assert ds["sc_sold"]["why"] == "billed_at_or_after_sale" and "distress_excluded" not in ds


def test_nc_rows_and_foreclosure_lane_untouched():
    assert "sc_sold" not in _score(_estate_row(ver([2023], ["2024-11-04"]), state="NC"))
    ds = {"lane": "foreclosure", "title_status": "clean", "sc_sold": {"status": "over"}}
    assert _derive_tier(ds, False, False) == "HOT"


def test_streaming_light_row_scores_like_the_full_row():
    """The streaming rescore carries the evidence the rule reads, so it cannot undo it."""
    from foreclosure_scraper.board_dedupe_stream import _light_listing_for_scoring
    rec = {"source": "x", "source_url": "https://example.com", "state": "SC", "county": "Union", "parcel_id": "1",
           "raw": {"qpaybill_roll": {"statuses": ["Sold"]}, "tax_aging_surfaced": {"tax_year": 2025},
                   "verification": [], "tax_sale_overage": {"tax_sale_date": "2022-11-01"}}}
    light = _light_listing_for_scoring(rec)
    for key in ("qpaybill_roll", "tax_aging_surfaced", "verification", "tax_sale_overage"):
        assert key in light.raw


@pytest.mark.parametrize("block", ["tax_aging_surfaced", "two_year_delinquent", "horry_delinquent_xlsx"])
def test_later_bill_in_any_block_blocks_over(block):
    raw = {"tax_sale_overage": {"tax_sale_date": "2023-11-01"}, block: {"tax_year": 2025}}
    assert sc_tax_sale_status([(raw, None)], date(2026, 12, 27))["status"] == "date_unknown"


def test_later_sale_list_blocks_over():
    raw = {"tax_sale_overage": {"tax_sale_date": "2022-11-01"}}
    got = sc_tax_sale_status([(raw, None, "x", "2026-11-02")], date(2026, 12, 27))
    assert got["status"] == "date_unknown"
