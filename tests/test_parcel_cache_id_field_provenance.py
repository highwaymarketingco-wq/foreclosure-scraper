"""parcel_cache's builder now records which id_field produced each cache key
(2026-12-23 ambiguity-safety fix), so an ambiguous id can be traced back to its source
field without re-deriving it from code. Network-free: refresh_county's own download step
is monkeypatched to return canned rows for a throwaway county config."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from foreclosure_scraper import parcel_cache as pc


@pytest.fixture(autouse=True)
def _clear():
    yield
    pc._CONN.clear()
    pc._CONN_COLS.clear()


def test_build_records_which_field_produced_each_key(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "CACHE_DIR", tmp_path)
    pc.PARCEL_LAYERS["_TestCounty"] = {
        "url": "https://example.invalid/query",
        "id_fields": ["GISPIN", "TaxAcct"],
        "map": {"owner": "Owner1", "address": "LocAddr"},
    }
    try:
        rows = [{"GISPIN": "0856-00-20-5318", "TaxAcct": "009800607",
                 "Owner1": "HOPSON JERRY", "LocAddr": "175 WHITE DOGWOOD LN"}]

        async def fake_download(*a, **k):
            return rows, len(rows)

        monkeypatch.setattr(pc, "_download_rows", fake_download)
        status = asyncio.run(pc.refresh_county("_TestCounty"))
        assert status["ok"]

        con = sqlite3.connect(pc._db_path("_TestCounty"))
        got = {(r[0], r[1]) for r in con.execute("SELECT id, id_field FROM parcels")}
        con.close()
        # GISPIN normalizes to the dashed-stripped digits; TaxAcct is its own value.
        assert ("085600205318", "GISPIN") in got
        assert ("009800607", "TaxAcct") in got
    finally:
        del pc.PARCEL_LAYERS["_TestCounty"]


def test_a_key_produced_by_two_fields_keeps_the_first_ones_field(tmp_path, monkeypatch):
    """_id_variants of two DIFFERENT raw fields can coincide on the same normalized
    string for the same row (e.g. GISPIN and PIN are often identical on one county's
    layer) -- id_field should record whichever id_fields entry is listed first, not
    crash or silently prefer an arbitrary one."""
    monkeypatch.setattr(pc, "CACHE_DIR", tmp_path)
    pc.PARCEL_LAYERS["_TestCounty2"] = {
        "url": "https://example.invalid/query",
        "id_fields": ["GISPIN", "PIN"],
        "map": {"owner": "Owner1", "address": "LocAddr"},
    }
    try:
        rows = [{"GISPIN": "123456", "PIN": "123456",
                 "Owner1": "SMITH", "LocAddr": "1 OAK ST"}]

        async def fake_download(*a, **k):
            return rows, len(rows)

        monkeypatch.setattr(pc, "_download_rows", fake_download)
        status = asyncio.run(pc.refresh_county("_TestCounty2"))
        assert status["ok"]

        con = sqlite3.connect(pc._db_path("_TestCounty2"))
        got = list(con.execute("SELECT id, id_field FROM parcels"))
        con.close()
        assert got == [("123456", "GISPIN")]
    finally:
        del pc.PARCEL_LAYERS["_TestCounty2"]
