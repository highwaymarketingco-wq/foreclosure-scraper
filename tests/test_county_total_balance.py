"""A total_due/years check (Davie, Dare, Watauga, Greenwood) writes the stored balance."""
from __future__ import annotations

from foreclosure_scraper import tax_binding as TB


def _row(county="Davie", state="NC", pid="E60000009201"):
    return {"state": state, "county": county, "parcel_id": pid, "source": "law_firms.kania",
            "raw": {"tax_owed": {"balance": 9770.70, "kind": "delinquent_tax", "source": "law_firms.kania",
                                 "parcel": pid, "not_yet_late_years": [2026]}}}


def _rec(verifier="tax_lien_davie", verdict="confirmed", **ev):
    base = {"parcel_id": "E60000009201", "bills_found": 6, "total_due": 7709.18,
            "years": [2022, 2023, 2024, 2025], "years_delinquent": 4}
    base.update(ev)
    return {"signal": "tax_lien", "verifier": verifier, "verdict": verdict, "evidence": base,
            "checked_at": "2026-12-03T10:10:56Z", "expires_at": "2099-01-01T00:00:00Z"}


def test_balance_takes_the_county_late_total():
    row, rec = _row(), _rec()
    to = TB.verified_tax_owed(row, rec)
    assert (to["balance"], to["years_delinquent"], to["delinquent_years"]) == (7709.18, 4, [2022, 2023, 2024, 2025])
    assert to["source"] == TB.VERIFIED_SOURCE and to["checked_at"] == rec["checked_at"]
    assert TB.county_check_note(rec)["detail"] == "$7,709.18 past due over 4 years"


def test_restore_replaces_the_list_figure():
    class Row:
        def __init__(self, d):
            self.__dict__.update(d)
    row = Row(_row())
    row.raw["verification"] = [_rec()]
    stats = TB.restore_verified_tax([row])
    assert stats["replaced_balance"] == 1
    assert row.raw["tax_owed"]["balance"] == 7709.18
    assert row.raw["tax_county_check"]["checked_at"] == "2026-12-03T10:10:56Z"


def test_other_verifiers_total_due_is_not_read():
    for name in ("tax_lien_ustaxdata", "tax_lien_johnston_crosswalk", "tax_lien_polk"):
        assert TB.verified_tax_owed(_row(), _rec(verifier=name)) is None


def test_another_parcel_is_not_written():
    assert TB.verified_tax_owed(_row(pid="Z99999999999"), _rec()) is None


def test_listing_for_the_balance_step_is_selected_once():
    import named_parcel_rows as N
    row = _row()
    row["raw"]["verification"] = [_rec()]
    assert N.county_total_differs(row) == "tax_lien_davie"
    row["raw"]["tax_owed"] = TB.verified_tax_owed(row, _rec())
    assert N.county_total_differs(row) is None
