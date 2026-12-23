"""board_db: the board in SQLite, routed in place of the file board for one bound docs/ dir.

The contract is parity: every routed call must leave the board in the same state, and return
the same stats, as the file implementation it replaces. Most tests here build two identical
boards (one on files, one imported into a database), run the same call against both, and
compare the full row streams.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, board_stream
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

FEMA = {"NC": {"declaration": {"disaster_number": 4827, "declaration_title": "TROPICAL STORM HELENE",
                               "programs": {"ih": True, "pa": True}}}}


def _lead(i: int, **kw) -> Listing:
    base = dict(source=f"src.{i % 2}", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
                parcel_id=None, street_address=f"{i + 1} Main St", zip_code="28052",
                raw={"grade": {"overall": "B"}, "comps": [{"addr": f"{i + 1} Elm St"}],
                     "vision": {"parsed": True}, "fema_disaster": FEMA})
    base.update(kw)
    return Listing(**base)


def _rows(docs: Path) -> list[dict]:
    return list(wa._iter_board_records(docs, files_only=True))


@pytest.fixture
def boards(tmp_path, monkeypatch):
    """(file_docs, db_docs): the same 6-row board twice; db_docs is imported and routed."""
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    file_docs = tmp_path / "files" / "docs"
    file_docs.mkdir(parents=True)
    leads = [_lead(i) for i in range(5)] + [_lead(9, parcel_id="3555-12-3456")]
    wa.write_artifact(leads, {"notes": "seed"}, docs_dir=file_docs)
    db_docs = tmp_path / "db" / "docs"
    shutil.copytree(file_docs, db_docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(db_docs, db)
    assert board_db.routes(db_docs) and not board_db.routes(file_docs)
    yield file_docs, db_docs
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()


def _key(li: Listing) -> str:
    return li.dedupe_key()


# --- import / read ---------------------------------------------------------------------------

def test_import_round_trips_every_row_exactly(boards):
    file_docs, db_docs = boards
    assert list(board_db.iter_records()) == _rows(file_docs)


def test_shared_fema_blob_is_stored_once_and_reattached(boards):
    _, db_docs = boards
    with board_db.closing(board_db.connect()) as c:
        assert c.execute("SELECT count(*) FROM shared_blobs").fetchone()[0] == 1
        doc = c.execute("SELECT doc FROM listings LIMIT 1").fetchone()[0]
    assert "fema_disaster" not in json.loads(doc)["raw"]
    assert all(r["raw"]["fema_disaster"] == FEMA for r in board_db.iter_records())


def test_routed_reads_come_from_the_database(boards):
    file_docs, db_docs = boards
    assert [r["source_url"] for r in wa.read_board_records(db_docs)] == \
        [r["source_url"] for r in _rows(file_docs)]
    assert len(wa.load_board(db_docs)) == 6


def test_board_stream_strips_lazy_detail_unless_asked(boards):
    file_docs, db_docs = boards
    slim = list(board_stream.iter_board_rows(db_docs / "listings.json.gz"))
    assert slim == list(board_stream.iter_board_rows(file_docs / "listings.json.gz"))
    assert all("comps" not in r["raw"] for r in slim)
    with_comps = list(board_stream.iter_board_rows_with_detail(db_docs / "listings.json.gz",
                                                               keys=("comps",)))
    assert all("comps" in r["raw"] and "vision" not in r["raw"] for r in with_comps)


def test_unbound_docs_dir_is_never_routed(boards, tmp_path):
    other = tmp_path / "scratch" / "docs"
    other.mkdir(parents=True)
    assert not board_db.routes(other)


# --- patch parity ----------------------------------------------------------------------------

def _both_patch(boards, patches):
    file_docs, db_docs = boards
    f = wa.patch_existing_rows(patches, {"notes": "p"}, docs_dir=file_docs)
    d = wa.patch_existing_rows(patches, {"notes": "p"}, docs_dir=db_docs)
    return f, d


def test_patch_matches_file_board_exactly(boards):
    file_docs, _ = boards
    patches = {_key(_lead(1)): {"parcel_id": "3555-00-1111", "raw": {"gis_fill": {"ok": 1}}},
               _key(_lead(3)): {"living_sqft": 1450},
               "addr:nowhere|00000": {"living_sqft": 1}}
    f, d = _both_patch(boards, patches)
    assert f == d
    assert d["applied"] == 2 and d["not_found"] == 1
    assert list(board_db.iter_records()) == _rows(file_docs)


def test_patch_merges_raw_and_keeps_detail(boards):
    _both_patch(boards, {_key(_lead(2)): {"raw": {"grade": {"overall": "A"}}}})
    row = next(r for r in board_db.iter_records() if r["source_url"].endswith("/u2"))
    assert row["raw"]["grade"] == {"overall": "A"}
    assert row["raw"]["comps"] == [{"addr": "3 Elm St"}] and row["raw"]["vision"]


_SHARED_KEY_CASES = {
    # Guilford 2026-11-06: identity-less rows sharing a portal-root URL share one url: key.
    "url_shared": (dict(street_address=None, source_url="https://bcpwa.ncptscloud.com/"),
                   "url:https://bcpwa.ncptscloud.com/", True),
    # Greenville 2026-12-15: a bare highway name, no zip, shared by distinct properties.
    "addr_county_wide": (dict(street_address="12 Hwy 276", zip_code=None, state="SC",
                              county="Greenville"), "addr:12 hwy 276|SC:greenville", True),
    # Zip-qualified addr: shared by two rows is the same property: patch both, flag duplicate.
    "addr_with_zip": (dict(street_address="7 Shared St"), "addr:7 shared st|28052", False),
    # Orangeburg: a digits-only instrument number reused across unrelated liens.
    "case_digits_only": (dict(street_address=None, zip_code=None, state="SC",
                              county="Orangeburg", case_number="2025000021"),
                         "case:SC:orangeburg:2025000021", True),
    # A case number with letters is a real docket: patch both, flag duplicate.
    "case_with_letters": (dict(street_address=None, zip_code=None, state="SC",
                               county="Orangeburg", case_number="2025CP3800021"),
                          None, False),
}


@pytest.mark.parametrize("case", sorted(_SHARED_KEY_CASES))
def test_key_shared_by_two_rows_is_handled_exactly_like_files(case, tmp_path, monkeypatch):
    """Same weak-identity refusals as patch_existing_rows() on files (_is_weak_identity_key),
    and the same patch-all-and-flag for strong keys that two rows share."""
    fields, want_key, refused = _SHARED_KEY_CASES[case]
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    seed = [_lead(0, **fields), _lead(1, **fields)]
    file_docs, db_docs = tmp_path / "f" / "docs", tmp_path / "d" / "docs"
    file_docs.mkdir(parents=True)
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=file_docs)
    shutil.copytree(file_docs, db_docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(db_docs)
    k = _key(seed[0])
    assert k == _key(seed[1]) and (want_key is None or k == want_key)
    f, d = _both_patch((file_docs, db_docs), {k: {"living_sqft": 9}})
    assert f == d
    if refused:
        assert d["unsafe_identity_skipped"] == [k] and d["applied"] == 0
    else:
        assert d["unsafe_identity_skipped"] == [] and d["applied"] == 2
        assert d["duplicate_key_matches"] == 1
    assert list(board_db.iter_records()) == _rows(file_docs)
    board_db._BOUND_CACHE.clear()


def test_patch_that_sets_a_parcel_rekeys_the_row(boards):
    _, db_docs = boards
    _both_patch(boards, {_key(_lead(4)): {"parcel_id": "3555-77-0004"}})
    new_key = _key(_lead(4, parcel_id="3555-77-0004"))
    d = wa.patch_existing_rows({new_key: {"living_sqft": 2000}}, {}, docs_dir=db_docs)
    assert d["applied"] == 1
    # and append dedupe sees the new parcel signature
    a = wa.append_new_rows([_lead(77, parcel_id="3555-77-0004", street_address=None)],
                           {}, docs_dir=db_docs)
    assert a["added"] == 0 and a["already_on_board"] == 1
    # the same parcel under ANOTHER house number is another property (dedupe.overlap_conflict)
    b = wa.append_new_rows([_lead(78, parcel_id="3555-77-0004", street_address="901 Other Rd")],
                           {}, docs_dir=db_docs)
    assert b["added"] == 1 and b["released_by_house_number"] == 1


def test_empty_patches_is_a_no_op(boards):
    f, d = _both_patch(boards, {})
    assert f == d and d["written"] is False


# --- append parity ---------------------------------------------------------------------------

def test_append_matches_file_board_exactly(boards):
    file_docs, db_docs = boards
    cands = [_lead(1), _lead(50), _lead(51, parcel_id="3555-12-3456", street_address="x"),
             _lead(52, street_address="99 Pine Ave", zip_code="28054")]
    f = wa.append_new_rows(cands, {"notes": "a"}, docs_dir=file_docs)
    d = wa.append_new_rows(cands, {"notes": "a"}, docs_dir=db_docs)
    # the db route has two extra keys the file route doesn't (skipped_dead_on_arrival[_by_
    # source], DPA audit 2026-12-22) -- every key the file route DOES have must still match.
    assert {k: d[k] for k in f} == f
    assert d["skipped_dead_on_arrival"] == 0
    assert d["added"] == 2 and d["already_on_board"] == 2
    assert list(board_db.iter_records()) == _rows(file_docs)


def test_append_with_a_custom_signature_function_matches_files(boards):
    """append_new_rows(sig_fn=..., sig_fields=...) (ingest_new_county_sources.py): the
    database checks the caller's own signatures, not its stored default index."""
    file_docs, db_docs = boards

    def street_only(li):  # deliberately narrower than _append_row_sigs: street address only
        return {("street", (li.street_address or "").lower())} if li.street_address else set()

    new = [_lead(2, parcel_id="9999-00-0002", source_url="https://example.test/other"),
           _lead(40, street_address="40 Fresh Ln")]
    kw = dict(sig_fn=street_only, sig_fields=("street_address",))
    f = wa.append_new_rows(new, {"notes": "a"}, docs_dir=file_docs, **kw)
    d = wa.append_new_rows(new, {"notes": "a"}, docs_dir=db_docs, **kw)
    assert {k: f[k] for k in d} == d
    assert d["added"] == 1 and d["already_on_board"] == 1
    assert list(board_db.iter_records()) == _rows(file_docs)


