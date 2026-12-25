"""The sweep's 2026-12-24 speed work: a host that does not answer rests by itself (not its whole
verifier), per-signal row caps that step up only after a round with no refusal, a per-verifier
quota, signals run side by side, a batch prefetch hook, and one punch-list export a day.
No network."""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from foreclosure_scraper.verification import core, fetch
from foreclosure_scraper.verification import ledger as L
from foreclosure_scraper.verification.registry import Verifier
from test_verification_sweep import _load_script

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _row(pid, county="Buncombe", lt="tax_lien", tier="COLD"):
    return {"source": "s", "source_url": "https://x/roll.pdf", "listing_type": lt, "state": "NC",
            "county": county, "parcel_id": pid, "street_address": f"{pid[-4:]} Main St",
            "raw": {"distress_stack": {"tier": tier}}}


def _board(tmp_path, rows):
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "listings.json.gz").write_bytes(gzip.compress(json.dumps(rows).encode()))
    return docs / "listings.json.gz"


def _verifier(name, signal, county=None, verify=None, module=None, transient=()):
    async def ok(row, client):
        return core.result(signal, "confirmed", {}, source="fake", version="v1", verifier=name)
    return Verifier(name=name, signal=signal, version="v1", ttl_days=30,
                    applies=lambda r: r.get("listing_type") == signal
                    and (county is None or r.get("county") == county),
                    verify=verify or ok, governs=(signal,), module=module,
                    transient_reasons=tuple(transient))


class _Net:
    """Stands in for http_client.get_text: per-host behaviour, counts the requests sent."""

    def __init__(self, dead=()):
        self.dead, self.sent = set(dead), []

    async def get_text(self, url, **kw):
        host = fetch._host(url)
        self.sent.append(host)
        if host in self.dead:
            raise TimeoutError("no answer")
        return "{}"


@pytest.fixture
def net(monkeypatch):
    import foreclosure_scraper.http_client as hc
    n = _Net()
    monkeypatch.setattr(hc, "get_text", n.get_text)
    return n


# ------------------------------------------------------------------ host rests (fetch.py)

def test_a_host_that_does_not_answer_rests_after_three_tries_and_is_then_never_asked(tmp_path, net):
    net.dead = {"dead.example"}
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")

    async def go():
        out = []
        for _ in range(6):
            try:
                await f.get_text("https://dead.example/q")
            except Exception as exc:  # noqa: BLE001
                out.append(type(exc).__name__)
        await f.get_text("https://alive.example/q")
        return out
    out = asyncio.run(go())
    assert out == ["TimeoutError"] * 3 + ["HostResting"] * 3
    assert net.sent.count("dead.example") == 3                    # the last three sent nothing
    saved = json.loads((tmp_path / "hosts.json").read_text())
    assert set(saved) == {"dead.example"} and saved["dead.example"]["hours"] == 6
    assert f.stats()["not_sent_host_resting"] == {"dead.example": 3}
    # the next run on this machine does not ask it at all
    f2 = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")
    with pytest.raises(fetch.HostResting):
        asyncio.run(f2.get_text("https://dead.example/q"))
    assert net.sent.count("dead.example") == 3


def test_an_error_page_is_an_answer_and_never_rests_the_host(tmp_path, monkeypatch):
    import foreclosure_scraper.http_client as hc

    class HTTPStatusError(Exception):
        pass

    async def refuse(url, **kw):
        raise HTTPStatusError("403 Forbidden")
    monkeypatch.setattr(hc, "get_text", refuse)
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")

    async def go():
        for _ in range(8):
            with pytest.raises(HTTPStatusError):
                await f.get_text("https://county.example/q")
    asyncio.run(go())
    assert not (tmp_path / "hosts.json").exists() and not f.resting_hosts


def test_a_rest_that_ended_is_tried_again_longer_if_it_fails_and_cleared_when_it_answers(tmp_path, net):
    path = tmp_path / "hosts.json"
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(json.dumps({"dead.example": {"until": past, "trips": 1, "hours": 6},
                                "back.example": {"until": past, "trips": 2, "hours": 24}}))
    net.dead = {"dead.example"}
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=path)

    async def go():
        for _ in range(3):
            with pytest.raises(TimeoutError):
                await f.get_text("https://dead.example/q")
        await f.get_text("https://back.example/q")
    asyncio.run(go())
    saved = json.loads(path.read_text())
    assert saved["dead.example"]["trips"] == 2 and saved["dead.example"]["hours"] == 24
    assert "back.example" not in saved


