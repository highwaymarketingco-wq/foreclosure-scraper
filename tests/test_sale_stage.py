"""sale_stage: dated foreclosure stage, suit kind, pre-foreclosure label, sale follow-up."""
from datetime import date

from foreclosure_scraper.distress_score import _dated_sale_days
from foreclosure_scraper.models import Listing
from foreclosure_scraper.sale_stage import (classify_suit, county_flag, followup_of, paid_before_sale_dropped,
                                             stage_of)

TODAY = date(2026, 12, 28)


def row(**kw):
    base = {"source": "counties_sc.sc_public_index", "listing_type": "lis_pendens", "state": "SC",
            "raw": {}}
    base.update(kw)
    return base


def suit(subtype, status="Pending", **kw):
    return row(plaintiff="Example Mortgage Llc",
               raw={"court": {"subtype": subtype, "status": status, "filed_date": "2026-10-01"}}, **kw)


def test_filed_foreclosure_without_sale_is_pre_foreclosure():
    s = stage_of(suit("Foreclosure 420"), TODAY)
    assert (s["stage"], s["date"], s["kind"], s["pre_foreclosure"]) == (
        "suit_filed", "2026-10-01", "mortgage", True)
    assert s["label"].startswith("pre-foreclosure")


def test_judgment_is_not_a_sale():
    assert stage_of(suit("Foreclosure 420", "Judgment"), TODAY)["stage"] == "judgment_entered"


def test_debt_judgment_is_classified_and_not_labelled():
    s = stage_of(suit("Transcript Judg 740"), TODAY)
    assert s["suit_kind"] == "debt_judgment" and s["stage"] is None and not s["pre_foreclosure"]


def test_lender_filing_without_foreclosure_words_is_unclassified():
    r = row(source="counties_nc.nc_ecourts_lis_pendens", state="NC",
            plaintiff="Example Loan Servicing, LLC",
            description="CV - Lis Pendens judgment in X District Court: 26M1")
    assert classify_suit(r)[0] == "unclassified"


def test_passed_date_is_outcome_unknown_never_sold():
    r = row(listing_type="foreclosure_sale", sale_date="2026-11-02", plaintiff="Example Bank")
    assert stage_of(r, TODAY)["stage"] == "sale_date_passed_outcome_unknown"
    assert followup_of(r, TODAY)["status"] == "passed_check_status"


def test_near_sale_and_pulled_sale():
    r = row(listing_type="foreclosure_sale", state="NC", sale_date="2027-01-04")
    assert followup_of(r, TODAY)["status"] == "sale_near"
    r["raw"] = {"verification": [{"signal": "foreclosure_sale_list", "verdict": "stale",
                                  "evidence": {"reason": "removed_before_sale"}}]}
    assert followup_of(r, TODAY)["reported_pulled"] is True
    assert stage_of(r, TODAY)["stage"] == "removed_from_sale_list"


def test_estimated_sale_date_is_not_a_sale():
    r = row(source="counties.nod_discovery", state="NC", sale_date="2026-12-27",
            description="NOD recorded 2026-09-28: x",
            raw={"nod": {"estimated_sale_date": "2026-12-27T00:00:00"}})
    s = stage_of(r, TODAY)
    assert (s["stage"], s["date"], s["pre_foreclosure"]) == ("notice_recorded", "2026-09-28", True)
    assert followup_of(r, TODAY) is None


def test_delinquent_roll_row_gets_no_stage():
    r = row(listing_type="tax_sale", raw={"sc_tax_stage": {"stage": "in_execution"}})
    assert stage_of(r, TODAY) is None


def test_sc_sold_in_redemption():
    r = row(listing_type="tax_sale", raw={"sc_tax_stage": {"stage": "sold_in_redemption",
                                                           "redemption_deadline": "2027-10-04"}})
    s = stage_of(r, TODAY)
    assert (s["stage"], s["date"], s["date_kind"]) == (
        "sold_redemption_open", "2027-10-04", "redemption_deadline")