def test_append_nothing_new_writes_nothing(boards):
    _, db_docs = boards
    before = board_db.count()
    d = wa.append_new_rows([_lead(0)], {}, docs_dir=db_docs)
    assert d["written"] is False and board_db.count() == before


def test_append_skips_a_brand_new_row_that_arrives_already_dead(boards):
    """DPA audit 2026-12-22: a candidate matching NO existing row, but whose OWN
    auction_status already reads as terminal, was never a lead to begin with (zacchaeus.py /
    buncombe_tax.py / nc_ecourts_lis_pendens.py all used to just drop such a row at parse
    time; the general fix belongs here, once, for every caller). It is counted, not inserted,
    and not confused with `already_on_board` (a real existing-row match)."""
    _, db_docs = boards
    before = board_db.count()
    dead = _lead(60, parcel_id="9999-DEAD-0060", auction_status="redeemed")
    live = _lead(61, parcel_id="9999-LIVE-0061", auction_status="Upset Bidding in Progress")
    d = wa.append_new_rows([dead, live], {"notes": "a"}, docs_dir=db_docs)
    assert d["added"] == 1 and d["already_on_board"] == 0
    assert d["skipped_dead_on_arrival"] == 1
    assert d["skipped_dead_on_arrival_by_source"] == {dead.source: 1}
    assert board_db.count() == before + 1
    kept = [r for r in board_db.iter_records() if r.get("parcel_id") == "9999-DEAD-0060"]
    assert kept == []


