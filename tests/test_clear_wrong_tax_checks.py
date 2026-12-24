"""scripts/clear_wrong_tax_checks.py: which checks are taken back, and what the row looks like after."""
import copy
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clear_wrong_tax_checks as K  # noqa: E402

SRC = "counties_nc.nc_ptscloud_delinquent_tax"


def rec(verifier=K.PTS, verdict="confirmed", **ev):
    return {"signal": "tax_lien", "verifier": verifier, "verifier_version": "v1", "verdict": verdict,
            "checked_at": "2026-12-20T00:00:00Z", "evidence": ev}


def roll_row(num="12962", verification=None, **raw):
    return {"source": SRC, "source_url": "https://x/", "listing_type": "tax_lien", "state": "NC",
            "county": "Hyde", "owner_name": "TESTOWNER ALPHA", "parcel_id": None,
            "raw": dict({"nc_ptscloud_delinquent_tax": {"parcel_raw": num, "amount_due": "150.00", "tax_year": "2023"},
                         "verification": verification or []}, **raw)}


def test_a_check_of_another_rows_parcel_is_a_victim_and_the_rows_own_is_not():
    other = rec(tax_parcel="99999", tax_parcel_from="row_parcel")
    own = rec(tax_parcel="12-962", tax_parcel_from="row_parcel")
    assert K.shared_key_victim(roll_row(), other)
    assert not K.shared_key_victim(roll_row(), own)
    assert not K.shared_key_victim(dict(roll_row(), parcel_id="77"), other)          # has a board parcel: not this defect
    assert not K.shared_key_victim(roll_row(), rec(verdict="unconfirmed", tax_parcel="99999"))
    assert not K.shared_key_victim(roll_row(), rec(K.ROWAN, tax_parcel="99999"))
    by_address = rec(tax_parcel="99999", tax_parcel_from="address_search", address_relation="match")
    assert not K.shared_key_victim(roll_row(), by_address)
    # the number the check itself wrote into tax_owed is not "the row's own number"
    stamped = roll_row(tax_owed={"parcel": "99999", "basis": "county_site_verified"})
    assert K.shared_key_victim(stamped, other)


def test_clearing_takes_only_the_wrong_check_and_what_it_wrote():
    wrong = rec(tax_parcel="99999", total_delinquent=1915.45)
    keep = {"signal": "bankruptcy_stay", "verdict": "refuted", "checked_at": "2026-12-01T00:00:00Z"}
    row = roll_row(verification=[keep, wrong],
                   tax_owed={"balance": 1915.45, "year": 2023, "basis": "county_site_verified", "parcel": "99999"},
                   tax_county_check={"verdict": "confirmed"}, tax_aging_high=True,
                   amount_owed={"source": "tax_owed", "amount": 1915.45}, comps={"n": 3})
    before = copy.deepcopy(row)
    raw = K.cleared_raw(row, wrong, "shared_key", date(2026, 12, 24))
    assert row == before                                                      # works on a copy
    assert raw["verification"] == [keep] and "tax_county_check" not in raw
    assert (raw.get("tax_owed") or {}).get("balance") != 1915.45              # the other parcel's figure is gone
    assert (raw.get("tax_owed") or {}).get("basis") != "county_site_verified"
    assert raw["comps"] == {"n": 3}
    note = raw[K.NOTE]
    assert note["verdict_was"] == "confirmed" and note["verifier"] == K.PTS and "balance" not in note


def test_a_row_a_wrong_paid_answer_emptied_gets_its_own_roll_figure_read_again():
    wrong = rec(verdict="stale", tax_parcel="99999")
    row = roll_row(verification=[wrong], tax_county_check={"verdict": "stale"})
    raw = K.cleared_raw(row, wrong, "shared_key", date(2026, 12, 24))
    assert "verification" not in raw and "tax_county_check" not in raw
    assert K.tax_record(raw) is None


def test_supersede_touches_only_shared_rowan_figures_and_left_keys():
    class Led:
        rows = {}
    fig = {"delinquent_by_year": {"2025": 10.0}, "bills_checked": 2}
    led = Led()
    led.rows = {
        "parcel:nc:rowan:1": {"latest": rec(K.ROWAN, tax_parcel="1", **fig)},
        "parcel:nc:rowan:2": {"latest": rec(K.ROWAN, tax_parcel="2", **fig)},
        "parcel:nc:rowan:3": {"latest": rec(K.ROWAN, tax_parcel="3", delinquent_by_year={"2025": 77.0})},
        "parcel:nc:rowan:4": {"latest": dict(rec(K.ROWAN, tax_parcel="4", **fig), verifier_version="v2")},
        "row:left": {"latest": rec(tax_parcel="9")},
        "row:kept": {"latest": rec(tax_parcel="9")},
        "row:left2": {"latest": rec(verdict="unconfirmed")},
    }
    n = K.supersede(led, "2026-12-24T10:00:00Z", {"row:left", "row:left2"})
    gone = {k for k, e in led.rows.items() if "latest" not in e}
    assert gone == {"parcel:nc:rowan:1", "parcel:nc:rowan:2", "row:left"}
    assert led.rows["row:left"]["superseded"]["verdict"] == "confirmed"
    assert led.rows["row:left"]["recheck"]["marked_at"] == "2026-12-24T10:00:00Z"
    assert sum(n.values()) == 3
