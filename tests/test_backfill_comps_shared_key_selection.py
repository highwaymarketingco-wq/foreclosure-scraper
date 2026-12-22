"""backfill_comps.py must not look up candidate rows that share a dedupe key: their
patches are dropped at staging, so looking them up repeats on every pass."""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "backfill_comps_shared_key", REPO / "scripts" / "backfill_comps.py")
bc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bc)


def _row(parcel=None, url=None, county="Spartanburg", state="SC", comps=False):
    raw = {"comps": []} if comps else {}
    return {"state": state, "county": county, "parcel_id": parcel, "street_address": None,
            "zip_code": None, "case_number": None, "source_url": url,
            "listing_type": "tax_lien", "raw": raw}


def _parcels(cands):
    return [li.parcel_id for li in cands]


def test_rows_sharing_a_key_are_left_out_before_the_lookup():
    rows = [_row(parcel="1-1"), _row(parcel="1-1"), _row(parcel="2-2")]
    cands, keys, before, scanned, _generic, shared = bc.select_candidates(rows, None, 10)
    assert _parcels(cands) == ["2-2"]
    assert shared == 2
    assert len(keys) == len(before) == 1


def test_shared_rows_do_not_use_up_the_batch():
    """A county whose first rows are all copies must still fill the batch with rows that
    can be saved (the old selection returned only the copies)."""
    rows = ([_row(parcel="7-7")] * 5
            + [_row(url="https://example.org/listing/9"), _row(url="https://example.org/listing/9")]
            + [_row(parcel="3-1"), _row(parcel="3-2"), _row(parcel="3-3")])
    cands, _keys, _before, _scanned, _generic, shared = bc.select_candidates(rows, None, 2)
    assert _parcels(cands) == ["3-1", "3-2"]
    assert shared == 7


def test_rows_already_attempted_and_other_counties_are_ignored():
    rows = [_row(parcel="4-1", comps=True), _row(parcel="4-2", county="York"),
            _row(parcel="4-3")]
    cands, *_ = bc.select_candidates(rows, {("SC", "Spartanburg")}, 10)
    assert _parcels(cands) == ["4-3"]


def test_no_candidate_left_means_nothing_to_look_up():
    rows = [_row(parcel="1-1"), _row(parcel="1-1")]
    cands, *_rest = bc.select_candidates(rows, None, 10)
    assert cands == []
