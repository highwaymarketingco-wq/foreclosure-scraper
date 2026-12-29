from datetime import date

from foreclosure_scraper.parties import NOT_PUBLISHED, parties_block, split_names, surplus_block
from foreclosure_scraper.publish_internal import scrub_raw

D = date(2026, 12, 29)


def names(s):
    return [p["name"] for p in split_names(s)]


def test_split_people_and_keep_organizations_whole():
    assert names("Doe, John A; Doe, Jane B") == ["Doe, John A", "Doe, Jane B"]
    assert names("DOE JOHN A & JANE B") == ["DOE JOHN A", "JANE B"]
    assert names("Q & Z FARMS OF NOWHERE INC") == ["Q & Z FARMS OF NOWHERE INC"]
    assert split_names("Q & Z FARMS OF NOWHERE INC")[0]["kind"] == "organization"
    assert names("Doe, John H, III") == ["Doe, John H, III"]


def test_flags_and_junk():
    p = split_names("DOE JOHN (HEIRS) ETAL")[0]
    assert p["name"] == "DOE JOHN" and p["heirs_of"] and p["others_not_named"]
    assert split_names("DOE JOHN &") == [{"name": "DOE JOHN", "kind": "person"}]
    assert split_names("DOE JOHN & ROE")[1]["surname_printed"] is False
    assert names("Each successful bidder other than") == []
    assert names("someone@example.com") == []
    assert names("DOE JOHN C / O ACME AGENT") == ["DOE JOHN"]


def test_estate_and_survivor_words_are_not_names():
    assert names("DOE JOHN P; ESTATE") == ["DOE JOHN P"]
    assert split_names("DOE RUTH F ESTATE") == [{"name": "DOE RUTH F", "kind": "person", "estate_of": True}]
    assert names("DOE SUE & JIM M SURVI") == ["DOE SUE", "JIM M"]


def test_suit_rows_are_named_by_plaintiff_with_nothing_invented():
    b = parties_block({"source": "x.lis_pendens", "defendant": "Doe, John", "owner_name": "ROE ANN"}, D)
    assert b["basis"] == "named by plaintiff"
    d = b["defendant"][0]
    assert d["note"] == "possibly wrongly joined" and d["service_date"] == NOT_PUBLISHED
    assert d["owner_of_record_match"] == "differs"


def test_roll_rows_need_two_names_and_logins_are_skipped():
    assert parties_block({"source": "x.delinquent_roll", "defendant": "DOE JOHN"}) is None
    b = parties_block({"source": "x.delinquent_roll", "defendant": "DOE JOHN & JANE"}, D)
    assert b["basis"] == "name as listed by source" and "note" not in b["defendant"][0]
    assert parties_block({"source": "counties_generic.liensnc", "defendant": "Builder15"}) is None


def test_surplus_block_and_both_blocks_are_internal():
    s = surplus_block({"source": "x.overage", "county": "York", "state": "SC",
                       "listing_type": "tax_sale_overage", "raw": {"tax_sale_overage": {"amount": 10}}}, D)
    assert s["computed_surplus"] == 10 and s["debt"] == NOT_PUBLISHED and s["claim_filed"] == NOT_PUBLISHED
    assert surplus_block({"source": "x", "raw": {}}) is None
    public, kept = scrub_raw({"parties": {"a": 1}, "surplus": s, "flags": []}, internal=True)
    assert set(public) == {"flags"} and set(kept) == {"parties", "surplus"}


def test_apply_and_undo_round_trip(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    from foreclosure_scraper import board_db
    from foreclosure_scraper.models import Listing, ListingType
    from foreclosure_scraper.web_artifact import board_lock, write_artifact

    docs = tmp_path / "docs"
    li = Listing(source="x.lis_pendens", source_url="http://x", listing_type=ListingType.TAX_LIEN,
                 state="NC", county="Wake", defendant="Doe, John; Doe, Jane", parcel_id="1234-56-7890")
    monkeypatch.delenv("BOARD_DB", raising=False)
    with board_lock(str(tmp_path), owner="t"):
        write_artifact([li], {}, docs)
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    board_db._BOUND_CACHE.clear()
    board_db.import_from_docs(docs)
    spec = importlib.util.spec_from_file_location(
        "aps", Path(__file__).resolve().parent.parent / "scripts" / "apply_parties_surplus.py")
    aps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aps)
    monkeypatch.setattr(aps, "ROOT", tmp_path)

    def raw():
        return next(iter(board_db.iter_records()))["raw"]

    aps.main([])
    assert "parties" not in raw()
    aps.main(["--apply"])
    assert len(raw()["parties"]["defendant"]) == 2
    undo = next((tmp_path / "data" / "undo").iterdir())
    aps.main(["--undo", str(undo), "--apply"])
    assert "parties" not in raw()