def test_scorer_sale_near_reads_a_lis_pendens_auction_date():
    li = Listing(source="newspapers.example", source_url="https://example.com/a",
                 listing_type="lis_pendens", state="NC", sale_date="2027-01-04T00:00:00")
    assert _dated_sale_days(li, TODAY) == 7


def ledger(verdict="stale", **evidence):
    return [{"signal": "tax_lien", "verdict": verdict, "evidence": evidence,
             "checked_at": "2026-12-23"}]


def flagged(**raw):
    raw.setdefault("tax_sale_status", "in_foreclosure")
    return row(source="counties_nc.nc_its_public_tax", listing_type="tax_lien", state="NC",
               county="Onslow", parcel_id="1-2", raw=raw)


ITS = {"county": "Onslow", "parcel": "1-2", "status": "in_tax_foreclosure"}


def test_county_flag_needs_the_rows_own_county_block():
    r = flagged(nc_its_public_tax=ITS)
    assert county_flag(r) is True
    assert stage_of(r, TODAY)["pre_foreclosure"] is True
    for bad in (flagged(), flagged(nc_its_public_tax=dict(ITS, county="Jones")),
                flagged(nc_its_public_tax=dict(ITS, status=None))):
        assert county_flag(bad) is False and stage_of(bad, TODAY) is None
    other = flagged(nc_its_public_tax=ITS)
    other["source"] = "counties_nc.nc_heir_estate_parcels"
    assert county_flag(other) is True
    other["parcel_id"] = "9-9"
    assert county_flag(other) is False


def test_no_pre_foreclosure_label_when_the_tax_ledger_says_paid():
    for verdict in ("stale", "refuted"):
        s = stage_of(flagged(nc_its_public_tax=ITS, verification=ledger(verdict)), TODAY)
        assert s["pre_foreclosure"] is False and "label" not in s and s["ledger_says_paid"]
    r = suit("Foreclosure 420")
    r["raw"]["verification"] = ledger()
    assert stage_of(r, TODAY)["pre_foreclosure"] is False


def sc_sale(**evidence):
    return row(listing_type="tax_sale", county="Florence", sale_date="2026-10-05",
               raw={"verification": ledger(**evidence)})


def test_sc_queue_drops_paid_before_the_sale_and_relabels_the_rest():
    before = sc_sale(bills_checked=[{"year": 2025, "paid_on": "2026-09-11"}])
    assert followup_of(before, TODAY, stage_of(before, TODAY)) is None
    assert paid_before_sale_dropped(before, TODAY, stage_of(before, TODAY))
    after = sc_sale(bills_checked=[{"year": 2025, "paid_on": "2026-11-11"}])
    assert "paid after" in followup_of(after, TODAY, stage_of(after, TODAY))["why"]
    for r in (sc_sale(reason="no_longer_listed"),
              sc_sale(bills_checked=[{"year": 2024, "paid_on": "2025-01-02"}]),
              sc_sale(sold_at_tax_sale_years=[2025],
                      bills_checked=[{"year": 2025, "paid_on": "2026-09-11"}])):
        f = followup_of(r, TODAY, stage_of(r, TODAY))
        assert f["ledger_says_paid"] and "payment date unknown" in f["why"]


def test_aggregator_row_gets_no_stage_without_evidence():
    r = row(source="national.zillow_foreclosures", listing_type="foreclosure_sale", state="NC",
            case_number="zillow-123", description="Foreclosure sale, notice of sale")
    s = stage_of(r, TODAY)
    assert s["stage"] is None and "aggregator" in s["reason"] and not s["pre_foreclosure"]
    lp = row(source="national.realtor_foreclosures", description="foreclosure")
    assert stage_of(lp, TODAY)["stage"] is None
    r["sale_date"] = "2027-01-04"
    assert stage_of(r, TODAY)["stage"] == "sale_dated"