# --- publish ---------------------------------------------------------------------------------

def test_export_writes_files_that_match_the_database_and_verify(boards):
    _, db_docs = boards
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 1234}}, {}, docs_dir=db_docs)
    wa.append_new_rows([_lead(60)], {}, docs_dir=db_docs)
    before = _rows(db_docs)
    assert len(before) == 6  # the files have not moved yet
    board_db.export_to_docs(db_docs)
    after = _rows(db_docs)
    assert after == list(board_db.iter_records())
    assert len(after) == 7
    assert wa.verify_manifest(db_docs)["ok"]


# --- full rewrite (write_artifact) -----------------------------------------------------------

def test_write_artifact_on_routed_docs_resyncs_the_database(boards):
    _, db_docs = boards
    leads = wa.load_board(db_docs)
    leads[0].living_sqft = 3333
    wa.write_artifact(leads, {"notes": "full"}, docs_dir=db_docs)
    assert next(board_db.iter_records())["living_sqft"] == 3333
    assert list(board_db.iter_records()) == _rows(db_docs)


def test_write_artifact_refuses_when_the_database_changed_since_load(boards):
    _, db_docs = boards
    leads = wa.load_board(db_docs)
    # another process patches after our load
    board_db._SEEN_SEQ[str(board_db.db_path())] -= 1
    with pytest.raises(board_db.BoardDbChangedSinceLoad):
        wa.write_artifact(leads, {"notes": "stale"}, docs_dir=db_docs)


def test_own_patch_after_load_does_not_block_own_rewrite(boards):
    _, db_docs = boards
    leads = wa.load_board(db_docs)
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 1}}, {}, docs_dir=db_docs)
    wa.write_artifact(leads, {"notes": "ok"}, docs_dir=db_docs)


def test_unrouted_writers_refuse_instead_of_diverging(boards):
    _, db_docs = boards
    with pytest.raises(board_db.NotRoutedYet):
        wa.delete_rows(["deadbeef"], {}, docs_dir=db_docs)
    with pytest.raises(board_db.NotRoutedYet):
        wa.merge_duplicate_rows([["a", "b"]], {}, docs_dir=db_docs)
    # direct listings.json writers re-cut the parts through reseal_board(); the next export
    # would erase their edits, so it refuses too
    with pytest.raises(board_db.NotRoutedYet):
        wa.reseal_board(db_docs, resplit=True)


