"""board_db.refresh_key_by_id(): bring stored keys back in line with dedupe_key() after the
key rule changes (2026-12-23). Rows are seeded with the house-number rule OFF, then the rule
is turned ON, which is exactly the state the board was left in by the row-identity merge."""
from __future__ import annotations

import json

import pytest

from foreclosure_scraper import board_db, models
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing


def _row(street, url, case=None, county="Cleveland"):
    return Listing(source="t.src", source_url=url, state="NC", county=county,
                   street_address=street, case_number=case, raw={"keep": {"me": 1}})


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    monkeypatch.setattr(models, "KEY_NEEDS_HOUSE_NUMBER", False)
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    seed = [_row("FALLS ST", "https://x.test/rec/1"),              # alone -> own url key
            _row("12 Falls St", "https://x.test/rec/2"),            # numbered: key unaffected
            _row("OAK RD", "https://x.test/roll"),                  # shared page, 1 of 2
            _row("ELM RD", "https://x.test/roll"),                  # shared page, 2 of 2
            _row("PINE RD", "https://x.test/p", case="24SP100"),    # -> case key, held below
            _row("7 Other Way", "https://x.test/q", case=None, county="Burke")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(docs)
    monkeypatch.setattr(models, "KEY_NEEDS_HOUSE_NUMBER", True)
    yield docs
    board_db._BOUND_CACHE.clear()


def _rows():
    with board_db.closing(board_db.connect()) as c:
        return {json.loads(d)["street_address"]: (i, k, json.loads(d)) for i, k, d in
                c.execute("SELECT id, dedupe_key, doc FROM listings ORDER BY id").fetchall()}


def test_a_row_alone_on_its_new_key_is_refreshed_and_patchable_again(db):
    lid, old, before = _rows()["FALLS ST"]
    assert old.startswith("addr:falls st")
    new = Listing(**{f: _rows()["FALLS ST"][2].get(f) for f in board_db.IDENTITY_FIELDS},
                  source="t.src").dedupe_key()
    assert new == "url:https://x.test/rec/1"
    miss = wa.patch_existing_rows({new: {"living_sqft": 5}}, {}, docs_dir=db)
    assert miss["not_found"] == 1                      # the fault being fixed
    out = wa.refresh_key_by_id({lid: old}, {}, docs_dir=db)
    assert out["refreshed"] == 1 and out["written"] and out["new_keys"] == {lid: new}
    _, key, doc = _rows()["FALLS ST"]
    assert key == new and doc == before                 # no field changed
    hit = wa.patch_existing_rows({new: {"living_sqft": 5}}, {}, docs_dir=db)
    assert hit["applied"] == 1 and len(_rows()) == 6   # nothing merged or deleted


def test_rows_of_a_shared_page_stay_on_their_old_keys(db):
    r = _rows()
    (a, ka, _), (b, kb, _) = r["OAK RD"], r["ELM RD"]
    out = wa.refresh_key_by_id({a: ka, b: kb}, {}, docs_dir=db)
    # the first takes url:.../roll; the second would share it, so it is left where it was
    assert out["refreshed"] == 1 and out["shared_url"] == 1 and out["shared_url_ids"] == [b]
    assert _rows()["ELM RD"][1] == kb
    with board_db.closing(board_db.connect()) as c:
        assert c.execute("SELECT count(*) FROM listings WHERE dedupe_key=?",
                         ("url:https://x.test/roll",)).fetchone()[0] == 1


def test_a_strong_key_another_row_holds_is_a_collision_left_alone(db, monkeypatch):
    r = _rows()
    lid, old, _ = r["PINE RD"]
    other, other_key, _ = r["7 Other Way"]
    with board_db.closing(board_db.connect()) as c, board_db.write_txn(c):
        c.execute("UPDATE listings SET dedupe_key=? WHERE id=?", ("case:NC:cleveland:24sp100", other))
    out = wa.refresh_key_by_id({lid: old}, {}, docs_dir=db)
    assert out["collisions"] == 1 and out["collision_ids"] == [lid] and out["refreshed"] == 0
    assert _rows()["PINE RD"][1] == old


def test_stale_unknown_and_unchanged_are_counted(db):
    r = _rows()
    lid, old, _ = r["12 Falls St"]
    out = wa.refresh_key_by_id({lid: old, r["FALLS ST"][0]: "addr:not what it is", 999999: "x"},
                               {}, docs_dir=db)
    assert (out["unchanged"], out["stale"], out["not_found"], out["refreshed"]) == (1, 1, 1, 0)
    assert not out["written"]


def test_dry_run_gives_the_same_counts_and_writes_nothing(db):
    r = _rows()
    expect = {i: k for i, k, _ in r.values()}
    before = {s: k for s, (i, k, _) in r.items()}
    dry = wa.refresh_key_by_id(expect, {}, docs_dir=db, dry_run=True)
    assert not dry["written"] and {s: k for s, (i, k, _) in _rows().items()} == before
    real = wa.refresh_key_by_id(expect, {}, docs_dir=db)
    for k in ("refreshed", "unchanged", "stale", "not_found", "shared_url", "collisions"):
        assert dry[k] == real[k], k
    assert dry["new_keys"] == real["new_keys"] and real["refreshed"] == 3