def test_without_a_rest_file_the_fetcher_behaves_as_before(net):
    net.dead = {"dead.example"}
    f = fetch.Fetcher(min_interval_s=0)

    async def go():
        for _ in range(5):
            with pytest.raises(TimeoutError):
                await f.get_text("https://dead.example/q")
    asyncio.run(go())
    assert len(net.sent) == 5


# ------------------------------------------------------------------ host rests (the sweep)

def _layer_verifier(sw):
    """One verifier of two counties, each on its own host (as heir_roll is)."""
    hosts = {"Dorchester": "dead.example", "Berkeley": "alive.example"}

    async def verify(row, client):
        try:
            await client.get_text(f"https://{hosts[row['county']]}/q?{row['parcel_id']}")
        except Exception as exc:  # noqa: BLE001
            return core.result("heir_roll", "unconfirmed",
                               {"reason": "fetch_failed", "detail": type(exc).__name__},
                               source="fake", version="v1", verifier="heirs")
        return core.result("heir_roll", "confirmed", {}, source="fake", version="v1", verifier="heirs")
    mod = types.SimpleNamespace(rest_host=lambda row: hosts.get(row.get("county"), ""))
    return _verifier("heirs", "heir_roll", verify=verify, module=mod, transient=("fetch_failed",))


def test_a_dead_county_host_rests_alone_and_the_other_counties_of_the_verifier_are_checked(tmp_path, net, monkeypatch):
    sw = _load_script()
    monkeypatch.setattr(sw, "REST_BREAK_AFTER", 5)
    net.dead = {"dead.example"}
    rows = [_row(f"D{i:09d}", "Dorchester", "heir_roll") for i in range(30)] \
        + [_row(f"B{i:09d}", "Berkeley", "heir_roll") for i in range(30)]
    board = _board(tmp_path, rows)
    v = _layer_verifier(sw)
    led = L.Ledger("heir_roll")
    plan, _ = sw.select(board, [v], {"heir_roll": led}, county=None, cap=100, now=NOW)
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=sw.HOST_REST_FILE)
    monkeypatch.setattr(sw, "_save", lambda led, host: None)
    t = asyncio.run(sw.run_checks(plan, {"heir_roll": led}, f, budget_s=60, save_every=1000,
                                  row_timeout_s=5, host="h", defer_wait_s=0,
                                  rest_file=sw.REST_FILE))["heir_roll"]
    assert net.sent.count("dead.example") == 3                    # not 30, and not one per retry
    assert t["confirmed"] == 30                                   # every Berkeley row answered
    assert t["left_for_a_resting_host"] >= 27
    assert not sw.load_resting(sw.REST_FILE)                      # the verifier itself is not resting
    recorded = {e["latest"]["verdict"] for e in led.rows.values()}
    assert recorded == {"confirmed"}                              # no Dorchester answer was written
    # next run: Dorchester rows are not selected at all, Berkeley is not due
    hosts = sw.load_resting_hosts(sw.HOST_REST_FILE)
    assert set(hosts) == {"dead.example"}
    plan2, why = sw.select(board, [v], {"heir_roll": led}, county=None, cap=100,
                           now=datetime.now(timezone.utc), resting_hosts=hosts)
    assert plan2["heir_roll"] == [] and why["heir_roll"]["resting_host"] == 30


# ------------------------------------------------------------------ caps

def test_caps_start_low_step_up_only_after_a_clean_full_round_and_halve_on_a_refusal(tmp_path):
    sw = _load_script()
    caps = sw.load_caps(tmp_path / "none.json", ["comps", "heir_roll", "vacant_lot", "divorce"], 500, 2000)
    assert set(caps.values()) == {500}
    planned = {"comps": 500, "heir_roll": 500, "vacant_lot": 500, "divorce": 40}
    tallies = {"comps": {"checked": 500}, "heir_roll": {"checked": 480, "deferred": 20},
               "vacant_lot": {"checked": 300, "budget_stop": 1}, "divorce": {"checked": 40}}
    nxt = sw.next_caps(caps, planned, tallies, set(), 500, 2000)
    assert nxt == {"comps": 1000, "heir_roll": 500, "vacant_lot": 500, "divorce": 500}
    # a refusal (a verifier of the signal sent to rest, or a host) halves, never below the start
    up = {"comps": 2000, "heir_roll": 1000}
    assert sw.next_caps(up, {"comps": 2000, "heir_roll": 1000},
                        {"comps": {"checked": 2000}, "heir_roll": {"checked": 900, "left_for_a_resting_host": 100}},
                        {"comps"}, 500, 2000) == {"comps": 1000, "heir_roll": 500}
    assert sw.next_caps({"comps": 2000}, {"comps": 2000}, {"comps": {"checked": 2000}}, set(), 500, 2000) == {"comps": 2000}
    sw.save_caps(tmp_path / "caps.json", {"comps": 99999, "heir_roll": "x"})
    assert sw.load_caps(tmp_path / "caps.json", ["comps", "heir_roll"], 500, 2000) == {"comps": 2000, "heir_roll": 500}
    sw.save_caps(tmp_path / "caps.json", {"divorce": 1000})               # a one-signal run
    assert sw.load_caps(tmp_path / "caps.json", ["comps", "divorce"], 500, 2000) == {"comps": 2000, "divorce": 1000}