def test_export_works_on_a_parts_only_docs_dir(boards):
    # A fresh clone has only the gzipped parts: no plain listings.json / listings_detail.json.
    # Backing up after the new parts are written fails there; export backs up first.
    _, db_docs = boards
    for name in ("listings.json", "listings_detail.json"):
        (db_docs / name).unlink(missing_ok=True)
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 777}}, {}, docs_dir=db_docs)
    board_db.export_to_docs(db_docs)
    assert _rows(db_docs) == list(board_db.iter_records())


def test_export_is_a_consistent_snapshot_while_others_write(boards):
    _, db_docs = boards
    seen = []
    real = wa.write_board_stream

    def spy(docs, rows, summary, **kw):
        it = iter(rows)
        first = next(it)
        wa.append_new_rows([_lead(90)], {}, docs_dir=db_docs)  # lands mid-export
        seen.append(kw["count"])
        return real(docs, iter([first, *it]), summary, **kw)

    wa.write_board_stream = spy
    try:
        board_db.export_to_docs(db_docs)
    finally:
        wa.write_board_stream = real
    assert len(_rows(db_docs)) == seen[0] == 6 and board_db.count() == 7


# --- cross-machine replay (scripts/sync_vm_patch_exports.py) --------------------------------

def _load_sync_script():
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "scripts" / "sync_vm_patch_exports.py"
    spec = importlib.util.spec_from_file_location("sync_vm_patch_exports", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_vm_patch_export_replays_into_the_database(boards, tmp_path, monkeypatch):
    """The VM side patches its own file board with PATCH_EXPORT_DIR set; the board machine
    replays that export file with the existing sync script. With BOARD_DB on, the replay goes
    to the database (seconds) instead of a full board rewrite, and lands the same rows."""
    file_docs, db_docs = boards
    export_dir = tmp_path / "patch_export"
    patches = {_key(_lead(2)): {"living_sqft": 1800, "raw": {"gis_fill": {"src": "vm"}}},
               _key(_lead(4)): {"parcel_id": "3555-00-4444"}}
    monkeypatch.setenv("PATCH_EXPORT_DIR", str(export_dir))
    vm = wa.patch_existing_rows(patches, {"notes": "vm"}, docs_dir=file_docs)
    monkeypatch.delenv("PATCH_EXPORT_DIR")
    [exported] = list(export_dir.glob("*.json"))
    payload = json.loads(exported.read_text())

    sync = _load_sync_script()
    stats = sync.apply_export(payload, db_docs, exported.name)
    assert stats["applied"] == vm["applied"] == 2 and stats["written"]
    assert list(board_db.iter_records()) == _rows(file_docs)


def _load_cli():
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "scripts" / "board_db.py"
    spec = importlib.util.spec_from_file_location("board_db_cli", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_setup_imports_and_proves_every_row(boards, tmp_path, monkeypatch, capsys):
    file_docs, _ = boards
    db = tmp_path / "fresh.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db._BOUND_CACHE.clear()
    cli = _load_cli()
    assert cli.main(["setup", "--docs", str(file_docs)]) == 0
    out = capsys.readouterr().out
    assert "all 6 rows match" in out and f"export {board_db.ENV}={db}" in out
    assert board_db.routes(file_docs)
    with pytest.raises(SystemExit, match="already holds 6 rows"):
        cli.main(["setup", "--docs", str(file_docs)])


# --- writes that bypass the save functions --------------------------------------------------

def test_direct_board_file_writes_refuse_on_routed_docs(boards):
    """Scripts that call write_parts()/write_manifest() themselves (backfill_lincoln_pin_parcel_id
    and others) would be erased by the next export, so they refuse; unrouted dirs are untouched."""
    from foreclosure_scraper import board_parts as bp
    file_docs, db_docs = boards
    with pytest.raises(board_db.NotRoutedYet, match="write_parts"):
        bp.write_parts(db_docs, [b"{}"])
    with pytest.raises(board_db.NotRoutedYet, match="write_manifest"):
        wa.write_manifest(db_docs)
    wa.write_manifest(file_docs)  # not routed: fine


def test_export_refuses_to_erase_a_write_made_without_board_db(boards, monkeypatch):
    """A job on the database machine that forgot BOARD_DB rewrites the files directly. The
    export notices (manifest fingerprint) instead of silently overwriting that work."""
    _, db_docs = boards
    board_db.export_to_docs(db_docs)
    board_db.export_to_docs(db_docs)  # its own previous export is not "outside"
    db = board_db.db_path()
    monkeypatch.delenv(board_db.ENV)
    board_db._BOUND_CACHE.clear()
    wa.patch_existing_rows({_key(_lead(0)): {"living_sqft": 777}}, {}, docs_dir=db_docs)
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db._BOUND_CACHE.clear()
    with pytest.raises(board_db.BoardFilesChangedOutsideDb):
        board_db.export_to_docs(db_docs)
    board_db.export_to_docs(db_docs, force=True)
    assert not any(r.get("living_sqft") == 777 for r in _rows(db_docs))


# --- keeping docs/ (and whatever serves it) from going silently stale -----------------------

def test_files_lag_tracks_writes_the_files_do_not_have_yet(boards):
    _, db_docs = boards
    assert board_db.files_lag()["unexported_writes"] == 0          # just imported
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 1}}, {}, docs_dir=db_docs)
    wa.patch_existing_rows({_key(_lead(2)): {"living_sqft": 2}}, {}, docs_dir=db_docs)
    assert board_db.files_lag()["unexported_writes"] == 2
    board_db.export_to_docs(db_docs)
    lag = board_db.files_lag()
    assert lag["unexported_writes"] == 0 and lag["files_at"] is not None


