"""scripts/clear_borrowed_fallback_tax.py: which rows carry a withdrawn parcel's bill, and what goes."""
import importlib.util
from datetime import date
from pathlib import Path

from foreclosure_scraper.board_db import DELETE_RAW_FIELD

_spec = importlib.util.spec_from_file_location(
    "clear_borrowed_fallback_tax", Path(__file__).resolve().parents[1] / "scripts/clear_borrowed_fallback_tax.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def row(owner, balance=99.73, parcel_id=None, **raw):
    base = {"parcel_withdrawn_fallback_point": {"parcel_id": "8821", "reason": "shared_point"},
            "tax_owed": {"balance": balance, "kind": "delinquent_tax", "year": 2025, "basis": "own_record",
                         "source": "nc_ecourts_judgments"},
            "amount_owed": {"value": balance, "source": "tax_owed"},
            "tax_aging_surfaced": {"tax_year": 2025, "source": "tax_owed"}, "comps": {"n": 3}}
    base.update(raw)
    return {"state": "NC", "county": "Cleveland", "source": "nc_ecourts_judgments", "owner_name": owner,
            "parcel_id": parcel_id, "raw": base}


def groups_of(rows):
    g = {}
    for i, r in enumerate(rows):
        k, _ = M.candidate(r)
        if k:
            g.setdefault(k, []).append((i, M.owner_key(r)))
    return g


def test_one_bill_on_three_owners_is_proven():
    ok, no = M.proven(groups_of([row("A ONE"), row("B TWO"), row("C THREE")]))
    assert ok == {0, 1, 2} and not no


def test_two_rows_or_one_owner_is_not_proof():
    ok, no = M.proven(groups_of([row("A ONE"), row("B TWO")]))
    assert not ok and len(no) == 2
    ok, no = M.proven(groups_of([row("A ONE"), row("A ONE"), row("A. One")]))
    assert not ok and len(no) == 3


def test_rows_left_alone():
    assert M.candidate(row("A", parcel_id="8821"))[1] == "the row's parcel is the withdrawn parcel"
    backed = row("A", my_roll={"amount_due": 99.73})
    assert M.candidate(backed)[1] == "a block on the row states the balance"
    verified = row("A"); verified["raw"]["tax_owed"]["basis"] = "county_site_verified"
    assert M.candidate(verified)[0] is None and M.candidate(verified)[1]
    lien = row("A"); lien["raw"]["tax_owed"]["kind"] = "state_tax_lien"
    assert M.candidate(lien)[0] is None and M.candidate(lien)[1]
    plain = row("A"); del plain["raw"]["parcel_withdrawn_fallback_point"]
    assert M.candidate(plain) == (None, None)


def test_a_row_resolved_to_another_parcel_still_counts():
    assert M.candidate(row("A", parcel_id="46176"))[0] is not None


def test_cleared_removes_only_the_bill_and_what_came_from_it():
    r = row("A")
    patch = M.cleared(r["raw"], date(2026, 12, 24), (47, 30))
    assert patch["tax_owed"] is DELETE_RAW_FIELD and patch["amount_owed"] is DELETE_RAW_FIELD
    assert patch["tax_aging_surfaced"] is DELETE_RAW_FIELD and "comps" not in patch
    note = patch["parcel_withdrawn_fallback_point"]
    assert note["parcel_id"] == "8821" and note["tax_removed"]["balance"] == 99.73
    assert note["tax_removed"]["keys"] == ["amount_owed", "tax_aging_surfaced", "tax_owed"]
    assert "tax_owed" in r["raw"]


def test_an_amount_owed_from_a_judgment_stays():
    r = row("A", amount_owed={"value": 5000, "source": "judgment"})
    assert "amount_owed" not in M.cleared(r["raw"], date(2026, 12, 24), (3, 2))


def test_roll_backed_note_names_the_roll_row_and_needs_no_withdrawn_note():
    r = row("A"); del r["raw"]["parcel_withdrawn_fallback_point"]
    patch = M.cleared(r["raw"], date(2026, 12, 24), (27, 20), {"id": 146871, "parcel": "R045", "owner": "x"})
    assert patch["tax_owed"] is DELETE_RAW_FIELD and "parcel_withdrawn_fallback_point" not in patch
    assert "146871" in patch["tax_owed_removed"]["why"] and patch["tax_owed_removed"]["removed_balance"] == 99.73
    assert "balance" not in patch["tax_owed_removed"] and "year" not in patch["tax_owed_removed"]


def test_registry_rows_with_an_unsourced_shared_figure():
    import sqlite3, json, types
    from foreclosure_scraper import enrichment_tax_owed as E
    conn = sqlite3.connect(":memory:")
    conn.execute("create table listings (id integer primary key, dedupe_key, state, county, source, parcel_id, doc)")
    def put(i, owner, src="counties_generic.liensnc", extra=None, bal=198.73):
        raw = {"liensnc": {"entry_number": str(i)}, "amount_owed": {"value": bal, "source": "tax_owed"},
               "tax_owed": {"balance": bal, "kind": "delinquent_tax", "year": None, "basis": "own_record", "source": src}}
        raw.update(extra or {})
        conn.execute("insert into listings values (?,?,?,?,?,?,?)", (i, f"k{i}", "NC", "Carteret", src, f"P{i}",
                     json.dumps({"owner_name": owner, "raw": raw})))
    for i in range(1, 7):
        put(i, f"OWNER {i}")
    put(7, "OWNER 7", extra={"some_tax_roll": {"total_due": 198.73}})          # a block states it
    put(8, "OWNER 8", src="counties_nc.other_list")                             # not a registry row
    ok, left, shared = M.registry_unsourced(conn, "NC,Carteret,198.73")
    assert sorted(ok) == [1, 2, 3, 4, 5, 6] and shared == (6, 6)
    assert "states the balance" in left[7] and "registry" in left[8]
    led = types.SimpleNamespace(find_row=lambda row: ("k", {"latest": {"verdict": "confirmed"}}) if row["owner_name"] == "OWNER 2" else (None, None))
    ok2, left2, _ = M.registry_unsourced(conn, "NC,Carteret,198.73", led)
    assert 2 not in ok2 and "county has answered" in left2[2]
    patch = M.cleared(ok[1][1]["raw"], M.date(2026, 12, 24), shared, {"registry": True})
    note = patch["tax_owed_removed"]
    assert note["removed_balance"] == 198.73 and "balance" not in note and "6 registry rows of 6 owners" in note["why"]
    after = {k: v for k, v in ok[1][1]["raw"].items() if patch.get(k) is not M.DELETE_RAW_FIELD}; after["tax_owed_removed"] = note
    assert "tax_owed" not in after and "amount_owed" not in after
    li = types.SimpleNamespace(raw=after, source="counties_generic.liensnc", state="NC", county="Carteret", parcel_id="P1")
    assert E._extract_passes(li) == (None, None, None)                           # nothing reads it back
    # one owner with several filings is not proof
    conn.execute("delete from listings")
    for i in range(1, 8):
        put(i, "ONE OWNER")
    assert M.registry_unsourced(conn, "NC,Carteret,198.73")[0] == {}
