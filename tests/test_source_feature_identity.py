"""Source feature identity for three ArcGIS layers (dedupe.source_feature_sig).

The publish step nulls an unmailable street_address ('99999 BREVARD RD', '0   WESTFIELD ST',
'x=..., y=...'), so the published row keeps only a url: key shared by the whole layer and a
re-scraped copy of the same feature never matched it: every apply pass re-added the same rows.
The identity is the layer's own per-feature id, used ONLY for the append "already on the
board" check (files, board_db, run_scoped_scrapers.board_overlap) and never for folding rows.
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, dedupe
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

P = "counties_generic.arcgis_distress."
BUN, GVL, SPA = (P + "buncombe_landslide_damage", P + "greenville_city_demolition_permits",
                 P + "spartanburg_property_cleanup")


def _bun(loc_id, addr="99999 BREVARD RD", **kw) -> Listing:
    base = dict(source=BUN, source_url="https://www.buncombecounty.org/landslides",
                listing_type=ListingType.DISTRESSED, state="NC", county="Buncombe",
                street_address=addr,
                raw={"arcgis_distress": {"layer": "buncombe_landslide_damage",
                                         "location_id": loc_id, "address": addr}})
    base.update(kw)
    return Listing(**base)


def _gvl(permit, addr="0   WESTFIELD ST") -> Listing:
    return Listing(source=GVL, source_url="https://www.greenvillesc.gov/permits",
                   listing_type=ListingType.DISTRESSED, state="SC", county="Greenville",
                   street_address=addr,
                   raw={"arcgis_distress": {"layer": "greenville_city_demolition_permits",
                                            "PERMIT_NUM": permit, "ADDRESS": addr}})


def _spa(oid, addr="x=1723207.607258, y=1128664.917164") -> Listing:
    blk = {"layer": "spartanburg_property_cleanup", "Match_addr": addr,
           "IN_City": "Spartanburg", "IN_Postal": "29306"}
    if oid is not None:
        blk["OBJECTID"] = oid
    return Listing(source=SPA, source_url="https://www.spartanburgcounty.org/",
                   listing_type=ListingType.DISTRESSED, state="SC", county="Spartanburg",
                   city="Spartanburg", zip_code="29306", street_address=addr,
                   raw={"arcgis_distress": blk})


def _rows(docs: Path) -> list[dict]:
    return list(wa._iter_board_records(docs, files_only=True))


# --------------------------------------------------------------------------- the signature

def test_sig_is_the_layers_own_id_and_reads_the_same_from_json_round_trips():
    assert dedupe.source_feature_sig(BUN, _bun(4411).raw) == (
        "fid", "buncombe_landslide_damage", "4411")
    assert dedupe.source_feature_sig(BUN, _bun(4411.0).raw) == dedupe.source_feature_sig(
        BUN, _bun("4411").raw)
    assert dedupe.source_feature_sig(GVL, _gvl("BD-24-0001 ").raw) == (
        "fid", "greenville_city_demolition_permits", "bd-24-0001")
    assert dedupe.source_feature_sig(SPA, _spa(17, "12 Oak St").raw) == (
        "fid", "spartanburg_property_cleanup", "17", "12 oak st")


def test_spartanburg_row_without_objectid_gets_no_sig_so_its_address_string_never_matches():
    assert dedupe.source_feature_sig(SPA, _spa(None, "12 Oak St").raw) is None
    # two separate cleanup requests at one geocoded address are two features
    assert dedupe.source_feature_sig(SPA, _spa(17, "12 Oak St").raw) != \
        dedupe.source_feature_sig(SPA, _spa(18, "12 Oak St").raw)
    # a renumbered layer (same OBJECTID, other address) reads as new, never as a wrong match
    assert dedupe.source_feature_sig(SPA, _spa(17, "12 Oak St").raw) != \
        dedupe.source_feature_sig(SPA, _spa(17, "99 Elm St").raw)


def test_rows_of_other_sources_carrying_the_block_get_no_sig():
    raw = _bun(4411).raw
    for src in ("counties_nc.buncombe_tax", "counties_generic.arcgis_distress.buncombe_unpaid_bills",
                P + "greenville_city_demolition_permits", None, ""):
        assert dedupe.source_feature_sig(src, raw) is None
    # own-source row whose block came from another layer (a merged row): nothing
    other = {"arcgis_distress": {"layer": "buncombe_unpaid_bills", "location_id": 4411}}
    assert dedupe.source_feature_sig(BUN, other) is None
    for raw in (None, {}, {"arcgis_distress": None}, {"arcgis_distress": {"layer": "buncombe_landslide_damage"}},
                {"arcgis_distress": {"layer": "buncombe_landslide_damage", "location_id": ""}},
                {"arcgis_distress": {"layer": "buncombe_landslide_damage", "location_id": True}}):
        assert dedupe.source_feature_sig(BUN, raw) is None


def test_a_nan_or_infinite_id_is_no_identity_and_does_not_abort_the_pass(tmp_path):
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert dedupe.source_feature_sig(BUN, _bun(bad).raw) is None
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([_bun(4411)], {"notes": "seed"}, docs_dir=docs)
    st = wa.append_new_rows([_bun(float("nan"), addr="12 Oak St"), _bun(4411)], {"notes": "p"},
                            docs_dir=docs)
    assert st["added"] == 1 and st["already_on_board"] == 1


def test_identity_is_not_a_fold_signature():
    """Full runs fold rows on _strong_sigs (dedupe) and on _append_row_sigs/_append_dict_sigs
    (board_persist's prior-board merge). The feature identity must be in none of them."""
    li = _bun(4411)
    row = wa._to_dict(li)
    for sigs in (dedupe._strong_sigs(li), wa._append_row_sigs(li), wa._append_dict_sigs(row)):
        assert not any(s[0] == "fid" for s in sigs)
    assert any(s[0] == "fid" for s in wa._append_skip_row_sigs(li))
    assert wa._append_skip_dict_sigs(row) - wa._append_dict_sigs(row) == {
        ("fid", "buncombe_landslide_damage", "4411")}
    two = dedupe.dedupe([_bun(4411, addr="12 Oak St"), _bun(4411, addr="99 Elm St")])
    assert len(two) == 2


# --------------------------------------------------------------------------- file board

SEED = [_bun(4411), _bun(4412), _gvl("BD-1"), _spa(17), _spa(18, "12 Oak St")]


def _seed(docs: Path) -> None:
    docs.mkdir(parents=True, exist_ok=True)
    wa.write_artifact([li.model_copy(deep=True) for li in SEED], {"notes": "seed"}, docs_dir=docs)


def test_the_published_rows_really_lose_their_unmailable_address(tmp_path):
    """The premise: without this the scenario below would pass for the wrong reason."""
    _seed(tmp_path / "docs")
    by = {(r["source"], str(r["raw"]["arcgis_distress"].get("location_id")
                            or r["raw"]["arcgis_distress"].get("PERMIT_NUM")
                            or r["raw"]["arcgis_distress"].get("OBJECTID"))): r
          for r in _rows(tmp_path / "docs")}
    assert by[(BUN, "4411")]["street_address"] is None
    assert by[(GVL, "BD-1")]["street_address"] is None
    assert by[(SPA, "17")]["street_address"] is None
    assert by[(SPA, "18")]["street_address"] == "12 Oak St"


def test_without_the_identity_the_same_features_are_re_added(tmp_path, monkeypatch):
    _seed(tmp_path / "docs")
    monkeypatch.setattr(dedupe, "source_feature_sig", lambda *a, **k: None)
    st = wa.append_new_rows([_bun(4411), _gvl("BD-1"), _spa(17)], {"notes": "x"},
                            docs_dir=tmp_path / "docs")
    assert st["added"] == 3


def test_file_board_skips_features_already_published_and_adds_only_new_ones(tmp_path):
    docs = tmp_path / "docs"
    _seed(docs)
    cands = [_bun(4411), _bun(4412), _gvl("BD-1"), _spa(17), _spa(18, "12 Oak St"),
             _bun(5000),                       # new slide, same placeholder address
             _gvl("BD-2"),                     # new permit, same placeholder address
             _spa(19, "12 Oak St")]            # second request at an address already there
    st = wa.append_new_rows(cands, {"notes": "p1"}, docs_dir=docs)
    assert st["added"] == 2 and st["already_on_board"] == 6, st
    # _spa(19) matches _spa(18) on its real street address (unchanged behaviour); the two
    # placeholder-address features are new by id.
    assert st["added_by_source"] == {BUN: 1, GVL: 1}
    again = wa.append_new_rows(cands, {"notes": "p2"}, docs_dir=docs)
    assert again["added"] == 0 and again["already_on_board"] == 8
    assert len(_rows(docs)) == 7


def test_existing_copies_are_never_folded_or_touched_by_an_append(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    dupes = [_bun(4411) for _ in range(4)] + [_bun(4412)]
    # write_artifact as the board already is: several published copies of one feature
    wa.write_artifact(dupes, {"notes": "seed"}, docs_dir=docs)
    before = _rows(docs)
    assert len(before) == 5
    st = wa.append_new_rows([_bun(4411), _bun(7000)], {"notes": "p"}, docs_dir=docs)
    assert st["added"] == 1
    after = _rows(docs)
    assert len(after) == 6 and after[:5] == before


def test_other_source_row_carrying_the_block_does_not_block_a_new_feature(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    carrier = Listing(source="counties_nc.buncombe_tax", source_url="https://tax.example/1",
                      listing_type=ListingType.TAX_LIEN, state="NC", county="Buncombe",
                      parcel_id="9649-11-2222", street_address="208 Cisco Rd",
                      raw=_bun(4411).raw)
    wa.write_artifact([carrier], {"notes": "seed"}, docs_dir=docs)
    st = wa.append_new_rows([_bun(4411)], {"notes": "p"}, docs_dir=docs)
    assert st["added"] == 1
    # and the reverse: a candidate of another source carrying the block is not skipped
    st = wa.append_new_rows([carrier.model_copy(update={"parcel_id": "9649-11-3333",
                                                        "street_address": "210 Cisco Rd",
                                                        "source_url": "https://tax.example/2"})],
                            {"notes": "p"}, docs_dir=docs)
    assert st["added"] == 1


def test_spartanburg_first_pass_after_the_fix_adds_once_then_stops(tmp_path):
    """Rows published before OBJECTID was kept have none: the feature is added one more time
    (now carrying its OBJECTID) and every later pass skips it."""
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([_spa(None), _spa(None)], {"notes": "old copies"}, docs_dir=docs)
    assert wa.append_new_rows([_spa(17)], {"notes": "p1"}, docs_dir=docs)["added"] == 1
    assert wa.append_new_rows([_spa(17)], {"notes": "p2"}, docs_dir=docs)["added"] == 0
    assert len(_rows(docs)) == 3


# --------------------------------------------------------------------------- board_overlap

_SPEC = importlib.util.spec_from_file_location(
    "run_scoped_scrapers_fid", Path(__file__).resolve().parent.parent / "scripts" / "run_scoped_scrapers.py")
rss = importlib.util.module_from_spec(_SPEC)
sys.modules["run_scoped_scrapers_fid"] = rss
_SPEC.loader.exec_module(rss)  # type: ignore[union-attr]


def test_board_overlap_matches_published_features_only_for_their_own_source(tmp_path):
    _seed(tmp_path / "docs")
    board = _rows(tmp_path / "docs")
    board.append({**wa._to_dict(_bun(9999)), "source": "counties_nc.buncombe_tax",
                  "street_address": None})
    cands = [_bun(4411), _bun(5000), _gvl("BD-1"), _spa(17), _bun(9999)]
    hit = rss.board_overlap(cands, iter(board))
    assert sorted(hit) == [0, 2, 3]


# --------------------------------------------------------------------------- board_db route

@pytest.fixture
def boards(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    file_docs = tmp_path / "files" / "docs"
    _seed(file_docs)
    db_docs = tmp_path / "db" / "docs"
    shutil.copytree(file_docs, db_docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(db_docs, db)
    assert board_db.routes(db_docs) and not board_db.routes(file_docs)
    yield file_docs, db_docs
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()


def test_db_route_matches_the_file_route_and_a_second_pass_adds_nothing(boards):
    file_docs, db_docs = boards
    cands = [_bun(4411), _gvl("BD-1"), _spa(17), _bun(5000), _gvl("BD-2"), _spa(19, "12 Oak St")]
    f = wa.append_new_rows(cands, {"notes": "a"}, docs_dir=file_docs)
    d = wa.append_new_rows(cands, {"notes": "a"}, docs_dir=db_docs)
    assert f == d and d["added"] == 2 and d["already_on_board"] == 4
    assert list(board_db.iter_records()) == _rows(file_docs)
    again = wa.append_new_rows(cands, {"notes": "b"}, docs_dir=db_docs)
    assert again["added"] == 0 and board_db.count() == 7


def _drop_fid_index():
    """Put the database in the state of one imported BEFORE the identity existed."""
    with board_db.closing(board_db.connect()) as conn:
        with board_db.write_txn(conn):
            for lid, doc in conn.execute("SELECT id, doc FROM listings").fetchall():
                import json
                rec = json.loads(doc)
                fid = dedupe.source_feature_sig(rec.get("source"), rec.get("raw"))
                if fid:
                    conn.execute("DELETE FROM sigs WHERE sig=? AND listing_id=?",
                                 (board_db._sig_hash(fid), lid))


def test_db_stored_before_the_identity_needs_the_reviewed_backfill_step(boards):
    _file_docs, db_docs = boards
    _drop_fid_index()
    with board_db.closing(board_db.connect()) as conn:
        n_sigs = conn.execute("SELECT count(*) FROM sigs").fetchone()[0]
    docs_before = list(board_db.iter_records())

    dry = board_db.backfill_feature_sigs()
    assert dry["applied"] is False and dry["inserted"] == 0
    assert {s: (v["rows"], v["with_id"], v["missing"]) for s, v in dry["by_source"].items()} == {
        BUN: (2, 2, 2), GVL: (1, 1, 1), SPA: (2, 2, 2)}
    with board_db.closing(board_db.connect()) as conn:
        assert conn.execute("SELECT count(*) FROM sigs").fetchone()[0] == n_sigs  # dry run wrote nothing

    done = board_db.backfill_feature_sigs(apply=True)
    assert done["inserted"] == 5
    assert board_db.backfill_feature_sigs(apply=True)["inserted"] == 0          # idempotent
    assert list(board_db.iter_records()) == docs_before                           # rows untouched
    st = wa.append_new_rows([_bun(4411), _gvl("BD-1"), _spa(17), _bun(5000)], {"notes": "a"},
                            docs_dir=db_docs)
    assert st["added"] == 1 and st["already_on_board"] == 3


def test_db_without_the_backfill_re_adds_which_is_why_the_step_exists(boards):
    _file_docs, db_docs = boards
    _drop_fid_index()
    st = wa.append_new_rows([_bun(4411), _gvl("BD-1"), _spa(17)], {"notes": "a"}, docs_dir=db_docs)
    assert st["added"] == 3


# ------------------------------------------------- link-only dated rows (2026-12-23)

def _notice(doc="8075/Ross-FC", **kw):
    """A sale notice with nothing but a document link: no owner, address, parcel or case."""
    from datetime import datetime
    base = dict(source="counties_nc.haywood_tax_foreclosures", state="NC", county="Haywood",
                source_url=f"https://www.example.gov/DocumentCenter/View/{doc}",
                listing_type=ListingType.TAX_SALE, sale_date=datetime(2027, 1, 8),
                opening_bid=2500.0, description="Tax Foreclosure Sale January 8, 2027 at 10:00 a.m.")
    base.update(kw)
    return Listing(**base)


def test_a_link_only_dated_row_is_added_once_on_both_routes(boards):
    """The stored row is JSON ('2027-01-08T00:00:00', 2500.0) and the candidate is typed (a
    datetime, a float). Compared as raw text they never agreed, so the same four Haywood notices
    were re-added on every pass."""
    file_docs, db_docs = boards
    cands = [_notice(), _notice("8132/A-Russell")]
    for docs in (file_docs, db_docs):
        first = wa.append_new_rows(cands, {"notes": "a"}, docs_dir=docs)
        assert first["added"] == 2
        for n in range(3):
            again = wa.append_new_rows([_notice(), _notice("8132/A-Russell")], {"notes": "b"}, docs_dir=docs)
            assert again["added"] == 0 and again["already_on_board"] == 2, (docs, n, again)
    # a real difference on the same link is still a second record
    other = wa.append_new_rows([_notice(description="Tax Foreclosure Sale March 3, 2027")],
                               {"notes": "c"}, docs_dir=db_docs)
    assert other["added"] == 1


@pytest.mark.parametrize("field,typed,stored", [
    ("sale_date", __import__("datetime").datetime(2027, 1, 8), "2027-01-08T00:00:00"),
    ("sale_date", __import__("datetime").datetime(2027, 1, 8), "2027-01-08 00:00:00"),
    ("sale_date", __import__("datetime").datetime(2027, 1, 8), "2027-01-08"),
    ("opening_bid", 10.0, 10), ("opening_bid", 10.0, "10"), ("judgment_amount", 2500.5, "2,500.50"),
    ("sale_time", None, ""), ("city", "Waynesville", " waynesville "),
    ("legal_description", "LOT 4  BLK 2", "Lot 4 Blk 2"), ("listing_type", ListingType.TAX_SALE, "tax_sale"),
])
def test_format_only_differences_are_the_same_record(field, typed, stored):
    base = {"source": "s", "source_url": "https://x/doc", "state": "NC", "county": "Haywood"}
    assert dedupe.url_same_record({**base, field: typed}, {**base, field: stored})
    assert dedupe._record_field_text(field, typed) == dedupe._record_field_text(field, stored)


def test_real_differences_are_still_two_records():
    base = {"source": "s", "source_url": "https://x/doc", "state": "NC", "county": "Haywood"}
    for field, a, b in (("sale_date", "2027-01-08T00:00:00", "2027-01-09T00:00:00"),
                        ("sale_date", "2027-01-08T10:00:00", "2027-01-08T00:00:00"),
                        ("opening_bid", 10.0, 10.5), ("sale_time", "10:00", None),
                        ("city", "Canton", "Clyde")):
        assert not dedupe.url_same_record({**base, field: a}, {**base, field: b}), field