def test_a_write_landing_mid_export_still_counts_as_unexported(boards):
    _, db_docs = boards
    real = wa.write_board_stream

    def spy(docs, rows, summary, **kw):
        it = iter(rows)
        first = next(it)
        wa.patch_existing_rows({_key(_lead(3)): {"living_sqft": 3}}, {}, docs_dir=db_docs)
        return real(docs, iter([first, *it]), summary, **kw)

    wa.write_board_stream = spy
    try:
        board_db.export_to_docs(db_docs)
    finally:
        wa.write_board_stream = real
    assert board_db.files_lag()["unexported_writes"] == 1   # not in the files yet: next export


def test_export_if_stale_skips_when_current_or_recent(boards, capsys):
    _, db_docs = boards
    cli = _load_cli()
    assert cli.main(["export", "--docs", str(db_docs), "--if-stale", "0"]) == 0
    assert "files already current" in capsys.readouterr().out
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 7}}, {}, docs_dir=db_docs)
    assert cli.main(["export", "--docs", str(db_docs), "--if-stale", "60"]) == 0
    assert "waiting for 60 min" in capsys.readouterr().out    # imported moments ago
    assert board_db.files_lag()["unexported_writes"] == 1
    assert cli.main(["export", "--docs", str(db_docs), "--if-stale", "0"]) == 0
    assert board_db.files_lag()["unexported_writes"] == 0
    row = next(r for r in _rows(db_docs) if r["source_url"].endswith("/u1"))
    assert row["living_sqft"] == 7


def test_status_alerts_once_the_files_have_been_behind_too_long(boards, capsys):
    _, db_docs = boards
    cli = _load_cli()
    assert cli.main(["status", "--alert-after", "30"]) == 0          # current: no alert
    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 7}}, {}, docs_dir=db_docs)
    assert cli.main(["status", "--alert-after", "30"]) == 0          # behind, but only just
    with board_db.closing(board_db.connect()) as c, board_db.write_txn(c):
        board_db.set_meta(c, "files_at", __import__("time").time() - 3 * 3600)
    capsys.readouterr()
    assert cli.main(["status", "--alert-after", "30"]) == 1
    err = capsys.readouterr().err
    assert "ALERT" in err and "1 database write(s) behind" in err


def _last_json(out: str) -> dict:
    """status prints pretty JSON (indent=2) after any structlog lines from the call itself;
    take from the last top-level '{' line to end, where the JSON print always lands."""
    lines = out.splitlines()
    start = max(i for i, l in enumerate(lines) if l == "{")
    return json.loads("\n".join(lines[start:]))


def test_status_reports_wal_bytes(boards, capsys):
    """2026-12-22: the WAL grew silently between weekly checkpoints until someone happened
    to look. status must surface its size so a fleet check can see it on its own."""
    _, db_docs = boards
    cli = _load_cli()
    capsys.readouterr()  # drain the fixture's own setup/import log lines first
    assert cli.main(["status"]) == 0
    out = _last_json(capsys.readouterr().out)
    assert out["wal_bytes"] == 0          # nothing written since import's own checkpoint

    wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 9}}, {}, docs_dir=db_docs)
    assert cli.main(["status"]) == 0
    out = _last_json(capsys.readouterr().out)
    wal_path = board_db.db_path().with_name(board_db.db_path().name + "-wal")
    assert out["wal_bytes"] == (wal_path.stat().st_size if wal_path.exists() else 0)


# --- board_lock() shared/exclusive split on a routed docs/ (2026-12-21) ----------------------
# Once routed, patch_existing_rows()/append_new_rows() are each one short SQLite transaction
# and don't need the external lock at all for correctness -- but write_artifact()'s full
# rewrite (load_board() -> mutate -> write_artifact()) still does, because it is a read-then-
# replace over a span, not one transaction. So board_lock() on a routed docs/ is not a pass-
# through: ordinary calls (exclusive=False, the default) take a fast SHARED hold; exclusive=True
# (full_rewrite/setup/import callers) takes a real EXCLUSIVE hold that blocks new SHARED
# registrations and drains the live ones before proceeding.

