"""SC: the current bill, not late until January 16 of the next year, is never a delinquent year;
the sold-at-tax-sale fact stays. Made-up parcels and amounts."""
from __future__ import annotations

import copy
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from foreclosure_scraper import sc_current_year as C
from foreclosure_scraper import tax_binding as TB
from foreclosure_scraper.board_db import DELETE_RAW_FIELD
from foreclosure_scraper.enrichment_tax_owed import tax_year_status
from foreclosure_scraper.verification.core import records_of
from foreclosure_scraper.verification.verifiers import tax_lien_qpaybill as Q

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import repair_sc_current_year as R  # noqa: E402

TODAY = date(2026, 12, 28)
PIN = "100-00-00-001"
CHECKED = "2026-12-17T00:00:00Z"


def _bill(year, amount, status="Sold at Tax Sale"):
    return {"notice": f"{year}-1", "owner": "OWNER", "address": None, "description": None,
            "rollback": False, "year": year, "ident": PIN, "type": "R", "status": status,
            "paid_on": None, "amount": amount}


def _record(by_year, **ev):
    total = round(sum(by_year.values()), 2)
    return {"signal": "tax_lien", "verdict": "confirmed", "verifier": "tax_lien_qpaybill",
            "checked_at": CHECKED,
            "evidence": {"delinquent_by_year": dict(by_year), "total_delinquent": total,
                         "years_delinquent": len(by_year), "not_yet_delinquent_due": {},
                         "claim_ident": PIN, "decided_on": "claim_ident",
                         "reason": "sold_at_tax_sale",
                         "sold_at_tax_sale_years": sorted((int(y) for y in by_year), reverse=True),
                         **ev}}


def _row(by_year, state="SC"):
    total = round(sum(by_year.values()), 2)
    years = sorted(int(y) for y in by_year)
    return {"state": state, "county": "Union", "parcel_id": PIN, "listing_type": "tax_sale",
            "source": "counties_sc.qpaybill_delinquent_roll",
            "raw": {"verification": [_record(by_year)],
                    "tax_owed": {"balance": total, "kind": "delinquent_tax",
                                 "source": "county_site_verified", "basis": "county_site_verified",
                                 "year": years[0], "years_delinquent": len(years),
                                 "delinquent_years": years, "unpaid_bill_years": len(years),
                                 "not_yet_late_years": [], "verifier": "tax_lien_qpaybill",
                                 "checked_at": CHECKED},
                    "amount_owed": {"value": total, "source": "tax_owed"},
                    "tax_aging_surfaced": {"source": "county_site_verified", "tax_year": years[0],
                                           "years_delinquent": len(years)},
                    "tax_aging_high": len(years) > 1,
                    "tax_county_check": {"verdict": "confirmed", "checked_at": CHECKED,
                                         "detail": "x"}}}


def test_sold_current_bill_is_the_sale_fact_only():
    a = Q.assess([_bill(2026, 30.0), _bill(2025, 100.0), _bill(2024, 90.0)], TODAY)
    assert a["delinquent_by_year"] == {"2025": 100.0, "2024": 90.0}
    assert a["not_yet_delinquent_due"] == {"2026": 30.0}
    assert a["sold_at_tax_sale_years"] == [2026, 2025, 2024] and a["sold_recent"]


def test_only_current_bill_sold():
    a = Q.assess([_bill(2026, 30.0)], TODAY)
    assert a["delinquent_by_year"] == {} and a["sold_recent"] and a["_sold_not_late"] == {2026}
    # late from January 16: the same rows count then
    assert Q.assess([_bill(2026, 30.0)], date(2027, 1, 19))["delinquent_by_year"] == {"2026": 30.0}