def test_auto_cap_runs_end_to_end_and_saves_the_next_caps(tmp_path, monkeypatch):
    sw = _load_script()
    rows = [_row(f"A{i:09d}") for i in range(7)] + [_row(f"C{i:09d}", lt="comps") for i in range(2)]
    board = _board(tmp_path, rows)
    monkeypatch.setattr(sw, "discover", lambda: [_verifier("t", "tax_lien"), _verifier("c", "comps")])
    monkeypatch.setenv("HANDOFF_PUSH", "0")
    rc = sw.main(["--auto-cap", "3:12", "--docs", str(board.parent), "--ledger-dir", str(tmp_path / "led")])
    assert rc == 0
    assert json.loads(sw.CAPS_FILE.read_text()) == {"comps": 3, "tax_lien": 6}   # only the full one grew
    assert L.Ledger.load("tax_lien", tmp_path / "led").counts()["rows"] == 3
    assert sw.main(["--auto-cap", "3:12", "--docs", str(board.parent), "--ledger-dir", str(tmp_path / "led")]) == 0
    assert L.Ledger.load("tax_lien", tmp_path / "led").counts()["rows"] == 7     # 3 + min(6, 4 left)
    assert sw.main(["--auto-cap", "nonsense", "--docs", str(board.parent), "--ledger-dir", str(tmp_path / "led")]) == 2


def test_a_per_signal_cap_overrides_the_shared_one(tmp_path):
    sw = _load_script()
    rows = [_row(f"A{i:09d}") for i in range(9)] + [_row(f"C{i:09d}", lt="comps") for i in range(9)]
    board = _board(tmp_path, rows)
    vs = [_verifier("t", "tax_lien"), _verifier("c", "comps")]
    plan, _ = sw.select(board, vs, {"tax_lien": L.Ledger("tax_lien"), "comps": L.Ledger("comps")},
                        county=None, cap=2, now=NOW, caps={"comps": 5})
    assert len(plan["tax_lien"]) == 2 and len(plan["comps"]) == 5


# ------------------------------------------------------------------ per-verifier quota

def test_per_verifier_quota_gives_every_county_site_rows_where_a_shared_cap_gives_one_site_all(tmp_path):
    sw = _load_script()
    rows = [_row(f"W{i:09d}", "Wake", tier="HOT") for i in range(20)] \
        + [_row(f"P{i:09d}", "Pitt") for i in range(20)] + [_row(f"Y{i:09d}", "Yancey") for i in range(2)]
    board = _board(tmp_path, rows)
    vs = [_verifier("wake", "tax_lien", "Wake"), _verifier("pitt", "tax_lien", "Pitt"),
          _verifier("yancey", "tax_lien", "Yancey")]
    led = {"tax_lien": L.Ledger("tax_lien")}
    shared, _ = sw.select(board, vs, led, county=None, cap=10, now=NOW)
    assert {i[3].name for i in shared["tax_lien"]} == {"wake"}            # the old behaviour
    plan, _ = sw.select(board, vs, led, county=None, cap=10, now=NOW, per_verifier=5)
    by = {}
    for _p, _k, r, v in plan["tax_lien"]:
        by.setdefault(v.name, []).append(r["parcel_id"])
    assert {k: len(x) for k, x in by.items()} == {"wake": 5, "pitt": 5, "yancey": 2}
    assert [i[2]["county"] for i in plan["tax_lien"]][:5] == ["Wake"] * 5  # HOT rows still first
    assert len({i[1] for i in plan["tax_lien"]}) == 12                     # no row twice