def test_two_shared_board_locks_land_without_the_real_mutex(boards):
    _, db_docs = boards
    root = db_docs.parent
    with wa.board_lock(root, owner="a"), wa.board_lock(root, owner="b"):
        # neither ordinary (shared) acquisition touched the real mkdir mutex
        assert not wa.board_lock_dir(root).is_dir()
        wa.patch_existing_rows({_key(_lead(1)): {"living_sqft": 111}}, {}, docs_dir=db_docs)
        wa.patch_existing_rows({_key(_lead(2)): {"living_sqft": 222}}, {}, docs_dir=db_docs)
    rows = {r["source_url"]: r for r in board_db.iter_records()}
    assert rows[_lead(1).source_url]["living_sqft"] == 111
    assert rows[_lead(2).source_url]["living_sqft"] == 222


@contextmanager
def _as_unrelated_process():
    """Simulate a real second OS process for the span of a `with` block: a real one would
    never see this process's inherited-lock env vars, so hide them for this attempt rather
    than let the "ancestor already holds it" fast path (meant for a legitimate child of an
    EXCLUSIVE holder) swallow an unrelated writer. Saves/restores by hand, inside the test's
    own scope, rather than via monkeypatch: monkeypatch's fixture-teardown restore would run
    AFTER the outer board_lock() has already done its own legitimate restore-on-exit, and
    "restoring" a value captured mid-hold would leak a stale env var into later tests."""
    saved = {k: os.environ.pop(k, None) for k in (wa.BOARD_LOCK_ENV, wa.BOARD_LOCK_TOKEN_ENV)}
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_shared_patch_waits_behind_a_live_exclusive_and_is_not_lost(boards):
    _, db_docs = boards
    root = db_docs.parent
    with wa.board_lock(root, owner="full_rescrape", exclusive=True):
        with _as_unrelated_process(), pytest.raises(wa.BoardLockBusy):
            with wa.board_lock(root, owner="patcher", wait=0.0):
                pass   # a live exclusive must refuse a new shared registration outright
    # once the exclusive releases, the same patch attempt succeeds and is not lost
    with wa.board_lock(root, owner="patcher", wait=0.0):
        wa.patch_existing_rows({_key(_lead(3)): {"living_sqft": 333}}, {}, docs_dir=db_docs)
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(3).source_url)
    assert row["living_sqft"] == 333


def test_exclusive_drains_a_live_shared_holder_before_proceeding(boards):
    _, db_docs = boards
    root = db_docs.parent
    shared_released_at = []
    exclusive_acquired_at = []
    shared_entered = threading.Event()
    release_shared = threading.Event()

    def hold_shared():
        with wa.board_lock(root, owner="patcher"):
            shared_entered.set()
            release_shared.wait(timeout=5)
            shared_released_at.append(time.monotonic())

    t = threading.Thread(target=hold_shared)
    t.start()
    assert shared_entered.wait(timeout=5)
    exclusive_done = threading.Event()

    def take_exclusive():
        with wa.board_lock(root, owner="full_rescrape", wait=5.0, exclusive=True):
            exclusive_acquired_at.append(time.monotonic())
        exclusive_done.set()

    t2 = threading.Thread(target=take_exclusive)
    t2.start()
    time.sleep(0.3)
    assert not exclusive_done.is_set(), "exclusive must not proceed while a shared holder is live"
    release_shared.set()
    t.join(timeout=5)
    assert exclusive_done.wait(timeout=5)
    t2.join(timeout=5)
    assert exclusive_acquired_at[0] >= shared_released_at[0]


def test_shared_concurrency_cap_is_enforced(boards, monkeypatch):
    _, db_docs = boards
    root = db_docs.parent
    monkeypatch.setattr(wa, "BOARD_SHARED_WRITERS_MAX", 2)
    from contextlib import ExitStack
    with ExitStack() as stack:
        stack.enter_context(wa.board_lock(root, owner="a"))
        stack.enter_context(wa.board_lock(root, owner="b"))
        with pytest.raises(wa.BoardLockBusy):
            with wa.board_lock(root, owner="c", wait=0.0):
                pass
    # cap released along with "a"/"b" on ExitStack exit -- a new shared acquisition now fits
    with wa.board_lock(root, owner="d", wait=0.0):
        pass


def test_exclusive_on_a_routed_docs_still_behaves_like_the_old_single_lock_for_setup(boards):
    """setup/import-class callers ask for exclusive=True; confirm it is still the SAME mkdir
    mutex (second exclusive attempt is refused, not silently shared) so board_lock_describe /
    stale-break / heartbeat all keep working exactly as before this split."""
    _, db_docs = boards
    root = db_docs.parent
    with wa.board_lock(root, owner="setup", exclusive=True):
        with _as_unrelated_process(), pytest.raises(wa.BoardLockBusy):
            with wa.board_lock(root, owner="setup2", wait=0.0, exclusive=True):
                pass


