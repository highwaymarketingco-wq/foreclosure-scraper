"""scripts/refresh_existing_rows.py: newer-wins refresh of rows already on the board."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, row_refresh
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("refresh_existing_rows",
                                               ROOT / "scripts" / "refresh_existing_rows.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

OLD = datetime(2026, 11, 1, 12, 0)
NEW = datetime(2026, 12, 20, 12, 0)
NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)
SRC = "counties_nc.nc_county_pdf_delinquent_tax"


def _sale(**kw) -> Listing:
    base = dict(source="law_firms.test", source_url="https://example.test/a",
                listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
                parcel_id="3555-12-3456", street_address="12 Main St", case_number="26SP100",
                sale_date=datetime(2026, 12, 1), opening_bid=5000.0, auction_status="active",
                first_seen=OLD, last_seen=OLD, raw={"grade": {"overall": "B"}})
    base.update(kw)
    return Listing(**base)


def _scrape(**kw) -> dict:
    return _sale(**{"last_seen": NEW, "raw": {}, **kw}).model_dump(mode="json")


def _tax(balance, year, **kw) -> Listing:
    return _sale(source=SRC, listing_type=ListingType.TAX_LIEN, case_number=None, sale_date=None,
                 opening_bid=None, auction_status=None,
                 raw={"nc_county_pdf_delinquent_tax": {"total_due": balance, "tax_year": year},
                      "tax_owed": {"balance": balance, "year": year, "source": SRC,
                                   "basis": "own_record", "kind": "delinquent_tax"}}, **kw)


def _tax_scrape(balance, year) -> dict:
    return _scrape(source=SRC, listing_type=ListingType.TAX_LIEN, case_number=None,
                   sale_date=None, opening_bid=None, auction_status=None,
                   raw={"nc_county_pdf_delinquent_tax": {"total_due": balance, "tax_year": year}})


@pytest.fixture
def board(tmp_path, monkeypatch):
    def make(*leads):
        monkeypatch.delenv(board_db.ENV, raising=False)
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()
        wa._LOAD_STAMPS.clear()
        docs = tmp_path / "docs"
        docs.mkdir()
        wa.write_artifact(list(leads), {"notes": "seed"}, docs_dir=docs)
        db = tmp_path / "board.db"
        monkeypatch.setenv(board_db.ENV, str(db))
        board_db.import_from_docs(docs, db)
        return docs
    yield make
    board_db._BOUND_CACHE.clear()


def _rows() -> list[dict]:
    return list(board_db.iter_records())


def _run(tmp_path, cands, apply=True):
    return R.refresh(cands, apply=apply, undo_path=tmp_path / "undo.jsonl", now=NOW)


def test_dry_run_writes_nothing_then_apply_and_undo(board, tmp_path):
    board(_sale())
    before = _rows()
    cand = _scrape(sale_date=datetime(2027, 1, 15), opening_bid=6000.0)
    dry = _run(tmp_path, [cand], apply=False)
    assert dry["rows_changed"] == 1 and dry["written"] == 0 and _rows() == before
    assert not (tmp_path / "undo.jsonl").exists()

    out = _run(tmp_path, [cand])
    row = _rows()[0]
    assert out["written"] == 1
    assert row["sale_date"].startswith("2027-01-15") and row["opening_bid"] == 6000.0
    assert row["last_seen"].startswith("2026-12-20")
    assert row["raw"]["grade"] == {"overall": "B"}
    assert row["raw"]["pull_refresh"]["previous"]["opening_bid"] == 5000.0

    again = _run(tmp_path, [cand])
    assert again["written"] == 0 and again["held"]["row_as_new_or_newer"] == 1

    assert R.undo(tmp_path / "undo.jsonl", apply=True)["written"] == 1
    assert _rows() == before


def test_blank_never_replaces_and_older_read_is_ignored(board, tmp_path):
    board(_sale())
    before = _rows()[0]
    _run(tmp_path, [_scrape(sale_date=None, opening_bid=0, auction_status=None,
                            last_seen=datetime(2026, 10, 1))])
    assert _rows()[0] == before
    _run(tmp_path, [_scrape(sale_date=None, opening_bid=0, auction_status=None)])
    row = _rows()[0]
    assert row["sale_date"] == before["sale_date"] and row["opening_bid"] == 5000.0
    assert row["auction_status"] == "active" and row["last_seen"].startswith("2026-11-01")


def test_input_without_observation_date_is_left_out(board, tmp_path):
    board(_sale())
    cand = _scrape(opening_bid=9000.0)
    del cand["last_seen"]
    out = _run(tmp_path, [cand])
    assert out["candidates"] == 0 and out["skipped_input"] == {"no_observation_date": 1}


@pytest.mark.parametrize("change,why", [
    ({"case_number": "26SP999"}, "case_number"),
    ({"street_address": "14 Main St"}, "house_number"),
    ({"source": "law_firms.other"}, "other_source"),
    ({"owner_name": "SOMEONE ELSE"}, "owner"),
])
def test_identity_mismatch_changes_nothing(board, tmp_path, change, why):
    board(_sale(owner_name="FIRST OWNER"))
    before = _rows()
    out = _run(tmp_path, [_scrape(**{"owner_name": "FIRST OWNER", "opening_bid": 9000.0, **change})])
    assert out["unmatched"][why] == 1 and out["written"] == 0 and _rows() == before


def test_two_matching_rows_are_ambiguous(board, tmp_path):
    board(_sale(), _sale(source_url="https://example.test/b"))
    out = _run(tmp_path, [_scrape(opening_bid=9000.0)])
    assert out["unmatched"]["ambiguous"] == 1 and out["written"] == 0


def test_two_reads_of_one_day_that_disagree_change_nothing(board, tmp_path):
    board(_sale())
    out = _run(tmp_path, [_scrape(opening_bid=7000.0), _scrape(opening_bid=8000.0)])
    assert out["held"]["conflict_in_batch"] == 1 and _rows()[0]["opening_bid"] == 5000.0


def test_verified_sale_and_terminal_status_are_kept(board, tmp_path):
    rec = [{"signal": "foreclosure_sale_list", "verdict": "confirmed",
            "checked_at": "2026-12-22T00:00:00Z", "expires_at": "2027-01-22T00:00:00Z"}]
    board(_sale(raw={"verification": rec}),
          _sale(parcel_id="9999-99-9999", case_number="26SP2", auction_status="sold"))
    out = _run(tmp_path, [_scrape(opening_bid=9000.0, auction_status="postponed"),
                          _scrape(parcel_id="9999-99-9999", case_number="26SP2")])
    assert out["held"]["verified_sale"] == 2 and out["held"]["terminal_status"] == 1
    assert [r["auction_status"] for r in _rows()] == ["active", "sold"]
    assert _rows()[0]["opening_bid"] == 5000.0


def test_past_earlier_sale_date_is_not_taken(board, tmp_path):
    board(_sale(sale_date=datetime(2027, 2, 1)))
    out = _run(tmp_path, [_scrape(sale_date=datetime(2026, 9, 1))])
    assert out["held"]["older_date"] == 1 and _rows()[0]["sale_date"].startswith("2027-02-01")


def test_tax_balance_refreshes_for_the_same_late_year(board, tmp_path):
    board(_tax(900.0, 2025))
    out = _run(tmp_path, [_tax_scrape(950.0, 2025)])
    row = _rows()[0]
    assert out["changed"]["raw:tax_owed"] == 1
    assert row["raw"]["tax_owed"]["balance"] == 950.0
    assert row["raw"]["nc_county_pdf_delinquent_tax"]["total_due"] == 950.0


@pytest.mark.parametrize("year,why", [(2024, "older_year"), (2026, "bill_not_late"),
                                      (None, "blank_year")])
def test_tax_older_current_or_yearless_bill_is_not_taken(board, tmp_path, year, why):
    board(_tax(900.0, 2025))
    out = _run(tmp_path, [_tax_scrape(50.0, year)])
    row = _rows()[0]
    assert out["held"][why] >= 1
    assert row["raw"]["tax_owed"]["balance"] == 900.0
    assert row["raw"]["nc_county_pdf_delinquent_tax"]["total_due"] == 900.0


def test_verified_tax_is_kept(board, tmp_path):
    lead = _tax(900.0, 2025)
    lead.raw["tax_county_check"] = {"verdict": "stale", "checked_at": "2026-12-22T00:00:00Z"}
    board(lead)
    out = _run(tmp_path, [_tax_scrape(950.0, 2025)])
    assert out["held"]["verified_tax"] == 2 and _rows()[0]["raw"]["tax_owed"]["balance"] == 900.0


def _lien(lien_id, balance, **kw):
    block = {"sc_dor_tax_lien": {"lien_id": lien_id, "balance": balance}}
    base = dict(source="counties_sc.sc_dor_tax_lien", listing_type=ListingType.TAX_LIEN,
                state="SC", county="Greenville", case_number=None, sale_date=None,
                opening_bid=None, auction_status=None, owner_name="SOME OWNER", raw=block)
    base.update(kw)
    return _sale(**base)


def test_another_record_of_the_same_parcel_is_not_this_row(board, tmp_path):
    board(_lien("1", "100.00"))
    out = _run(tmp_path, [_lien("2", "900.00", last_seen=NEW).model_dump(mode="json")])
    assert out["unmatched"]["record_id"] == 1 and out["written"] == 0


def test_two_bills_of_one_day_do_not_pick_a_balance(board, tmp_path):
    board(_tax(900.0, 2025))
    out = _run(tmp_path, [_tax_scrape(950.0, 2025), _tax_scrape(20.0, 2025)])
    assert out["held"]["conflict_in_batch"] == 2
    assert _rows()[0]["raw"]["tax_owed"]["balance"] == 900.0


def test_yearless_total_with_a_bill_not_late_is_not_taken():
    hold = row_refresh._yearless_hold
    assert hold({"not_yet_late_years": [2026]}, None, {}) == "bill_not_late"
    assert hold({"years_delinquent": 0}, None, None) == "blank_year"
    assert hold({"years_delinquent": 2, "not_yet_late_years": []}, None, None) is None


def test_undo_leaves_a_field_changed_since(board, tmp_path):
    board(_sale())
    _run(tmp_path, [_scrape(opening_bid=6000.0)])
    key = board_db._light_key(_rows()[0])
    board_db.patch_existing_rows({key: {"opening_bid": 7777.0}}, {})
    out = R.undo(tmp_path / "undo.jsonl", apply=True)
    assert out["fields_changed_since"] == 1 and _rows()[0]["opening_bid"] == 7777.0
    assert _rows()[0]["last_seen"].startswith("2026-11-01")


def test_note_block_is_not_read_back_as_tax(board, tmp_path):
    from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
    board(_tax(900.0, 2025))
    _run(tmp_path, [_tax_scrape(950.0, 2025)])
    li = Listing.model_validate(_rows()[0])
    enrich_tax_owed([li], today=NOW.date())
    assert li.raw["tax_owed"]["balance"] == 950.0


def test_transform_rows_refuses_identity_change(board):
    board(_sale())

    def plan(conn, shared):
        rec = next(iter(board_db.iter_records()))
        return {1: {**rec, "parcel_id": "1111-11-1111"}}

    with pytest.raises(ValueError):
        board_db.transform_rows(plan)


def test_batch_dir_excludes_court_index_and_cli_dry_run(board, tmp_path, capsys):
    from foreclosure_scraper import stealth_handoff_store as store
    docs = board(_sale())
    f = tmp_path / "rows.json"
    f.write_text(json.dumps([_scrape(opening_bid=6000.0),
                             _scrape(source="counties_sc.sc_coastal_rosters")]))
    rows, problems = R.read_inputs([f], [tmp_path / "nowhere"], ["sc_coastal_rosters"])
    assert len(rows) == 1 and problems and store.read_manifest(tmp_path / "nowhere") is None
    assert R.main(["--load-json", str(f), "--docs", str(docs)]) == 0
    assert "\nDRY RUN: {" in capsys.readouterr().out
    assert _rows()[0]["opening_bid"] == 5000.0


@pytest.mark.parametrize("kw", [
    {"source": "national.landwatch"},
    {"source": "national.zillow_foreclosures"},
    {"raw": {"board_category": "listed_for_sale"}},
    {"raw": {"board_category": "bank_owned"}},
    {"listing_type": ListingType.REO},
])
def test_asking_price_is_never_written_as_a_bid(board, tmp_path, kw):
    board(_sale(opening_bid=None, **kw))
    cand = {k: v for k, v in kw.items() if k != "raw"}
    out = _run(tmp_path, [_scrape(opening_bid=225000.0, **cand)])
    assert out["held"]["asking_price_not_a_bid"] == 1 and out["written"] == 0
    assert _rows()[0]["opening_bid"] is None


def test_asking_price_already_kept_as_list_price_does_not_hold(board, tmp_path):
    board(_sale(source="national.landwatch", opening_bid=None, raw={"list_price": 225000.0}))
    out = _run(tmp_path, [_scrape(source="national.landwatch", opening_bid=225000.0)])
    assert not out["held"] and _rows()[0]["opening_bid"] is None
    assert _rows()[0]["last_seen"].startswith("2026-12-20")


def test_held_change_keeps_last_seen_and_an_older_read_cannot_undo(board, tmp_path):
    board(_sale(source="national.landwatch"))
    out = _run(tmp_path, [_scrape(source="national.landwatch", opening_bid=9000.0,
                                  sale_date=datetime(2027, 1, 15))])
    row = _rows()[0]
    assert out["last_seen_kept"] == 1 and row["opening_bid"] == 5000.0
    assert row["sale_date"].startswith("2027-01-15") and row["last_seen"].startswith("2026-11-01")
    _run(tmp_path, [_scrape(source="national.landwatch", sale_date=datetime(2027, 3, 1),
                            last_seen=datetime(2026, 12, 1))])
    assert _rows()[0]["sale_date"].startswith("2027-01-15")


@pytest.mark.parametrize("blank_field", ["sale_date", "opening_bid", "auction_status"])
def test_field_not_re_reported_keeps_last_seen(board, tmp_path, blank_field):
    board(_sale())
    out = _run(tmp_path, [_scrape(**{blank_field: None})])
    assert out["held"]["not_re_reported"] == 1 and out["written"] == 0
    assert _rows()[0]["last_seen"].startswith("2026-11-01")


LP = "counties_nc.nc_ecourts_lis_pendens"


def _lp(**kw) -> Listing:
    base = dict(source=LP, listing_type=ListingType.LIEN_CLAIM, sale_date=None,
                opening_bid=None, auction_status=None,
                raw={"nc_ecourts": {"cause": "CV - Claim of Lien", "judgmentId": 1,
                                    "civilJudgmentStatus": None}})
    base.update(kw)
    return _sale(**base)


@pytest.mark.parametrize("raw,why", [
    ({}, "status_without_block"),
    ({"nc_ecourts": {"judgmentId": 1, "civilJudgmentStatus": None}}, "status_without_block"),
    ({"nc_ecourts": {"judgmentId": 2, "civilJudgmentStatus": "Canceled"}}, "other_judgment"),
])
def test_cancelled_is_not_filled_without_its_block(board, tmp_path, raw, why):
    board(_lp())
    out = _run(tmp_path, [_lp(auction_status="cancelled", raw=raw,
                              last_seen=NEW).model_dump(mode="json")])
    assert out["held"][why] == 1 and out["written"] == 0
    assert _rows()[0]["auction_status"] is None


def test_cancelled_is_filled_with_its_block_and_undone(board, tmp_path):
    board(_lp())
    before = _rows()
    block = {"judgmentId": 1, "civilJudgmentStatus": "Canceled"}
    _run(tmp_path, [_lp(auction_status="cancelled", raw={"nc_ecourts": block},
                        last_seen=NEW).model_dump(mode="json")])
    row = _rows()[0]
    assert row["auction_status"] == "cancelled"
    assert row["raw"]["nc_ecourts"]["civilJudgmentStatus"] == "Canceled"
    assert row["raw"]["nc_ecourts"]["cause"] == "CV - Claim of Lien"
    R.undo(tmp_path / "undo.jsonl", apply=True)
    assert _rows() == before


@pytest.mark.parametrize("verdict,status", [("confirmed", None), ("stale", "cancelled")])
def test_cancelled_against_a_court_verification(board, tmp_path, verdict, status):
    rec = [{"signal": "nc_ecourts_case", "verdict": verdict,
            "checked_at": "2026-12-22T00:00:00Z", "expires_at": "2027-01-22T00:00:00Z"}]
    board(_lp(raw={"verification": rec,
                   "nc_ecourts": {"judgmentId": 1, "civilJudgmentStatus": "Active"}}))
    block = {"judgmentId": 1, "civilJudgmentStatus": "Canceled"}
    _run(tmp_path, [_lp(auction_status="cancelled", raw={"nc_ecourts": block},
                        last_seen=NEW).model_dump(mode="json")])
    row = _rows()[0]
    assert row["auction_status"] == status
    assert row["raw"]["nc_ecourts"]["civilJudgmentStatus"] == ("Canceled" if status else "Active")
