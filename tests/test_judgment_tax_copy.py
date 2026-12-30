"""A county tax bill merged onto a court row is not a judgment (2026-12-30). Invented values."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_judgment_tax_copies as F  # noqa: E402
from foreclosure_scraper import rutherford_roll  # noqa: E402
from foreclosure_scraper.enrichment_amount_owed import tax_bill_copy  # noqa: E402


class _Roll:
    read = "2026-11-25"

    def __init__(self, by_year):
        self.account, self.by_pin, self.by_year = {"100": {}}, {}, by_year

    def marker(self, accounts):
        return {"read": self.read, "account": "100", "accounts": accounts, "by_year": self.by_year}


def _row():
    return {"source": "national.courtlistener_bankruptcy", "listing_type": "bankruptcy", "county": "Rutherford",
            "state": "NC", "judgment_amount": 126.22, "raw": {
                "rutherford_tax": {"parcel": "100", "amount_owed": 126.22},
                "tax_owed": {"balance": 126.22, "year": 2025, "basis": "own_record", "kind": "delinquent_tax"},
                "amount_owed": {"value": 126.22, "source": "judgment", "is_actual_debt": True}}}


def test_a_copied_bill_becomes_tax_and_an_unrelated_judgment_does_not():
    assert tax_bill_copy(_row()["raw"], 126.22)
    assert not tax_bill_copy(_row()["raw"], 5000.0)
    assert not tax_bill_copy(dict(_row()["raw"], sc_state_tax_lien={}) | {"sc_state_tax_lien": {"a": 1}}, 126.22)


def test_the_county_read_removes_a_paid_bill():
    row = _row()
    patch, undo, what = F.change(row, _Roll({}), False)
    assert what.startswith("county: no unpaid bill") and patch["judgment_amount"] is None
    assert "amount_owed" not in row["raw"] and "tax_owed" not in row["raw"]
    assert rutherford_roll.covers(row["source"], row["raw"]) and undo["judgment_amount"] == 126.22


def test_more_years_give_the_total_and_a_held_row_is_only_relabelled():
    row = _row()
    F.change(row, _Roll({"2024": 100.0, "2025": 126.22}), False)
    assert row["raw"]["amount_owed"] == {**row["raw"]["amount_owed"], "value": 226.22, "source": "tax_owed"}
    assert row["judgment_amount"] is None
    held = _row()
    assert F.change(held, _Roll({}), True)[2] == "relabelled as tax"
    assert held["raw"]["amount_owed"]["source"] == "tax_owed" and held["judgment_amount"] is None


def test_a_later_court_judgment_on_a_checked_row_is_kept():
    row = _row()
    F.change(row, _Roll({}), False)
    row["judgment_amount"] = 8000.0
    row["raw"]["amount_owed"] = {"value": 8000.0, "source": "judgment"}
    rutherford_roll.apply(row)
    assert row["judgment_amount"] == 8000.0 and row["raw"]["amount_owed"]["value"] == 8000.0
