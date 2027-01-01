"""Faults found in the 2026-12-31 audit of the callable rows. No real names or numbers."""
import csv
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import apply_callable_audit as A  # noqa: E402
import record_ledger_answers as R  # noqa: E402

from foreclosure_scraper import enrichment_voter_phone as V  # noqa: E402
from foreclosure_scraper.call_ready import call_ready  # noqa: E402
from foreclosure_scraper.dedupe import merge_rows  # noqa: E402
from foreclosure_scraper.models import Listing, hold_identity  # noqa: E402
from foreclosure_scraper.placeholder_twins import absorb_copies  # noqa: E402
from foreclosure_scraper.publish_internal import INTERNAL_BLOCKS  # noqa: E402
from foreclosure_scraper.situs_match import street_key  # noqa: E402
from foreclosure_scraper.verification import ledger as L  # noqa: E402
from foreclosure_scraper.web_artifact import _slim_raw  # noqa: E402

TODAY = date(2027, 1, 1)


def _row(owner="SAMPLE, PAT", parcel="P1", street="12 OAK ST", tier="A", owner_match="same", **raw):
    evidence = {"tax_parcel": "77", "owner_match": owner_match, "total_delinquent": 900.0,
                "years_delinquent": 3, "delinquent_by_year": {"2023": 300, "2024": 300, "2025": 300}}
    return {"owner_name": owner, "parcel_id": parcel, "street_address": street, "state": "NC",
            "county": "Buncombe", "listing_type": "tax_lien", "source": "test", "source_url": "https://x",
            "raw": {"verification": [{"signal": "tax_lien", "verdict": "confirmed", "evidence": evidence,
                                      "checked_at": "2026-12-30T00:00:00Z",
                                      "verifier": "tax_lien_buncombe", "verifier_version": "v9"}],
                    "call_ready": {"tier": tier, "unmet": []}, **raw}}


def test_a_state_and_zip_plus_four_is_not_a_road_number():
    assert street_key("10 MOUNT ELM RD SOMETOWN NC 28170-7118") == ("10", "MT ELM RD")
    assert street_key("12 NC 150 HWY") == ("12", "HWY 150")


def test_bills_in_another_name_are_not_a_call():
    stamp = {"row_owner": "SAMPLE, PAT", "checked_on": "2027-01-01"}
    assert "tax_bill_other_owner" in call_ready(_row(tax_bill_other_owner=stamp), TODAY)["unmet"]
    # the ledger's flag alone, or a stamp read against an owner the row no longer names: no hold
    assert "tax_bill_other_owner" not in call_ready(_row(owner_match="different"), TODAY)["unmet"]
    renamed = _row(owner="BILLED, LEE", tax_bill_other_owner=stamp)
    assert "tax_bill_other_owner" not in call_ready(renamed, TODAY)["unmet"]


def test_a_second_row_of_one_account_is_held_and_the_placed_one_kept():
    bare, placed = _row(parcel=None, street=None), _row()
    assert A.duplicates([(9, bare), (3, placed)]) == {9: 3}
    assert A.duplicates([(9, _row(owner="OTHER, LEE", parcel=None)), (3, placed)]) == {}
    got = call_ready(_row(call_duplicate_of={"id": 3}), TODAY)
    assert got["tier"] == "D" and "duplicate_row" in got["unmet"]


def test_plan_writes_only_rows_with_a_fault():
    other = {2: {"owner": "SAMPLE, PAT", "checked_on": "2027-01-01"}}
    plan = A.plan_rows({1: _row(), 2: _row(), 3: _row()}, {3: 1}, set(), {}, TODAY, other)
    assert {i for i, *_ in plan} == {2, 3}
    for _i, new, old, _why in plan:
        assert set(old) == set(new) and new["call_ready"]["tier"] == "D"


def test_a_number_many_surnames_list_is_blocked(tmp_path):
    with open(tmp_path / "ncvoter_t.txt", "w", encoding="latin-1", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["h"] * 26)
        for n, phone in [(n, "8282223333") for n in range(5)] + [(9, "8284445555")]:
            row = [""] * 26
            row[1], row[4], row[5], row[8], row[23] = "X", f"SUR{n}", "PAT", "A", phone
            w.writerow(row)
    assert V.shared_numbers(tmp_path, {"8282223333", "8284445555"}) == {"8282223333"}


def test_the_holds_survive_a_full_rewrite_and_are_not_published():
    raw = {"call_duplicate_of": {"id": 3}, "tax_bill_other_owner": {"row_owner": "SAMPLE, PAT"}}
    assert _slim_raw(raw) == raw
    assert set(raw) <= INTERNAL_BLOCKS


def test_the_kept_row_is_the_one_whose_address_the_bills_carry():
    wrong, right = _row(), _row(parcel=None)
    wrong["raw"]["verification"][0]["evidence"]["address_relation"] = "conflict"
    right["raw"]["verification"][0]["evidence"]["address_relation"] = "match"
    assert A.duplicates([(9, wrong), (3, right)]) == {9: 3}


def _listing(parcel=None, street="12 OAK ST", source="test", **raw):
    return Listing(source=source, source_url="https://x.invalid/1", listing_type="tax_lien",
                   state="NC", county="Buncombe", parcel_id=parcel, street_address=street,
                   owner_name="SAMPLE, PAT", raw=raw)


def test_a_merged_pair_is_callable_again_whichever_side_is_the_base():
    held, kept = _listing(), _listing(parcel="P1")
    held.raw["call_duplicate_of"] = {"id": 3, "held": hold_identity(held), "keeper": hold_identity(kept)}
    for merged in (held.merge(kept), kept.merge(held), merge_rows(held, kept), merge_rows(kept, held),
                   absorb_copies(held, [kept])[0]):
        assert "call_duplicate_of" not in merged.raw
    assert "call_duplicate_of" in held.raw      # the inputs are not changed
    assert "call_duplicate_of" not in _listing(call_duplicate_of={"id": 3}).merge(kept).raw


def test_the_hold_stays_when_the_held_row_is_only_seen_again():
    held, kept = _listing(), _listing(parcel="P1")
    held.raw["call_duplicate_of"] = {"id": 3, "held": hold_identity(held), "keeper": hold_identity(kept)}
    assert "call_duplicate_of" in _listing().merge(held).raw
    assert "call_duplicate_of" in held.merge(_listing()).raw


def test_recorded_answers_reach_the_ledger_and_can_be_undone(tmp_path):
    def entry(verdict, when):
        latest = {"signal": "tax_lien", "verdict": verdict, "evidence": {}, "checked_at": when,
                  "verifier": "tax_lien_buncombe", "verifier_version": "v6", "source": "x"}
        return {"keys": ["parcel:NC:buncombe:p1"], "latest": latest, "history": [], "checks": 1}

    old = entry("confirmed", "2026-12-18T00:00:00Z")
    L.Ledger("tax_lien", {"parcel:NC:buncombe:p1": old}).save(tmp_path / "tax_lien.json")
    new = L.Ledger("tax_lien", {"parcel:NC:buncombe:p1": entry("stale", "2027-01-01T00:00:00Z")})
    changes, undo = R.record(tmp_path, new, True)
    assert changes == [("confirmed 2026-12-18", "stale 2027-01-01")]
    R.restore(tmp_path, "tax_lien", undo)
    got = L.Ledger.load("tax_lien", tmp_path).rows["parcel:NC:buncombe:p1"]
    assert got["latest"]["verdict"] == "confirmed"
