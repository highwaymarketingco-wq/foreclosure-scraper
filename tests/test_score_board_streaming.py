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