# --- files_lock(): the one race SQLite's own transactions don't cover (export's deferred
# read doesn't block, or get blocked by, a concurrent writer under WAL) ----------------------

def test_files_lock_serialises_two_concurrent_holders(boards):
    _, db_docs = boards
    released_at = []
    acquired_at = []
    entered = threading.Event()
    release = threading.Event()

    def hold():
        with board_db.files_lock(db_docs):
            entered.set()
            release.wait(timeout=5)
            released_at.append(time.monotonic())

    t = threading.Thread(target=hold)
    t.start()
    assert entered.wait(timeout=5)
    done = threading.Event()

    def take():
        with board_db.files_lock(db_docs, wait=5.0):
            acquired_at.append(time.monotonic())
        done.set()

    t2 = threading.Thread(target=take)
    t2.start()
    time.sleep(0.3)
    assert not done.is_set(), "a second file-writer must wait behind a live one"
    release.set()
    t.join(timeout=5)
    assert done.wait(timeout=5)
    t2.join(timeout=5)
    assert acquired_at[0] >= released_at[0]


def test_files_lock_times_out_instead_of_hanging_forever(boards):
    _, db_docs = boards
    with board_db.files_lock(db_docs):
        with pytest.raises(TimeoutError):
            with board_db.files_lock(db_docs, wait=0.05):
                pass


def test_export_concurrent_with_another_export_does_not_interleave_writes(boards):
    """Two export_to_docs() calls racing on the same docs/ must serialise their actual file
    writes via files_lock(), not interleave them into a torn board."""
    _, db_docs = boards
    real = wa.write_board_stream
    entered_first = threading.Event()
    let_first_finish = threading.Event()

    def spy(docs, rows, summary, **kw):
        entered_first.set()
        let_first_finish.wait(timeout=5)
        return real(docs, rows, summary, **kw)

    def run_first():
        wa.write_board_stream = spy
        try:
            board_db.export_to_docs(db_docs)
        finally:
            wa.write_board_stream = real

    t = threading.Thread(target=run_first)
    t.start()
    assert entered_first.wait(timeout=5)
    second_done = threading.Event()

    def run_second():
        board_db.export_to_docs(db_docs)
        second_done.set()

    t2 = threading.Thread(target=run_second)
    t2.start()
    time.sleep(0.3)
    assert not second_done.is_set(), "the second export must wait behind the first's file write"
    let_first_finish.set()
    t.join(timeout=5)
    t2.join(timeout=5)
    assert second_done.is_set()
    assert _rows(db_docs) == list(board_db.iter_records())


# --- patch_rows_by_id() (2026-12-22) ---------------------------------------------------------
# The database-only counterpart to patch_existing_rows(), for rows whose dedupe_key() also
# matches rows on other parcels -- patch_existing_rows() refuses those (unsafe_identity_skipped)
# because it cannot tell which same-keyed row the caller meant. A caller that already has one
# specific row's own database id (it read that row directly) can name it precisely.

def _id_of(docs: Path, key: str) -> int:
    with board_db.closing(board_db.connect()) as c:
        row = c.execute("SELECT id FROM listings WHERE dedupe_key=?", (key,)).fetchone()
    assert row is not None, f"no row for key {key!r}"
    return row[0]


def test_two_rows_sharing_a_key_receive_different_values_by_id(tmp_path, monkeypatch):
    """The exact case patch_existing_rows() cannot handle: two rows share one dedupe_key (a
    bare portal-root URL, Guilford-2026-11-06-shaped), so it refuses the whole patch as
    unsafe_identity_skipped. patch_rows_by_id() targets each row's own id instead and gives
    each its own value."""
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    fields = dict(street_address=None, source_url="https://bcpwa.ncptscloud.com/")
    seed = [_lead(0, **fields), _lead(1, **fields)]
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs)
    key = _key(seed[0])
    assert key == _key(seed[1])

    # patch_existing_rows() refuses outright -- the baseline this function improves on.
    refused = wa.patch_existing_rows({key: {"living_sqft": 9}}, {}, docs_dir=docs)
    assert refused["unsafe_identity_skipped"] == [key] and refused["applied"] == 0

    with board_db.closing(board_db.connect()) as c:
        ids = [r[0] for r in c.execute(
            "SELECT id FROM listings WHERE dedupe_key=? ORDER BY id", (key,)).fetchall()]
    assert len(ids) == 2 and ids[0] != ids[1]

    d = wa.patch_rows_by_id(
        {ids[0]: {"living_sqft": 1111, "_expect_key": key},
         ids[1]: {"living_sqft": 2222, "_expect_key": key}}, {}, docs_dir=docs)
    assert d["applied"] == 2 and d["stale"] == 0 and d["not_found"] == 0 and d["written"]

    with board_db.closing(board_db.connect()) as c:
        got = dict(c.execute("SELECT id, doc FROM listings WHERE dedupe_key=?", (key,)).fetchall())
    import json as _json
    assert _json.loads(got[ids[0]])["living_sqft"] == 1111
    assert _json.loads(got[ids[1]])["living_sqft"] == 2222
    board_db._BOUND_CACHE.clear()


