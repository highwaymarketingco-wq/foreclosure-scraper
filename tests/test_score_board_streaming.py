"""The streaming scoring pass forms the scorer's own parcel groups from the database columns."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

from foreclosure_scraper.distress_score import _parcel_key
from foreclosure_scraper.models import Listing

_spec = importlib.util.spec_from_file_location(
    "sbs", Path(__file__).resolve().parents[1] / "scripts" / "score_board_streaming.py")
sbs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sbs)


def test_group_key_is_the_scorers_parcel_key():
    for st, co, pid in (("NC", "Wake County", "0123-45-6789"), ("sc", "Greenville", "0505010201004"),
                        ("NC", "", "12 34"), ("NC", "Wake", "N/A"), ("NC", "Wake", "0000"), ("NC", "Wake", None)):
        li = Listing(source="t", source_url="https://x", state=st, county=co, parcel_id=pid)
        want = _parcel_key(li)
        assert sbs.group_key(st, co, pid) == (want if want.startswith("p:") else None)


def _db(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, dedupe_key TEXT, state TEXT, county TEXT,"
                 " source TEXT, parcel_id TEXT, shared_refs TEXT, doc TEXT, updated_at REAL)")
    for i, (key, st, co, src, pid, addr) in enumerate(rows, 1):
        conn.execute("INSERT INTO listings VALUES (?,?,?,?,?,?,NULL,?,0)",
                     (i, key, st, co, src, pid, '{"street_address": "%s"}' % addr))
    return conn


def test_plan_groups_by_parcel_ungroups_an_over_shared_key_and_leaves_out_a_source():
    rows = [("parcel:NC:wake:1111", "NC", "Wake", "a", "1111", "1 A St"),
            ("parcel:NC:wake:1111", "NC", "Wake", "b", "1111", "1 A St"),
            ("url:https://x", "NC", "Wake", "a", "", "9 Z St")]
    rows += [("parcel:NC:pender:2222", "NC", "Pender", "a", "2222", f"{n} Lot Rd") for n in range(4)]
    groups, key_of, per_key, suspicious = sbs.plan(_db(rows))
    assert suspicious == frozenset({"parcel:NC:pender:2222"})
    assert sorted(sorted(g) for g in groups) == [[1, 2], [3], [4], [5], [6], [7]]
    assert per_key["parcel:NC:wake:1111"] == 2 and key_of[3] == "url:https://x"
    groups, *_ = sbs.plan(_db(rows), exclude_sources=frozenset({"b"}))
    assert sorted(sorted(g) for g in groups) == [[3], [4], [5], [6], [7]]      # row 2 and its parcel-mate
    assert sbs.plan.excluded_rows == 2


def test_the_scored_on_date_is_ignored_when_scores_are_compared():
    a = {"tier": "WARM", "score": 28, "signals": ["tax_lien"]}
    assert sbs.core({**a, sbs.SCORED_ON: "2026-12-22"}) == a == sbs.core(a)
    assert sbs.core(None) is None


def test_readers_ignore_the_added_scored_on_field():
    """A stack carrying scored_on validates, survives publish slimming, and is read by the
    verification and scoring code as before; the scorer's next run simply replaces it."""
    from datetime import date
    from foreclosure_scraper import web_artifact as wa
    from foreclosure_scraper.distress_score import score_board
    stack = {"tier": "WARM", "stack": 1, "categories": ["FINANCIAL"], "signals": ["tax_lien"], "score": 28,
             sbs.SCORED_ON: "2026-12-22"}
    li = Listing(source="t", source_url="https://x/1", state="NC", county="Wake", parcel_id="0123456789",
                 listing_type="tax_lien", raw={"distress_stack": dict(stack)})
    assert li.raw["distress_stack"][sbs.SCORED_ON] == "2026-12-22"
    assert wa.RAW_KEEP["distress_stack"] == "*"                       # publish keeps every stack field
    score_board([li], previous_path=Path("/nonexistent"), today=date(2026, 12, 22))
    assert li.raw["distress_stack"]["tier"] in ("HOT", "WARM", "COLD")
    assert sbs.SCORED_ON not in li.raw["distress_stack"]             # a re-score is a fresh stack


