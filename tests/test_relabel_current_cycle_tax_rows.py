"""The relabel tool is a dry run: it plans a mark and an undo, and refuses to apply."""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "relabel", Path(__file__).resolve().parents[1] / "scripts" / "relabel_current_cycle_tax_rows.py")
rl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rl)
DEC = date(2026, 12, 22)


def gv(acct="202600028178377001", **raw_extra):
    return {"source": rl.SOURCES[0], "source_url": "https://x/1", "listing_type": "tax_lien", "state": "SC",
            "county": "Greenville", "parcel_id": "0116000501000", "owner_name": "DOE JOHN Q",
            "raw": {"arcgis_distress": {"layer": "greenville_unpaid_tax_parcels", "ACCTNO": acct, "TOTTAX": 1847.08},
                    "tax_owed": {"balance": 1847.08, "kind": "delinquent_tax", "source": rl.SOURCES[0]},
                    "distress_stack": {"tier": "WARM", "score": 28, "signals": ["recorded_debt", "tax_lien"]},
                    **raw_extra}}


def test_a_current_cycle_row_gets_a_mark_a_rescore_without_the_tax_claim_and_an_undo():
    s = rl.simulate(gv(), DEC)
    assert s["mark"] == {"was_type": "tax_lien", "bill_years": [2026], "first_late_day": "2027-01-16",
                         "source": rl.SOURCES[0], "marked_at": "2026-12-22"}
    # Since 2026-12-22 the scorer itself gives a not-yet-due bill no tax credit (it reads the
    # account-number year the intake guard reads), so "before" already has none. The relabel this
    # dry-run tool planned was applied by scripts/tax_label_sync.py; the tool stays as a record.
    assert "tax_lien" not in s["before"]["signals"] and "tax_lien" not in s["after"]["signals"]
    assert s["after"]["score"] <= s["before"]["score"]
    assert s["patch"]["raw"][rl.MARK] == s["mark"] and s["patch"]["raw"]["distress_stack"] == s["after"]
    # the undo puts back exactly what the row holds now and removes the mark
    assert s["undo"]["raw"] == {rl.MARK: None, "distress_stack": {"tier": "WARM", "score": 28,
                                                                  "signals": ["recorded_debt", "tax_lien"]}}


def test_a_row_with_a_prior_year_owing_is_left_alone():
    assert rl.simulate(gv(acct="202500028178377001"), DEC) is None
    assert rl.simulate(gv(), date(2027, 1, 16)) is None           # after the due date nothing is "not yet due"


def test_apply_is_refused(capsys):
    assert rl.main(["--apply"]) == 2
    assert "REFUSED" in capsys.readouterr().out
