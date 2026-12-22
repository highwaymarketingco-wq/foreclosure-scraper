"""Greenville tax backfill: a row the county has no bills for is stamped and not queried
again, and rows whose result could never be saved are not queried at all."""
from __future__ import annotations

import asyncio
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import foreclosure_scraper.enrichment_greenville_tax as gt
from foreclosure_scraper.models import Listing

REPO = Path(__file__).resolve().parent.parent


def _li(parcel: str) -> Listing:
    li = Listing.model_construct(state="SC", county="Greenville", parcel_id=parcel,
                                 street_address=None, zip_code=None, case_number=None,
                                 source_url=None, listing_type="tax_lien")
    li.raw = {}
    return li


def _run(monkeypatch, rows, bills_by_map):
    calls: list[str] = []

    async def fake_fetch(_client, map_no):
        calls.append(map_no)
        return {"bills": bills_by_map.get(map_no, []), "count": len(bills_by_map.get(map_no, []))}

    monkeypatch.setattr(gt, "_ENABLED", True)
    monkeypatch.setattr(gt, "fetch_bill_history", fake_fetch)
    stats = asyncio.run(gt.enrich_greenville_tax(rows))
    return stats, calls


def test_a_row_with_no_bills_is_stamped_and_not_queried_again(monkeypatch):
    row = _li("0123456789012")
    stats, calls = _run(monkeypatch, [row], {})
    assert stats["not_found"] == 1 and len(calls) == 1
    assert row.raw[gt.CHECK_KEY]["result"] == "no_bills"

    stats2, calls2 = _run(monkeypatch, [row], {})
    assert stats2["targets"] == 0 and calls2 == []


def test_an_old_no_bills_stamp_is_checked_again(monkeypatch):
    row = _li("0123456789012")
    old = datetime.utcnow() - timedelta(days=gt._RECHECK_DAYS + 5)
    row.raw[gt.CHECK_KEY] = {"result": "no_bills",
                             "checked_at": old.isoformat(timespec="seconds") + "Z"}
    stats, calls = _run(monkeypatch, [row], {})
    assert stats["targets"] == 1 and len(calls) == 1


def test_rows_that_cannot_be_saved_are_not_queried():
    spec = importlib.util.spec_from_file_location(
        "backfill_greenville_tax_no_redo", REPO / "scripts" / "backfill_greenville_tax.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert gt.CHECK_KEY in mod._WATCH_KEYS      # the stamp reaches the board patch
    a, b, c, d = _li("0123456789012"), _li("0123456789012"), _li("0999999999999"), _li("")
    keys = ["k1", "k1", "k2", None]
    counts = {"k1": 2, "k2": 1}
    assert mod.savable_rows([a, b, c, d], keys, counts) == [c]