def test_a_stored_score_is_held_when_an_expired_paid_verdict_would_let_the_signal_back():
    from datetime import date
    today = date(2026, 12, 22)
    old = {"tier": "COLD", "signals": []}
    new = {"tier": "WARM", "signals": ["recorded_debt", "tax_sale"]}
    ver = [{"signal": "tax_lien", "verdict": "stale", "expires_at": "2026-11-07T00:00:00+00:00",
            "governs": ["tax_lien:property_tax", "tax_sale:property_tax", "recorded_debt:tax"]}]
    assert "expired" in sbs.held_reason(old, new, ver, today)
    live = [{**ver[0], "expires_at": "2027-01-07T00:00:00+00:00"}]
    assert sbs.held_reason(old, new, live, today) is None                     # a live verdict: the scorer handles it
    assert sbs.held_reason(old, {"tier": "WARM", "signals": ["vacant_lot"]}, ver, today) is None   # not governed
    assert sbs.held_reason(old, new, [{**ver[0], "verdict": "confirmed"}], today) is None
    assert sbs.held_reason(None, new, ver, today) is None                     # a first score is not held


def test_a_stored_score_is_held_when_it_would_lose_a_price_cut():
    from datetime import date
    old = {"tier": "WARM", "signals": ["price_cut", "stale_on_market"]}
    assert "price-cut" in sbs.held_reason(old, {"tier": "COLD", "signals": ["stale_on_market"]}, [], date(2026, 12, 22))


def _tax_row(**raw):
    return Listing(source="t", source_url="https://x/9", state="NC", county="Wake", parcel_id="0123456789",
                   listing_type="lis_pendens", owner_name="DOE JOHN Q", raw=dict(raw))


def test_a_tier_that_needs_a_name_only_prison_match_is_found_and_one_that_does_not_is_not():
    from datetime import date
    from foreclosure_scraper.distress_score import score_board
    today = date(2026, 12, 22)
    inc = {"state": "NC", "source": "NC DAC offender search", "matched_name": "JOHN DOE", "results": 1,
           "facility_type": "prison", "confidence": "name_only_low"}
    with_match, without = _tax_row(incarceration=dict(inc)), _tax_row()
    score_board([with_match], previous_path=Path("/nonexistent"), today=today)
    score_board([without], previous_path=Path("/nonexistent"), today=today)
    t_with, t_without = with_match.raw["distress_stack"]["tier"], without.raw["distress_stack"]["tier"]
    dep = sbs.name_only_dependent([with_match], [None], today, frozenset())
    assert dep == ({0} if sbs._RANK[t_with] > sbs._RANK[t_without] and t_with in ("WARM", "HOT") else set())
    assert sbs.tiers_without_name_only([with_match], today, frozenset())[0] == t_without
    assert "incarceration" in with_match.raw                                   # the row itself is not altered
    # already at that tier in the stored score: nothing to hold
    assert sbs.name_only_dependent([with_match], [t_with], today, frozenset()) == set()
    # a corroborated match is not a name-only match
    ok = _tax_row(incarceration={**inc, "confidence": "middle_corroborated"})
    score_board([ok], previous_path=Path("/nonexistent"), today=today)
    assert sbs.name_only_dependent([ok], [None], today, frozenset()) == set()


def test_the_name_only_hold_with_a_scorer_whose_tier_is_known(monkeypatch):
    """The dependence test itself, with a stand-in scorer: WARM when a prison flag is present."""
    from datetime import date

    def fake(listings, **_):
        for li in listings:
            has = "incarceration" in li.raw
            li.raw["distress_stack"] = {"tier": "WARM" if has else "COLD",
                                        "signals": ["incarceration"] if has else []}
    monkeypatch.setattr(sbs, "score_board", fake)
    inc = {"source": "NC DAC offender search", "confidence": "name_only_low"}
    row = _tax_row(incarceration=dict(inc))
    fake([row])
    today = date(2026, 12, 22)
    assert sbs.name_only_dependent([row], [None], today, frozenset()) == {0}      # unscored -> WARM on the match
    assert sbs.name_only_dependent([row], ["COLD"], today, frozenset()) == {0}
    assert sbs.name_only_dependent([row], ["WARM"], today, frozenset()) == set()  # was WARM already
    solid = _tax_row(incarceration={**inc, "confidence": "middle_corroborated"})
    fake([solid])
    assert sbs.name_only_dependent([solid], [None], today, frozenset()) == set()


