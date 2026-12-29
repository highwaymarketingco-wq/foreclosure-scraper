"""backfill_tax_aging never saves a smaller years_delinquent or balance over a stored one, and an
apply run can be put back from its undo file.

Mac board dry run, 2026-12-28: a multi-year list block (some of the years) was rebuilt over the
county roll's total on 7 Spartanburg rows (15704.52 -> 1831.66, 19 years -> 11).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

_SPEC = importlib.util.spec_from_file_location(
    "backfill_tax_aging", Path(__file__).resolve().parent.parent / "scripts" / "backfill_tax_aging.py")
bta = importlib.util.module_from_spec(_SPEC)
sys.modules["backfill_tax_aging"] = bta
_SPEC.loader.exec_module(bta)  # type: ignore[union-attr]

FULL = {"balance": 15704.52, "kind": "delinquent_tax", "source": "s", "basis": "own_record",
        "years_delinquent": 19}


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("change,why", [
    ({"years_delinquent": 11}, "fewer_years"),
    ({"years_delinquent": 11, "balance": 1831.66}, "fewer_years"),
    ({"balance": 1831.66}, "lower_balance"),
    ({"balance": 1831.66, "years_delinquent": 20}, "lower_balance"),
    ({}, None),
    ({"balance": 20000.0, "years_delinquent": 20}, None),
])
def test_a_smaller_years_or_balance_is_held(allow, change, why):
    new = {**FULL, **change}
    assert bta._hold_reason(FULL, new, cleared=False, allow_loss=allow) == why


def test_years_that_vanish_are_held_even_with_allow_loss():
    new = {k: v for k, v in FULL.items() if k != "years_delinquent"}
    assert bta._hold_reason(FULL, new, cleared=False, allow_loss=False) == "history"
    assert bta._hold_reason(FULL, new, cleared=False, allow_loss=True) == "fewer_years"


def _lead(parcel: str, balance: float, owed: dict | None) -> Listing:
    raw = {"spartanburg_delinquent_tax": {"balance": balance, "tax_year": 2025}}
    if owed:
        raw["tax_owed"] = owed
    return Listing(source="counties_sc.spartanburg_delinquent_tax", state="SC", county="Spartanburg",
                   source_url=f"https://x.example/{parcel}", parcel_id=parcel,
                   listing_type=ListingType.TAX_LIEN, raw=raw)


def _owed() -> dict:
    return {r["parcel_id"]: r["raw"].get("tax_owed") for r in board_db.iter_records()}


def test_apply_holds_the_lowering_row_and_undo_restores_the_rest(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    docs = tmp_path / "docs"
    docs.mkdir()
    stored = {"balance": 9000.0, "kind": "delinquent_tax", "basis": "own_record", "year": 2025,
              "source": "counties_sc.spartanburg_delinquent_tax"}
    wa.write_artifact([_lead("111-22-33-444", 100.0, stored),          # would lower: held
                       _lead("555-66-77-888", 500.0, None),            # new block: saved
                       _lead("999-88-77-666", 9500.0, stored)],        # higher: saved
                      {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    monkeypatch.setattr(bta, "DOCS", docs)
    monkeypatch.setattr(bta, "REPO", tmp_path)
    monkeypatch.setattr(bta, "UNDO_DIR", tmp_path / "undo")
    before = _owed()

    monkeypatch.setattr(sys, "argv", ["backfill_tax_aging.py", "--rest-hours", "0"])
    assert bta.main() == 0
    after = _owed()
    assert after["111-22-33-444"] == before["111-22-33-444"]
    assert after["555-66-77-888"]["balance"] == 500.0
    assert after["999-88-77-666"]["balance"] == 9500.0
    (undo_file,) = (tmp_path / "undo").glob("*.jsonl")
    assert len([json.loads(x) for x in undo_file.read_text().splitlines()]) == 2
    assert "lower_balance" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["backfill_tax_aging.py", "--undo", str(undo_file), "--dry-run"])
    assert bta.main() == 0
    assert _owed() == after
    monkeypatch.setattr(sys, "argv", ["backfill_tax_aging.py", "--undo", str(undo_file)])
    assert bta.main() == 0
    assert _owed() == before
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
