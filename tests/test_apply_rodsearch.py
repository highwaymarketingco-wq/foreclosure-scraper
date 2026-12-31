"""scripts/apply_rodsearch_results.py: what is verified, what stays a candidate, apply and undo."""
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, publish_internal
from foreclosure_scraper.owner_lien_fields import open_mortgage

_spec = importlib.util.spec_from_file_location(
    "apply_rodsearch", Path(__file__).resolve().parents[1] / "scripts" / "apply_rodsearch_results.py")
A = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(A)

REF = {"county_deed_ref": {"book": "12", "page": "34"}}


def doc(**kw):
    return {"doc_type": "DEED", "book": "12", "page": "34", "grantor": "ROE RICHARD", "grantee": "DOE JANE",
            "recorded_date": "2015-02-03T00:00:00", "parcel_id": None, "raw": {}, **kw}


def rec(docs, **kw):
    return {"key": "k", "docs": docs, "truncated": False, "module": "m", "fetched_at": "2026-12-30T00:00:00Z",
            "status": "ok", **kw}


def patch(docs, raw=REF, parcel="1234567", **kw):
    return A.build_patch(raw, parcel, "DOE JANE", rec(docs, **kw), date(2026, 12, 31))


def test_own_deed_by_book_page_is_verified():
    p, info = patch([doc()])
    assert p["rod"]["instruments"][0]["owner_side"] == "grantee" and info["verified"]


def test_own_deed_by_parcel_number_is_verified():
    p, _ = patch([doc(book="99", page="1", parcel_id="123-4567")])
    assert p["rod"]["bound_by"] == A.PARCEL_BOUND_BY


def test_name_only_is_a_candidate():
    p, info = patch([doc(book="99", page="1")])
    assert "rod" not in p and p["rod_candidates"]["instrument_count"] == 1 and not info["verified"]
    assert set(p) == {"rod_candidates", "rod_unconfirmed"}


def test_mortgage_at_same_book_page_does_not_bind():
    p, _ = patch([doc(doc_type="MORTGAGE", grantor="DOE JANE", grantee="BANK")])
    assert "rod" not in p


def test_owner_who_is_the_seller_is_not_bound():
    p, info = patch([doc(grantor="DOE JANE", grantee="ROE RICHARD")])
    assert "rod" not in p and info["not_buyer"]


def test_truncated_never_says_none_found():
    p, _ = patch([doc()], truncated=True)
    assert p["rod_candidates"]["truncated"] and p["rod_candidates"]["mortgage_count"] is None
    assert open_mortgage({"raw": {**REF, **p}})["state"] == "unknown"
    whole, _ = patch([doc()])
    assert open_mortgage({"raw": {**REF, **whole}})["state"] == "searched_none_found"


def test_candidates_are_not_published():
    assert "rod_candidates" in publish_internal.INTERNAL_BLOCKS
    p, _ = patch([doc(raw={"secret": 1}, property_address="1 Main St")])
    assert "raw" not in p["rod"]["instruments"][0] and "property_address" not in p["rod"]["instruments"][0]


def test_nothing_kept_has_no_counts():
    p, info = patch([doc(grantor="DOE JANE", grantee="ROE RICHARD")])
    c = p["rod_candidates"]
    assert c["mortgage_count"] is c["satisfaction_count"] is c["open_mortgages_est"] is None
    assert open_mortgage({"raw": {**REF, **p}})["state"] == "unknown"


def test_a_full_list_counts_as_truncated():
    p, info = patch([doc()] + [doc(book="9", page=str(n)) for n in range(79)])
    assert info["truncated"] and p["rod_candidates"]["mortgage_count"] is None


def test_later_deed_away_holds_the_row():
    mine = doc(parcel_id="1234567")
    gone = doc(book="50", page="1", grantor="DOE JANE", grantee="ROE RICHARD", parcel_id="1234567",
               recorded_date="2020-01-01T00:00:00")
    assert patch([mine, gone])[0] is None
    again = doc(book="60", page="1", parcel_id="1234567", recorded_date="2022-01-01T00:00:00")
    assert patch([mine, gone, again])[0] is not None


@pytest.mark.parametrize("owner,grantee", [
    ("BELL CAROLYN A ESTATE ETAL C/O BEVERLY JILCOTT", "JILCOTT BEVERLY B"),
    ("LEPPARD, L. E.", "LEPPARD ANTHONY ALLEN"),
])
def test_a_shared_word_is_not_the_owner(owner, grantee):
    assert not A.is_person(owner, grantee)


def test_the_same_person_written_differently():
    assert A.is_person("LEPPARD, L. E.", "LEPPARD L E ESTATE")
    assert A.is_person("JANE DOE", "DOE JANE Q; ROE RICHARD")


def test_verified_only_leaves_name_only_rows_out(board):
    _, conn = board
    key = conn.execute("select dedupe_key from listings").fetchone()[0]
    records = [rec([doc(book="99", page="1")], key=key, state="NC", county="Polk", parcel="1234567",
                   owner="DOE JANE", ref=None)]
    assert A.build(conn, records)[0] and not A.build(conn, records, verified_only=True)[0]


@pytest.fixture
def board(tmp_path, monkeypatch):
    db = tmp_path / "board.db"
    monkeypatch.setenv("BOARD_DB", str(db))
    conn = board_db.connect(db)
    with board_db.write_txn(conn):
        board_db.set_meta(conn, "docs_dir", str((tmp_path / "docs").resolve()))
        shared = board_db._Shared(conn)
        board_db._insert(conn, {"state": "NC", "county": "Polk", "parcel_id": "1234567", "owner_name": "DOE JANE",
                                "source": "s", "raw": {**REF, "distress_stack": {"tier": "HOT"}}}, shared)
    board_db._BOUND_CACHE.clear()
    yield tmp_path, conn
    board_db._BOUND_CACHE.clear()


def test_apply_then_undo(board):
    tmp, conn = board
    key = conn.execute("select dedupe_key from listings").fetchone()[0]
    before = json.loads(conn.execute("select doc from listings").fetchone()[0])
    records = [rec([doc()], key=key, state="NC", county="Polk", parcel="1234567", owner="DOE JANE", ref=None)]
    plan, counts = A.build(conn, records)
    assert counts["rows HOT"] == 1
    undo = tmp / "undo.jsonl"
    A.write_undo(undo, plan)
    assert A.apply_plan(plan, tmp / "docs")["applied"] == 1
    after = json.loads(conn.execute("select doc from listings").fetchone()[0])
    assert after["raw"]["rod"] and after["raw"]["distress_stack"] == before["raw"]["distress_stack"]
    assert not A.build(conn, records)[0]      # second run writes nothing
    assert A.undo_plan(undo, conn, tmp / "docs")["applied"] == 1
    assert json.loads(conn.execute("select doc from listings").fetchone()[0])["raw"] == before["raw"]