def test_stored_record_is_read_without_the_not_late_year():
    raw = {"verification": [_record({"2026": 30.0, "2025": 100.0})]}
    stored = copy.deepcopy(raw)
    ev = records_of(raw)[0]["evidence"]
    assert ev["delinquent_by_year"] == {"2025": 100.0}
    assert (ev["total_delinquent"], ev["years_delinquent"]) == (100.0, 1)
    assert ev["not_yet_delinquent_due"] == {"2026": 30.0}
    assert ev["sold_at_tax_sale_years"] == [2026, 2025] and ev["reason"] == "sold_at_tax_sale"
    assert raw == stored                              # the stored list is not changed
    # judged on the day it was read: the answer does not change when January comes
    assert C.clean_record(raw["verification"][0], date(2027, 6, 1))["evidence"][
        "delinquent_by_year"] == {"2025": 100.0}


def test_record_with_only_the_current_bill_is_not_confirmed():
    got = C.clean_record(_record({"2026": 30.0}))
    assert got["verdict"] == "unconfirmed"
    assert got["evidence"]["reason"] == "sold_at_tax_sale"
    assert got["evidence"]["years_delinquent"] == 0
    assert C.clean_record(got) is got


def test_nc_verifier_and_clean_records_are_untouched():
    nc = dict(_record({"2026": 30.0}), verifier="tax_lien_buncombe")
    assert C.clean_record(nc) is nc
    ok = _record({"2025": 100.0})
    assert C.clean_record(ok) is ok


def test_stored_balance_years_are_filtered_on_read():
    st = tax_year_status(_row({"2026": 30.0, "2025": 100.0})["raw"], "SC", "Union", TODAY)
    assert st["delinquent_years"] == [2025] and st["years_delinquent"] == 1
    assert st["not_yet_late_years"] == [2026]


def test_restore_drops_a_balance_that_was_only_the_current_bill():
    row = _row({"2026": 30.0})
    stats = TB.restore_verified_tax([row])
    assert stats["current_bill_only_removed"] == 1
    assert "tax_owed" not in row["raw"] and "amount_owed" not in row["raw"]


def test_repair_and_undo():
    row = _row({"2026": 30.0, "2025": 100.0, "2024": 90.0})
    before = copy.deepcopy(row)
    changes = R.repair_row(row, TODAY, Counter())
    assert row == before
    new = dict(row, raw={**row["raw"], **{k: v for k, v in changes.items()
                                          if v is not DELETE_RAW_FIELD}})
    to = new["raw"]["tax_owed"]
    assert to["delinquent_years"] == [2025, 2024] or to["delinquent_years"] == [2024, 2025]
    assert to["balance"] == 190.0 and to["not_yet_late_years"] == [2026]
    assert new["raw"]["amount_owed"]["value"] == 190.0
    assert "2026 bill $30.00 not late yet" in new["raw"]["tax_county_check"]["detail"]
    assert R.repair_row(new, TODAY, Counter()) == {}
    back = R.undo_patch({"key": "k", **R.undo_entry(row, changes)})["raw"]
    restored = dict(new["raw"])
    for k, v in back.items():
        restored.pop(k, None) if v is DELETE_RAW_FIELD else restored.__setitem__(k, v)
    assert restored == before["raw"]


def test_repair_only_current_and_leaves_nc_alone():
    changes = R.repair_row(_row({"2026": 30.0}), TODAY, Counter())
    for k in ("tax_owed", "amount_owed", "tax_aging_surfaced", "tax_county_check"):
        assert changes[k] is DELETE_RAW_FIELD
    assert changes["verification"][0]["verdict"] == "unconfirmed"
    assert R.repair_row(_row({"2026": 30.0}, state="NC"), TODAY, Counter()) == {}


def test_repair_trims_the_roll_block():
    row = {"state": "SC", "raw": {"qpaybill_roll": {"years_unpaid": ["2025", "2026"],
                                                    "years_delinquent": 2,
                                                    "is_two_year_plus": True}}}
    q = R.repair_row(row, TODAY, Counter())["qpaybill_roll"]
    assert q["years_unpaid"] == ["2025"] and q["all_unpaid_years"] == ["2025", "2026"]
    assert q["years_delinquent"] == 1 and q["is_two_year_plus"] is False
