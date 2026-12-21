"""Rows Charlotte cannot be asked about must be recorded and skipped, and two address shapes
that used to be unaskable must now produce a search keyword.

VM1, 2026-12-21: 275-277 of every 300-row batch were the same unanswerable rows on every run
(68 with no address, 177 on streets named for a direction, the rest possessives whose
apostrophe broke the SQL), so the loop screened about 23 new rows per run.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from foreclosure_scraper.enrichment_code_enforcement import _street_keywords
from foreclosure_scraper.models import Listing

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_mecklenburg_code_enforcement.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("backfill_meck_ce_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("addr,kw", [
    ("3830 BROWNE'S FERRY RD", "BROWNE"),
    ("12300 MOORE'S CHAPEL ROAD", "CHAPEL"),
    ("6700 South Blvd", "6700 South"),
    ("7836 EAST LANE DR", "7836 EAST"),
    ("232 PANGLE DRIVE", "PANGLE"),
    ("123 N Main St", "Main"),
])
def test_keyword(addr, kw):
    got = _street_keywords(addr)
    assert got == kw
    assert "'" not in got


def test_reason(mod):
    assert mod.unanswered_reason(Listing.model_construct(street_address=None)) == "no street_address"
    assert mod.unanswered_reason(Listing.model_construct(street_address="S St")) == \
        "address gives no search keyword"
    assert mod.unanswered_reason(Listing.model_construct(street_address="232 PANGLE DRIVE")) == \
        "query failed"


def test_recorded_rows_are_skipped_until_their_retry_day(mod, tmp_path):
    f = tmp_path / "u.jsonl"
    day = 86400
    mod.record_unanswered({"a": "no street_address", "b": "query failed"}, path=f, now=0)
    assert mod.load_unanswered(path=f, now=day // 2) == {"a": "no street_address", "b": "query failed"}
    assert mod.load_unanswered(path=f, now=2 * day) == {"a": "no street_address"}
    assert mod.load_unanswered(path=f, now=31 * day) == {}
    f.write_text(f.read_text() + "not json\n")
    assert mod.load_unanswered(path=f, now=0) == {"a": "no street_address", "b": "query failed"}