# ------------------------------------------------------------------ signals side by side

def test_signals_run_side_by_side_and_each_saves_only_its_own_ledger(tmp_path, monkeypatch):
    sw = _load_script()
    live, peak = [0], [0]

    def slow(signal):
        async def verify(row, client):
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            await asyncio.sleep(0.02)
            live[0] -= 1
            return core.result(signal, "confirmed", {}, source="fake", version="v1", verifier=signal)
        return verify
    sigs = ["tax_lien", "comps", "heir_roll"]
    rows = [_row(f"{s[0].upper()}{i:09d}", lt=s) for s in sigs for i in range(6)]
    board = _board(tmp_path, rows)
    vs = [_verifier(s, s, verify=slow(s)) for s in sigs]
    ldir = tmp_path / "led"
    leds = {s: L.Ledger.load(s, ldir) for s in sigs}
    plan, _ = sw.select(board, vs, leds, county=None, cap=50, now=NOW)
    t0 = time.monotonic()
    t = asyncio.run(sw.run_checks(plan, leds, None, budget_s=60, save_every=2, row_timeout_s=5, host="h"))
    assert peak[0] == 3 and time.monotonic() - t0 < 0.02 * 18              # not one after another
    assert {s: t[s]["checked"] for s in sigs} == {s: 6 for s in sigs}
    for s in sigs:
        saved = L.Ledger.load(s, ldir)
        assert saved.counts()["rows"] == 6
        assert {e["latest"]["verifier"] for e in saved.rows.values()} == {s}
    # the old order is still there
    live[0] = peak[0] = 0
    leds2 = {s: L.Ledger.load(s, tmp_path / "led2") for s in sigs}
    asyncio.run(sw.run_checks(plan, leds2, None, budget_s=60, save_every=2, row_timeout_s=5,
                              host="h", concurrent=False))
    assert peak[0] == 1


def test_one_signal_crashing_outside_a_check_does_not_lose_the_other_signals(tmp_path, monkeypatch):
    sw = _load_script()
    rows = [_row(f"A{i:09d}") for i in range(3)] + [_row(f"C{i:09d}", lt="comps") for i in range(3)]
    board = _board(tmp_path, rows)
    vs = [_verifier("t", "tax_lien"), _verifier("c", "comps")]
    leds = {"tax_lien": L.Ledger.load("tax_lien", tmp_path / "led"), "comps": L.Ledger.load("comps", tmp_path / "led")}
    plan, _ = sw.select(board, vs, leds, county=None, cap=50, now=NOW)
    real = sw._save

    def save(led, host):
        if led.signal == "comps":
            raise OSError("disk")
        real(led, host)
    monkeypatch.setattr(sw, "_save", save)
    t = asyncio.run(sw.run_checks(plan, leds, None, budget_s=60, save_every=1, row_timeout_s=5, host="h"))
    assert t["comps"]["signal_error"] == 1 and t["tax_lien"]["checked"] == 3
    assert L.Ledger.load("tax_lien", tmp_path / "led").counts()["rows"] == 3


def test_the_time_budget_is_the_runs_not_each_signals(tmp_path):
    sw = _load_script()

    async def verify(row, client):
        await asyncio.sleep(0.05)
        return core.result(row["listing_type"], "confirmed", {}, source="fake", version="v1", verifier="x")
    rows = [_row(f"A{i:09d}") for i in range(40)] + [_row(f"C{i:09d}", lt="comps") for i in range(40)]
    board = _board(tmp_path, rows)
    vs = [_verifier("t", "tax_lien", verify=verify), _verifier("c", "comps", verify=verify)]
    leds = {"tax_lien": L.Ledger("tax_lien"), "comps": L.Ledger("comps")}
    plan, _ = sw.select(board, vs, leds, county=None, cap=50, now=NOW)
    for led in leds.values():
        led.save = lambda host=None: None
        led.path = None
    import unittest.mock as um
    with um.patch.object(sw, "_save", lambda led, host: None):
        t = asyncio.run(sw.run_checks(plan, leds, None, budget_s=0.4, save_every=100, row_timeout_s=5, host="h"))
    assert all(0 < t[s]["checked"] < 40 and t[s]["budget_stop"] == 1 for s in t)


# ------------------------------------------------------------------ prefetch hook

