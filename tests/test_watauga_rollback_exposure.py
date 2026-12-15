import asyncio

import foreclosure_scraper.enrichment_watauga_rollback_exposure as mod
from foreclosure_scraper.enrichment_watauga_rollback_exposure import (
    SRC_KEY, _already_done, build_rollback_block, enrich_watauga_rollback_exposure,
)
from foreclosure_scraper.models import Listing


def _li(pid, county="Watauga", state="NC", raw=None):
    return Listing.model_construct(parcel_id=pid, county=county, state=state, raw=raw if raw is not None else {})


def _patch_fetch(monkeypatch, data, calls):
    async def fake(c):
        calls.append(1)
        if isinstance(data, Exception):
            raise data
        return data
    monkeypatch.setattr(mod, "fetch_deferred_by_pid", fake)


def test_block_none_without_gap():
    assert build_rollback_block({}) is None
    assert build_rollback_block({"deferred_value": 0}) is None
    assert build_rollback_block({"deferred_value": 307800.0})["deferred_value"] == 307800.0


def test_marks_match_and_no_match_and_is_idempotent(monkeypatch):
    calls = []
    _patch_fetch(monkeypatch, {"186937276 0000".replace(" ", ""): {"deferred_value": 307800.0, "market_value": 320700, "taxable_value": 12900}}, calls)
    hit, miss, other = _li("1869-37-2760-000"), _li("1111-11-1111-000"), _li("9", county="Ashe")
    s = asyncio.run(enrich_watauga_rollback_exposure([hit, miss, other]))
    assert s["eligible"] == 2 and s["matched"] == 1
    assert "rollback_exposure" in hit.raw and _already_done(hit.raw)
    assert "rollback_exposure" not in miss.raw and _already_done(miss.raw)
    assert SRC_KEY not in other.raw
    s2 = asyncio.run(enrich_watauga_rollback_exposure([hit, miss]))
    assert s2["eligible"] == 0 and len(calls) == 1  # no refetch


def test_failed_fetch_leaves_rows_unmarked(monkeypatch):
    _patch_fetch(monkeypatch, RuntimeError("boom"), [])
    li = _li("1869-37-2760-000")
    s = asyncio.run(enrich_watauga_rollback_exposure([li]))
    assert s["errors"] == 1 and not _already_done(li.raw)


# ---- fixture-based tests (real gissvr.watgov.org response saved 2026-12-09) ----
import importlib.util
import json
import sys
from pathlib import Path

import httpx

FIX = Path(__file__).parent / "fixtures" / "watauga_parcelsdbf_page.json"


def _fixture():
    return json.loads(FIX.read_text())


def _run_fetch(pages):
    """Run fetch_deferred_by_pid against a MockTransport serving `pages` in order."""
    seen = []

    def handler(req):
        seen.append(dict(req.url.params))
        return httpx.Response(200, json=pages[min(len(seen) - 1, len(pages) - 1)])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await mod.fetch_deferred_by_pid(c)
    return asyncio.run(go()), seen


def test_fetch_parses_real_fixture_and_filters_noise():
    page = _fixture()
    page["exceededTransferLimit"] = False
    page["features"].append({"attributes": {"PIN": "1111-11-1111-000", "APTOTALVAL": 100500, "TAXTOTAL": 100000}})  # gap 500 < MIN_GAP
    page["features"].append({"attributes": {"PIN": "2222-22-2222-000", "APTOTALVAL": None, "TAXTOTAL": 5}})
    out, _ = _run_fetch([page])
    assert out["1869372760000"] == {"deferred_value": 307800.0, "market_value": 320700, "taxable_value": 12900}
    assert len(out) == 6 and "1111111111000" not in out and "2222222222000" not in out


def test_fetch_paginates_on_exceeded_transfer_limit():
    p1, p2 = _fixture(), _fixture()
    p2["features"] = [{"attributes": {"PIN": "9999-99-9999-000", "APTOTALVAL": 50000, "TAXTOTAL": 1000}}]
    p2["exceededTransferLimit"] = False
    out, seen = _run_fetch([p1, p2])
    assert len(seen) == 2 and seen[1]["resultOffset"] == "6" and "9999999999000" in out


def test_fetch_raises_when_truncated_or_error(monkeypatch):
    monkeypatch.setattr(mod, "MAX_PAGES", 2)
    try:
        _run_fetch([_fixture()])
        assert False, "expected truncation error"
    except RuntimeError as e:
        assert "MAX_PAGES" in str(e)
    try:
        _run_fetch([{"error": {"code": 400}}])
        assert False
    except RuntimeError as e:
        assert "query error" in str(e)


def test_enrich_end_to_end_on_fixture(monkeypatch):
    page = _fixture()
    page["exceededTransferLimit"] = False
    monkeypatch.setattr(mod, "ENABLED", True)

    class FakeClient(httpx.AsyncClient):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, json=page))
            super().__init__(*a, **k)
    monkeypatch.setattr(mod.httpx, "AsyncClient", FakeClient)
    hit, miss = _li("1869-37-2760-000"), _li("0000-00-0000-000", county="Watauga County")
    s = asyncio.run(enrich_watauga_rollback_exposure([hit, miss]))
    assert s["matched"] == 1 and s["deferred_pids"] == 6
    b = hit.raw["rollback_exposure"]
    assert b["deferred_value"] == 307800.0 and b["match_method"] == "parcel_id" and b["estimate_is_floor"]
    assert hit.raw[SRC_KEY]["matched"] is True and miss.raw[SRC_KEY]["matched"] is False


