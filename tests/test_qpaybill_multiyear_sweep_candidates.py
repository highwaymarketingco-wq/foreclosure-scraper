"""backfill_qpaybill_multiyear_sweep._collect_candidates(): rows that cannot be addressed by a
patch are left out instead of being staged every pass and refused every pass.

VM3, 2026-12-21: each pass printed "patches staged: 6 ... patched 0/6". The six were one row
per county keyed url:<the county's roll page>, a key shared by 4 to 1,062 rows of that county
(no parcel, address or case number), which patch_existing_rows() refuses as an unsafe identity.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "backfill_qpaybill_multiyear_sweep",
    Path(__file__).resolve().parent.parent / "scripts" / "backfill_qpaybill_multiyear_sweep.py")
sweep = importlib.util.module_from_spec(_SPEC)
sys.modules["backfill_qpaybill_multiyear_sweep"] = sweep
_SPEC.loader.exec_module(sweep)  # type: ignore[union-attr]

URL = "https://orangeburgtreasurer.qpaybill.com/Taxes/TaxesDefaultType4.aspx"


def _row(county="Orangeburg", url=URL, **kw) -> dict:
    base = {"state": "SC", "county": county, "source": "counties_sc.qpaybill_delinquent_roll",
            "source_url": url, "listing_type": "tax_lien",
            "raw": {sweep.SOURCE_KEY: {"years": [2024, 2025]}}}
    base.update(kw)
    return base


def _collect(monkeypatch, rows):
    monkeypatch.setattr(sweep, "iter_board_rows", lambda _p: iter(rows))
    return sweep._collect_candidates(Path("unused"))


def test_rows_sharing_a_url_key_are_left_out_and_counted(monkeypatch):
    rows = [_row() for _ in range(5)] + [
        _row(parcel_id="0173-00-01-001.000"),
        _row(street_address="12 Oak St", zip_code="29115"),
        _row(county="Jasper", url="https://jasper.example/roll"),
        _row(county="Jasper", url="https://jasper.example/roll"),
    ]
    cands, before = _collect(monkeypatch, rows)
    assert len(cands) == 2 and set(cands) == set(before)
    assert not any(k.startswith("url:") for k in cands)
    assert sweep.SHARED_WEAK_KEY_SKIPPED == {"Orangeburg": 5, "Jasper": 2}


def test_a_lone_url_keyed_row_and_shared_parcel_rows_are_still_candidates(monkeypatch):
    """Only a weak key shared between candidates is dropped: a single identity-less row is
    still tried (the board refuses it if another row shares the key), and two rows on one
    parcel key keep the existing behaviour (the patch applies to both)."""
    rows = [_row(county="Laurens", url="https://laurens.example/roll"),
            _row(parcel_id="111-22-33"), _row(parcel_id="111-22-33")]
    cands, _before = _collect(monkeypatch, rows)
    assert len(cands) == 2
    assert sum(k.startswith("url:") for k in cands) == 1
    assert sweep.SHARED_WEAK_KEY_SKIPPED == {}


def test_the_skip_count_is_reset_on_each_collect(monkeypatch):
    _collect(monkeypatch, [_row(), _row()])
    assert sweep.SHARED_WEAK_KEY_SKIPPED == {"Orangeburg": 2}
    _collect(monkeypatch, [_row(parcel_id="9")])
    assert sweep.SHARED_WEAK_KEY_SKIPPED == {}
