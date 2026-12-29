"""Drafts never publish; internal blocks stay in the database and out of the files made from it."""
import json

from foreclosure_scraper import publish_internal as PI

RAW = {
    "outreach": {"owner": "SAMPLE PERSON", "letter": "Dear", "sms": "Hi", "email": "Subject: x\n\ny"},
    "owner_mailing_candidates": [{"withheld_outreach": {"owner": "A", "letter": "Dear"}}],
    "heir_research": {"status": "x"},
    "payment_history": {"series": [{"paid_on": "2026-01-01"}]},
    "county_tax": {"balance": 1, "payments": [1], "bills": [{"year": 2025, "paid_on": "2026-01-01"}]},
    "owner_email": {"email": "o@example.test"},
}


def test_scrub_removes_drafts_and_internal_without_mutating():
    before = json.dumps(RAW)
    public, kept = PI.scrub_raw(RAW, internal=True)
    text = json.dumps(public)
    for gone in ("letter", "sms", "Subject:", "heir_research", "payment", "paid_on"):
        assert gone not in text
    assert public["county_tax"] == {"balance": 1, "bills": [{"year": 2025}]}
    assert public["owner_email"] == {"email": "o@example.test"}
    assert set(kept) == {"heir_research", "payment_history", "county_tax", "owner_mailing_candidates"}
    assert json.dumps(RAW) == before


def test_file_board_keeps_internal():
    public, kept = PI.scrub_raw(RAW, internal=False)
    assert kept == {} and "heir_research" in public and "letter" not in public["outreach"]


def test_clean_raw_is_returned_as_is():
    raw = {"a": {"b": [1]}}
    assert PI.scrub_raw(raw, internal=True)[0] is raw


def test_database_keeps_internal_blocks_through_export_and_full_rewrite(tmp_path, monkeypatch):
    from foreclosure_scraper import board_db
    from foreclosure_scraper.models import Listing, ListingType
    from foreclosure_scraper.web_artifact import board_lock, load_board, write_artifact

    docs = tmp_path / "docs"
    li = Listing(source="t", source_url="http://x", listing_type=ListingType.TAX_LIEN, state="SC",
                 county="Spartanburg", street_address="128 Boiler Rd", parcel_id="1-23-45-678",
                 raw={"heir_research": {"status": "x"}, "payment_history": {"payment_plan": "p"},
                      "outreach": {"owner": "A", "letter": "Dear"}})
    monkeypatch.delenv("BOARD_DB", raising=False)
    with board_lock(str(tmp_path), owner="t"):
        write_artifact([li], {}, docs)
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    board_db._BOUND_CACHE.clear()
    board_db.import_from_docs(docs)

    def published():
        import gzip
        return b"".join(gzip.decompress(p.read_bytes()) for p in docs.glob("listings_part_*.gz")).decode()

    def stored():
        return next(iter(board_db.iter_records()))["raw"]

    with board_lock(str(tmp_path), owner="t"):
        board_db.export_to_docs(docs)
    assert "heir_research" not in published() and "payment_history" not in published()
    assert "Dear" not in published() and "heir_research" in stored()
    with board_lock(str(tmp_path), owner="t"):
        write_artifact(load_board(docs), {}, docs)
    assert "heir_research" not in published() and "payment_history" not in published()
    assert stored()["heir_research"] == {"status": "x"} and "payment_history" in stored()
    board_db.import_from_docs(docs)          # setup --force: no overlay
    assert "heir_research" in stored()


def _file_board(tmp_path, monkeypatch, rows):
    from foreclosure_scraper import board_db
    from foreclosure_scraper.web_artifact import board_lock, write_artifact

    docs = tmp_path / "docs"
    monkeypatch.delenv("BOARD_DB", raising=False)
    with board_lock(str(tmp_path), owner="t"):
        write_artifact(rows, {}, docs)
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    board_db._BOUND_CACHE.clear()
    return docs


def _li(desc, **raw):
    from foreclosure_scraper.models import Listing, ListingType

    return Listing(source="t", source_url="http://x", listing_type=ListingType.TAX_LIEN,
                   state="SC", county="Spartanburg", parcel_id="1-23-45-678",
                   legal_description=desc, raw=raw)


def test_file_board_publishes_no_internal_blocks(tmp_path, monkeypatch):
    import gzip

    from foreclosure_scraper.web_artifact import private_internal_path

    docs = _file_board(tmp_path, monkeypatch,
                       [_li("a", heir_research={"status": "x"},
                            county_tax={"balance": 1, "payments": [1]})])
    for f in docs.rglob("*"):
        if f.is_file() and f.name.endswith((".json", ".gz")):
            data = f.read_bytes()
            text = (gzip.decompress(data) if f.suffix == ".gz" else data).decode()
            assert "heir_research" not in text and '"payments"' not in text, f.name
    private = private_internal_path(docs)
    assert docs.resolve() not in private.parents
    assert b"heir_research" in gzip.decompress(private.read_bytes())


def test_reimport_keeps_internal_values_of_rows_sharing_a_dedupe_key(tmp_path, monkeypatch):
    import pytest

    from foreclosure_scraper import board_db
    from foreclosure_scraper.web_artifact import board_lock, write_artifact

    rows = [_li("lot one"), _li("lot two"), _li("lot three")]
    assert len({r.dedupe_key() for r in rows}) == 1
    docs = _file_board(tmp_path, monkeypatch, rows)
    board_db.import_from_docs(docs)

    def stored():
        return {r["legal_description"]: (r["raw"] or {}).get("heir_research")
                for r in board_db.iter_records()}

    ids = {d["legal_description"]: i for i, _, d in board_db.iter_records_with_ids()}
    key = rows[0].dedupe_key()
    board_db.patch_rows_by_id(
        {ids["lot one"]: {"_expect_key": key, "raw": {"heir_research": {"n": 1}}},
         ids["lot two"]: {"_expect_key": key, "raw": {"heir_research": {"n": 2}}}}, {})
    want = {"lot one": {"n": 1}, "lot two": {"n": 2}, "lot three": None}
    assert stored() == want
    board_db.import_from_docs(docs)
    assert stored() == want

    # files rewritten outside the database, no row recognisably one of the two: refuse
    monkeypatch.delenv("BOARD_DB")
    monkeypatch.setenv("BOARD_ALLOW_SHRINK", "1")
    with board_lock(str(tmp_path), owner="t"):
        write_artifact([_li("other a"), _li("other b")], {}, docs)
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    board_db._BOUND_CACHE.clear()
    with pytest.raises(board_db.InternalValuesNotPlaced):
        board_db.import_from_docs(docs)
    assert stored() == want
    board_db.import_from_docs(docs, drop_unplaced_internal=True)
    assert stored() == {"other a": None, "other b": None}