def test_patch_rows_by_id_updates_the_named_row(boards):
    _, db_docs = boards
    key = _key(_lead(1))
    lid = _id_of(db_docs, key)
    d = wa.patch_rows_by_id({lid: {"living_sqft": 1450, "_expect_key": key}}, {}, docs_dir=db_docs)
    assert d == {"patches": 1, "applied": 1, "stale": 0, "not_found": 0, "written": True}
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(1).source_url)
    assert row["living_sqft"] == 1450


def test_patch_rows_by_id_merges_raw_and_supports_delete(boards):
    _, db_docs = boards
    key = _key(_lead(2))
    lid = _id_of(db_docs, key)
    wa.patch_rows_by_id({lid: {"_expect_key": key, "raw": {"gis_fill": {"ok": 1}}}}, {},
                        docs_dir=db_docs)
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(2).source_url)
    assert row["raw"]["gis_fill"] == {"ok": 1}
    assert row["raw"]["grade"] == {"overall": "B"}  # merged, not replaced

    wa.patch_rows_by_id(
        {lid: {"_expect_key": key, "raw": {"gis_fill": board_db.DELETE_RAW_FIELD}}}, {},
        docs_dir=db_docs)
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(2).source_url)
    assert "gis_fill" not in row["raw"]
    assert row["raw"]["grade"] == {"overall": "B"}  # untouched by the delete


def test_patch_rows_by_id_skips_a_stale_expect_key(boards):
    _, db_docs = boards
    key = _key(_lead(3))
    lid = _id_of(db_docs, key)
    d = wa.patch_rows_by_id({lid: {"living_sqft": 1, "_expect_key": "addr:wrong|00000"}}, {},
                            docs_dir=db_docs)
    assert d == {"patches": 1, "applied": 0, "stale": 1, "not_found": 0, "written": False}
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(3).source_url)
    assert "living_sqft" not in row or row["living_sqft"] is None


def test_patch_rows_by_id_counts_an_unknown_id_as_not_found(boards):
    _, db_docs = boards
    d = wa.patch_rows_by_id({999999: {"living_sqft": 1, "_expect_key": "whatever"}}, {},
                            docs_dir=db_docs)
    assert d == {"patches": 1, "applied": 0, "stale": 0, "not_found": 1, "written": False}


def test_patch_rows_by_id_refuses_an_identity_field_change(boards):
    _, db_docs = boards
    key = _key(_lead(1))
    lid = _id_of(db_docs, key)
    with pytest.raises(ValueError, match="identity field"):
        wa.patch_rows_by_id({lid: {"_expect_key": key, "parcel_id": "9999-99-9999"}}, {},
                            docs_dir=db_docs)
    # refused before any write -- the row is untouched
    row = next(r for r in board_db.iter_records() if r["source_url"] == _lead(1).source_url)
    assert row["parcel_id"] is None


def test_patch_rows_by_id_refuses_an_unknown_top_level_field(boards):
    _, db_docs = boards
    key = _key(_lead(1))
    lid = _id_of(db_docs, key)
    with pytest.raises(ValueError, match="unknown top-level field"):
        wa.patch_rows_by_id({lid: {"_expect_key": key, "not_a_real_field": 1}}, {},
                            docs_dir=db_docs)


def test_patch_rows_by_id_refuses_when_not_routed(boards):
    file_docs, _ = boards
    with pytest.raises(board_db.IdsNotRouted):
        wa.patch_rows_by_id({1: {"_expect_key": "whatever"}}, {}, docs_dir=file_docs)


def test_patch_rows_by_id_empty_is_a_noop(boards):
    _, db_docs = boards
    d = wa.patch_rows_by_id({}, {}, docs_dir=db_docs)
    assert d == {"patches": 0, "applied": 0, "stale": 0, "not_found": 0, "written": False}


def test_patch_rows_by_id_bumps_the_sequence_counter_so_exports_see_it(boards):
    _, db_docs = boards
    assert board_db.files_lag()["unexported_writes"] == 0
    key = _key(_lead(1))
    lid = _id_of(db_docs, key)
    wa.patch_rows_by_id({lid: {"living_sqft": 5, "_expect_key": key}}, {}, docs_dir=db_docs)
    assert board_db.files_lag()["unexported_writes"] == 1
    board_db.export_to_docs(db_docs)
    assert board_db.files_lag()["unexported_writes"] == 0
