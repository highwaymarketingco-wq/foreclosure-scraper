"""scripts/verification_sweep.py on a scratch board: selection order (HOT -> WARM -> COLD, then
oldest check), one check per property, TTL skip, county filter, cap, incremental ledger, and
the board is never written. No network (a fake verifier)."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from foreclosure_scraper.verification import core
from foreclosure_scraper.verification import ledger as L
from foreclosure_scraper.verification.registry import Verifier

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)


def _load_script():
    spec = importlib.util.spec_from_file_location("verification_sweep", REPO / "scripts" / "verification_sweep.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # the machine's own state must not decide a test: on a VM the real ownership file names
    # verifiers the fakes here do not register, and a live sweep holds the real run lock
    scratch = Path(tempfile.mkdtemp(prefix="verify_sweep_test_"))
    mod.OWNERSHIP_FILE = scratch / "verify_ownership.json"
    mod.FRONT_FILE = scratch / "verify_front_keys.json"
    mod.REST_FILE = scratch / "verify_resting.json"
    mod.RUN_LOCK = scratch / ".verification_sweep.lock"
    mod.HOST_REST_FILE = scratch / "verify_resting_hosts.json"
    mod.CAPS_FILE = scratch / "verify_caps.json"
    mod.PUNCHLIST_STAMP = scratch / "verify_punchlist_last.stamp"
    return mod


def _row(pid, tier, county="Buncombe", addr=None):
    return {"source": "s", "source_url": "https://x/roll.pdf", "listing_type": "tax_lien",
            "state": "NC", "county": county, "parcel_id": pid, "street_address": addr or f"{pid[-3:]} Main St",
            "raw": {"distress_stack": {"tier": tier}}}


ROWS = [_row("1000000001", "COLD"), _row("1000000002", "WARM"), _row("1000000003", "HOT"),
        _row("1000000004", "WARM"), _row("1000000003", "COLD", addr="Other Name Rd"),   # same parcel
        _row("1000000005", "HOT", county="Henderson"), _row("1000000006", "HOT")]


@pytest.fixture
def board(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "listings.json.gz").write_bytes(gzip.compress(json.dumps(ROWS).encode()))
    return docs


def _fake_verifier(calls):
    async def verify(row, client):
        calls.append(row["parcel_id"])
        verdict = "refuted" if row["parcel_id"].endswith("2") else "confirmed"
        return core.result("tax_lien", verdict, {"pid": row["parcel_id"]}, source="fake",
                           version="v1", verifier="fake_tax")
    return Verifier(name="fake_tax", signal="tax_lien", version="v1", ttl_days=30,
                    applies=lambda r: r.get("listing_type") == "tax_lien", verify=verify,
                    governs=("tax_lien",))


def test_selection_order_dedupe_ttl_county_and_cap(board):
    sw = _load_script()
    v = _fake_verifier([])
    led = L.Ledger("tax_lien")
    # 1000000006 (HOT) was checked yesterday: not due; 1000000004 (WARM) checked 40 days ago: due
    led.record(ROWS[6], core.result("tax_lien", "confirmed", {}, version="v1", verifier="fake_tax",
                                    now=NOW - timedelta(days=1)), ttl_days=30, now=NOW)
    led.record(ROWS[3], core.result("tax_lien", "confirmed", {}, version="v1", verifier="fake_tax",
                                    now=NOW - timedelta(days=40)), ttl_days=30, now=NOW)
    plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, county="Buncombe",
                          cap=10, now=NOW)
    order = [row["parcel_id"] for _p, _k, row, _v in plan["tax_lien"]]
    # HOT first; WARM never-checked before WARM re-check; COLD last; same parcel once (the HOT
    # row kept); Henderson filtered; the fresh HOT row not due
    assert order == ["1000000003", "1000000002", "1000000004", "1000000001"]
    assert plan["tax_lien"][0][2]["raw"]["distress_stack"]["tier"] == "HOT"
    assert why["tax_lien"]["same_property_queued"] == 1
    assert why["tax_lien"]["not_due_ttl"] == 1 and why["tax_lien"]["due_ttl"] == 1
    capped, _ = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, county=None,
                          cap=2, now=NOW)
    assert [r["parcel_id"] for _p, _k, r, _v in capped["tax_lien"]] == ["1000000003", "1000000005"]


def test_end_to_end_writes_the_ledger_and_never_the_board(board, tmp_path, monkeypatch):
    sw = _load_script()
    calls: list[str] = []
    monkeypatch.setattr(sw, "discover", lambda: [_fake_verifier(calls)])
    monkeypatch.setattr(sw, "RUN_LOCK", tmp_path / "sweep.lock")
    monkeypatch.setenv("HANDOFF_PUSH", "0")
    before = hashlib.sha256((board / "listings.json.gz").read_bytes()).hexdigest()
    ldir = tmp_path / "ledger"
    rc = sw.main(["--signal", "tax_lien", "--county", "Buncombe", "--max-rows", "50",
                  "--docs", str(board), "--ledger-dir", str(ldir), "--save-every", "1"])
    assert rc == 0
    assert hashlib.sha256((board / "listings.json.gz").read_bytes()).hexdigest() == before
    assert sorted(calls) == ["1000000001", "1000000002", "1000000003", "1000000004", "1000000006"]
    led = L.Ledger.load("tax_lien", ldir)
    assert led.counts()["rows"] == 5 and led.counts()["refuted"] == 1
    assert led.last_run["result"]["checked"] == 5
    # a second run finds nothing due
    calls.clear()
    assert sw.main(["--signal", "tax_lien", "--docs", str(board), "--ledger-dir", str(ldir)]) == 0
    assert calls == ["1000000005"]      # only the Henderson row the first run filtered out


def test_a_crashing_verifier_is_an_unconfirmed_answer(board, tmp_path, monkeypatch):
    sw = _load_script()

    async def verify(row, client):
        raise RuntimeError("parser exploded")
    v = Verifier(name="boom", signal="tax_lien", version="v1", ttl_days=30,
                 applies=lambda r: r["parcel_id"] == "1000000003", verify=verify)
    monkeypatch.setattr(sw, "discover", lambda: [v])
    monkeypatch.setattr(sw, "RUN_LOCK", tmp_path / "sweep.lock")
    monkeypatch.setenv("HANDOFF_PUSH", "0")
    ldir = tmp_path / "ledger"
    assert sw.main(["--docs", str(board), "--ledger-dir", str(ldir), "--defer-wait-s", "0"]) == 0
    e = next(iter(L.Ledger.load("tax_lien", ldir).rows.values()))
    assert e["latest"]["verdict"] == "unconfirmed"
    assert e["latest"]["evidence"]["reason"] == "verifier_error"
    # a crash is about the run, not the row: re-checked once at the end of the run, and due
    # again after the transient retry (6 hours), not RETRY_DAYS
    assert e["checks"] == 1 and L.SWEEP_TRANSIENT_REASONS == {"verifier_error"}
    assert L.is_due(e, v, L.parse_ts(e["latest"]["checked_at"]) + timedelta(hours=7)) == \
        (True, "retry_transient")


def test_the_sweep_holds_no_board_write_path():
    src = (REPO / "scripts" / "verification_sweep.py").read_text()
    for banned in ("patch_existing_rows(", "write_artifact(", "load_board(", "append_new_rows("):
        assert banned not in src


def test_recheck_only_takes_just_rows_already_in_the_ledger(board):
    sw = _load_script()
    v = _fake_verifier([])
    led = L.Ledger("tax_lien")
    led.record(ROWS[0], core.result("tax_lien", "confirmed", {}, version="v0", verifier="fake_tax",
                                    now=NOW - timedelta(days=1)), ttl_days=30, now=NOW)
    plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, county=None,
                          cap=10, now=NOW, recheck_only=True)
    assert [r["parcel_id"] for _p, _k, r, _v in plan["tax_lien"]] == ["1000000001"]
    assert why["tax_lien"]["due_version"] == 1


def test_tier_filter(board):
    sw = _load_script()
    plan, _ = sw.select(board / "listings.json.gz", [_fake_verifier([])], {"tax_lien": L.Ledger("tax_lien")},
                        county=None, cap=10, now=NOW, tiers={"COLD"})
    # the two COLD rows (1000000003's second row is COLD; its HOT twin is filtered out)
    assert sorted(r["parcel_id"] for _p, _k, r, _v in plan["tax_lien"]) == ["1000000001", "1000000003"]


def test_source_filter(board):
    sw = _load_script()
    plan, _ = sw.select(board / "listings.json.gz", [_fake_verifier([])], {"tax_lien": L.Ledger("tax_lien")},
                        county=None, cap=10, now=NOW, sources={"nope"})
    assert plan["tax_lien"] == []
    plan, _ = sw.select(board / "listings.json.gz", [_fake_verifier([])], {"tax_lien": L.Ledger("tax_lien")},
                        county=None, cap=10, now=NOW, sources={"s"})
    assert len(plan["tax_lien"]) == 6


def test_a_verifiers_priority_orders_rows_within_a_tier(tmp_path):
    """registry priority(row): the tax verifiers check the "2+ years and $500" rows first inside
    a tier (_tax_common.flag_priority); the tier still comes first."""
    from foreclosure_scraper.verification.verifiers import _tax_common as tc
    flag = {"two_year_delinquent": {"is_two_year_plus": True}, "tax_owed": {"balance": 812.4}}
    rows = [dict(_row("2000000001", "COLD")), dict(_row("2000000002", "COLD")),
            dict(_row("2000000003", "WARM"))]
    rows[1]["raw"] = {**rows[1]["raw"], **flag}
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "listings.json.gz").write_bytes(gzip.compress(json.dumps(rows).encode()))
    sw = _load_script()
    base = _fake_verifier([])
    v = Verifier(name="fake_tax", signal="tax_lien", version="v1", ttl_days=30, applies=base.applies,
                 verify=base.verify, priority_fn=tc.flag_priority)
    plan, _ = sw.select(docs / "listings.json.gz", [v], {"tax_lien": L.Ledger("tax_lien")},
                        county=None, cap=10, now=NOW)
    assert [r["parcel_id"] for _p, _k, r, _v in plan["tax_lien"]] == \
        ["2000000003", "2000000002", "2000000001"]
    assert tc.two_years_and_500(rows[1]) and not tc.two_years_and_500(rows[0])
    assert not tc.two_years_and_500({"raw": {"tax_aging_high": True, "tax_owed": {"balance": 499}}})
    assert v.priority_of(rows[1]) == 0 and v.priority_of({"raw": "junk"}) == 1


# ---- queue order by band (2026-12-23) -----------------------------------------------------

def test_order_band_table():
    sw = _load_script()
    hot, warm, cold = 0, 1, 2
    assert sw.order_band(warm, "new", None) == 0 and sw.order_band(hot, "new", None) == 0
    assert sw.order_band(warm, "ttl", "confirmed") == 1 and sw.order_band(warm, "version", "stale") == 1
    assert sw.order_band(cold, "new", None) == 2
    assert sw.order_band(warm, "retry", "unconfirmed") == 3 and sw.order_band(hot, "retry_transient", "unconfirmed") == 3
    assert sw.order_band(cold, "ttl", "confirmed") == 4
    assert sw.order_band(cold, "ttl", "stale") == 5 and sw.order_band(cold, "retry", "unconfirmed") == 5


def _write_board(tmp_path, rows):
    d = tmp_path / "bandboard"; d.mkdir()
    with gzip.open(d / "listings.json.gz", "wt") as fh:
        json.dump(rows, fh)
    return d / "listings.json.gz"


def test_a_cold_never_checked_row_goes_before_a_warm_retry_and_cold_stale_rereads_last(tmp_path):
    sw = _load_script()
    v = _fake_verifier([])
    rows = [_row("2000000001", "WARM"), _row("2000000002", "COLD"), _row("2000000003", "COLD"),
            _row("2000000004", "WARM"), _row("2000000005", "COLD")]
    led = L.Ledger("tax_lien")
    old = NOW - timedelta(days=400)
    led.record(rows[0], core.result("tax_lien", "unconfirmed", {}, version="v1", verifier="fake_tax", now=old), ttl_days=30, now=NOW)
    led.record(rows[2], core.result("tax_lien", "stale", {}, version="v1", verifier="fake_tax", now=old), ttl_days=30, now=NOW)
    led.record(rows[3], core.result("tax_lien", "confirmed", {}, version="v1", verifier="fake_tax", now=old), ttl_days=30, now=NOW)
    led.record(rows[4], core.result("tax_lien", "confirmed", {}, version="v1", verifier="fake_tax", now=old), ttl_days=30, now=NOW)
    plan, why = sw.select(_write_board(tmp_path, rows), [v], {"tax_lien": led}, county=None, cap=20, now=NOW)
    order = [r["parcel_id"][-1] for _p, _k, r, _v in plan["tax_lien"]]
    # WARM aged-out answer, COLD never checked, WARM retry, COLD aged-out confirmed, COLD stale
    assert order == ["4", "2", "1", "5", "3"]


def test_warm_retries_cannot_fill_a_round(tmp_path, monkeypatch):
    sw = _load_script()
    monkeypatch.setattr(sw, "RETRY_SLOTS", 2)
    v = _fake_verifier([])
    retries = [_row(f"30000000{i:02d}", "WARM") for i in range(12)]
    cold = [_row(f"40000000{i:02d}", "COLD") for i in range(30)]
    led = L.Ledger("tax_lien")
    for r in retries:
        led.record(r, core.result("tax_lien", "unconfirmed", {}, version="v1", verifier="fake_tax",
                                  now=NOW - timedelta(days=400)), ttl_days=30, now=NOW)
    plan, _ = sw.select(_write_board(tmp_path, retries + cold), [v], {"tax_lien": led}, county=None, cap=20, now=NOW)
    got = [r["parcel_id"][:2] for _p, _k, r, _v in plan["tax_lien"]]
    assert len(got) == 20 and got.count("30") == 2 and got.count("40") == 18
    assert got[:18] == ["40"] * 18            # never-checked COLD rows first, then the two retries


def test_retry_slots_never_displace_a_warm_row_that_was_never_checked(tmp_path, monkeypatch):
    sw = _load_script()
    monkeypatch.setattr(sw, "RETRY_SLOTS", 5)
    v = _fake_verifier([])
    retries = [_row(f"50000000{i:02d}", "WARM") for i in range(8)]
    fresh = [_row(f"60000000{i:02d}", "WARM") for i in range(25)]
    led = L.Ledger("tax_lien")
    for r in retries:
        led.record(r, core.result("tax_lien", "unconfirmed", {}, version="v1", verifier="fake_tax",
                                  now=NOW - timedelta(days=400)), ttl_days=30, now=NOW)
    plan, _ = sw.select(_write_board(tmp_path, retries + fresh), [v], {"tax_lien": led}, county=None, cap=20, now=NOW)
    assert [r["parcel_id"][:2] for _p, _k, r, _v in plan["tax_lien"]] == ["60"] * 20


# ---- one machine per source (var/verify_ownership.json) -----------------------------------

def test_ownership_file_forms(tmp_path):
    sw = _load_script()
    f = tmp_path / "own.json"
    assert sw.load_ownership(f) == {} and sw.owned_here("anything", {})
    f.write_text(json.dumps({"only": ["fake_tax"]}))
    own = sw.load_ownership(f)
    assert sw.owned_here("fake_tax", own) and not sw.owned_here("other", own)
    f.write_text(json.dumps({"not": ["fake_tax"]}))
    own = sw.load_ownership(f)
    assert not sw.owned_here("fake_tax", own) and sw.owned_here("other", own)
    for bad in ({"only": ["a"], "not": ["b"]}, {}, {"only": "fake_tax"}, ["fake_tax"]):
        f.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            sw.load_ownership(f)


def test_two_machines_with_complementary_files_never_select_the_same_row(board):
    sw = _load_script()
    v = _fake_verifier([])
    led = L.Ledger("tax_lien")
    kw = dict(county=None, cap=50, now=NOW)
    here, why_here = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, ownership={"only": frozenset({"fake_tax"})}, **kw)
    there, why_there = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, ownership={"not": frozenset({"fake_tax"})}, **kw)
    everything, _ = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, **kw)
    assert len(here["tax_lien"]) == len(everything["tax_lien"]) > 0
    assert there["tax_lien"] == [] and why_there["tax_lien"]["not_owned_here"] > 0
    assert why_here["tax_lien"]["not_owned_here"] == 0


def test_a_misspelt_verifier_name_in_the_ownership_list_refuses_the_sweep(board, tmp_path, monkeypatch, capsys):
    sw = _load_script()
    known = {"tax_lien_ptscloud", "tax_lien_buncombe"}
    assert sw.unknown_owner_names({"not": frozenset({"tax_lien_ptscloud"})}, known) == []
    assert sw.unknown_owner_names({"not": frozenset({"tax_lien_ptcloud"})}, known) == ["tax_lien_ptcloud"]
    assert sw.unknown_owner_names({"only": frozenset({"tax_lien_buncombe", "nope"})}, known) == ["nope"]
    assert sw.unknown_owner_names({}, known) == []
    # end to end: main() refuses before selecting anything
    f = tmp_path / "own.json"; f.write_text(json.dumps({"not": ["tax_lien_ptcloud"]}))
    monkeypatch.setattr(sw, "OWNERSHIP_FILE", f)
    monkeypatch.setattr(sw, "select", lambda *a, **k: (_ for _ in ()).throw(AssertionError("selected")))
    monkeypatch.setattr("sys.argv", ["verification_sweep.py", "--signal", "tax_lien", "--dry-run",
                                     "--docs", str(board), "--ledger-dir", str(tmp_path / "led")])
    assert sw.main() == 1
    assert "not registered verifiers" in capsys.readouterr().out


# ---- front list (var/verify_front_keys.json): due rows someone is waiting on go first ----

def test_front_keys_go_first_but_only_when_the_row_would_be_selected_anyway(board):
    sw = _load_script()
    v = _fake_verifier([])
    led = L.Ledger("tax_lien")
    # 1000000006 (HOT) was checked yesterday: not due, and a front key does not make it due
    led.record(ROWS[6], core.result("tax_lien", "confirmed", {}, version="v1", verifier="fake_tax",
                                    now=NOW - timedelta(days=1)), ttl_days=30, now=NOW)
    cold, fresh = v.ledger_keys(ROWS[0])[0], v.ledger_keys(ROWS[6])[0]
    kw = dict(county="Buncombe", cap=10, now=NOW)
    plain, _ = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, **kw)
    assert [r["parcel_id"] for _p, _k, r, _v in plain["tax_lien"]][-1] == "1000000001"   # COLD is last
    plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, front={"tax_lien": {cold, fresh}}, **kw)
    order = [r["parcel_id"] for _p, _k, r, _v in plan["tax_lien"]]
    assert order[0] == "1000000001" and "1000000006" not in order
    assert sorted(order) == sorted(r["parcel_id"] for _p, _k, r, _v in plain["tax_lien"])   # same rows
    assert why["tax_lien"]["front"] == 1
    # a front key of a verifier this machine does not own, or whose source rests, is not selected
    for extra in (dict(ownership={"not": frozenset({"fake_tax"})}), dict(resting={"fake_tax"})):
        plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, front={"tax_lien": {cold}}, **kw, **extra)
        assert plan["tax_lien"] == [] and why["tax_lien"]["front"] == 0
    # with a cap of 1 the front row is the one row taken, ahead of the HOT row
    plan, _ = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, front={"tax_lien": {cold}}, county="Buncombe", cap=1, now=NOW)
    assert [r["parcel_id"] for _p, _k, r, _v in plan["tax_lien"]] == ["1000000001"]


def test_front_key_of_another_signal_does_nothing_and_a_retry_stays_in_the_retry_slots(board):
    sw = _load_script()
    v = _fake_verifier([])
    led = L.Ledger("tax_lien")
    cold = v.ledger_keys(ROWS[0])[0]
    kw = dict(county="Buncombe", now=NOW)
    plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, front={"comps": {cold}}, cap=10, **kw)
    assert why["tax_lien"]["front"] == 0 and plan["tax_lien"][-1][2]["parcel_id"] == "1000000001"
    # WARM rows 2 and 4 both hold an unconfirmed answer old enough to retry (band 3). With a cap
    # of 10 the round has one retry slot: the front row takes it, and the list adds no slot.
    for r in (ROWS[1], ROWS[3]):
        led.record(r, core.result("tax_lien", "unconfirmed", {"reason": "x"}, version="v1", verifier="fake_tax",
                                  now=NOW - timedelta(days=20)), ttl_days=30, now=NOW)
    k4 = v.ledger_keys(ROWS[3])[0]
    plain, _ = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, cap=10, **kw)
    plan, why = sw.select(board / "listings.json.gz", [v], {"tax_lien": led}, front={"tax_lien": {k4}}, cap=10, **kw)
    ids = lambda p: [r["parcel_id"] for _p, _k, r, _v in p["tax_lien"]]
    assert len(ids(plan)) == len(ids(plain)) and "1000000004" in ids(plan) and "1000000002" not in ids(plan)
    assert "1000000002" in ids(plain) and "1000000004" not in ids(plain)
    assert why["tax_lien"]["front"] == 1 and why["tax_lien"]["band_3"] == 2


def test_a_malformed_front_file_refuses_the_sweep(board, tmp_path, monkeypatch, capsys):
    sw = _load_script()
    f = tmp_path / "front.json"
    f.write_text("{not json")
    monkeypatch.setattr(sw, "FRONT_FILE", f)
    monkeypatch.setattr(sw, "RUN_LOCK", tmp_path / "lock")
    rc = sw.main(["--signal", "tax_lien", "--docs", str(board), "--ledger-dir", str(tmp_path / "led"), "--dry-run"])
    assert rc == 1 and "front list unreadable" in capsys.readouterr().out


def test_front_file_forms(tmp_path):
    sw = _load_script()
    f = tmp_path / "front.json"
    assert sw.load_front(f) == {}
    f.write_text(json.dumps({"keys": {"tax_lien": ["parcel:NC:x:1", "parcel:NC:x:2"]}}))
    assert sw.load_front(f) == {"tax_lien": {"parcel:NC:x:1", "parcel:NC:x:2"}}
    for bad in (["parcel:NC:x:1"], {"keys": ["parcel:NC:x:1"]}, {"keys": {"tax_lien": [1]}}, {"keys": {}}, {}):
        f.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            sw.load_front(f)
