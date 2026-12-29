"""The repair removes only values traced to another property's record, and can be undone."""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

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


def test_phone_only_when_voter_street_differs_from_property_and_mailing():
    voter = [("DOE", "12 OAK RIDGE RD")]
    judge = lambda street, mailing, recs=voter: R.judge_phone(street, None, "DOE", recs, mailing)[0]
    assert judge("12 Oak Hill Rd", ["40 Pine St Testville NC 28000"]) == "remove"
    assert judge("12 Oak Hill Rd", ["12 Oak Ridge Road, Testville NC 28000"]) == "keep"
    assert judge("12 Oak Hill Rd", []) == "review"
    assert judge("12 Oak Hill Rd", ["12 Oak Ridge Testville NC 28000"]) == "review"
    assert judge("12 Oak", ["40 Pine St"]) == "review"
    for variant in ("12 OAK HILL DR", "12 OAK HL RD", "12 OAK HILL ST", "12 OAK RD"):
        assert judge("12 Oak Hill Rd", ["40 Pine St"], [("DOE", variant)]) == "review", variant
    assert judge("12 Oak Hill Rd", ["40 Pine St"], [("DOE", "12 OAK HILL RD")]) == "keep"
    assert judge("12 Timber View Dr", ["40 Pine St"], [("DOE", "12 TIMBERVIEW RD")]) == "review"
    assert judge("12 Oak Lee Dr", ["40 Pine St"], [("DOE", "12 OAK ST")]) == "remove"
    # the voter has since moved: nothing shows the match was wrong
    assert judge("12 Oak Hill Rd", ["40 Pine St"], [("DOE", "900 PINE ST")]) == "keep"
    assert judge("12 Oak Hill Rd", ["40 Pine St"], []) == "keep"


def test_mailing_streets_skip_po_box_and_placeholder():
    row = {"raw": {"owner_mailing": {"mailing": "PO BOX 10 TESTVILLE NC 28000"}}}
    assert R.mailing_streets(row) == []
    row["raw"]["owner_mailing"]["mailing"] = "1 UNKNOWN ST UNKNOWN NC 99999"
    assert R.mailing_streets(row) == []


@pytest.mark.parametrize("row,source", [
    ("12 Oak", "12 Oak Hill Rd"), ("12 Oak Hill R", "12 Oak Hill Rd"),
    ("12 Oak H", "12 Oak Hill Rd"), ("12 Big Cove", "12 Big Cove Branch Rd"),
    ("12 Pleasant Grove Rd", "12 Pleasent Grove Rd"), ("12 Oak St", "12 Oak St Ext"),
    ("12A Oak St", "12 Oak St"), ("12 Old Fort Rd", "12 Fort Rd"), ("12 Oak", "12 Oak Ridge Rd"),
    ("12 Wint Haven Rd", "12 Winterton Haven Rd"), ("12 Elm Bpt Ch Rd", "12 Elm Baptist Church Rd"),
    ("40 PM 12 Oak St", "12 Oak St"),
])
def test_cut_off_or_differently_written_street_is_ambiguous(row, source):
    assert R.relation(row, source) == "ambiguous"
    assert R.relation(source, row) == "ambiguous"


def test_a_record_with_no_house_number_proves_nothing():
    assert R.relation("12 Oak Dr", "Oak Dr") == "ambiguous"


def test_specs_are_kept_for_a_cut_off_row_street():
    row = _row("12 Elm Grove Rd")
    row["street_address"] = "12 Elm"
    review: list = []
    assert R.plan_row(row, Counter(), review) == ({}, {})
    assert [r["kind"] for r in review] == ["comps"]


@pytest.mark.parametrize("a,b", [
    ("12 US Hwy 70 E", "12 E US 70 Highway"), ("12 NC 9 Hwy", "12 Hwy 9"),
    ("12 St Andrews Dr", "12 Saint Andrews Drive"), ("12 Bear Creek Rd", "12 BEAR CRK RD"),
    ("12 Main St N", "12 N Main St"),
    ("12 Birch St SW Testville 28000 County", "12 Birch St SW"), ("12 Carolina Dr #7A", "12 Carolina Dr"), ("12 Elm St", "12 Elm St Testville NC 28000"),
])
def test_abbreviations_and_route_order_are_the_same_street(a, b):
    assert R.relation(a, b) == "same"


def test_spelling_variants_are_not_proof_of_another_street():
    for a, b in (("12 NC Hwy 9", "12 NC 9"), ("12 North Wood Dr", "12 Northwood Dr"),
                 ("12 Main Shelby", "12 Main St"), ("12 Elm Street", "12 ELM ST")):
        assert not R.proven_other_street(a, b), (a, b)
    for a, b in (("1 Elm St", "11 Elm St"), ("12 Oak Rd", "12 Oak Hill Rd"),
                 ("12 Oak Ct", "12 Oak Dr"), ("12 N Main St", "12 S Main St"),
                 ("12 NC Hwy 9", "12 NC Hwy 150"), ("Elm St", "1 Elm St"), ("12A Oak St", "12B Oak St")):
        assert R.proven_other_street(a, b), (a, b)
