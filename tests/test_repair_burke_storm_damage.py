"""The Burke storm-damage parcel repair must only touch junk record numbers and must never
trust a parcel whose own situs disagrees with the lead's street address."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from repair_burke_storm_damage_parcels import addresses_agree, is_junk_burke_id  # noqa: E402

SRC = "counties_nc.burke_storm_damage"


def test_short_record_numbers_on_the_storm_source_are_junk():
    for pid in ("1", "4821", "99999", "123456"):
        assert is_junk_burke_id(SRC, "NC", "Burke", pid)


def test_real_pins_and_other_sources_and_counties_are_left_alone():
    assert not is_junk_burke_id(SRC, "NC", "Burke", "2711234567")          # a real 10-digit PIN
    assert not is_junk_burke_id(SRC, "NC", "Burke", "")
    assert not is_junk_burke_id(SRC, "NC", "Burke", None)
    assert not is_junk_burke_id("counties_nc.nc_ptscloud_delinquent_tax", "NC", "Burke", "4821")
    assert not is_junk_burke_id(SRC, "NC", "Caldwell", "4821")
    assert not is_junk_burke_id(SRC, "SC", "Burke", "4821")
    assert not is_junk_burke_id(SRC, "NC", "Burke", "12AB")                # not all digits


def test_same_house_number_and_a_shared_street_word_agrees():
    assert addresses_agree("101 Woodsway Ln", "101 WOODSWAY LN")
    assert addresses_agree("2201 N Main St", "2201 MAIN ST")               # direction and suffix ignored
    assert addresses_agree("55 Old Mill Rd, Morganton", "55 OLD MILL ROAD")


def test_a_neighbours_parcel_does_not_agree():
    assert not addresses_agree("101 Woodsway Ln", "103 WOODSWAY LN")       # wrong house number
    assert not addresses_agree("101 Woodsway Ln", "101 CEDAR CT")          # right number, wrong street


def test_a_missing_side_never_agrees():
    assert not addresses_agree("", "101 WOODSWAY LN")
    assert not addresses_agree("101 Woodsway Ln", None)
    assert not addresses_agree("Woodsway Ln", "101 WOODSWAY LN")           # no house number to compare


import sqlite3  # noqa: E402

from repair_burke_storm_damage_parcels import resolve_by_address  # noqa: E402


def _cache(rows):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE parcels (id TEXT, address TEXT)")
    con.executemany("INSERT INTO parcels VALUES (?, ?)", rows)
    return con


def test_a_unique_address_match_resolves_to_the_10_digit_pin():
    con = _cache([("2711234567", "101 WOODSWAY LN"), ("271123456700000", "101 WOODSWAY LN"),
                  ("2711999999", "103 WOODSWAY LN")])
    assert resolve_by_address(con, "101 Woodsway Ln") == ("unique", "2711234567")


def test_two_parcels_at_one_address_is_ambiguous_not_guessed():
    con = _cache([("2711234567", "101 N MAIN ST"), ("2711234568", "101 S MAIN ST")])
    assert resolve_by_address(con, "101 Main St")[0] == "ambiguous"


def test_no_matching_parcel_and_no_street_are_reported_not_resolved():
    con = _cache([("2711234567", "101 WOODSWAY LN")])
    assert resolve_by_address(con, "500 Nowhere Rd") == ("none", None)
    assert resolve_by_address(con, "Woodsway Ln") == ("no_street", None)
    assert resolve_by_address(con, "") == ("no_street", None)


# --------------------------------------------------------------------------- #
# --apply: streamed rewrite (2026-12-14)
# --------------------------------------------------------------------------- #

import repair_burke_storm_damage_parcels as B  # noqa: E402


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _row(i, parcel_id, street_address, raw=None):
    return {"state": "NC", "county": "Burke", "parcel_id": parcel_id,
            "street_address": street_address, "zip_code": "28655", "case_number": None,
            "source_url": f"https://example.test/{i}", "source": SRC,
            "raw": raw if raw is not None else {}}


def test_apply_resolves_unique_matches_and_leaves_ambiguous_and_none_alone(monkeypatch, tmp_path):
    rows = [
        _row(1, "4821", "101 Woodsway Ln"),           # resolves uniquely
        _row(2, "4822", "101 Main St"),                # ambiguous: two parcels at that address
        _row(3, "4823", "500 Nowhere Rd"),              # no match
        _row(4, "2711234567", "999 Real Pin Ave"),      # not junk at all: real 10-digit PIN
    ]
    con = _cache([("2711234567", "101 WOODSWAY LN"), ("271123456700000", "101 WOODSWAY LN"),
                  ("2711111111", "101 N MAIN ST"), ("2711111112", "101 S MAIN ST")])
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(B, "_connect", lambda: con)
    monkeypatch.setattr(sys, "argv", ["repair_burke_storm_damage_parcels.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    rc = B.main()
    assert rc == 0
    patches = captured["patches"]
    assert len(patches) == 1
    patch = next(iter(patches.values()))
    assert patch["parcel_id"] == "2711234567"
    assert patch["raw"] == {"parcel_from_geo": {"source": "burke_cache_situs_address",
                                                 "verified": "address_exact"}}
    backups = list((tmp_path / "backups").glob("burke_storm_damage_record_ids_*.json"))
    assert len(backups) == 1
    import json
    stash = json.loads(backups[0].read_text())
    assert len(stash) == 1
    assert next(iter(stash.values())) == {
        "street": "101 Woodsway Ln", "old_parcel_id": "4821", "new_pin": "2711234567"}


def test_apply_preserves_other_raw_keys_via_the_one_level_merge(monkeypatch, tmp_path):
    """The patch only ever carries raw['parcel_from_geo'] -- patch_existing_rows merges
    'raw' one level deep, so a sibling raw key (divorce, distress_stack, ...) already on
    the stored row survives untouched. This test only checks the patch SHAPE (one key,
    no others); the merge itself is patch_existing_rows's own contract, exercised in its
    own tests."""
    rows = [_row(1, "4821", "101 Woodsway Ln", raw={"divorce": {"filed": True}})]
    con = _cache([("2711234567", "101 WOODSWAY LN")])
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(B, "_connect", lambda: con)
    monkeypatch.setattr(sys, "argv", ["repair_burke_storm_damage_parcels.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    captured = {}
    monkeypatch.setattr(B, "patch_existing_rows",
                         lambda patches, summary, docs_dir: captured.update(patches=patches) or
                         {"applied": len(patches)})
    rc = B.main()
    assert rc == 0
    patch = next(iter(captured["patches"].values()))
    assert set(patch["raw"].keys()) == {"parcel_from_geo"}     # divorce is never in the patch


def test_dry_run_takes_the_dry_run_path_not_apply(monkeypatch):
    """_dry_run() keeps its own lazy, zero-argument iter_board_rows() call (unchanged,
    already safe) -- stub the whole function rather than try to intercept that import,
    or this falls through to the real 913,536-row board (safe but slow)."""
    called = {"dry_run": False}

    def _stub_dry_run():
        called["dry_run"] = True
        return 0

    def _boom(*a, **kw):
        raise AssertionError("--apply path must not run on a dry run")

    monkeypatch.setattr(B, "_dry_run", _stub_dry_run)
    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    monkeypatch.setattr(B, "board_lock", _boom)
    monkeypatch.setattr(sys, "argv", ["repair_burke_storm_damage_parcels.py"])
    rc = B.main()
    assert rc == 0 and called["dry_run"] is True


def test_nothing_to_resolve_skips_the_lock_and_writes_no_backup(monkeypatch, tmp_path):
    rows = [_row(1, "4823", "500 Nowhere Rd")]       # resolves to "none"
    con = _cache([("2711234567", "101 WOODSWAY LN")])
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(B, "_connect", lambda: con)
    monkeypatch.setattr(sys, "argv", ["repair_burke_storm_damage_parcels.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    def _boom(*a, **kw):
        raise AssertionError("must not be called when there is nothing to resolve")

    monkeypatch.setattr(B, "board_lock", _boom)
    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0
    assert not (tmp_path / "backups").exists()


def test_shared_dedupe_key_drops_both_candidates(monkeypatch, tmp_path):
    import copy
    a = _row("dup", "4821", "101 Woodsway Ln")
    a["source_url"] = "https://example.test/shared"
    b = copy.deepcopy(a)
    b["source"] = SRC + "_resurvey"      # still contains "burke_storm_damage": still a candidate
    con = _cache([("2711234567", "101 WOODSWAY LN")])
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([a, b]))
    monkeypatch.setattr(B, "_connect", lambda: con)
    monkeypatch.setattr(sys, "argv", ["repair_burke_storm_damage_parcels.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called with zero patches")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0
