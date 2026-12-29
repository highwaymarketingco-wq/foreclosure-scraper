"""scripts/sc_tax_list_check.py: Greenville / Greenwood status from county lists (made-up rows)."""
import contextlib
import importlib.util
from datetime import date
from pathlib import Path

from test_board_db import _id_of, _lead, boards  # noqa: F401  (fixture)

from foreclosure_scraper import board_db

_spec = importlib.util.spec_from_file_location(
    "sc_tax_list_check", Path(__file__).resolve().parent.parent / "scripts" / "sc_tax_list_check.py")
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

DAY = date(2026, 12, 29)


def _bill(year=2026, tax=100.0, paid_on=None):
    return {"year": year, "tax": tax, "paid_on": paid_on}


def _judge(bills, day=DAY, hist=(), hist_date=None):
    return S.judge(list(bills), day, list(hist), hist_date, source="s", verifier="tax_list_greenville")


def test_unpaid_current_bill_is_not_yet_due_and_expires_when_it_turns_late():
    r = _judge([_bill()])
    assert r["verdict"] == "stale" and r["evidence"]["status"] == "unpaid_not_yet_due"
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


def test_greenwood_held_list_and_newer_list_absence():
    row = {"source": S.GREENWOOD, "parcel_id": "123", "raw": {"greenwood_corebtpay_delinquent_tax": {
        "bills": [{"year": 2024, "amount": 10, "status": "Unpaid"},
                  {"year": 2024, "amount": 10, "status": "Unpaid"}]}}}
    r = S.row_record(row, {}, DAY, None, date(2026, 12, 1))
    assert r["verdict"] == "confirmed" and r["evidence"]["total_delinquent"] == 10.0
    r = S.row_record(row, {}, DAY, {}, date(2027, 1, 30))
    assert r["evidence"]["reason"] == "not_on_newer_unpaid_list"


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
    li = SimpleNamespace(raw={"verification": [dict(new, verifier="tax_lien_greenville")]})
    A.apply_verification([li], tmp_path)
    assert li.raw["verification"] == [older]
