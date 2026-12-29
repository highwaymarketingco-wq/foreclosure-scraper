"""scripts/verification_sweep.py: a verifier whose source gives this machine nothing but
source-health answers rests, and its rows stop using up the round (VM1, 2026-12-23: 1,755 of
every 2,000 tax_lien rows were the same refused Rutherford rows). No network."""
from __future__ import annotations

import gzip
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from foreclosure_scraper.verification import core
from foreclosure_scraper.verification import ledger as L
from foreclosure_scraper.verification.registry import Verifier

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def _load_script():
    spec = importlib.util.spec_from_file_location("verification_sweep_rest", REPO / "scripts" / "verification_sweep.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(n, county):
    return {"source": "s", "source_url": "https://x/roll.pdf", "listing_type": "tax_lien",
            "state": "NC", "county": county, "parcel_id": f"{county[:2].upper()}{n:08d}",
            "street_address": f"{n} Main St", "raw": {"distress_stack": {"tier": "WARM"}}}


def _verifier(name, county, calls, refuse):
    async def verify(row, client):
        calls.append(row["parcel_id"])
        if refuse():
            return core.result("tax_lien", "unconfirmed", {"reason": "source_refusing"},
                               source="fake", version="v1", verifier=name)
        return core.result("tax_lien", "confirmed", {}, source="fake", version="v1", verifier=name)
    return Verifier(name=name, signal="tax_lien", version="v1", ttl_days=30,
                    applies=lambda r: r.get("county") == county, verify=verify,
                    governs=("tax_lien",), transient_reasons=("source_refusing",))


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    sw = _load_script()
    docs = tmp_path / "docs"
    docs.mkdir()
    rows = [_row(i, "Rutherford") for i in range(40)] + [_row(i, "Buncombe") for i in range(10)]
    (docs / "listings.json.gz").write_bytes(gzip.compress(json.dumps(rows).encode()))
    monkeypatch.setattr(sw, "RUN_LOCK", tmp_path / "sweep.lock")
    monkeypatch.setattr(sw, "REST_FILE", tmp_path / "var" / "verify_resting.json")
    monkeypatch.setenv("HANDOFF_PUSH", "0")
    return sw, docs, tmp_path


def test_rests_grow_and_an_answer_starts_the_count_over(tmp_path):
    sw = _load_script()
    f = tmp_path / "rest.json"
    assert sw.load_resting(f, NOW) == {}
    hours = []
    for i in range(5):
        e = sw.note_round(f, {"v_a": "source_refusing"}, set(), NOW)["v_a"]
        hours.append(e["hours"])
        assert e["trips"] == i + 1
    assert hours == [6, 24, 72, 168, 168]
    assert set(sw.load_resting(f, NOW + timedelta(hours=167))) == {"v_a"}
    assert sw.load_resting(f, NOW + timedelta(hours=169)) == {}
    assert sw.note_round(f, {}, {"v_a"}, NOW) == {}          # it answered about a row
    assert sw.load_resting(f, NOW) == {}
    assert sw.note_round(f, {"v_a": "x"}, set(), NOW)["v_a"]["hours"] == 6     # count started over
    before = f.read_text()
    sw.note_round(f, {}, {"v_other"}, NOW)                    # nothing to change: file left as is
    assert f.read_text() == before


def test_a_resting_verifiers_rows_are_not_selected(sweep):
    sw, docs, _ = sweep
    ru, bu = _verifier("fake_ru", "Rutherford", [], lambda: True), _verifier("fake_bu", "Buncombe", [], lambda: False)
    led = {"tax_lien": L.Ledger("tax_lien")}
    plan, why = sw.select(docs / "listings.json.gz", [ru, bu], led, county=None, cap=20, now=NOW)
    assert sum(r["county"] == "Rutherford" for _p, _k, r, _v in plan["tax_lien"]) >= 10
    plan, why = sw.select(docs / "listings.json.gz", [ru, bu], led, county=None, cap=20, now=NOW,
                          resting={"fake_ru": {}})
    assert [r["county"] for _p, _k, r, _v in plan["tax_lien"]] == ["Buncombe"] * 10
    assert why["tax_lien"]["resting_source"] == 40


def test_a_refusing_source_ends_its_round_early_rests_and_frees_the_next_round(sweep, monkeypatch):
    sw, docs, tmp = sweep
    ru_calls, bu_calls, refusing = [], [], [True]
    monkeypatch.setattr(sw, "discover", lambda: [_verifier("fake_ru", "Rutherford", ru_calls, lambda: refusing[0]),
                                                 _verifier("fake_bu", "Buncombe", bu_calls, lambda: False)])
    ldir = tmp / "ledger"
    args = ["--signal", "tax_lien", "--max-rows", "60", "--docs", str(docs), "--ledger-dir", str(ldir),
            "--defer-wait-s", "0"]
    assert sw.main(args) == 0
    # 25 refused answers in a row end the verifier's round: no second fetch, the rest unfetched
    assert len(ru_calls) == sw.REST_BREAK_AFTER
    assert len(bu_calls) == 10
    led = L.Ledger.load("tax_lien", ldir)
    assert led.counts()["confirmed"] == 10 and led.counts()["unconfirmed"] == sw.REST_BREAK_AFTER
    assert led.last_run["result"]["left_for_a_resting_source"] >= 10
    rest = json.loads(sw.REST_FILE.read_text())
    assert rest["fake_ru"]["trips"] == 1 and rest["fake_ru"]["hours"] == 6
    # next round: none of its rows is selected or fetched while it rests
    ru_calls.clear()
    bu_calls.clear()
    assert sw.main(args) == 0
    assert ru_calls == [] and bu_calls == []
    assert L.Ledger.load("tax_lien", ldir).last_run["selection"]["resting_source"] == 40
    # --no-rest tries the source again by hand; it answers now, and the rest is not touched
    refusing[0] = False
    assert sw.main(args + ["--no-rest"]) == 0
    assert len(ru_calls) == 40 - sw.REST_BREAK_AFTER   # the 25 refused 0 hours ago are not due yet
    assert "fake_ru" in json.loads(sw.REST_FILE.read_text())


def test_a_short_outage_does_not_rest_a_verifier(sweep, monkeypatch):
    sw, docs, tmp = sweep
    calls, n = [], [0]

    def refuse():
        n[0] += 1
        return n[0] <= 10                     # ten refused answers, then the source is back
    monkeypatch.setattr(sw, "discover", lambda: [_verifier("fake_ru", "Rutherford", calls, refuse)])
    assert sw.main(["--signal", "tax_lien", "--max-rows", "40", "--docs", str(docs),
                    "--ledger-dir", str(tmp / "ledger"), "--defer-wait-s", "0"]) == 0
    assert len(calls) == 50                   # 40 rows, the ten deferred ones fetched once more
    assert not sw.REST_FILE.exists()
    assert L.Ledger.load("tax_lien", tmp / "ledger").counts()["confirmed"] == 40


def test_held_sources_are_not_selected_before_their_date_unless_named(sweep, monkeypatch):
    sw, docs, _ = sweep
    src = "counties_generic.arcgis_distress.greenville_unpaid_tax_parcels"
    rows = [dict(_row(i, "Greenville"), source=src) for i in range(5)] + [_row(i, "Buncombe") for i in range(3)]
    (docs / "listings.json.gz").write_bytes(gzip.compress(json.dumps(rows).encode()))
    v = Verifier(name="fake_any", signal="tax_lien", version="v1", ttl_days=30,
                 applies=lambda r: True, verify=None, governs=("tax_lien",))
    led = {"tax_lien": L.Ledger("tax_lien")}
    assert sw.held_sources(NOW) == {src: "tax_lien", "counties_sc.greenwood_corebtpay_delinquent_tax": "tax_lien"}
    assert sw.held_sources(datetime(2027, 1, 16, tzinfo=timezone.utc)) == {src: "tax_lien"}
    assert sw.held_sources(datetime(2027, 2, 28, tzinfo=timezone.utc)) == {}
    monkeypatch.setenv("TAX_VERIFY_GREENVILLE_NOT_BEFORE", "2026-12-01")
    assert src not in sw.held_sources(NOW)
    monkeypatch.delenv("TAX_VERIFY_GREENVILLE_NOT_BEFORE")
    plan, why = sw.select(docs / "listings.json.gz", [v], led, county=None, cap=20, now=NOW,
                          held=sw.held_sources(NOW))
    assert [r["county"] for _p, _k, r, _v in plan["tax_lien"]] == ["Buncombe"] * 3
    assert why["tax_lien"]["held_source"] == 5
    plan, _ = sw.select(docs / "listings.json.gz", [v], led, county=None, cap=20, now=NOW)
    assert len(plan["tax_lien"]) == 8          # no hold passed (a --source run): all rows
    other = Verifier(name="fake_other", signal="code_enforcement", version="v1", ttl_days=30,
                     applies=lambda r: True, verify=None, governs=("code_enforcement",))
    plan, _ = sw.select(docs / "listings.json.gz", [other], {"code_enforcement": L.Ledger("code_enforcement")},
                        county=None, cap=20, now=NOW, held=sw.held_sources(NOW))
    assert len(plan["code_enforcement"]) == 8  # the hold is about the tax check only
