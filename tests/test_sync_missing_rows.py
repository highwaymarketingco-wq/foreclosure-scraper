"""scripts/sync_missing_rows.py: rows one machine's board has and another lacks, carried by
identity (never by row id), append only, with a dry run and an undo file."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

REPO = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("sync_missing_rows",
                                                  REPO / "scripts" / "sync_missing_rows.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = _tool()


def _rec(i: int, **kw) -> dict:
    base = dict(source="src.a", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
                parcel_id=f"{1000 + i}", street_address=f"{i + 1} Main St", zip_code="28052",
                raw={"note": i, "fema_disaster": {"NC": {"n": 4827}}})
    base.update(kw)
    return wa._to_dict(Listing(**base))


def _board(path: Path, recs: list[dict]):
    conn = board_db.connect(path)
    with board_db.closing(conn):
        shared = board_db._Shared(conn)
        with board_db.write_txn(conn):
            for r in recs:
                board_db._insert(conn, json.loads(json.dumps(r, default=str)), shared)


def _all(path: Path) -> list[tuple]:
    conn = board_db.connect(path)
    with board_db.closing(conn):
        return conn.execute("SELECT id, dedupe_key, doc, shared_refs FROM listings ORDER BY id").fetchall()


def _carry(tmp_path, monkeypatch, source_recs, target_recs):
    """keys on target -> export on source -> returns (rows file, target db path, export stats)."""
    src, tgt = tmp_path / "src.db", tmp_path / "tgt.db"
    _board(src, source_recs)
    _board(tgt, target_recs)
    keys, rows = tmp_path / "k.jsonl.gz", tmp_path / "rows.jsonl.gz"
    c = board_db.connect(tgt)
    with board_db.closing(c):
        T.dump_keys(c, keys)
    c = board_db.connect(src)
    with board_db.closing(c):
        stats = T.export_missing(c, T.read_keys(keys), rows)
    monkeypatch.setenv(board_db.ENV, str(tgt))
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    return rows, tgt, stats


def test_missing_rows_are_appended_whole_and_existing_rows_are_untouched(tmp_path, monkeypatch):
    # the target holds rows 0-1 plus a row of its own, so ids differ between the machines
    own = _rec(50)
    src_recs = [_rec(i) for i in range(5)]
    rows, tgt, stats = _carry(tmp_path, monkeypatch, src_recs, [own, src_recs[0], src_recs[1]])
    assert stats["missing_on_target_rows"] == 3 and stats["only_on_target_rows"] == 1
    before = _all(tgt)
    meta, cand = T.read_rows(rows)
    out = T.apply_rows(cand, tmp_path / "undo.json", set(meta["hold_sources"]), apply=True)
    assert out["appended"] == 3 and out["rows_after"] == 6
    after = _all(tgt)
    assert after[:3] == before                                   # nothing existing changed
    undo = json.loads((tmp_path / "undo.json").read_text())["appended"]
    assert [u["id"] for u in undo] == [r[0] for r in after[3:]]
    assert {u["source_id"] for u in undo} == {3, 4, 5}           # the source's ids, not ours
    # each appended row is the source's record, shared blocks included
    conn = board_db.connect(tgt)
    with board_db.closing(conn):
        sh = board_db._Shared(conn)
        got = [sh.inflate(json.loads(d), r) for _, _, d, r in after[3:]]
    want = [json.loads(json.dumps(src_recs[i], default=str)) for i in (2, 3, 4)]
    assert got == want
    # a second run finds nothing left to do
    again = T.apply_rows(cand, tmp_path / "undo2.json", set(), apply=True)
    assert again["appended"] == 0 and again["not_appended"] == {"already_here_by_key": 3}


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    rows, tgt, _ = _carry(tmp_path, monkeypatch, [_rec(i) for i in range(3)], [_rec(0)])
    before = _all(tgt)
    _, cand = T.read_rows(rows)
    out = T.apply_rows(cand, tmp_path / "undo.json", set(), apply=False)
    assert out["to_append"] == 2 and out["written"] is False
    assert _all(tgt) == before and not (tmp_path / "undo.json").exists()


def test_an_existing_undo_file_is_never_overwritten(tmp_path, monkeypatch):
    rows, tgt, _ = _carry(tmp_path, monkeypatch, [_rec(0), _rec(1)], [_rec(0)])
    undo = tmp_path / "undo.json"
    undo.write_text("earlier undo")
    _, cand = T.read_rows(rows)
    with pytest.raises(FileExistsError):
        T.apply_rows(cand, undo, set(), apply=True)
    assert undo.read_text() == "earlier undo" and len(_all(tgt)) == 1


def test_a_row_already_here_under_another_key_is_held_by_its_signature(tmp_path, monkeypatch):
    # same street address, another parcel number: the keys differ, the address signature matches
    here = _rec(7, parcel_id="9999")
    rows, tgt, stats = _carry(tmp_path, monkeypatch, [_rec(7)], [here])
    _, cand = T.read_rows(rows)
    assert len(cand) == 1
    out = T.apply_rows(cand, tmp_path / "undo.json", set(), apply=True)
    assert out["appended"] == 0
    assert out["not_appended"] == {"held_signature_matches_a_row_here": 1}
    assert len(_all(tgt)) == 1


def test_a_source_the_target_keys_differently_is_held_whole(tmp_path, monkeypatch):
    # src.b: the source has rows the target lacks AND the target has rows the source lacks
    r0 = _rec(0)
    s = [r0] + [_rec(i, source="src.b") for i in (1, 2, 3, 4)]
    t = [r0] + [_rec(i, source="src.b") for i in (30, 31, 32)]
    rows, tgt, stats = _carry(tmp_path, monkeypatch, s, t)
    assert stats["hold_sources"] == ["src.b"]
    meta, cand = T.read_rows(rows)
    out = T.apply_rows(cand, tmp_path / "undo.json", set(meta["hold_sources"]), apply=True)
    assert out["appended"] == 0 and out["not_appended"] == {"held_source": 4}
    assert not (tmp_path / "undo.json").exists()                 # nothing appended, no undo file


def test_a_few_rows_the_target_added_itself_do_not_hold_a_source(tmp_path, monkeypatch):
    r0 = _rec(0)
    s = [r0, _rec(1), _rec(2)]
    rows, tgt, stats = _carry(tmp_path, monkeypatch, s, [r0, _rec(40)])
    assert stats["hold_sources"] == [] and stats["only_on_target_rows"] == 1


def test_a_failed_apply_leaves_no_undo_file_and_no_rows_and_can_be_run_again(tmp_path, monkeypatch):
    rows, tgt, _ = _carry(tmp_path, monkeypatch, [_rec(i) for i in range(3)], [_rec(9)])
    before = _all(tgt)
    _, cand = T.read_rows(rows)
    real = board_db._bump

    def boom(conn):
        # the undo file is on disk before the commit
        assert len(json.loads((tmp_path / "undo.json").read_text())["appended"]) == 3
        raise RuntimeError("disk full")
    monkeypatch.setattr(board_db, "_bump", boom)
    with pytest.raises(RuntimeError):
        T.apply_rows(cand, tmp_path / "undo.json", set(), apply=True)
    assert _all(tgt) == before and not (tmp_path / "undo.json").exists()
    monkeypatch.setattr(board_db, "_bump", real)
    out = T.apply_rows(cand, tmp_path / "undo.json", set(), apply=True)   # same list, in process
    assert out["appended"] == 3
    conn = board_db.connect(tgt)
    with board_db.closing(conn):
        sh = board_db._Shared(conn)
        got = [sh.inflate(json.loads(d), r) for _, _, d, r in _all(tgt)[1:]]
        assert all(g["raw"]["fema_disaster"] == {"NC": {"n": 4827}} for g in got)
        assert board_db._seq(conn) >= 1                          # readers are told the board changed


def test_a_row_with_no_key_or_no_signature_is_held(tmp_path, monkeypatch):
    rows, tgt, _ = _carry(tmp_path, monkeypatch, [_rec(0), _rec(1)], [_rec(0)])
    _, cand = T.read_rows(rows)
    keyless = [dict(cand[0], key=None)]
    out = T.apply_rows(keyless, tmp_path / "u1.json", set(), apply=True)
    assert out["appended"] == 0 and out["not_appended"] == {"held_key_differs_here": 1}
    monkeypatch.setattr(board_db, "_row_sig_hashes", lambda rec: set())
    out = T.apply_rows(cand, tmp_path / "u2.json", set(), apply=True)
    assert out["appended"] == 0 and out["not_appended"] == {"held_no_signature": 1}


def test_a_key_on_both_boards_with_more_rows_on_the_source_is_reported_not_carried(tmp_path, monkeypatch):
    twin = _rec(3)
    rows, tgt, stats = _carry(tmp_path, monkeypatch, [twin, dict(twin), _rec(4)], [twin])
    assert stats["uneven_keys"] == 1 and stats["uneven_extra_source_rows"] == 1
    _, cand = T.read_rows(rows)
    assert [c["source_id"] for c in cand] == [3]                 # only the row whose key is absent


def test_a_record_this_machine_would_key_differently_is_held(tmp_path, monkeypatch):
    rows, tgt, _ = _carry(tmp_path, monkeypatch, [_rec(0), _rec(1)], [_rec(0)])
    _, cand = T.read_rows(rows)
    cand[0]["key"] = "parcel:something-else|NC:gaston"
    out = T.apply_rows(cand, tmp_path / "undo.json", set(), apply=True)
    assert out["appended"] == 0 and out["not_appended"] == {"held_key_differs_here": 1}


def test_a_file_of_another_format_is_refused(tmp_path):
    import gzip
    p = tmp_path / "x.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write(json.dumps({"id": 1}) + "\n")
    with pytest.raises(ValueError):
        T.read_rows(p)
