"""Houses put back after the phantom-house step (2026-12-29)."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_rutherford_and_hot_rows as F  # noqa: E402
import restore_phantom_houses as R  # noqa: E402

WAS = {"property_kind": "single_family", "living_sqft": 1200.0}
MARK = {"basis": R.BASIS, "at": "2026-12-29"}


def _row(**kw):
    row = {"property_kind": "land", "living_sqft": None, "year_built": 1950, "raw": {"vacant_per_county": dict(MARK)}}
    row.update(kw)
    return row


def test_a_row_with_house_facts_gets_its_house_back():
    patch, old = R.change_for(_row(), WAS)
    assert patch["property_kind"] == "single_family" and patch["living_sqft"] == 1200.0
    assert old["raw"]["vacant_per_county"] == MARK and old["property_kind"] == "land"


def test_no_house_facts_or_a_later_change_is_left_alone():
    assert R.change_for(_row(year_built=None), WAS) == ({}, {})
    assert R.change_for(_row(property_kind="single_family"), WAS) == ({}, {})
    assert R.change_for(_row(raw={}), WAS) == ({}, {})


def test_the_removing_step_no_longer_takes_a_house_with_house_facts():
    row = {"property_kind": "single_family", "living_sqft": 1200.0, "county": "Buncombe", "bedrooms": 3,
           "parcel_id": "1111111111", "source": F.HEIR, "raw": {}}
    F.change_for(row, {"phantom"}, None, {"1111111111": ["0"]}, Counter())
    assert row["property_kind"] == "single_family"
