"""scripts/sc_tax_list_check.py: Greenville / Greenwood status from county lists (made-up rows)."""
import contextlib
import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

from test_board_db import _id_of, _lead, boards  # noqa: F401  (fixture)

from foreclosure_scraper import board_db
from foreclosure_scraper.call_ready import tax_fact
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.tax_binding import restore_verified_tax

_spec = importlib.util.spec_from_file_location(
    "sc_tax_list_check", Path(__file__).resolve().parent.parent / "scripts" / "sc_tax_list_check.py")
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)


def _bill(year=2026, tax=100.0, paid_on=None):
    return {"year": year, "tax": tax, "paid_on": paid_on}


def _judge(bills, day=DAY, hist=(), hist_date=None):
    return S.judge(list(bills), day, list(hist), hist_date, source="s", verifier="tax_list_greenville")


def test_unpaid_current_bill_is_not_yet_due_and_expires_when_it_turns_late():
    r = _judge([_bill()])
    assert r["verdict"] == "refuted" and r["evidence"]["status"] == "unpaid_not_yet_due"
    assert r["evidence"]["reason"] == "not_yet_delinquent"
    assert r["expires_at"].startswith("2027-01-16")


def test_paid_by_the_deadline_is_refuted_and_keeps_the_chronic_claim_without_history():
    r = _judge([_bill(paid_on=date(2026, 11, 1))])
    assert r["verdict"] == "refuted" and r["evidence"]["status"] == "paid"
    assert "tax_lien_chronic" not in r["governs"] and "recorded_debt:tax" in r["governs"]


def test_unpaid_after_the_deadline_is_confirmed_only_past_the_postmark_grace():
    assert _judge([_bill()], date(2027, 1, 20))["evidence"]["reason"] == "within_postmark_grace"
    r = _judge([_bill()], date(2027, 1, 27))
    assert r["verdict"] == "confirmed" and r["evidence"]["total_delinquent"] == 100.0


def test_prior_year_balance_from_the_held_history_is_confirmed():
    hist = [S.sb.Bill(year=2025, owed=50.0)]
    r = _judge([_bill()], hist=hist, hist_date=date(2026, 12, 21))
    assert r["verdict"] == "confirmed" and r["checked_at"].startswith("2026-12-21")


def test_a_second_unpaid_account_is_not_hidden_by_a_paid_one():
    r = _judge([_bill(paid_on=date(2026, 11, 1)), _bill(tax=40.0)])
    assert r["evidence"]["status"] == "unpaid_not_yet_due" and r["evidence"]["amount_due"] == 40.0


def test_parcel_missing_from_the_list_is_unknown():
    r = _judge([])
    assert r["verdict"] == "unconfirmed" and r["evidence"]["reason"] == "parcel_not_on_county_list"


GW_PID, GV_PID = "6800000000001", "0001000100100"


def _gw_row(**kw):
    return {"source": S.GREENWOOD, "parcel_id": GW_PID, "raw": {"greenwood_corebtpay_delinquent_tax": {
        "parcel_id": GW_PID, "bills": [{"year": 2024, "amount": 100, "status": "Unpaid"},
                                       {"year": 2024, "amount": 100, "status": "Unpaid"},
                                       {"year": 2025, "amount": 200, "status": "Unpaid"}]}}, **kw}


def test_greenwood_held_list_cannot_confirm_the_claim_it_made():
    r = S.row_record(_gw_row(), {}, DAY, None, date(2026, 12, 1))
    assert r["verdict"] == "unconfirmed"
    assert r["evidence"]["reason"] == "only_the_list_that_made_the_claim"
    assert "delinquent_by_year" not in r["evidence"]
    assert r["evidence"]["tax_parcel"] == GW_PID and r["evidence"]["tax_parcel_row_own"] is True
    # a "newer" file dated as the held sweep is the same list
    assert S.row_record(_gw_row(), {}, DAY, {}, date(2026, 12, 1))["verdict"] == "unconfirmed"


def test_greenwood_newer_list_confirms_and_absence_is_not_payment():
    newer = {GW_PID: _gw_row()["raw"]["greenwood_corebtpay_delinquent_tax"]["bills"]}
    r = S.row_record(_gw_row(), {}, DAY, newer, date(2027, 1, 30))
    assert r["verdict"] == "confirmed" and r["evidence"]["total_delinquent"] == 300.0
    r = S.row_record(_gw_row(), {}, DAY, {}, date(2027, 1, 30))
    assert r["evidence"]["reason"] == "not_on_newer_unpaid_list"


def test_evidence_says_when_the_matched_parcel_is_not_the_rows_own():
    r = S.row_record(_gw_row(parcel_id="6811111111111"), {}, DAY, None, date(2026, 12, 1))
    assert r["evidence"]["tax_parcel"] == GW_PID and r["evidence"]["tax_parcel_row_own"] is False


# ------------------------------------------------- through the two readers of the record

def _gv_row(rec_bills, hist=None):
    layer = {GV_PID: {f"{b['year']}{i}": b for i, b in enumerate(rec_bills)}}
    raw = {"tax_owed": {"balance": 100.0, "kind": "delinquent_tax", "year": 2026}}
    if hist:
        raw["greenville_tax_history"] = {"map_number": GV_PID, "fetched_at": "2026-12-21", "bills": hist}
    li = Listing(source=S.GREENVILLE, source_url="https://example.invalid/x", state="SC",
                 county="Greenville", listing_type=ListingType.TAX_LIEN, parcel_id=GV_PID, raw=raw)
    rec = S.row_record({"source": li.source, "parcel_id": GV_PID, "raw": dict(raw)}, layer, DAY,
                       None, DAY)
    li.raw["verification"] = [rec]
    return li, rec


