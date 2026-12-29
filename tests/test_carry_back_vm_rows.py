"""scripts/carry_back_vm_rows.py: VM rows, card values and tax files carried back to the Mac."""
from __future__ import annotations

import gzip
import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

REPO = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 28)


def _tool():
    spec = importlib.util.spec_from_file_location("carry_back_vm_rows",
                                                  REPO / "scripts" / "carry_back_vm_rows.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod      # the history workers pickle functions by module name
    spec.loader.exec_module(mod)
    return mod


T = _tool()


def _rec(i: int, **kw) -> dict:
    base = dict(source="src.a", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="SC", county="Newberry",
                parcel_id=f"{1000 + i}", street_address=f"{i + 1} Main St", owner_name="OWNER A",
                first_seen="2026-12-28T00:00:00")
    base.update(kw)
    return wa._to_dict(Listing(**base))


def _row(i: int, rec: dict) -> dict:
    return {"source_id": i, "key": board_db._light_key(rec), "rec": rec}


def _board(path: Path, recs: list[dict]) -> Path:
    conn = board_db.connect(path)
    with board_db.closing(conn):
        shared = board_db._Shared(conn)
        with board_db.write_txn(conn):
            for r in recs:
                board_db._insert(conn, json.loads(json.dumps(r, default=str)), shared)
    return path


def _docs(path: Path) -> list[dict]:
    conn = T.ro(path)
    out = [json.loads(d) for (d,) in conn.execute("SELECT doc FROM listings ORDER BY id")]
    conn.close()
    return out


def test_rows_that_must_not_come_back_are_held():
    junk = _rec(1, parcel_id=None, street_address=None, owner_name=None, case_number="24CP1")
    dead = _rec(2, auction_status="cancelled")
    not_lead = _rec(3, raw={"not_a_lead_reason": "civil case"})
    removed = _rec(4)
    old = _rec(5, first_seen="2026-10-06T00:00:00")
    current_year = _rec(6, listing_type=ListingType.TAX_LIEN,
                        raw={"tax_owed": {"year": 2026, "balance": 10}})
    paid_lien = _rec(7, raw={"sc_dew_lien_registry": {"balance": 0}})
    good = _rec(8)
    rows = [_row(i, r) for i, r in enumerate(
        [junk, dead, not_lead, removed, old, current_year, paid_lien, good, good])]
    keep, why = T.select_rows(rows, {3: "abc"}, "2026-12-21", TODAY)
    assert [d["source_id"] for d in keep] == [7]
    assert why == {"no_address_no_parcel_no_owner": 1, "terminal_status": 1, "not_a_lead": 1,
                   "mac_once_had_it_removed_or_rekeyed": 1, "first_seen_before_split": 1,
                   "current_year_tax_only": 1, "lien_with_no_balance": 1, "exact_copy_in_file": 1}


def test_history_finds_rows_in_a_checkpoint_and_in_a_removal_file(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    was, removed, new = _rec(1), _rec(2), _rec(3)
    with gzip.open(repo / "docs" / "listings_part_000.json.gz", "wt") as f:
        json.dump([was], f)
    for cmd in (["init", "-q"], ["add", "docs"],
                ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "c"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    gone = tmp_path / "removed.jsonl"
    gone.write_text(json.dumps({"id": 9, "row": removed}) + "\n")
    found, scanned = T.history([_row(1, was), _row(2, removed), _row(3, new)], ["HEAD"], [gone],
                               repo, workers=1)
    assert found == {1: "HEAD", 2: "removed.jsonl"}
    assert scanned == {"HEAD": 1}


def test_rows_dry_run_writes_nothing_and_apply_appends_with_undo(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    board = _board(tmp_path / "b.db", [_rec(1)])
    monkeypatch.setenv(board_db.ENV, str(board))
    rows = [_row(1, _rec(1)), _row(2, _rec(2))]
    undo = tmp_path / "undo.json"
    assert T.append_rows(rows, board, undo, apply=False)["to_append"] == 1
    assert len(_docs(board)) == 1 and not undo.exists()
    assert T.append_rows(rows, board, undo, apply=True)["appended"] == 1
    assert len(_docs(board)) == 2 and undo.exists()


def _card(addr: str, parcel: str, **kw) -> dict:
    base = dict(state="card", address_on_card=True, market_value=90000.0, county="Newberry",
                street_address=addr, ts=1797892903,
                url=f"https://example.test/a?KeyValue={parcel}")
    base.update(kw)
    return base


def test_card_values_go_only_to_the_matching_empty_row(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    board = _board(tmp_path / "b.db", [
        _rec(1, parcel_id="343-3-4-39"),
        _rec(2, parcel_id="111-1", market_value=50000.0),
        _rec(3, parcel_id="222-2"),
        _rec(4, parcel_id="333-3"),
    ])
    monkeypatch.setenv(board_db.ENV, str(board))
    res = [_card("2 Main St", "343-3-4-39"), _card("3 Main St", "111-1"),
           _card("4 Main St", "999-9"), _card("5 Main St", "333-3", address_on_card=False),
           _card("6 Main St", "1", state="ambiguous", market_value=None)]
    conn = T.ro(board)
    patches, stats = T.plan_values(res, conn)
    conn.close()
    assert stats["rows_to_patch"] == 1
    assert stats["held"] == {"row_already_has_value": 1, "parcel_differs_from_card": 1,
                             "card_address_unconfirmed": 1, "no_card": 1}
    undo = tmp_path / "u.json"
    assert T.apply_values(patches, board, undo)["applied"] == 1
    got = _docs(board)
    assert got[0]["market_value"] == 90000.0
    assert got[0]["raw"]["qpublic_card_value"]["matched_on"] == "county+street_address"
    assert [d.get("market_value") for d in got[1:]] == [50000.0, None, None]
    with pytest.raises(FileExistsError):
        T.apply_values(patches, board, undo)


def _bill(parcel: str, year: int) -> dict:
    return {"_county": "Burke", "AbstractType": "REI", "ParcelNumber": parcel,
            "IDHash": f"{parcel}-{year}", "Year": year, "Bill": f"{parcel}-{year}",
            "OwnerName1": "OWNER A", "Values": {"AmountDue": 100.0},
            "SitusAddress": {"Line1": "1 MAIN ST"}}


def test_tax_files_drop_parcels_that_owe_only_the_current_year(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("".join(json.dumps(b) + "\n" for b in
                         [_bill("1", 2026), _bill("2", 2025), _bill("2", 2026)]))
    rows, stats = T.tax_rows([f], TODAY)
    assert stats["Burke"] == {"bills": 3, "parcels": 2, "current_year_only_dropped": 1,
                              "parcels_with_a_late_year": 1}
    assert [d["rec"]["parcel_id"] for d in rows] == ["2"]


def test_junk_and_bare_tax_rows_are_held():
    header = _rec(1, parcel_id="NUMBER", street_address=None, owner_name=None)
    bare = _rec(2, listing_type=ListingType.TAX_LIEN, street_address=None, owner_name=None)
    with_amount = _rec(3, listing_type=ListingType.TAX_SALE, street_address=None,
                       owner_name=None, raw={"tax_owed": {"balance": 431.82}})
    with_year = _rec(4, listing_type=ListingType.TAX_SALE, street_address=None, owner_name=None,
                     raw={"marion_tax_sale_advertisement": {"tax_year": 2025}})
    with_owner = _rec(5, listing_type=ListingType.TAX_SALE, street_address=None)
    assert T.hold_reason(header, TODAY) == "parcel_id_without_digit"
    assert T.hold_reason(bare, TODAY) == "tax_row_with_no_owner_address_year_or_amount"
    for r in (with_amount, with_year, with_owner):
        assert T.hold_reason(r, TODAY) is None


def test_disabled_unknown_and_sold_comp_rows_are_held_until_released():
    rows = [_row(1, _rec(1, source="src.off")), _row(2, _rec(2, source="src.gone")),
            _row(3, _rec(3, raw={"sold_comp": True})), _row(4, _rec(4))]
    gate = {"known": frozenset({"src.a", "src.off"}), "disabled": frozenset({"src.off"})}
    keep, why = T.select_rows(rows, {}, "", TODAY, **gate)
    assert [d["source_id"] for d in keep] == [4]
    assert why == {"disabled_source": 1, "source_not_in_scraper_code": 1, "sold_comp": 1}
    keep, _ = T.select_rows(rows, {}, "", TODAY, allowed=frozenset({"src.off"}),
                            allow_sold=True, **gate)
    assert [d["source_id"] for d in keep] == [1, 3, 4]
    assert T.held_sources(rows, gate["known"], gate["disabled"], frozenset()) == {
        "src.off": 1, "src.gone": 1}


def test_the_sources_the_code_disables_are_read_from_the_scraper_classes():
    known, disabled = T.source_registry()
    assert {"counties_sc.sc_dew_lien_registry", "counties_sc.sc_tax_delinquent",
            "counties_sc.beaufort_flc", "national.landsofamerica"} <= disabled
    assert set(T.WILDFIRE_SLUGS.values()) <= known - disabled


def test_the_card_value_note_survives_a_listing_rewrite():
    block = {"market_value": 90000.0, "matched_on": "county+street_address"}
    assert _rec(1, raw={"qpublic_card_value": block})["raw"]["qpublic_card_value"] == block


def test_the_documented_array_command_runs_in_zsh(tmp_path):
    zsh = shutil.which("zsh")
    if not zsh:
        pytest.skip("no zsh")
    cmd = 'T=("$1" "$2"); "${T[@]}" --help'
    got = subprocess.run([zsh, "-f", "-c", cmd, "zsh", sys.executable,
                          str(REPO / "scripts" / "carry_back_vm_rows.py")],
                         capture_output=True, text=True)
    assert got.returncode == 0 and "pull" in got.stdout