# ---- backfill script: --allow-large guard, board_lock, idempotency ----
def _load_backfill():
    p = Path(__file__).resolve().parent.parent / "scripts" / "backfill_watauga_rollback_exposure.py"
    spec = importlib.util.spec_from_file_location("bf_watauga", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _wire_backfill(monkeypatch, bf, rows, size_ok):
    from contextlib import contextmanager
    events = []

    @contextmanager
    def fake_lock(repo, owner=None):
        events.append(("lock", owner))
        yield
    monkeypatch.setattr(bf, "board_lock", fake_lock)
    monkeypatch.setattr(bf, "iter_board_rows", lambda p: iter(rows))
    monkeypatch.setattr(bf, "board_patch_size_state",
                        lambda d: {"ok": size_ok, "reason": "board too large"})
    monkeypatch.setattr(bf, "patch_existing_rows",
                        lambda patches, meta, docs_dir=None: events.append(("patch", patches)) or
                        {"applied": len(patches), "existing": 1, "not_found": 0, "duplicate_key_matches": 0})
    return events


def _rows():
    # Row 2's parcel is deliberately a real-shaped NON-match (no fixture page entry covers it),
    # not a degenerate one: "0000-00-0000-000" used to serve this "no match" role until
    # Listing._normalize_parcel() started rejecting an all-zero value (2026-12-15, the
    # Spartanburg parcel:...:0 placeholder fix) -- after that, this row's parcel no longer
    # takes the parcel: dedupe_key() branch, it falls through to the url: one, and this
    # fixture's rows carry no source_url at all (only _collect_candidates's own
    # _APPEND_SIG_FIELDS-scoped "light" Listing is built from them), so dedupe_key() raised
    # AttributeError and _collect_candidates's `except Exception: continue` silently dropped
    # the row -- a latent fixture gap this test's intent never meant to exercise.
    base = dict(county="Watauga", state="NC", address="1 A St", source="x", listing_type="tax_delinquent")
    return [dict(base, parcel_id="1869-37-2760-000", raw={}),
            dict(base, parcel_id="1870-05-3399-000", address="2 B St", raw={}),
            dict(base, parcel_id="1877-19-1128-000", address="3 C St", raw={SRC_KEY: {"matched": False}}),
            dict(base, parcel_id="", address="4 D St", raw={}),
            dict(base, county="Ashe", parcel_id="5", raw={})]


def test_backfill_collect_skips_attempted_and_non_watauga(monkeypatch):
    bf = _load_backfill()
    monkeypatch.setattr(bf, "iter_board_rows", lambda p: iter(_rows()))
    cands, total, amb = bf._collect_candidates("x")
    assert total == 5 and len(cands) == 2 and amb == 0
    assert all(li.parcel_id in ("1869-37-2760-000", "1870-05-3399-000") for li in cands.values())


def test_backfill_refuses_large_board_without_flag_and_locks(monkeypatch, capsys):
    bf = _load_backfill()
    events = _wire_backfill(monkeypatch, bf, _rows(), size_ok=False)
    _patch_fetch(monkeypatch, {"1869372760000": {"deferred_value": 307800.0, "market_value": 320700, "taxable_value": 12900}}, [])
    monkeypatch.setattr(sys, "argv", ["bf"])
    assert bf.main() == 1
    assert ("lock", "watauga_rollback_backfill") in events
    assert not any(e[0] == "patch" for e in events)
    assert "REFUSING" in capsys.readouterr().out


def test_backfill_allow_large_writes_marker_for_every_attempted_row(monkeypatch):
    bf = _load_backfill()
    monkeypatch.delenv("BOARD_PATCH_ALLOW_LARGE", raising=False)
    events = _wire_backfill(monkeypatch, bf, _rows(), size_ok=False)
    _patch_fetch(monkeypatch, {"1869372760000": {"deferred_value": 307800.0, "market_value": 320700, "taxable_value": 12900}}, [])
    monkeypatch.setattr(sys, "argv", ["bf", "--allow-large"])
    assert bf.main() == 0
    patches = next(e[1] for e in events if e[0] == "patch")
    assert len(patches) == 2  # match AND no-match both marked
    raws = [p["raw"] for p in patches.values()]
    assert sum("rollback_exposure" in r for r in raws) == 1
    assert all(SRC_KEY in r for r in raws)
    import os
    assert os.environ.pop("BOARD_PATCH_ALLOW_LARGE") == "1"


def test_backfill_dry_run_no_lock_no_write(monkeypatch):
    bf = _load_backfill()
    events = _wire_backfill(monkeypatch, bf, _rows(), size_ok=True)
    _patch_fetch(monkeypatch, {}, [])
    monkeypatch.setattr(sys, "argv", ["bf", "--dry-run"])
    assert bf.main() == 0 and events == []


def test_backfill_second_pass_has_zero_candidates(monkeypatch):
    """Regression guard (Brunswick _already_done bug): after a run, rows applied back to the board
    with markers -- including no-match rows -- are never candidates again."""
    bf = _load_backfill()
    rows = _rows()
    events = _wire_backfill(monkeypatch, bf, rows, size_ok=True)
    _patch_fetch(monkeypatch, {"1869372760000": {"deferred_value": 307800.0, "market_value": 320700, "taxable_value": 12900}}, [])
    monkeypatch.setattr(sys, "argv", ["bf"])
    assert bf.main() == 0
    patches = next(e[1] for e in events if e[0] == "patch")
    # apply patches to the simulated board (keys are dedupe_key; map via the same function)
    for r in rows:
        li = bf._light(r)
        try:
            k = li.dedupe_key()
        except Exception:
            continue
        if k in patches:
            r["raw"].update(patches[k]["raw"])
    cands, _, _ = bf._collect_candidates("x")
    assert cands == {}