def test_reasons_a_row_is_not_newly_promoted_to_hot():
    from datetime import date
    today = date(2026, 12, 22)
    ds = {"tier": "HOT", "signals": ["recorded_debt", "tax_lien", "vacant_lot"]}
    assert sbs.hot_block_reasons(_tax_row(), ds, today) == []
    # dropped from its source: not a hold any more, the pipeline's downrank handles it
    assert sbs.hot_block_reasons(_tax_row(pulled_sale={"presumed_withdrawn": True}), ds, today) == []
    assert sbs._stale_reason(_tax_row(pulled_sale={"presumed_withdrawn": True}), {"pulled_sale": {"presumed_withdrawn": True}}, today) == (
        "pulled_sale_presumed_withdrawn", True)
    # no deadline published is not a closed window, and a tax row's sale_date is not a sale
    assert sbs.hot_block_reasons(_tax_row(upset_bid={"in_window": False, "deadline_iso": None}), ds, today) == []
    assert sbs.hot_block_reasons(_tax_row(tax_owed={"balance": 33.23}), ds, today) == ["tax owed is under $100"]
    paid = _tax_row(verification=[{"signal": "tax_lien", "verdict": "stale"}])
    assert sbs.hot_block_reasons(paid, ds, today) == ["the county check found the tax paid or not owed"]
    confirmed = _tax_row(tax_owed={"balance": 33.23}, verification=[{"signal": "tax_lien", "verdict": "confirmed"}])
    assert sbs.hot_block_reasons(confirmed, ds, today) == []
    past = _tax_row()
    past.sale_date = date(2026, 10, 1)
    assert sbs.hot_block_reasons(past, ds, today) == []
    inc = _tax_row(incarceration={"confidence": "name_only_low"})
    # no longer a hold reason (2026-12-22): the scorer itself leaves a match out unless its
    # county is the property's or the owner's, so one among the signals has passed that test
    assert sbs.hot_block_reasons(inc, {"tier": "HOT", "signals": ["incarceration", "tax_lien"]}, today) == []


def test_resume_leaves_out_only_parcels_whose_rows_were_all_scored_that_day():
    rows = [("parcel:NC:wake:1111", "NC", "Wake", "a", "1111", "1 A St"),      # both rows dated: skipped
            ("parcel:NC:wake:1111", "NC", "Wake", "b", "1111", "1 A St"),
            ("parcel:NC:wake:2222", "NC", "Wake", "a", "2222", "2 B St"),      # one of two dated: kept
            ("parcel:NC:wake:2222", "NC", "Wake", "b", "2222", "2 B St"),
            ("parcel:NC:wake:3333", "NC", "Wake", "a", "3333", "3 C St")]      # dated another day: kept
    conn = _db(rows)
    for lid, on in ((1, "2026-12-22"), (2, "2026-12-22"), (3, "2026-12-22"), (5, "2026-12-21")):
        conn.execute("UPDATE listings SET doc = json_set(doc, '$.raw', json(?)) WHERE id = ?",
                     ('{"distress_stack": {"tier": "COLD", "scored_on": "%s"}}' % on, lid))
    groups, *_ = sbs.plan(conn, skip_scored_on="2026-12-22")
    assert sorted(sorted(g) for g in groups) == [[3, 4], [5]]
    assert sbs.plan.already_scored == 2
    groups, *_ = sbs.plan(conn)
    assert sorted(sorted(g) for g in groups) == [[1, 2], [3, 4], [5]]


