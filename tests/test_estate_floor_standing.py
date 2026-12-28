"""scripts/estate_floor_standing.py: the estate floor on the parcels the scoring pass leaves standing."""
from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import distress_score as D
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing

_spec = importlib.util.spec_from_file_location(
    "efs", Path(__file__).resolve().parents[1] / "scripts" / "estate_floor_standing.py")
efs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efs)

TODAY = date(2026, 12, 28)
HEIR = "counties_nc.nc_heir_estate_parcels"
AWAY = {"mailing": "99 OTHER RD ELSEWHERE NC 28000", "absentee": True}
HOME = {"mailing": "12 TEST ST TESTTOWN NC 28801", "absentee": False}


def stored(tier="COLD", **kw):
    return {"tier": tier, "stack": 1, "categories": ["TITLE"], "signals": ["estate_lead"], "score": 20,
            "equity_band": None, "absentee": True, "out_of_state": False, "contactable": True,
            "surviving_senior_debt_risk": False, "labels": ["kept label"], **kw}


def li(n, *, ds, owner="TESTOWNER HEIRS", source=HEIR, mail=AWAY, parcel=None, lt="distressed", **raw):
    r = {"owner_mailing": dict(mail), **raw}
    if ds is not None:
        r["distress_stack"] = ds
    return Listing(source=source, source_url=f"https://example.test/{n}", listing_type=lt, state="NC",
                   county="Testcounty", city="Testtown", zip_code="28801", owner_name=owner,
                   street_address=f"{12 + n} TEST ST", parcel_id=parcel or f"2370-{n:02d}-2222", raw=r)


