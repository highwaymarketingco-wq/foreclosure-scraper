"""Payment rows are kept; payer names never reach a published output."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

from foreclosure_scraper import payment_history as ph
from foreclosure_scraper.scrapers.counties_nc import rutherford_wildfire_tax as ruth
from foreclosure_scraper.scrapers.counties_sc import greenwood_corebtpay_delinquent_tax as gwd
from foreclosure_scraper.verification.verifiers import _sc_bills as sb
from foreclosure_scraper.web_artifact import _slim_raw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import scrub_payer_names_board as scrub  # noqa: E402

PAYER = "TESTPAYER ZED"
OWNER = "SAMPLEOWNER QUINN"


def _block():
    return {"county": "Burke", "parcel": "1", "owner": OWNER,
            "payments": [{"date": "2025-03-01", "amount": 10.0, "payer": PAYER},
                         {"date": "2026-02-01", "amount": 5.0, "payer": OWNER}],
            "last_payment_date": "2026-02-01", "last_payment_amount": 5.0,
            "last_payment_payer": OWNER,
            "years_detail": [{"year": 2025, "line_items": [
                {"taxing_unit": "COUNTY", "amount": 100, "amount_due": 40},
                {"taxing_unit": "FIRE 1", "amount": 20, "amount_due": 20}]}]}


def test_public_block_dates_units_plan_and_no_names():
    b = ph.public_block([{"year": 2024, "paid_on": "03/08/2025", "amount": "$1,200.50", "paid_by": PAYER},
                         {"year": 2025, "owed": 90, "status": "Payment Agreement"}],
                        owner=OWNER, units=[{"unit": "COUNTY", "billed": 1, "owed": 1}])
    assert b["last_payment_date"] == "2025-03-08" and b["last_payment_amount"] == 1200.5
    assert b["payer_vs_owner"] == "different" and b["payment_plan"] == "PAYMENT AGREEMENT"
    assert b["taxing_units"][0]["unit"] == "COUNTY" and b["series_total"] == 2
    assert PAYER not in json.dumps(b)
    assert ph.plan_status(["installment 1 of 2"]) == ph.NOT_PUBLISHED
    assert ph.public_block([]) is None


def test_publish_slim_removes_names_and_keeps_them_privately(tmp_path, monkeypatch):
    monkeypatch.setenv("PAYMENT_HISTORY_DIR", str(tmp_path))
    out = _slim_raw({"avalon_wildfire": _block(), "payment_history": {"series": []}})
    assert PAYER not in json.dumps(out) and "payment_history" in out
    assert out["avalon_wildfire"]["payments"][0]["payer_vs_owner"] == "different"
    assert out["avalon_wildfire"]["last_payment_payer_vs_owner"] == "same"
    assert PAYER in (tmp_path / "avalon_wildfire.jsonl").read_text()


def test_rutherford_keeps_every_payment_and_unit(tmp_path, monkeypatch):
    monkeypatch.setenv("PAYMENT_HISTORY_DIR", str(tmp_path))
    rec = {"AbstractType": "REI", "ParcelNumber": "123", "Year": 2025, "Bill": "b1",
           "OwnerName1": OWNER, "Values": {"AmountDue": 40},
           "LineItems": [{"TaxingUnit": "FIRE 1", "LevyAmount": 20, "LevyAmountDue": 20}],
           "FilePaymentHistory": {
               "a": {"TransactionCreateDate": "03012025 10:00:00", "PaidAmount": 10, "PaidBy": PAYER},
               "b": {"TransactionCreateDate": "02012026 10:00:00", "PaidAmount": 5, "PaidBy": PAYER}}}
    [li] = ruth._records_to_listings([rec], "https://example.invalid")
    hist = li.raw["payment_history"]
    assert [p["paid_on"] for p in hist["series"]] == ["2026-02-01", "2025-03-01"]
    assert hist["taxing_units"] == [{"unit": "FIRE 1", "year": 2025, "billed": 20.0, "owed": 20.0}]
    assert PAYER not in json.dumps(li.raw)
    assert PAYER in (tmp_path / "rutherford_wildfire_tax.jsonl").read_text()


def test_greenwood_keeps_paid_years_of_a_listed_parcel():
    row = lambda y, unpaid, paid_on: {"account": f"123456{y}", "tax_year": y, "name": OWNER,  # noqa: E731
                                      "unpaid": unpaid, "status_text": "Unpaid" if unpaid else "Paid",
                                      "date_paid": paid_on, "amount": 100.0}
    [li] = gwd._aggregate([row(2025, True, None), row(2024, False, "04/02/2025")], {})
    assert li.raw["payment_history"]["last_payment_date"] == "2025-04-02"
    assert li.raw["greenwood_corebtpay_delinquent_tax"]["years"] == [2025]


def test_sc_judge_puts_the_series_in_evidence():
    _, ev = sb.judge([sb.Bill(year=2024, owed=0.0, paid_on=date(2025, 3, 8), billed=50.0)],
                     claimed=[2024], today=date(2026, 12, 28), ev={}, unbound=False)
    assert ev["payment_history"]["last_payment_date"] == "2025-03-08"


def test_scrub_script_plans_patch_and_undo_reading_only(tmp_path):
    db = tmp_path / "b.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, dedupe_key TEXT, doc TEXT)")
    c.execute("INSERT INTO listings VALUES (1,'k1',?)", (json.dumps({"raw": {"avalon_wildfire": _block()}}),))
    c.execute("INSERT INTO listings VALUES (2,'k2',?)", (json.dumps({"raw": {}}),))
    c.commit()
    c.close()
    patches, undo, n = scrub.plan_rows(db)
    assert list(patches) == [1] and patches[1]["_expect_key"] == "k1"
    assert PAYER not in json.dumps(patches)
    assert patches[1]["raw"]["payment_history"]["taxing_units"]
    assert undo[0]["before"]["avalon_wildfire"] == _block()
    assert n["rows with payer names to remove"] == 1


def test_list_shaped_and_nested_blocks_are_scrubbed_and_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("PAYMENT_HISTORY_DIR", str(tmp_path))
    second = {**_block(), "parcel": "2", "payments": [{"date": "2024-01-01", "amount": 1.0,
                                                       "payer": "OTHERPAYER ZED"}],
              "last_payment_payer": None}
    raw = {"avalon_wildfire_recovered": [_block(), second],
           "merged_records": [{"blocks": {"x": {"owner": OWNER, "paid_by": "NESTEDPAYER ZED"}}}]}
    assert ph.has_payer_names(raw)
    out = ph.scrub_payer_names(raw)
    assert not ph.has_payer_names(out) and "ZED" not in json.dumps(out)
    assert PAYER in json.dumps(raw)                       # the input is not edited
    a, b = out["avalon_wildfire_recovered"]
    assert a["last_payment_payer_vs_owner"] == "same" and b["payments"][0]["amount"] == 1.0
    assert a["payments"][0]["payer_vs_owner"] == "different"
    assert out["merged_records"][0]["blocks"]["x"]["payer_vs_owner"] == "different"
    kept = (tmp_path / "avalon_wildfire_recovered.jsonl").read_text().splitlines()
    assert [json.loads(line)["parcel"] for line in kept] == ["1", "2"]
    assert PAYER in kept[0] and "OTHERPAYER ZED" in kept[1]
    assert "NESTEDPAYER ZED" in (tmp_path / "merged_records.jsonl").read_text()


def test_scrub_script_patches_a_list_shaped_block(tmp_path):
    db = tmp_path / "b.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, dedupe_key TEXT, doc TEXT)")
    c.execute("INSERT INTO listings VALUES (1,'k1',?)",
              (json.dumps({"raw": {"avalon_wildfire_recovered": [_block()]}}),))
    c.commit()
    c.close()
    patches, undo, n = scrub.plan_rows(db)
    assert n["rows with payer names to remove"] == 1
    assert PAYER not in json.dumps(patches)
    assert not ph.has_payer_names(patches[1]["raw"])
    assert undo[0]["before"]["avalon_wildfire_recovered"] == [_block()]
