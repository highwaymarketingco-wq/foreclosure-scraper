"""The name-match rule dry run: the helpers that decide acquisition date and corroboration."""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "nmr", Path(__file__).resolve().parents[1] / "scripts" / "name_match_rule_dry_run.py")
nmr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nmr)


def test_acquired_is_the_newest_recorded_sale_or_deed_date():
    row = {"raw": {"gis": {"last_sale": {"date": "2018-03-05"}},
                   "county_deed_ref": {"date": "2025-07-16"},
                   "deed_chain": {"transfers": [{"date": "2021-01-02"}, {"date": None}]},
                   "arcgis_distress": {"DEEDDATE": 1269475200000}}}          # 2010-03-25, epoch ms
    assert nmr.acquired(row) == date(2025, 7, 16)
    assert nmr.acquired({"raw": {"arcgis_distress": {"DEEDDATE": 1269475200000}}}) == date(2010, 3, 25)
    assert nmr.acquired({"raw": {}}) is None and nmr.acquired({}) is None


def test_dates_read_iso_us_and_epoch_ms_and_nothing_else():
    assert nmr._d("2026-04-09") == date(2026, 4, 9)
    assert nmr._d("12/06/2013") == date(2013, 12, 6)
    assert nmr._d("") is None and nmr._d("soon") is None and nmr._d(58) is None


def test_only_a_middle_name_label_counts_as_a_second_field():
    assert nmr.corroborated({"confidence": "middle_corroborated"})
    assert nmr.corroborated({"confidence": "middle_corroborated_cross_county"})
    assert not nmr.corroborated({"confidence": "name_only_low"})
    assert not nmr.corroborated(None) and not nmr.corroborated({})
