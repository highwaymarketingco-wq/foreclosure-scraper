"""plan_patches: stale rows are refused and undo restores exactly what apply wrote."""
import importlib.util
import json
import sqlite3
from pathlib import Path

from foreclosure_scraper.board_db import DELETE_RAW_FIELD

_spec = importlib.util.spec_from_file_location(
    "apply_sc_county_mailing", Path(__file__).resolve().parents[1] / "scripts" / "apply_sc_county_mailing.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

ENTRY = {"id": 1, "key": "k", "raw": {"owner_mailing": {"mailing": "m"}}, "fields": {"market_value": 5.0},
         "before_raw": {}, "before_fields": {"market_value": None}}


def _db(tmp_path, key, doc):
    p = tmp_path / "b.db"
    p.unlink(missing_ok=True)
    c = sqlite3.connect(p)
    c.execute("create table listings (id integer primary key, dedupe_key text, doc text)")
    c.execute("insert into listings values (1, ?, ?)", (key, json.dumps(doc)))
    c.commit()
    c.close()
    return p


def test_apply_then_undo(tmp_path):
    patches, _, _ = mod.plan_patches(_db(tmp_path, "k", {"raw": {}}), [ENTRY], undo=False)
    assert patches[1]["market_value"] == 5.0 and patches[1]["_expect_key"] == "k"
    after = {"raw": {"owner_mailing": {"mailing": "m"}}, "market_value": 5.0}
    patches, _, _ = mod.plan_patches(_db(tmp_path, "k", after), [ENTRY], undo=True)
    assert patches[1]["raw"]["owner_mailing"] is DELETE_RAW_FIELD
    assert patches[1]["market_value"] is None


def test_refuses_changed_or_rekeyed(tmp_path):
    changed = {"raw": {"owner_mailing": {"mailing": "other"}}}
    assert mod.plan_patches(_db(tmp_path, "k", changed), [ENTRY], undo=False)[0] == {}
    assert mod.plan_patches(_db(tmp_path, "x", {"raw": {}}), [ENTRY], undo=False)[0] == {}