# ---------------------------------------------------------------- --by-id (2026-12-23)
def _routing_case():
    from collections import Counter
    by_key = {"parcel:NC:wake:1": [({"distress_stack": {"tier": "COLD"}}, {"distress_stack": None}, 11)],
              "url:https://x": [({"distress_stack": {"tier": "WARM"}}, {"distress_stack": None}, 21),
                                ({"distress_stack": {"tier": "WARM"}}, {"distress_stack": None}, 22)],
              None: [({"distress_stack": {"tier": "COLD"}}, {}, 31)]}
    per_key = Counter({"parcel:NC:wake:1": 1, "url:https://x": 2, None: 1})
    return by_key, per_key, Counter(per_key)


def test_by_id_sends_every_row_by_its_id_with_the_key_it_was_read_under():
    from collections import Counter
    by_key, per_key, in_batch = _routing_case()
    c = Counter()
    patches, id_patches, undo = sbs.route_writes(by_key, per_key, in_batch, c, by_id=True)
    assert patches == {}                                       # nothing reaches the key guards
    assert id_patches == {11: {"_expect_key": "parcel:NC:wake:1", "raw": {"distress_stack": {"tier": "COLD"}}},
                          21: {"_expect_key": "url:https://x", "raw": {"distress_stack": {"tier": "WARM"}}},
                          22: {"_expect_key": "url:https://x", "raw": {"distress_stack": {"tier": "WARM"}}}}
    assert sorted(u["id"] for u in undo) == [11, 21, 22] and all("key" in u and "raw" in u for u in undo)
    assert c["written by row id (--by-id)"] == 3 and c["left alone: no key"] == 1


def test_without_by_id_the_routing_is_what_it_was():
    from collections import Counter
    by_key, per_key, in_batch = _routing_case()
    c = Counter()
    patches, id_patches, undo = sbs.route_writes(by_key, per_key, in_batch, c)
    assert set(patches) == {"parcel:NC:wake:1", "url:https://x"} and id_patches == {}
    assert len(undo) == 3 and c["patched together with the rows sharing their key"] == 2
    # rows sharing a key that get different results still go by id
    by_key["url:https://x"][1] = ({"distress_stack": {"tier": "COLD"}}, {"distress_stack": None}, 22)
    patches, id_patches, _ = sbs.route_writes(by_key, per_key, in_batch, Counter())
    assert set(patches) == {"parcel:NC:wake:1"} and set(id_patches) == {21, 22}


def test_check_ids_counts_ok_stale_and_not_found_without_writing(monkeypatch, tmp_path):
    from foreclosure_scraper import board_db
    db = tmp_path / "b.db"
    conn = board_db.connect(db)
    conn.execute("INSERT INTO listings (id, dedupe_key, state, county, source, parcel_id, doc, updated_at)"
                 " VALUES (1,'parcel:NC:wake:1','NC','Wake','a','1','{}',0), (2,'parcel:NC:wake:NEW','NC','Wake','a','2','{}',0)")
    conn.close()
    monkeypatch.setattr(board_db, "db_path", lambda: db)
    out = sbs.check_ids({1: {"_expect_key": "parcel:NC:wake:1", "raw": {"x": 1}},
                         2: {"_expect_key": "parcel:NC:wake:OLD", "raw": {"x": 1}},
                         3: {"_expect_key": "parcel:NC:wake:3", "raw": {"x": 1}}})
    assert out == {"ok": 1, "stale: the key changed since the row was read": 1, "not found": 1}
    conn = board_db.connect(db)
    assert [r[0] for r in conn.execute("SELECT doc FROM listings ORDER BY id")] == ["{}", "{}"]   # nothing written
    conn.close()


# ---------------------------------------------------------------- the ledger is named and checked (2026-12-23)
def test_ledger_newest_reads_sharded_and_single_file_ledgers(tmp_path):
    import json
    (tmp_path / "tax_lien").mkdir()
    (tmp_path / "tax_lien" / "000.json").write_text(json.dumps({"rows": {
        "a": {"latest": {"checked_at": "2026-12-20T10:00:00Z"}}, "b": {"latest": {"checked_at": "2026-12-23T13:17:00Z"}}}}))
    (tmp_path / "tax_lien" / "manifest.json").write_text("{}")
    (tmp_path / "divorce.json").write_text(json.dumps({"rows": {"c": {"latest": {"checked_at": "2026-12-21T00:00:00Z"}}}}))
    assert sbs.ledger_newest(tmp_path) == (3, "2026-12-23T13:17:00Z")
    assert sbs.ledger_newest(tmp_path / "nothing_here") == (0, "")
    assert sbs.ledger_by_signal(tmp_path) == {"divorce": 1, "tax_lien": 2}


