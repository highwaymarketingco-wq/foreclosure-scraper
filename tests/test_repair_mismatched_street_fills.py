"""The repair removes only values traced to another property's record, and can be undone."""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

_p = Path(__file__).resolve().parents[1] / "scripts" / "repair_mismatched_street_fills.py"
_s = importlib.util.spec_from_file_location("repair_street_fills", _p)
R = importlib.util.module_from_spec(_s)
sys.modules[_s.name] = R
_s.loader.exec_module(R)


def _row(comp_street, **raw):
    return {"street_address": "1 Elm St", "zip_code": "28000", "city": "Testville",
            "living_sqft": 1500.0, "bedrooms": 3.0, "year_built": 1990, "bathrooms": 1.0,
            "lot_size_sqft": None,
            "raw": {"sqft_source": "comp_backfill", "living_sqft_estimated": True,
                    "comps": [{"address": comp_street, "zip": "28000", "city": "Testville",
                               "sqft": 1500.0, "beds": 3.0, "baths": 2.0, "year_built": 1990}], **raw}}


def test_neighbour_values_are_removed_and_the_rest_kept():
    row = _row("11 Elm St")
    top, rawp = R.plan_row(row, Counter())
    assert top == {"living_sqft": None, "bedrooms": None, "year_built": None}
    assert rawp == {"sqft_source": None, "living_sqft_estimated": None}
    undo = R.undo_record(1, "k", row, top, rawp)
    assert undo["top"]["living_sqft"] == 1500.0
    assert undo["raw"]["sqft_source"] == {"v": "comp_backfill"}
    json.dumps(undo)


def test_own_record_and_unrelated_street_are_left_alone():
    for comp in ("1 Elm St", "40 Oak Ave"):
        assert R.plan_row(_row(comp), Counter()) == ({}, {})


def test_code_cases_at_another_address_are_removed():
    row = {"street_address": "1 Elm St", "city": "Greensboro",
           "raw": {"code_enforcement": [{"address": "11 Elm St"}, {"address": "1 Elm St"}]}}
    assert R.plan_row(row, Counter())[1] == {"code_enforcement": [{"address": "1 Elm St"}]}


def test_phone_only_when_the_loose_key_matched_another_street():
    assert R.phone_is_mismatched("12 Oak Hill Rd", None, "DOE", [("DOE", "12 OAK RIDGE RD")])
    assert not R.phone_is_mismatched("12 Oak Hill Rd", None, "DOE", [("DOE", "12 OAK HILL RD")])
    # the voter has since moved: nothing shows the match was wrong
    assert not R.phone_is_mismatched("12 Oak Hill Rd", None, "DOE", [("DOE", "900 PINE ST")])
    assert not R.phone_is_mismatched("12 Oak Hill Rd", None, "DOE", [])


def test_spelling_variants_are_not_proof_of_another_street():
    for a, b in (("12 NC Hwy 9", "12 NC 9"), ("12 North Wood Dr", "12 Northwood Dr"),
                 ("12 Main Shelby", "12 Main St"), ("12 Elm Street", "12 ELM ST")):
        assert not R.proven_other_street(a, b), (a, b)
    for a, b in (("1 Elm St", "11 Elm St"), ("12 Oak Rd", "12 Oak Hill Rd"),
                 ("12 Oak Ct", "12 Oak Dr"), ("12 N Main St", "12 S Main St"),
                 ("12 NC Hwy 9", "12 NC Hwy 150"), ("Elm St", "1 Elm St")):
        assert R.proven_other_street(a, b), (a, b)