def verdict(expires):
    return [{"signal": "heir_roll", "verdict": "refuted", "governs": ["estate_lead"],
             "checked_at": "2026-12-01T00:00:00+00:00", "expires_at": f"{expires}T00:00:00+00:00"}]


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    monkeypatch.setenv("VERIFICATION_LEDGER_DIR", str(tmp_path / "ledger"))
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    docs = tmp_path / "repo" / "docs"
    docs.mkdir(parents=True)
    leads = [
        li(1, ds=stored()),                                                  # raised
        li(2, ds=stored("WARM")),                                            # never touched
        li(3, ds=stored("HOT")),                                             # never touched
        li(4, ds=stored(stale_reason="sale passed")),                        # stored blocker
        li(5, ds=stored(), mail=HOME),                                       # mail to the property
        li(6, ds=stored(), owner="TESTOWNER ALPHA", source="counties_nc.other"),   # not standing
        li(7, ds=stored(), source="counties_nc.other"),                      # not standing, has proof
        li(8, ds=stored(), parcel="2370-08-9999"),                           # raised, with its sibling
        li(9, ds=stored(), parcel="2370-08-9999", source="counties_nc.other"),
        li(10, ds=stored(absentee=False)),                                   # stored stack: not away
        li(11, ds=None),                                                     # no stored tier
        li(12, ds=stored(), lt="estate_lead"),                               # WARM by the base rule: not this script's
        li(13, ds=stored(), parcel="2370-13-9999", source="counties_nc.other",   # marked not a lead: left alone
           not_a_lead_reason="merged_container: several lots folded into one row"),
        li(14, ds=stored(), parcel="2370-13-9999"),                          # its heir-roll sibling: own proof
    ]
    wa.write_artifact(leads, {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    yield docs
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()


def stacks():
    return {int(r["source_url"].rsplit("/", 1)[1]): (r.get("raw") or {}).get("distress_stack")
            for r in board_db.iter_records()}


def run(docs, tmp_path, *extra):
    return efs.main(["--docs-dir", str(docs), "--ledger-dir", str(tmp_path / "ledger"), "--allow-stale-ledger",
                     "--as-of", TODAY.isoformat(), "--undo-dir", str(tmp_path / "undo"), *extra])


def test_dry_run_counts_and_writes_nothing(board, tmp_path, capsys):
    before = stacks()
    assert run(board, tmp_path) == 0
    out = capsys.readouterr().out
    assert "COLD -> WARM by the estate floor: 4 rows in 3 parcel groups" in out
    assert "NC: 4 rows in 1 counties: Testcounty 4" in out
    assert "stored stack carries a COLD blocker: stale_reason: 1" in out
    assert "stored stack does not say the mail goes elsewhere: 1" in out
    assert "would say WARM by another rule, not by the estate floor: 1" in out
    assert "left alone: row marked not a lead: 1" in out
    assert stacks() == before and not (tmp_path / "undo").exists()


def test_apply_writes_only_the_four_fields_then_is_a_no_op_and_restores(board, tmp_path, capsys):
    before = stacks()
    assert run(board, tmp_path, "--apply") == 0
    after = stacks()
    assert {n for n in after if after[n] != before[n]} == {1, 8, 9, 14}
    for n in (1, 8, 9, 14):
        changed = {k for k in set(after[n]) | set(before[n]) if after[n].get(k) != before[n].get(k)}
        assert changed == {"tier", "tier_floor", "estate_proof", "labels"}
        assert after[n]["tier"] == "WARM" and after[n]["tier_floor"] == "estate_absentee"
        assert after[n]["labels"] == ["kept label", D.LABEL_DEATH_NOT_VERIFIED]
    undo = list((tmp_path / "undo").glob("*.jsonl"))
    assert len(undo) == 1 and len(undo[0].read_text().splitlines()) == 4

    capsys.readouterr()
    assert run(board, tmp_path, "--apply") == 0
    assert "rows written: 0" in capsys.readouterr().out and stacks() == after
    assert list((tmp_path / "undo").glob("*.jsonl")) == undo

    assert run(board, tmp_path, "--restore", str(undo[0])) == 0 and stacks() == after      # dry
    assert run(board, tmp_path, "--restore", str(undo[0]), "--apply") == 0
    assert stacks() == before


def test_a_later_full_pass_leaves_the_written_stack_standing(board, tmp_path):
    assert run(board, tmp_path, "--apply") == 0
    row = next(r for r in board_db.iter_records() if r["source_url"].endswith("/1"))
    lead = efs.sbs.hydrate(json.loads(json.dumps(row)))
    want = dict(lead.raw["distress_stack"])
    D.score_board([lead], today=TODAY)
    assert lead.raw["distress_stack"] == want
    D.score_board([lead], today=TODAY, leave_scored_sources=())       # even a re-score keeps WARM
    assert lead.raw["distress_stack"]["tier"] == "WARM"


def test_the_real_full_pass_does_not_undo_it(board, tmp_path, monkeypatch):
    assert run(board, tmp_path, "--apply") == 0
    written = stacks()
    monkeypatch.setattr(efs.sbs, "UNDO_DIR", tmp_path / "full_undo")
    assert efs.sbs.main(["--whole-board", "--by-id", "--refresh-equity", "--docs-dir", str(board),
                         "--ledger-dir", str(tmp_path / "ledger"), "--allow-stale-ledger",
                         "--as-of", TODAY.isoformat(), "--apply"]) == 0
    after = stacks()
    for n in (1, 8, 9, 14):
        assert {k: after[n].get(k) for k in efs.FIELDS} == {k: written[n].get(k) for k in efs.FIELDS}


def test_apply_and_restore_keep_other_writers_out(board, tmp_path, monkeypatch):
    """A routed writer takes a shared hold: it must be blocked while this script reads and writes."""
    root = board.parent
    seen = []
    real = efs.sbs.patch_rows_by_id

    def spy(*a, **kw):
        seen.append(wa._bl_shared_blocked(wa.board_lock_dir(root), root))
        return real(*a, **kw)

    monkeypatch.setattr(efs.sbs, "patch_rows_by_id", spy)
    assert run(board, tmp_path, "--apply") == 0
    undo = next((tmp_path / "undo").glob("*.jsonl"))
    assert run(board, tmp_path, "--restore", str(undo), "--apply") == 0
    assert len(seen) == 2 and all(why.startswith("exclusive held") for why in seen), seen


def test_an_expired_refuted_verdict_holds_the_row():
    old = stored(signals=[])
    new = {"tier": "WARM", "tier_floor": "estate_absentee", "estate_proof": ["owner_name"],
           "signals": ["estate_lead"]}
    out, why = efs.decide(old, new, verdict("2026-12-10"), TODAY)
    assert out is None and "expired" in why
    assert efs.decide(old, new, [], TODAY)[0]["tier"] == "WARM"


@pytest.mark.parametrize("blocker", [
    {"stale_reason": "x"}, {"scope_capped": "x"}, {"surviving_senior_debt_risk": True},
    {"unscored_category": "surplus"}, {"distress_excluded": "x"}, {"downranked_stale": True},
    {"sc_sold": {"status": sorted(D.SOLD_OUT_OF_DISTRESS)[0]}},
])
def test_every_cold_blocker_holds_the_row(blocker):
    new = {"tier": "WARM", "tier_floor": "estate_absentee", "estate_proof": ["owner_name"]}
    out, why = efs.decide(stored(**blocker), new, [], TODAY)
    assert out is None and why


def test_a_row_marked_not_a_lead_is_never_raised():
    new = {"tier": "WARM", "tier_floor": "estate_absentee", "estate_proof": ["owner_name"]}
    assert efs.decide(stored(), new, [], TODAY, not_a_lead="x") == (None, "row marked not a lead")
    assert efs.decide(stored("WARM"), new, [], TODAY, not_a_lead="x") == (None, None)


def test_only_the_estate_floor_raises_a_row():
    for new in ({"tier": "WARM"}, {"tier": "WARM", "tier_floor": "tax_two_year", "estate_proof": ["owner_name"]},
                {"tier": "HOT", "estate_proof": ["owner_name"]}, {"tier": "COLD"}, None):
        assert efs.decide(stored(), new, [], TODAY) == (None, None)


def test_restore_leaves_a_row_something_else_rescored():
    assert efs.reverted({"tier": "HOT"}, {"tier": "COLD"}) is None
    assert efs.reverted({"tier": "WARM"}, {"tier": "COLD"}) is None


def test_a_stored_out_of_state_the_scorer_no_longer_finds_opens_nothing():
    old = stored(absentee=False, out_of_state=True)
    new = {"tier": "WARM", "tier_floor": "estate_absentee", "estate_proof": ["x"], "absentee": True,
           "out_of_state": False}
    assert efs.decide(old, new, None, TODAY) == (None, "stored stack does not say the mail goes elsewhere")
    stack, why = efs.decide(stored(out_of_state=True), new, None, TODAY)
    assert why is None and stack["out_of_state"] is False and stack["absentee"] is True