def test_a_ledger_more_than_a_day_behind_the_board_is_stale():
    assert sbs.ledger_is_stale("2026-12-21T18:47:00Z", "2026-12-23T13:17:00Z") is True      # the worktree copy
    assert sbs.ledger_is_stale("2026-12-23T01:00:00Z", "2026-12-23T13:17:00Z") is False
    assert sbs.ledger_is_stale("", "2026-12-23T13:17:00Z") is True                           # no ledger at all
    assert sbs.ledger_is_stale("", "") is False                                              # a board with no verdicts


def test_board_newest_verdict_reads_the_rows_own_verdict_stamps():
    conn = _db([("k1", "NC", "Wake", "a", "1", "1 A St")])
    conn.execute("UPDATE listings SET doc=?", ('{"raw": {"verification": [{"checked_at": "2026-12-22T00:33:56Z"}, {"checked_at": "2026-12-23T06:00:00Z"}]}}',))
    assert sbs.board_newest_verdict(conn) == "2026-12-23T06:00:00Z"


def test_the_price_cut_hold_does_not_protect_a_row_marked_not_a_lead():
    from datetime import date
    old = {"tier": "WARM", "signals": ["distressed", "price_cut"]}
    assert sbs.held_reason(old, {"tier": "COLD", "signals": []}, {}, date(2026, 12, 23)) \
        == "would lose a price-cut signal this pass cannot compute"
    new = {"tier": "COLD", "signals": [], "held_signals": ["not_a_lead: listed for sale, not a lead source"]}
    assert sbs.held_reason(old, new, {}, date(2026, 12, 23)) is None


def test_heir_estate_parcels_are_left_out_unless_included():
    heir = "counties_nc.nc_heir_estate_parcels"
    assert sbs.excluded_sources() == frozenset({heir})
    assert sbs.excluded_sources(exclude=["x"]) == frozenset({heir, "x"})
    assert sbs.excluded_sources(include=[heir]) == frozenset()
    assert sbs.excluded_sources(exclude=[heir], include=[heir]) == frozenset({heir})    # an explicit exclude wins


def test_held_row_ids_leave_their_whole_parcel_out():
    groups = [[1, 2], [3], [4, 5, 6]]
    kept, n = sbs.drop_held(groups, [2, 9])
    assert kept == [[3], [4, 5, 6]] and n == 2
    assert sbs.drop_held(groups, []) == (groups, 0)


def test_refresh_equity_needs_by_id():
    assert sbs.main(["--refresh-equity"]) == 2


def test_refresh_equity_reports_the_old_block_and_deletes_one_that_goes_away():
    from collections import Counter
    from foreclosure_scraper import board_db
    li = Listing(source="t", source_url="https://x/1", state="NC", county="Wake",
                 raw={"equity": {"value": 1}, "not_a_lead_reason": "criminal case"})
    upd, old = sbs.refresh_equity([li], Counter())[id(li)]
    assert upd == {"equity": board_db.DELETE_RAW_FIELD} and old == {"equity": {"value": 1}}


def test_restore_is_a_dry_run_that_keeps_the_first_old_value(tmp_path, monkeypatch, capsys):
    db = tmp_path / "b.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, dedupe_key TEXT)")
    conn.execute("INSERT INTO listings VALUES (1, 'k')")
    conn.commit()
    conn.close()
    monkeypatch.setenv("BOARD_DB", str(db))
    undo = tmp_path / "u.jsonl"
    undo.write_text('{"id": 1, "key": "k", "raw": {"equity": null}}\n'
                    '{"id": 2, "key": "gone", "raw": {"equity": null}}\n')
    before = db.read_bytes()
    assert sbs.main(["--restore", str(undo)]) == 0
    assert "'ok': 1" in capsys.readouterr().out and db.read_bytes() == before