def test_a_verifier_with_prefetch_is_given_its_rows_in_batches_and_a_failing_prefetch_costs_nothing(tmp_path, monkeypatch):
    sw = _load_script()
    seen, fail = [], [False]

    async def prefetch(rows, client):
        seen.append([r["parcel_id"] for r in rows])
        if fail[0]:
            raise RuntimeError("boom")
    mod = types.SimpleNamespace(PREFETCH_BATCH=4, prefetch=prefetch)
    rows = [_row(f"A{i:09d}") for i in range(10)]
    board = _board(tmp_path, rows)
    v = _verifier("t", "tax_lien", module=mod)
    monkeypatch.setattr(sw, "_save", lambda led, host: None)
    for failing in (False, True):
        seen.clear()
        fail[0] = failing
        led = {"tax_lien": L.Ledger("tax_lien")}
        plan, _ = sw.select(board, [v], led, county=None, cap=50, now=NOW)
        t = asyncio.run(sw.run_checks(plan, led, None, budget_s=60, save_every=100, row_timeout_s=5, host="h"))
        assert [len(b) for b in seen] == [4, 4, 2] and t["tax_lien"]["checked"] == 10
        assert [p for b in seen for p in b] == [i[2]["parcel_id"] for i in plan["tax_lien"]]


# ------------------------------------------------------------------ punch list once a day

def test_the_punch_list_is_exported_once_a_day_on_the_real_ledger_directory(tmp_path, monkeypatch, capsys):
    sw = _load_script()
    ran = []
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd) or types.SimpleNamespace(
        returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(sw.L, "LEDGER_DIR", tmp_path / "led")
    monkeypatch.delenv("VERIFY_PUNCHLIST_EXPORT", raising=False)
    monkeypatch.delenv("VERIFY_PUNCHLIST_MIN_HOURS", raising=False)
    assert sw.export_punchlist(tmp_path / "b.gz", tmp_path / "led") == 0 and len(ran) == 1
    assert sw.export_punchlist(tmp_path / "b.gz", tmp_path / "led") == 0 and len(ran) == 1
    assert "skipped (last one" in capsys.readouterr().out
    old = time.time() - 21 * 3600
    os.utime(sw.PUNCHLIST_STAMP, (old, old))
    sw.export_punchlist(tmp_path / "b.gz", tmp_path / "led")
    assert len(ran) == 2
    monkeypatch.setenv("VERIFY_PUNCHLIST_MIN_HOURS", "0")                  # every run, as before
    sw.export_punchlist(tmp_path / "b.gz", tmp_path / "led")
    assert len(ran) == 3
    # a failed export is tried again next run
    sw.PUNCHLIST_STAMP.unlink()
    monkeypatch.delenv("VERIFY_PUNCHLIST_MIN_HOURS")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd) or types.SimpleNamespace(
        returncode=1, stdout="", stderr="x"))
    sw.export_punchlist(tmp_path / "b.gz", tmp_path / "led")
    assert not sw.PUNCHLIST_STAMP.exists()


def test_a_verifier_that_reports_a_refused_host_as_a_plain_answer_gets_nothing_recorded_and_waits(tmp_path, net, monkeypatch):
    """Most verifiers have no TRANSIENT_REASONS and no rest_host: a refused request must still
    never become a ledger entry, must not count as a clean round, and the verifier's rows must
    not be selected again while the host rests."""
    sw = _load_script()
    net.dead = {"dead.example"}

    async def verify(row, client):
        try:
            await client.get_text(f"https://dead.example/q?{row['parcel_id']}")
        except Exception as exc:  # noqa: BLE001
            return core.result("comps", "unconfirmed", {"reason": "lookup_failed", "detail": str(exc)},
                               source="fake", version="v1", verifier="comps_x")
        return core.result("comps", "confirmed", {}, source="fake", version="v1", verifier="comps_x")
    v = _verifier("comps_x", "comps", verify=verify)
    board = _board(tmp_path, [_row(f"C{i:09d}", lt="comps") for i in range(20)])
    led = L.Ledger("comps")
    plan, _ = sw.select(board, [v], {"comps": led}, county=None, cap=20, now=NOW)
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=sw.HOST_REST_FILE)
    monkeypatch.setattr(sw, "_save", lambda led, host: None)
    t = asyncio.run(sw.run_checks(plan, {"comps": led}, f, budget_s=60, save_every=1000,
                                  row_timeout_s=5, host="h", rest_file=sw.REST_FILE))["comps"]
    assert net.sent.count("dead.example") == 3
    assert t["checked"] == 3 and t["left_for_a_resting_host"] == 17 and len(led.rows) == 3
    assert sw.next_caps({"comps": 20}, {"comps": 20}, {"comps": t}, set(), 20, 80) == {"comps": 20}
    hosts = sw.load_resting_hosts(sw.HOST_REST_FILE)
    assert hosts["dead.example"]["verifiers"] == ["comps_x"]
    plan2, why = sw.select(board, [v], {"comps": L.Ledger("comps")}, county=None, cap=20,
                           now=datetime.now(timezone.utc), resting_hosts=hosts)
    assert plan2["comps"] == [] and why["comps"]["resting_host"] == 20


