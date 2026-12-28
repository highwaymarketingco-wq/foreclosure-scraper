"""scripts/backfill_comps.py's outer write-retry loop (2026-12-17).

Added after finding, live on VM1 (ps -ef + logs/.board.lock's own pid file, polled live --
not assumed), that tonight's comps_sweep_20261217.log had 945 BoardIntegrityError
(_TornPartsError) crashes with ZERO successful patch_existing_rows() writes in 5+ hours,
against 17 such crashes across the entire prior 11-day comps_sweep_20261206.log run. Root
cause: 8 concurrent board-writing backfills on VM1 at once tonight, a disk at 97% full, and
patch_existing_rows()'s own full-board rewrite on every call (deliberate, not a bug -- see
write_parts()'s docstring) together push a single writer's lock-held commit well past the
~48s budget _bp.resolve()'s own internal retry spends before raising -- one hold was directly
observed still in progress after 8+ continuous minutes for a single 300-row batch. Before
this change backfill_comps.py had nothing standing between that raise and losing its entire
invocation's live-fetched comps data; only BoardLockBusy was even caught, and not retried.

Covers:
  1. A transient BoardLockBusy/BoardChangedSinceLoad/BoardIntegrityError on an early attempt,
     succeeding on a later one, returns 0 and reports the real result -- the SAME `patches`
     dict object is reused across attempts (no live re-fetch, no re-diffing).
  2. Exhausting every attempt on BoardLockBusy returns 1 with the original "patches...lost"
     message (unchanged user-facing behavior from before this change, just retried first).
  3. Exhausting every attempt on BoardIntegrityError returns 1 with a message naming the real
     fix (scripts/board_manifest.py --rebuild), not a bare traceback -- and does NOT claim
     more attempts would help.
  4. The lock is released between attempts (a fresh board_lock(...) call happens each time,
     never one call held across the whole retry loop) and time.sleep() is called with the
     growing backoff between attempts, never after the last one.
  5. A clean first attempt makes exactly one board_lock()/patch_existing_rows() call and
     sleeps zero times -- the retry path adds no overhead on the common case.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import backfill_comps as B  # noqa: E402


class _FakeLockCM:
    """A board_lock(...) stand-in: raises `exc` on __enter__ when given one, else a no-op
    context manager, matching how the real board_lock() is used here (no `as` binding)."""

    def __init__(self, exc=None):
        self._exc = exc

    def __enter__(self):
        if self._exc is not None:
            raise self._exc
        return self

    def __exit__(self, *a):
        return False


def _comps_row(i, source_url=None, parcel_id="123456789"):
    return {
        "state": "NC", "county": "Buncombe", "parcel_id": parcel_id, "street_address": f"{i} Main St",
        "zip_code": None, "case_number": None, "source_url": source_url or f"https://x/{i}",
        "listing_type": "foreclosure", "city": None, "latitude": None, "longitude": None,
        "property_kind": None, "living_sqft": None, "bedrooms": None, "bathrooms": None,
        "year_built": None, "lot_size_sqft": None, "acreage": None, "market_value": None,
        "tax_value": None, "land_use": None, "description": None, "source": "test", "raw": {},
    }


def _set_up_one_real_patch(monkeypatch):
    """One candidate row that enrich_with_comps() will mark as matched, so exactly one patch
    reaches the write block -- common setup for every test below."""
    rows = [_comps_row(1)]
    monkeypatch.setattr(B, "iter_board_rows_with_detail", lambda path, keys: iter(rows))

    async def fake_enrich(candidates):
        candidates[0].raw = {"comps": [{"address": "1 Main St"}]}
        return {"backfilled": 1}

    monkeypatch.setattr(B, "enrich_with_comps", fake_enrich)
    monkeypatch.setattr(sys, "argv", ["backfill_comps.py", "--max-rows", "10"])


def test_transient_failures_then_success_retries_the_same_patches(monkeypatch, capsys):
    _set_up_one_real_patch(monkeypatch)

    lock_calls = []

    def fake_board_lock(*a, **kw):
        lock_calls.append((a, kw))
        # succeed every time -- these two failures come from patch_existing_rows() itself
        return _FakeLockCM(None)

    monkeypatch.setattr(B, "board_lock", fake_board_lock)

    patch_calls = []

    def fake_patch_existing_rows(patches, meta, docs_dir):
        patch_calls.append(patches)
        if len(patch_calls) == 1:
            raise B.BoardLockBusy("logs/.board.lock", 999, "other_writer")
        if len(patch_calls) == 2:
            raise B.BoardIntegrityError("torn")
        return {"applied": len(patches), "matched": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", fake_patch_existing_rows)

    sleeps = []
    monkeypatch.setattr(B.time, "sleep", lambda s: sleeps.append(s))

    rc = B.main()

    assert rc == 0
    assert len(patch_calls) == 3
    # the exact same dict object every time -- nothing was rebuilt between attempts
    assert patch_calls[0] is patch_calls[1] is patch_calls[2]
    assert len(lock_calls) == 3
    assert sleeps == [B._WRITE_BACKOFF_S[0], B._WRITE_BACKOFF_S[1]]
    out = capsys.readouterr().out
    assert "patch_existing_rows: {'applied'" in out


def test_board_lock_busy_exhausted_returns_1_with_lost_patches_message(monkeypatch, capsys):
    _set_up_one_real_patch(monkeypatch)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _FakeLockCM(
        B.BoardLockBusy("logs/.board.lock", 1, "other_writer")))
    sleeps = []
    monkeypatch.setattr(B.time, "sleep", lambda s: sleeps.append(s))

    rc = B.main()

    assert rc == 1
    assert len(sleeps) == B._WRITE_ATTEMPTS - 1
    out = capsys.readouterr().out
    assert "refusing to write" in out
    assert "lost" in out
    assert "re-run to redo them" in out


def test_board_integrity_error_exhausted_names_the_real_fix_not_a_traceback(monkeypatch, capsys):
    _set_up_one_real_patch(monkeypatch)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _FakeLockCM(None))

    def always_torn(patches, meta, docs_dir):
        raise B.BoardIntegrityError("listings_part_015.json.gz: size mismatch")

    monkeypatch.setattr(B, "patch_existing_rows", always_torn)
    sleeps = []
    monkeypatch.setattr(B.time, "sleep", lambda s: sleeps.append(s))

    rc = B.main()

    assert rc == 1
    assert len(sleeps) == B._WRITE_ATTEMPTS - 1
    out = capsys.readouterr().out
    assert "board_manifest.py --rebuild" in out
    assert "REFUSING" in out
    assert "Traceback" not in out


def test_lock_released_between_attempts_not_held_across_the_whole_retry(monkeypatch):
    """Each attempt gets its OWN board_lock(...) call (and so its own __enter__/__exit__) --
    never one lock instance reused or held across a sleep between attempts."""
    _set_up_one_real_patch(monkeypatch)

    lock_instances = []

    def fake_board_lock(*a, **kw):
        cm = _FakeLockCM(B.BoardLockBusy("logs/.board.lock", 999, "other_writer") if len(lock_instances) < 2 else None)
        lock_instances.append(cm)
        return cm

    monkeypatch.setattr(B, "board_lock", fake_board_lock)
    monkeypatch.setattr(B, "patch_existing_rows",
                        lambda patches, meta, docs_dir: {"applied": len(patches)})
    monkeypatch.setattr(B.time, "sleep", lambda s: None)

    rc = B.main()

    assert rc == 0
    assert len(lock_instances) == 3
    assert len(set(id(cm) for cm in lock_instances)) == 3  # three distinct instances


def test_clean_first_attempt_calls_lock_and_patch_exactly_once_and_never_sleeps(
        monkeypatch, capsys):
    _set_up_one_real_patch(monkeypatch)
    lock_calls = []
    monkeypatch.setattr(B, "board_lock",
                        lambda *a, **kw: (lock_calls.append(1), _FakeLockCM(None))[1])
    patch_calls = []
    monkeypatch.setattr(B, "patch_existing_rows", lambda patches, meta, docs_dir: (
        patch_calls.append(patches), {"applied": len(patches)})[1])
    sleeps = []
    monkeypatch.setattr(B.time, "sleep", lambda s: sleeps.append(s))

    rc = B.main()

    assert rc == 0
    assert len(lock_calls) == 1
    assert len(patch_calls) == 1
    assert sleeps == []