def test_not_yet_due_reads_as_not_owed_and_never_as_paid():
    li, rec = _gv_row([_bill()])
    assert rec["evidence"]["tax_parcel"] == GV_PID and rec["evidence"]["tax_parcel_row_own"] is True
    assert tax_fact(li, DAY)["status"] == "tax_not_owed"
    stats = restore_verified_tax([li], NOW)
    assert stats["balance_removed"] == 1 and stats["not_own_parcel_or_no_years"] == 0
    assert "tax_owed" not in li.raw
    detail = li.raw["tax_county_check"]["detail"]
    assert "not late yet" in detail and "paid" not in detail


def test_confirmed_balance_binds_to_the_row_through_both_readers():
    hist = [{"year": 2024, "owed": 300.0}, {"year": 2025, "owed": 200.0}]
    li, rec = _gv_row([_bill()], hist)
    assert rec["verdict"] == "confirmed"
    assert tax_fact(li, DAY)["status"] == "confirmed"
    assert restore_verified_tax([li], NOW)["restored"] == 1
    assert li.raw["tax_owed"]["balance"] == 500.0 and li.raw["tax_owed"]["years_delinquent"] == 2


def test_an_unconfirmed_greenwood_record_shows_no_balance_as_checked():
    li = Listing(source=S.GREENWOOD, source_url="https://example.invalid/g", state="SC",
                 county="Greenwood", listing_type=ListingType.TAX_LIEN, parcel_id=GW_PID,
                 raw=_gw_row()["raw"])
    li.raw["verification"] = [S.row_record(_gw_row(), {}, DAY, None, date(2026, 12, 1))]
    assert tax_fact(li, DAY)["status"] == "tax_check_unconfirmed"
    stats = restore_verified_tax([li], NOW)
    assert stats["confirmed"] == 0 and "tax_county_check" not in li.raw


def test_merge_keeps_newer_and_uncontradicted_confirmed_records():
    new = _judge([_bill()])
    other = {"signal": "comps", "verdict": "confirmed"}
    newer = {"signal": "tax_lien", "verdict": "stale", "verifier": "tax_lien_greenville",
             "checked_at": "2027-01-01T00:00:00Z"}
    assert S.merged([newer], new) is None
    confirmed = {"signal": "tax_lien", "verdict": "confirmed", "verifier": "tax_lien_greenville",
                 "checked_at": "2026-11-01T00:00:00Z", "evidence": {"delinquent_by_year": {"2025": 5}}}
    assert S.merged([confirmed], new) is None
    old = dict(newer, checked_at="2026-11-01T00:00:00Z")
    out = S.merged([other, old], new)
    assert [r["signal"] for r in out] == ["comps", "tax_lien"] and out[1] == new


def test_apply_and_undo_round_trip_on_a_temp_database(boards, monkeypatch, tmp_path):
    """The plan's shape goes through the real by-id writer and comes back off again."""
    import json
    _, docs = boards
    lead = _lead(1)
    key, lid = lead.dedupe_key(), _id_of(docs, lead.dedupe_key())

    def raw():
        return next(r for r in board_db.iter_records() if r["source_url"] == lead.source_url)["raw"]

    before = raw().get("verification")
    plan = tmp_path / "plan.jsonl"
    plan.write_text(json.dumps({"id": lid, "key": key, "rec": _judge([_bill()])}) + "\n"
                    + json.dumps({"id": lid, "key": "parcel:other", "rec": _judge([_bill()])}) + "\n")
    monkeypatch.setattr(S, "_connect_env", lambda root: None)
    (tmp_path / "data").mkdir()
    S.apply(tmp_path, plan, None, False)
    assert raw().get("verification") == before
    monkeypatch.setattr(S, "_lock", lambda root: contextlib.nullcontext())
    monkeypatch.setattr(S, "_docs", lambda root: docs)
    S.apply(tmp_path, plan, None, True)
    assert raw()["verification"][-1]["verifier"] == "tax_list_greenville"
    undo = next((tmp_path / "data" / "undo").iterdir())
    S.apply(tmp_path, None, undo, True)
    assert raw().get("verification") == before


def test_an_older_ledger_verdict_does_not_replace_a_newer_list_check(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from foreclosure_scraper.verification import apply as A

    new = _judge([_bill()])
    older = {"signal": "tax_lien", "verdict": "confirmed", "checked_at": "2026-11-01T00:00:00Z"}

    class Led:
        rows = {"k": 1}

        def index(self):
            pass

    monkeypatch.setattr(A, "load_all", lambda d: ({"tax_lien": Led()}, {}))
    monkeypatch.setattr(A, "row_keys", lambda li: ["k"])
    monkeypatch.setattr(A, "find_entry", lambda *a: ("k", {}))
    monkeypatch.setattr(A, "attachable", lambda e, m: dict(older))
    li = SimpleNamespace(raw={"verification": [new]})
    A.apply_verification([li], tmp_path)
    assert li.raw["verification"] == [new]
    unsure = dict(new, verdict="unconfirmed")        # a list that could not tell loses
    li = SimpleNamespace(raw={"verification": [unsure]})
    A.apply_verification([li], tmp_path)
    assert li.raw["verification"] == [older]
    li = SimpleNamespace(raw={"verification": [dict(new, verifier="tax_lien_greenville")]})
    A.apply_verification([li], tmp_path)
    assert li.raw["verification"] == [older]
