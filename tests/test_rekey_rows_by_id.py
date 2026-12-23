"""board_db.rekey_rows_by_id(): change one row's identity fields by row id (2026-12-23).

The case it exists for: many rows share one key because an identity field is wrong (a
placeholder case number). By key they cannot be told apart; by id, patch_rows_by_id refuses
identity fields. Each row gets its own number here, and nothing is merged or deleted."""
from __future__ import annotations

import json

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing

PLACE = "2026CP1006378"


def _row(i: int, case: str = PLACE, **kw) -> Listing:
    return Listing(source="national.sc_public_index", source_url="https://publicindex.sccourts.org/",
                   state="SC", county="Charleston", case_number=case,
                   raw={"sc_public_index": {"case_number": f"2025CP10{i:05d}"}}, **kw)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    seed = [_row(1), _row(2), _row(3), _row(9, case="2025CP1000002")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(docs)
    yield docs
    board_db._BOUND_CACHE.clear()


def _rows():
    with board_db.closing(board_db.connect()) as c:
        return [(i, k, json.loads(d)) for i, k, d in
                c.execute("SELECT id, dedupe_key, doc FROM listings ORDER BY id").fetchall()]


def _sig_count(lid):
    with board_db.closing(board_db.connect()) as c:
        return c.execute("SELECT count(*) FROM sigs WHERE listing_id=?", (lid,)).fetchone()[0]


def test_each_row_on_a_shared_placeholder_gets_its_own_key(db):
    shared = [(i, k) for i, k, d in _rows() if d["case_number"] == PLACE]
    assert len(shared) == 3 and len({k for _, k in shared}) == 1
    (a, key), (b, _), _third = shared
    out = wa.rekey_rows_by_id(
        {a: {"_expect_key": key, "case_number": "2025CP1000001", "raw": {"rekeyed": {"from": PLACE}}},
         b: {"_expect_key": key, "case_number": "2025CP1000777"}}, {}, docs_dir=db)
    assert out["applied"] == 2 and out["written"] and out["collisions"] == 0
    after = {i: (k, d) for i, k, d in _rows()}
    assert after[a][0] == "case:SC:charleston:2025cp1000001"
    assert after[a][1]["case_number"] == "2025CP1000001"
    assert after[a][1]["raw"]["rekeyed"] == {"from": PLACE}
    assert after[a][1]["raw"]["sc_public_index"]            # the rest of raw is kept
    assert after[b][0] == "case:SC:charleston:2025cp1000777"
    assert len(after) == 4                                    # nothing merged, nothing deleted
    assert _sig_count(a) >= 1


def test_a_new_key_another_row_already_has_is_refused_not_merged(db):
    rows = _rows()
    a, key = next((i, k) for i, k, d in rows if d["case_number"] == PLACE)
    out = wa.rekey_rows_by_id({a: {"_expect_key": key, "case_number": "2025CP1000002"}}, {},
                              docs_dir=db)
    assert out["applied"] == 0 and out["collisions"] == 1 and out["collision_ids"] == [a]
    assert not out["written"]
    assert {i: k for i, k, _ in _rows()}[a] == key            # untouched


def test_two_changes_landing_on_one_key_only_the_first_applies(db):
    (a, key), (b, _) = [(i, k) for i, k, d in _rows() if d["case_number"] == PLACE][:2]
    out = wa.rekey_rows_by_id({a: {"_expect_key": key, "case_number": "2025CP1000555"},
                               b: {"_expect_key": key, "case_number": "2025CP1000555"}}, {},
                              docs_dir=db)
    assert out["applied"] == 1 and out["collision_ids"] == [b]


def test_stale_unknown_and_unchanged_are_counted_not_applied(db):
    a, key = next((i, k) for i, k, d in _rows() if d["case_number"] == PLACE)
    out = wa.rekey_rows_by_id(
        {a: {"_expect_key": "case:SC:charleston:somethingelse", "case_number": "2025CP1000444"},
         999999: {"_expect_key": key, "case_number": "2025CP1000445"}}, {}, docs_dir=db)
    assert (out["stale"], out["not_found"], out["applied"]) == (1, 1, 0)
    out = wa.rekey_rows_by_id({a: {"_expect_key": key, "case_number": PLACE}}, {}, docs_dir=db)
    assert out["unchanged"] == 1 and out["applied"] == 0


def test_only_identity_fields_and_raw_are_accepted(db):
    a, key = next((i, k) for i, k, d in _rows() if d["case_number"] == PLACE)
    with pytest.raises(ValueError):
        wa.rekey_rows_by_id({a: {"_expect_key": key, "living_sqft": 9}}, {}, docs_dir=db)
    with pytest.raises(ValueError):
        wa.rekey_rows_by_id({a: {"_expect_key": key, "raw": {"x": 1}}}, {}, docs_dir=db)
    with pytest.raises(ValueError):
        wa.rekey_rows_by_id({a: {"case_number": "2025CP1000446"}}, {}, docs_dir=db)


def test_refuses_a_board_that_is_not_in_the_database(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    with pytest.raises(board_db.IdsNotRouted):
        wa.rekey_rows_by_id({1: {"_expect_key": "k", "case_number": "x"}}, {},
                            docs_dir=tmp_path / "docs")


def test_a_link_only_change_is_written_only_when_asked_for(db):
    """Most rows of a shared-page source key on a parcel or address: giving them a record
    id changes source_url and nothing else. Off by default (counted unchanged); written and
    counted with allow_same_key=True."""
    from foreclosure_scraper.models import record_url
    with board_db.closing(board_db.connect()) as c:
        lid, key, doc = c.execute("SELECT id, dedupe_key, doc FROM listings ORDER BY id LIMIT 1").fetchone()
    new_url = record_url(json.loads(doc)["source_url"], "REC-1")
    assert new_url.endswith("#rec=REC-1") and new_url.split("#")[0] == json.loads(doc)["source_url"]
    ch = {lid: {"_expect_key": key, "source_url": new_url}}
    out = wa.rekey_rows_by_id(ch, {}, docs_dir=db)
    assert (out["applied"], out["unchanged"]) == (0, 1)
    assert {i: d for i, k, d in _rows()}[lid]["source_url"] != new_url
    out = wa.rekey_rows_by_id(ch, {}, docs_dir=db, allow_same_key=True)
    assert (out["applied"], out["applied_same_key"], out["unchanged"]) == (1, 1, 0) and out["written"]
    after = {i: (k, d) for i, k, d in _rows()}[lid]
    assert after[0] == key and after[1]["source_url"] == new_url
    again = wa.rekey_rows_by_id(ch, {}, docs_dir=db, allow_same_key=True)
    assert again["applied"] == 0 and again["unchanged"] == 1          # nothing left to change