def test_a_request_cut_off_by_the_row_deadline_and_a_dropped_connection_both_count_as_unanswered(tmp_path, monkeypatch):
    import foreclosure_scraper.http_client as hc

    class ReadError(Exception):
        pass

    async def hang(url, **kw):
        if "drop" in url:
            raise ReadError("peer closed")
        await asyncio.sleep(30)
    monkeypatch.setattr(hc, "get_text", hang)
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")

    async def go():
        for _ in range(3):
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(f.get_text("https://hung.example/q"), timeout=0.01)
            with pytest.raises(ReadError):
                await f.get_text("https://drop.example/q")
    asyncio.run(go())
    assert set(f.resting_hosts) == {"hung.example", "drop.example"}


def test_an_error_page_between_timeouts_restarts_the_count(tmp_path, monkeypatch):
    import foreclosure_scraper.http_client as hc

    class HTTPStatusError(Exception):
        pass
    seq = iter([TimeoutError(), TimeoutError(), HTTPStatusError("503"), TimeoutError(), TimeoutError()])

    async def answer(url, **kw):
        raise next(seq)
    monkeypatch.setattr(hc, "get_text", answer)
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")

    async def go():
        for _ in range(5):
            with pytest.raises(Exception):
                await f.get_text("https://x.example/q")
    asyncio.run(go())
    assert not f.resting_hosts


# ------------------------------------------------------------------ our own stalls (2026-12-25)

def test_a_request_that_timed_out_across_our_own_stall_does_not_count_against_its_host(tmp_path, monkeypatch):
    import foreclosure_scraper.http_client as hc
    f = fetch.Fetcher(min_interval_s=0, host_rest_file=tmp_path / "hosts.json")

    async def stalled(url, **kw):
        f.note_stall()                        # a ledger save held the loop while this was in flight
        raise TimeoutError("connect timed out")
    monkeypatch.setattr(hc, "get_text", stalled)

    async def go(n):
        for _ in range(n):
            with pytest.raises(TimeoutError):
                await f.get_text("https://slow.example/q")
    asyncio.run(go(6))
    assert not f.resting_hosts and not (tmp_path / "hosts.json").exists()

    async def silent(url, **kw):
        raise TimeoutError("connect timed out")
    monkeypatch.setattr(hc, "get_text", silent)
    asyncio.run(go(3))                        # no stall: the host's own silence still rests it
    assert set(f.resting_hosts) == {"slow.example"}


def test_the_ledger_is_saved_mid_run_no_more_often_than_the_minimum_gap(tmp_path, net, monkeypatch):
    sw = _load_script()
    rows = [_row(f"B{i:09d}", "Berkeley", "heir_roll") for i in range(40)]
    board = _board(tmp_path, rows)
    v = _layer_verifier(sw)
    saves, stalls = [], []
    monkeypatch.setattr(sw, "_save", lambda led, host: saves.append(1))

    def run(gap):
        saves.clear()
        stalls.clear()
        monkeypatch.setattr(sw, "SAVE_MIN_SECONDS", gap)
        led = L.Ledger("heir_roll")
        plan, _ = sw.select(board, [v], {"heir_roll": led}, county=None, cap=100, now=NOW)
        f = fetch.Fetcher(min_interval_s=0)
        monkeypatch.setattr(f, "note_stall", lambda end=None: stalls.append(1))
        asyncio.run(sw.run_checks(plan, {"heir_roll": led}, f, budget_s=60, save_every=10,
                                  row_timeout_s=5, host="h", defer_wait_s=0))
        return len(saves)
    assert run(0) == 5                        # every 10 rows, and once at the end of the signal
    assert len(stalls) == 5                   # each save is reported to the fetcher as a stall
    assert run(3600) == 1                     # inside the gap: only the save at the end
