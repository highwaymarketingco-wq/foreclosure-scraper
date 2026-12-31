"""Merging copies of one listing, and retyping listings typed from their wording. Invented data."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import merge_listing_copies as mc  # noqa: E402
import retype_listing_wording as rt  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.scrapers.national import homeharvest_distressed as hd  # noqa: E402

URL = "https://www.realtor.com/realestateandhomes-detail/1-Sample_Testwood"


def li(seen="2000-01-01", url=URL, street=None, kind=ListingType.DISTRESSED, **kw):
    base = dict(source="national.distressed", source_url=url, listing_type=kind, state="NC",
                county="Gaston", zip_code="28052", street_address=street,
                first_seen=seen + "T00:00:00", last_seen=seen + "T00:00:00",
                raw={"distressed": {"matched_keywords": ["estate sale"]}})
    base.update(kw)
    return Listing(**base)


@pytest.fixture
def board(tmp_path, monkeypatch):
    def make(leads):
        monkeypatch.delenv(board_db.ENV, raising=False)
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()
        wa._LOAD_STAMPS.clear()
        docs = tmp_path / "docs"
        docs.mkdir()
        wa.write_artifact(leads, {"notes": "seed"}, docs_dir=docs)
        db = tmp_path / "board.db"
        monkeypatch.setenv(board_db.ENV, str(db))
        board_db.import_from_docs(docs, db)
        return docs
    yield make
    board_db._BOUND_CACHE.clear()


def records():
    ro = board_db.connect_ro()
    shared = board_db._Shared(ro)
    out = {i: shared.inflate(json.loads(d), r)
           for i, r, d in ro.execute("select id,shared_refs,doc from listings order by id")}
    ro.close()
    return out


def merge(entries=None):
    def plan(conn, shared):
        from collections import Counter
        return mc.plan(conn, shared.inflate, Counter(), [])
    saved = [] if entries is None else entries
    return board_db.merge_copies_by_id(plan, before_commit=saved.extend), saved


def test_copies_merge_into_the_fullest_row_with_the_latest_listing_facts_and_undo_restores(board):
    board([li("2000-01-01", opening_bid=100.0,
              raw={"distressed": {"matched_keywords": ["as-is"]}, "flood": {"zone": "X"}, "grade": {"o": "B"}}),
           li("2000-01-03", opening_bid=80.0, bedrooms=3.0),
           li("2000-01-02", url=URL + "-other")])
    before = records()
    got, saved = merge()
    after = records()
    assert got["groups"] == 1 and got["removed"] == 1 and len(after) == len(before) - 1
    row = next(r for r in after.values() if r["source_url"] == URL)
    assert row["opening_bid"] == 80.0 and row["bedrooms"] == 3.0
    assert row["first_seen"] < row["last_seen"] and row["raw"]["flood"] == {"zone": "X"}

    saved = json.loads(json.dumps(saved, default=str))
    back = board_db.restore_merged_copies(saved)
    assert back["rows_put_back"] == 1 and records() == before
    again = board_db.restore_merged_copies(saved)
    assert again["rows_put_back"] == 0 and records() == before


def test_removed_rows_come_back_even_after_the_survivor_changed(board):
    board([li("2000-01-01"), li("2000-01-02")])
    _, saved = merge()
    (lid, rec), = records().items()
    board_db.patch_rows_by_id({lid: {"_expect_key": "url:" + URL, "listing_type": "reo"}}, {})
    back = board_db.restore_merged_copies(json.loads(json.dumps(saved, default=str)))
    assert back["survivors_changed_since"] == 1 and back["rows_put_back"] == 1
    assert len(records()) == 2 and records()[lid]["listing_type"] == "reo"


@pytest.mark.parametrize("other", [dict(street="12 Elm St"), dict(county="Lincoln"),
                                   dict(zip_code="28054"), dict(city="Elsewhere"), dict(owner_name="SAMPLE TWO"),
                                   dict(parcel_id="999999")])
def test_rows_that_disagree_are_held(board, other):
    one = dict(street="10 Elm St", city="Testwood", owner_name="SAMPLE ONE", parcel_id="111111")
    board([li("2000-01-01", **one), li("2000-01-02", **{**one, **other})])
    got, _ = merge()
    assert got["groups"] == 0 and len(records()) == 2


def test_retype_takes_wording_rows_and_holds_rows_with_a_case(board):
    board([li(url=URL + "a", kind=ListingType.TAX_SALE),
           li(url=URL + "b", kind=ListingType.LIS_PENDENS),
           li(url=URL + "c", kind=ListingType.LIS_PENDENS, case_number="00CP0000001"),
           li(url=URL + "d", kind=ListingType.REO)])
    from collections import Counter
    held = []
    ro = board_db.connect_ro()
    out = rt.plan(ro, Counter(), held)
    assert len(out) == 2 and len(held) == 1
    assert rt._write(out, "new", "old", ro)["applied"] == 2
    kinds = sorted(r["listing_type"] for r in records().values())
    assert kinds == ["distressed", "distressed", "lis_pendens", "reo"]
    assert rt._write(out, "old", "new", ro)["applied"] == 2
    assert sorted(r["listing_type"] for r in records().values()) == ["lis_pendens", "lis_pendens", "reo", "tax_sale"]


@pytest.mark.parametrize("words,kind", [(["tax sale"], "distressed"), (["estate sale"], "distressed"),
                                        (["probate"], "distressed"), (["bank owned"], "reo"),
                                        (["pre-foreclosure"], "foreclosure_sale")])
def test_listing_wording_never_makes_a_tax_sale_or_lis_pendens(words, kind):
    got = hd._to_listing({"property_url": URL}, "Gaston", words)
    assert got.listing_type.value == kind


def test_identical_copies_all_come_back_and_a_second_undo_adds_none(board):
    board([li(), li(), li()])
    before = records()
    _, saved = merge()
    saved = json.loads(json.dumps(saved, default=str))
    assert board_db.restore_merged_copies(saved)["rows_put_back"] == 2
    assert records() == before
    lid = max(before)
    board_db.patch_rows_by_id({lid: {"_expect_key": "url:" + URL, "listing_type": "reo"}}, {})
    assert board_db.restore_merged_copies(saved)["rows_put_back"] == 0 and len(records()) == 3


def test_a_dropped_value_stays_dropped():
    kept = {"raw": {"tax_owed_removed": "x", "a": 1}, "last_seen": "2000-01-02"}
    old = {"raw": {"tax_owed": {"balance": 1}}, "sale_date": "1999-01-01",
           "auction_status": "sold", "last_seen": "2000-01-01"}
    _, out = mc.merge([(1, {**kept, "parcel_id": "1"}), (2, old)])
    assert "tax_owed" not in out["raw"] and not out.get("sale_date") and not out.get("auction_status")
