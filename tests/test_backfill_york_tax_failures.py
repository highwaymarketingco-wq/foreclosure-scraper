"""backfill_york_tax.py must say WHY lookups fail and exit non-zero when the source is down.

On VM1 the York portal answered HTTP 403 for 849 straight runs; the script swallowed every
failure, printed only "circuit breaker tripped" and exited 0, so the loop looked healthy.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_york_tax.py"


@pytest.fixture()
def mod(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("backfill_york_tax_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "CHECKPOINT", tmp_path / "checkpoint.jsonl")
    return m


def _client_factory(handler):
    real = httpx.AsyncClient

    def make(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)
    return make


def test_403_is_named_and_trips_the_breaker(mod, monkeypatch):
    monkeypatch.setattr(mod.httpx, "AsyncClient",
                        _client_factory(lambda req: httpx.Response(403, text="Forbidden")))
    targets = [(f"k{i}", f"1234567{i:03d}") for i in range(40)]
    done, reasons, tripped = asyncio.run(mod.run(targets, conc=1, pace=0))
    assert done == {}
    assert tripped is True
    assert reasons == {"HTTP 403": mod.BREAKER}


def test_good_answers_are_kept_and_do_not_trip(mod, monkeypatch):
    body = {"records": [], "totalRecords": 0}
    monkeypatch.setattr(mod.httpx, "AsyncClient",
                        _client_factory(lambda req: httpx.Response(200, json=body)))
    done, reasons, tripped = asyncio.run(mod.run([("k1", "12345678")], conc=1, pace=0))
    assert set(done) == {"k1"} and not reasons and tripped is False


def test_main_exits_2_and_prints_the_reason(mod, monkeypatch, capsys):
    monkeypatch.setattr(mod.httpx, "AsyncClient",
                        _client_factory(lambda req: httpx.Response(403, text="Forbidden")))
    rows = [{"state": mod.STATE, "county": mod.COUNTY, "parcel_id": f"1234567{i:03d}",
             "address": f"{i} Main St", "source": "t", "raw": {}} for i in range(30)]
    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_york_tax.py", "--limit", "30", "--pace", "0"])
    rc = mod.main()
    out = capsys.readouterr()
    assert rc == 2
    assert "HTTP 403 x15" in out.out
    assert "SOURCE FAILING" in out.err
