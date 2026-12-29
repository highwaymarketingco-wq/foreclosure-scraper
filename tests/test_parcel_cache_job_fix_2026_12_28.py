"""The weekly parcel-cache job: keyset paging, and which failures fail the job."""
import asyncio
import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import foreclosure_scraper.http_client as hc
import foreclosure_scraper.parcel_cache as pc

REPO = Path(__file__).resolve().parent.parent


def test_keyset_paging_walks_sparse_object_ids(monkeypatch):
    ids = [1, 7, 900, 901, 315822]

    async def fake(url, **kw):
        q = parse_qs(urlsplit(url).query)
        if "returnCountOnly" in q:
            return json.dumps({"count": len(ids)})
        assert "resultOffset" not in q and q["orderByFields"] == ["OBJECTID"]
        w = q["where"][0]
        last = int(w.split(">")[1]) if ">" in w else 0
        return json.dumps({"features": [{"attributes": {"OBJECTID": i, "PIN": str(i)}}
                                        for i in ids if i > last][:2]})

    monkeypatch.setattr(hc, "get_text", fake)
    rows, exp = asyncio.run(pc._download_rows("u/query", "1=1", "PIN", 2, keyset="OBJECTID"))
    assert exp == 5 and [r["OBJECTID"] for r in rows] == ids


def _script():
    spec = importlib.util.spec_from_file_location("refresh_parcel_cache",
                                                  REPO / "scripts" / "refresh_parcel_cache.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("county,error,age,rc", [
    ("Charleston", "count: 404", 20.0, 0),            # known outage, old cache kept
    ("Charleston", "incomplete", 20.0, 1),            # any other failure still fails
    ("Charleston", "count: 404", None, 1),            # nothing to keep
    ("Buncombe", "count: 404", 20.0, 1),              # not a listed outage
])
def test_only_a_listed_outage_with_a_cache_is_tolerated(monkeypatch, county, error, age, rc):
    mod = _script()

    async def fake_refresh(c, s=None):
        return {"ok": False, "error": error}
    monkeypatch.setattr(mod, "refresh_county", fake_refresh)
    monkeypatch.setattr(mod, "cache_age_days", lambda c, s=None: age)
    monkeypatch.setattr(mod.sys, "argv", ["x", county])
    assert asyncio.run(mod.main()) == rc


def test_skipped_counties_are_never_requested(monkeypatch):
    mod = _script()

    async def fake_refresh(c, s=None):
        raise AssertionError("requested")
    monkeypatch.setattr(mod, "refresh_county", fake_refresh)
    monkeypatch.setattr(mod.sys, "argv", ["x", "Jasper", "Williamsburg"])
    assert asyncio.run(mod.main()) == 0
