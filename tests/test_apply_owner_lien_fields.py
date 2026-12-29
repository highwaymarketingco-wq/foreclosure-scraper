"""apply_owner_lien_fields.py: plan -> apply -> undo on a throwaway database-routed board."""
import gzip
import importlib.util
import json
import shutil
from datetime import date
from pathlib import Path

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

spec = importlib.util.spec_from_file_location(
    "aolf", Path(__file__).resolve().parents[1] / "scripts" / "apply_owner_lien_fields.py")
aolf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aolf)


def test_apply_then_undo_restores_the_rows(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    lead = Listing(source="test.src", source_url="https://example.invalid/1", state="NC", county="Gaston",
                   listing_type=ListingType.FORECLOSURE_SALE, street_address="1 Main St", zip_code="28052",
                   owner_name="DOE JOHN HEIRS", raw={"distress_stack": {"tier": "WARM"}})
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([lead], {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    monkeypatch.setattr(aolf, "ROOT", tmp_path)
    before = list(board_db.iter_records())

    aolf.dry_run(tmp_path, tmp_path / "data", date(2026, 12, 29))
    plan = next((tmp_path / "data").glob("owner_lien_plan_*.jsonl.gz"))
    assert list(board_db.iter_records()) == before  # dry run writes nothing
    with gzip.open(tmp_path / "undo.gz", "wt") as fh:
        assert aolf._write(plan, fh)["applied"] == 1
    raw = next(iter(board_db.iter_records()))["raw"]
    assert raw["open_mortgage"]["state"] == "unknown" and raw["owner_record"]["estate_named"]
    assert aolf._write(tmp_path / "undo.gz", undo=True)["applied"] == 1
    assert list(board_db.iter_records()) == before
    # the command line path: board lock, undo file written first, then undo
    monkeypatch.setattr("sys.argv", ["x", "--root", str(tmp_path), "--apply", "--plan", str(plan)])
    assert aolf.main() == 0
    undo = next((tmp_path / "data" / "undo").glob("owner_lien_*.jsonl.gz"))
    monkeypatch.setattr("sys.argv", ["x", "--root", str(tmp_path), "--undo", str(undo)])
    assert aolf.main() == 0
    assert list(board_db.iter_records()) == before
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()



def test_recheck_drops_what_the_row_gained_or_was_flagged_for():
    e = {"new": {"owner_name": "DOE JOHN", "raw": {"owner_name_source": "parcel_cache_parcel_id",
                                                  "owner_record": {}, "open_mortgage": {"state": "unknown"},
                                                  "sc_sos_entity": {"status": "x"}}},
         "old": {"owner_name": None, "raw": {}}}
    n = aolf.recheck(e, {"owner_name": "", "raw": {"owner_mismatch": {"a": 1},
                                                   "sc_sos_entity": {"status": "held"}}})
    assert "owner_name" not in e["new"] and set(e["new"]["raw"]) == {"open_mortgage"}
    assert e["old"] == {"raw": {"open_mortgage": None}}
    assert n["owner fill skipped"] == 1 and n["company status skipped"] == 1
