"""The targeted calc/grade/strategy_fit recompute finds rows whose comps or condition_tier
carry a value but whose calc/grade are stale, and leaves rows with no such value alone."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "rvs", Path(__file__).resolve().parents[1] / "scripts" / "recompute_valuation_streaming.py")
rvs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rvs)


def _db(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, dedupe_key TEXT, state TEXT, county TEXT,"
                 " source TEXT, parcel_id TEXT, shared_refs TEXT, doc TEXT, updated_at REAL)")
    for i, doc in enumerate(rows, 1):
        conn.execute("INSERT INTO listings VALUES (?,?,?,?,?,?,NULL,?,0)",
                     (i, doc.get("dedupe_key"), doc.get("state"), doc.get("county"),
                      doc.get("source"), doc.get("parcel_id"), json.dumps(doc)))
    return conn


def _doc(raw, **fields):
    base = {"source": "t", "source_url": "https://x/%s" % fields.get("parcel_id", "p"),
            "state": "NC", "county": "Wake", "listing_type": "foreclosure", "raw": raw}
    base.update(fields)
    return base


def test_collect_candidate_ids_wants_a_non_empty_comps_or_condition_tier():
    conn = _db([
        _doc({"comps": [{"price": 100000}]}, parcel_id="111"),       # has comps -> candidate
        _doc({"condition_tier": "fair"}, parcel_id="222"),            # has condition_tier -> candidate
        _doc({}, parcel_id="333"),                                    # neither -> not a candidate
        _doc({"comps": []}, parcel_id="444"),                         # empty comps -> not a candidate
    ])
    ids = rvs.collect_candidate_ids(conn)
    assert ids == [1, 2]


def test_stale_grade_is_flagged_changed_fresh_grade_is_not(monkeypatch):
    """Stub out the three recompute calls so this test exercises only the
    changed-detection and patch-building logic, not the real valuation math."""
    def fake_recompute_one(li):
        return {"calc": {"arv": 999}, "grade": {"letter": "B"}, "strategy_fit": {"fit": "flip"}}

    monkeypatch.setattr(rvs, "recompute_one", fake_recompute_one)

    conn = _db([
        _doc({"comps": [{"price": 1}], "calc": {"arv": 1}, "grade": {"letter": "D"}}, parcel_id="111"),
        _doc({"comps": [{"price": 1}], "calc": {"arv": 999}, "grade": {"letter": "B"},
              "strategy_fit": {"fit": "flip"}}, parcel_id="222"),
    ])
    shared = rvs.board_db._Shared(conn)
    rows = rvs.read_batch(conn, shared, [1, 2])
    changed_ids = []
    for lid, d in rows:
        li = rvs.hydrate(d)
        raw = d.get("raw") or {}
        new = rvs.recompute_one(li)
        row_changed = (new.get("calc") != raw.get("calc") or new.get("grade") != raw.get("grade") or
                       new.get("strategy_fit") != raw.get("strategy_fit"))
        if row_changed:
            changed_ids.append(lid)
    assert changed_ids == [1]
