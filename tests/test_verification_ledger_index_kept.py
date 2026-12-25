"""Ledger.record() keeps index() up to date for the one entry it changed.

It used to throw the index away on every recorded row, so the next record() rebuilt it over the
whole ledger: 0.4 to 1.4 s a row on the 149,000-row tax ledger, on the sweep's event loop (VM1,
2026-12-25). These tests hold the kept index to what a rebuild from scratch gives, and the
ledger's contents to what the old throw-away behaviour produced, over rows that re-key, share
parcels and addresses, and collide."""
from __future__ import annotations

import copy
import random
from datetime import datetime, timedelta, timezone

import pytest

from foreclosure_scraper.verification import core
from foreclosure_scraper.verification import ledger as L

T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def _rebuilt(led: L.Ledger) -> dict:
    owners: dict[str, set[str]] = {}
    for ek, e in led.rows.items():
        for k in {ek, *(e.get("keys") or [])}:
            owners.setdefault(k, set()).add(ek)
    return {k: next(iter(v)) for k, v in owners.items() if len(v) == 1}


def _rows(rng: random.Random, n: int) -> list[dict]:
    """Rows over a small pool so that the same parcel, address and case come up again with
    different companions: a parcel filled in later, two addresses on one parcel, one address on
    two parcels, rows with no house-numbered address."""
    parcels = [None, None, *[f"10{i:03d}" for i in range(6)]]
    streets = [None, "Main St", *[f"{10 + i} Oak Rd" for i in range(6)]]
    cases = [None, None, *[f"26SP{i:04d}" for i in range(4)]]
    out = []
    for _ in range(n):
        out.append({"state": "NC", "county": rng.choice(["Wake", "Wake", "Durham"]),
                    "parcel_id": rng.choice(parcels), "street_address": rng.choice(streets),
                    "case_number": rng.choice(cases), "owner_name": "X"})
    return out


@pytest.mark.parametrize("signal", ["tax_lien", "vacant_lot"])     # address-scoped, and not
@pytest.mark.parametrize("seed", range(12))
def test_the_kept_index_equals_a_rebuild_and_the_ledger_is_unchanged(signal, seed):
    rng = random.Random(seed)
    kept, old = L.Ledger(signal), L.Ledger(signal)
    kept.index()                                   # built once; record() must keep it right
    verdicts = ["confirmed", "refuted", "unconfirmed", "stale"]
    for n, row in enumerate(_rows(rng, 400)):
        row = dict(row, listing_type=signal)
        at = T0 + timedelta(hours=n)
        res = core.result(signal, rng.choice(verdicts), {"n": n}, source="s", version="v1",
                          verifier="v", now=at)
        kept.record(row, res, ttl_days=30, now=at)
        old._index = None                          # the old behaviour: rebuild every time
        old.record(copy.deepcopy(row), res, ttl_days=30, now=at)
        assert kept._index is not None
        assert kept._index == _rebuilt(kept), f"row {n}: kept index differs from a rebuild"
        assert kept.rows == old.rows, f"row {n}: the ledger differs from the old behaviour"
    assert len(kept.rows) > 20                     # the pool really made distinct entries


def test_record_does_not_rebuild_the_index():
    led = L.Ledger("tax_lien")
    for i in range(50):
        led.rows[f"parcel:NC:wake:{i}"] = {"keys": [f"parcel:NC:wake:{i}"]}
    first = led.index()
    row = {"state": "NC", "county": "Wake", "parcel_id": "99", "street_address": "5 Elm St",
           "listing_type": "tax_lien"}
    led.record(row, core.result("tax_lien", "confirmed", {}, source="s", version="v1",
                                verifier="v", now=T0), ttl_days=30, now=T0)
    assert led._index is first                     # the same dict, updated in place
    assert led.index()["parcel:NC:wake:99"] == "parcel:NC:wake:99"


def test_an_index_never_built_is_left_unbuilt():
    led = L.Ledger("tax_lien")
    row = {"state": "NC", "county": "Wake", "parcel_id": "99", "listing_type": "tax_lien"}
    led.record(row, core.result("tax_lien", "confirmed", {}, source="s", version="v1",
                                verifier="v", now=T0), ttl_days=30, now=T0)
    led._index = None                              # what every outside editor of rows does
    led.rows["parcel:NC:wake:7"] = {"keys": ["parcel:NC:wake:7"]}
    assert led.index()["parcel:NC:wake:7"] == "parcel:NC:wake:7"
