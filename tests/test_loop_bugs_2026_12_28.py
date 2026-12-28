"""Loops that saved nothing (2026-12-28): every row is either saved or left to rest."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper.models import Listing
from foreclosure_scraper.patch_identity import save_by_key_or_id
from foreclosure_scraper.verification import ledger as L
from foreclosure_scraper.verification.core import result
from foreclosure_scraper.verification.verifiers import tax_lien_ptscloud as pts

REPO = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def db(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    monkeypatch.delenv("PATCH_EXPORT_DIR", raising=False)
    rows = [{"state": "NC", "county": "Wake", "source": "s", "listing_type": "tax_lien",
             "source_url": "https://example.org/list", "street_address": None, "raw": {}},
            {"state": "NC", "county": "Wake", "source": "s", "listing_type": "tax_lien",
             "source_url": "https://example.org/list", "street_address": None, "raw": {}},
            {"state": "NC", "county": "Wake", "source": "s", "listing_type": "tax_lien",
             "parcel_id": "0001112223", "raw": {}}]
    conn = board_db.connect()
    with board_db.closing(conn), board_db.write_txn(conn):
        conn.execute("INSERT INTO meta(key,value) VALUES ('docs_dir',?)",
                     (str(docs.resolve()),))
        for i, r in enumerate(rows, 1):
            key = Listing.model_construct(**r).dedupe_key()
            conn.execute("INSERT INTO listings(id,dedupe_key,state,county,doc) VALUES (?,?,?,?,?)",
                         (i, key, r["state"], r["county"], json.dumps(r)))
    board_db._BOUND_CACHE.clear()
    yield docs
    board_db._BOUND_CACHE.clear()


def test_rows_on_a_shared_key_are_saved_one_by_one_by_row_id(db):
    items = [(lid, key, {"raw": {"tax_owed": {"balance": lid}}})
             for lid, key, _ in board_db.iter_records_with_ids()]
    stats = save_by_key_or_id(items, {"t": 1}, db)
    assert (stats["by_key"], stats["by_id"], stats["applied"]) == (1, 2, 3)
    assert [r["raw"]["tax_owed"]["balance"]
            for _, _, r in board_db.iter_records_with_ids()] == [1, 2, 3]


def test_comps_keeps_shared_key_rows_that_carry_an_id():
    bc = _load("backfill_comps")
    rows = [{"state": "NC", "county": "Wake", "parcel_id": "1-1", "street_address": "1 A ST",
             "raw": {}, "_board_id": i, "_board_key": "parcel:NC:wake:11"} for i in (1, 2)]
    ids: list = []
    cands, *_ = bc.select_candidates(rows, None, 10, ids_out=ids)
    assert len(cands) == 2 and ids == [1, 2]


def _row(address, parcel="9999"):
    return {"state": "NC", "county": "Henderson", "parcel_id": parcel, "street_address": address,
            "listing_type": "tax_lien", "source": "s", "raw": {}}


def _record(led, row):
    led.record(row, result("tax_lien", "confirmed", {}, source="x", version="v4",
                           verifier="tax_lien_ptscloud"))


def test_an_addressed_row_on_held_keys_is_found_again():
    """Its keys claimed by several entries, the row got '#unaddressed' and find() would never
    give that entry back to a row with an address: checked again every round."""
    led = L.Ledger("tax_lien")
    a, b = _row("1 Main St"), _row("2 Oak St")
    rows = [a, b, {**a, "case_number": "22CVD1"}, {**b, "case_number": "22CVD2"}]
    for r in rows:
        _record(led, r)
    keys_of = {"parcel": L.row_keys(a)[0]}
    # claim every key of a third and fourth address before they are checked
    led.rows["x"] = {"keys": [keys_of["parcel"], "addr:NC:henderson:3 elm st"], "row": _row("7 X St")}
    led.rows["y"] = {"keys": ["addr:NC:henderson:3 elm st"], "row": _row("8 Y St")}
    led._index = None
    c, d = _row("3 Elm St"), _row("4 Ash St")
    led.rows.setdefault(L.row_keys(c)[1], {"keys": [L.row_keys(c)[1]], "row": _row("8 Y St")})
    led.rows.setdefault(L.row_keys(d)[1], {"keys": [L.row_keys(d)[1]], "row": _row("8 Y St")})
    led._index = None
    for r in (c, d, c, d):
        _record(led, r)
    for r in (c, d):
        _, entry = led.find_row(r)
        assert entry is not None and entry["checks"] == 2, r["street_address"]
        assert entry["row"]["street_address"] == r["street_address"]


def test_a_retraction_is_not_a_step_back():
    sync = _load("ledger_two_way_sync")
    old = {"verdict": "confirmed", "checked_at": "2026-12-23T02:00:00Z", "verifier": "v"}
    mac = L.Ledger("tax_lien", {"row:a": {"keys": ["row:a"], "row": {},
                                          "superseded": dict(old),
                                          "recheck": {"marked_at": "2026-12-24T00:00:00Z"}}})
    vm = L.Ledger("tax_lien", {"row:a": {"keys": ["row:a"], "row": {}, "latest": dict(old)}})
    gained, back = sync.merge_gain(vm, mac)
    assert (gained, back) == (1, 0)
    assert "latest" not in vm.rows["row:a"]


def test_guilford_map_ids_are_not_asked_of_the_bill_search():
    row = {"state": "NC", "county": "Guilford", "raw": {}}
    assert pts.parcel_candidates(dict(row, parcel_id="7812345678"), "Guilford", None) == []
    assert pts.parcel_candidates(dict(row, parcel_id="123456"), "Guilford", None)
    assert pts.parcel_candidates(dict(row, parcel_id="7812345678"), "Forsyth", None)


@pytest.mark.parametrize("last_rows,rests", [(33, True), (900, False)])
def test_the_supervisor_rests_the_tax_sweep_after_a_thin_pass(tmp_path, last_rows, rests):
    text = (REPO / "scripts" / "supervise_wrappers.sh").read_text()
    fn = text[text.index('TAX_LIEN_LOG="'):text.index('if ! alive "verification_sweep.py')]
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "manual_tax_lien_relaunch.log").write_text(
        f"tax_lien: {{}} | this run {last_rows} rows {{}}\n")
    rc = subprocess.run(["bash", "-c", f"ROOT={tmp_path}\n{fn}\ntax_lien_resting"],
                        env=dict(os.environ)).returncode
    assert (rc == 0) is rests


def test_tax_aging_does_not_replace_a_lookup_answer_with_a_list_block():
    bta = _load("backfill_tax_aging")
    looked_up = {"source": "county", "status": "paid", "years_delinquent": 0, "balance": 1.0}
    assert bta._loses_history(looked_up, {"source": "layer", "balance": 2.0})
    assert not bta._loses_history(looked_up, {**looked_up, "balance": 2.0})
    assert not bta._loses_history(None, {"balance": 2.0})
