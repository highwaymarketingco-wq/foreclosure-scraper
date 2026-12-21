"""scripts/backfill_sc_divorce.py -- two-pass streaming rewrite (2026-12-14).

The original loaded the whole board via load_board(), held board_lock() for the
entire run, and rewrote the FULL board via write_artifact() after every round
(up to MAX_ROUNDS_DEFAULT=60 times). See the module's own docstring for the
full OOM history and the two-pass design this replaces it with.

Covers:
  1. scan_thin()'s eligibility filter (SC + owner_name + resolvable county) --
     the same pre-staleness filter enrich_sc_divorce() applies internally.
  2. _select_targets() reproduces enrich_sc_divorce()'s own
     targets/_order/cap logic byte-for-byte against equivalent real Listings
     (cross-checked directly against the real module's private helpers, not
     just against this script's own mirrors).
  3. fetch_full_rows() returns the FULL, unmodified raw dict for exactly the
     rows pass 1 selected (by dedupe_key), bounded by that selection -- never
     by board size -- and never touches a non-SC row even when present.
  4. build_patches(): only rows whose watched raw keys actually changed get a
     patch; a dedupe_key collision drops both; distress_stack's sibling
     fields (tier/score/stack/signals) survive a categories-only append
     untouched in the patch (the shallow raw.update() hazard the module
     docstring calls out).
  5. --dry-run computes total_pending via pass 1 alone, zero network calls,
     zero patch_existing_rows calls.
  6. A real round: patches are built from exactly the searched/changed rows
     and handed to patch_existing_rows() once, inside board_lock().
  7. Round-to-round: a row patched in round 1 is stale no longer, so round 2's
     fresh re-scan does not re-select it -- the design's "no in-memory state
     needed across rounds" property, exercised against a fake board that the
     fake patch_existing_rows actually mutates.
"""
from __future__ import annotations

import copy
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import backfill_sc_divorce as B  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

NOW = datetime.now(timezone.utc)


def _sc_row(i, owner="John Smith", county="Spartanburg", fetched_days_ago=None,
            case_count=0, tier=None, distress_extra=None, source="counties_sc.tax_delinquent"):
    raw = {}
    if fetched_days_ago is not None:
        raw["divorce"] = {"fetched_at": (NOW - timedelta(days=fetched_days_ago)).isoformat(),
                           "case_count": case_count}
    ds = {"tier": tier, "categories": []}
    if distress_extra:
        ds.update(distress_extra)
    raw["distress_stack"] = ds
    return {
        "state": "SC", "county": county, "parcel_id": f"P{i}", "street_address": f"{i} Main St",
        "zip_code": "29601", "case_number": None, "source_url": f"https://example.test/sc/{i}",
        "source": source, "owner_name": owner, "sale_date": None, "raw": raw,
    }


def _nc_row(i, owner="Jane Doe", county="Wake"):
    return {
        "state": "NC", "county": county, "parcel_id": f"NC{i}", "street_address": f"{i} Oak St",
        "zip_code": "27601", "case_number": None, "source_url": f"https://example.test/nc/{i}",
        "source": "counties_nc.tax", "owner_name": owner, "sale_date": None, "raw": {},
    }


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _dedupe_key_of_rec(rec: dict) -> str:
    li = Listing.model_construct(**{k: rec.get(k) for k in B._IDENTITY_FIELDS})
    return B._dedupe_key(li)


# --------------------------------------------------------------------------- #
# scan_thin(): eligibility filter
# --------------------------------------------------------------------------- #

def test_scan_thin_keeps_only_sc_owner_named_resolvable_county_rows(tmp_path, monkeypatch):
    rows = [
        _sc_row(1),                                   # eligible
        _nc_row(2),                                   # wrong state
        _sc_row(3, owner=""),                          # no owner_name
        _sc_row(4, county="Nowhereville"),             # unresolvable county
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    thin, scanned = B.scan_thin(tmp_path)
    assert scanned == 4
    assert len(thin) == 1
    assert thin[0].owner_name == "John Smith"


def _bulk_portal_row(i, owner, county="Orangeburg",
                      shared_url="https://orangeburgtreasurer.qpaybill.com/Taxes/TaxesDefaultType4.aspx"):
    """A row with no parcel_id/street_address/case_number -- only a shared bulk-portal
    source_url, same shape as the real Orangeburg/Lexington/Newberry/Laurens qpaybill
    clusters found live 2026-12-17 (see scan_thin()'s own docstring)."""
    return {
        "state": "SC", "county": county, "parcel_id": None, "street_address": None,
        "zip_code": None, "case_number": None, "source_url": shared_url,
        "source": "counties_sc.qpaybill_tax", "owner_name": owner, "sale_date": None,
        "raw": {"distress_stack": {"tier": None, "categories": []}},
    }


def test_scan_thin_excludes_rows_with_no_real_identity_signal(tmp_path, monkeypatch):
    """Guard added 2026-12-17 alongside the dedupe_key collision it was causing (same
    shape as backfill_voter_phone.py's own guard). Must exclude a row with none of
    parcel_id/street_address/(case_number+county), keep one with any single one of
    those fields, and NOT key off whether source_url happens to be shared -- that's
    incidental to the real bulk-portal pattern, not the guard's own condition."""
    rows = [
        _sc_row(1, owner="Has Parcel And Address"),
        _bulk_portal_row(2, owner="No Identity A"),      # excluded: no identity field
        _bulk_portal_row(3, owner="No Identity B"),      # same shared URL, also excluded
        {**_sc_row(4, owner="Has Case Number"), "parcel_id": None, "street_address": None,
         "case_number": "2024DR1234"},                   # kept: case_number + county
        {**_bulk_portal_row(5, owner="Has Parcel Despite Shared Url"), "parcel_id": "P5"},
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    thin, scanned = B.scan_thin(tmp_path)
    assert scanned == 5
    kept = {r.owner_name for r in thin}
    assert kept == {"Has Parcel And Address", "Has Case Number", "Has Parcel Despite Shared Url"}


# --------------------------------------------------------------------------- #
# _select_targets(): staleness + ordering + cap, cross-checked against the
# real enrichment_sc_divorce module's own private helpers on equivalent
# Listings (not just against this script's own mirrors of them).
# --------------------------------------------------------------------------- #

def test_select_targets_matches_real_module_ordering_and_pending_count():
    import random

    from foreclosure_scraper import enrichment_sc_divorce as E

    rng = random.Random(7)
    counties = ["Spartanburg", "Anderson", "Pickens", "Oconee", "Cherokee"]
    sources = ["counties_sc.tax_delinquent", "counties_sc.vacant_lot", "sc_dew_lien_registry"]
    recs = []
    for i in range(300):
        has_fetched = rng.random() < 0.6
        fetched_days_ago = rng.uniform(0, 60) if has_fetched else None
        recs.append(_sc_row(
            i, owner=("ACME CORP" if rng.random() < 0.2 else "Person") + f" {i}",
            county=rng.choice(counties), source=rng.choice(sources),
            fetched_days_ago=fetched_days_ago,
            case_count=rng.choice([0, 0, 0, 1]) if has_fetched else 0,
            tier=("HOT" if rng.random() < 0.1 else None),
        ))

    thin = [B._thin_row(r) for r in recs]
    selected_thin, pending_thin = B._select_targets(thin, cap=40, now=NOW)
    thin_keys = [B._dedupe_key_of_thin(r) for r in selected_thin]

    listings = [Listing.model_construct(
        state=r["state"], county=r["county"], parcel_id=r["parcel_id"],
        street_address=r["street_address"], zip_code=r["zip_code"],
        case_number=r["case_number"], source_url=r["source_url"], source=r["source"],
        owner_name=r["owner_name"], sale_date=r["sale_date"], raw=r["raw"],
    ) for r in recs]
    targets = [li for li in listings
               if li.state == "SC" and E._county_code(li.county) is not None
               and li.owner_name and E._stale(li, NOW)]
    rates = E._source_hit_rates(listings, NOW)

    def _order(li):
        age = E._divorce_age_days(li, NOW)
        return (True, -age) if age is not None else (False, -E._yield_prior(li, rates))

    targets.sort(key=_order)
    assert pending_thin == len(targets)
    real_keys = [li.dedupe_key() for li in targets[:40]]
    assert thin_keys == real_keys


def test_select_targets_prefers_never_fetched_then_stalest_first():
    recs = [
        _sc_row(1, fetched_days_ago=5),     # fresh -- not stale (< 30d default window)
        _sc_row(2, fetched_days_ago=40),    # stale, age 40
        _sc_row(3, fetched_days_ago=None),  # never fetched -- always first
        _sc_row(4, fetched_days_ago=90),    # stale, age 90 -- staler than p2
    ]
    thin = [B._thin_row(r) for r in recs]
    selected, pending = B._select_targets(thin, cap=10, now=NOW)
    assert pending == 3  # p1 (fresh) excluded
    # never-fetched (p3) first, then stalest-first among the fetched (p4 age90 before p2 age40)
    keys = [B._dedupe_key_of_thin(r) for r in selected]
    assert keys[0] == _dedupe_key_of_rec(recs[2])   # never-fetched first
    assert keys[1] == _dedupe_key_of_rec(recs[3])   # then stalest (90d)
    assert keys[2] == _dedupe_key_of_rec(recs[1])   # then next-stalest (40d)


def test_select_targets_hot_tier_uses_the_short_refresh_window():
    # HOT tier -> 7-day refresh window instead of 30; 10 days ago is stale for HOT
    # but would NOT be stale under the default 30-day window.
    recs = [_sc_row(1, fetched_days_ago=10, tier="HOT")]
    thin = [B._thin_row(r) for r in recs]
    _, pending = B._select_targets(thin, cap=10, now=NOW)
    assert pending == 1


# --------------------------------------------------------------------------- #
# fetch_full_rows(): targeted, bounded, full-raw refetch
# --------------------------------------------------------------------------- #

def test_fetch_full_rows_returns_only_the_requested_keys_with_full_raw(tmp_path, monkeypatch):
    sibling_fields = {"tier": "warm", "score": 55, "stack": 2, "signals": ["recorded_debt"]}
    target = _sc_row(1, fetched_days_ago=40, distress_extra=sibling_fields)
    other = _sc_row(2, fetched_days_ago=40)  # eligible but NOT requested
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([target, other]))

    want = {_dedupe_key_of_rec(target)}
    candidates, keys, before = B.fetch_full_rows(tmp_path, want)

    assert len(candidates) == 1
    li = candidates[0]
    # full real raw dict, including distress_stack's sibling fields -- not a slim copy
    assert li.raw["distress_stack"]["tier"] == "warm"
    assert li.raw["distress_stack"]["score"] == 55
    assert li.raw["distress_stack"]["signals"] == ["recorded_debt"]
    assert before[0]["distress_stack"] == target["raw"]["distress_stack"]


def test_fetch_full_rows_never_touches_non_sc_rows(tmp_path, monkeypatch):
    nc = _nc_row(1)
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([nc]))
    # Even if an NC row's identity happened to be in `want`, the state=='SC'
    # pre-filter means it is never considered a candidate.
    want = {_dedupe_key_of_rec(nc)}
    candidates, keys, before = B.fetch_full_rows(tmp_path, want)
    assert candidates == []


def test_fetch_full_rows_is_bounded_by_want_keys_not_board_size(tmp_path, monkeypatch):
    rows = [_sc_row(i, fetched_days_ago=40) for i in range(200)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    want = {_dedupe_key_of_rec(rows[5]), _dedupe_key_of_rec(rows[17])}
    candidates, keys, before = B.fetch_full_rows(tmp_path, want)
    assert len(candidates) == 2


# --------------------------------------------------------------------------- #
# build_patches(): diff + dedupe_key collision guard + shallow-merge safety
# --------------------------------------------------------------------------- #

def test_build_patches_only_includes_rows_with_a_real_diff():
    rec_changed = _sc_row(1, fetched_days_ago=40)
    rec_unchanged = _sc_row(2, fetched_days_ago=40)
    candidates = []
    keys = []
    before = []
    for rec in (rec_changed, rec_unchanged):
        li = Listing.model_construct(**{k: rec.get(k) for k in B._IDENTITY_FIELDS},
                                      source=rec["source"], owner_name=rec["owner_name"],
                                      sale_date=rec["sale_date"], raw=copy.deepcopy(rec["raw"]))
        candidates.append(li)
        keys.append(B._dedupe_key(li))
        before.append(copy.deepcopy({k: li.raw.get(k) for k in B._RAW_WATCH_KEYS}))

    # simulate enrich_sc_divorce()'s _apply() on only the first candidate
    candidates[0].raw["divorce"] = {"fetched_at": NOW.isoformat(), "case_count": 0}

    patches, collisions = B.build_patches(candidates, keys, before)
    assert collisions == 0
    assert len(patches) == 1
    (key, patch), = patches.items()
    assert key == keys[0]
    assert patch["raw"]["divorce"]["case_count"] == 0


def test_build_patches_preserves_distress_stack_siblings_on_a_categories_append():
    """The RAW-UPDATE GOTCHA this module's docstring calls out: patch_existing_rows()
    merges a raw update only one level deep, so the patch for a row whose
    distress_stack.categories gained an append must carry the COMPLETE
    distress_stack (tier/score/stack/signals intact), never a partial dict."""
    sibling_fields = {"tier": "warm", "score": 55, "stack": 2, "signals": ["recorded_debt"]}
    rec = _sc_row(1, fetched_days_ago=40, distress_extra=sibling_fields)
    li = Listing.model_construct(**{k: rec.get(k) for k in B._IDENTITY_FIELDS},
                                  source=rec["source"], owner_name=rec["owner_name"],
                                  sale_date=rec["sale_date"], raw=copy.deepcopy(rec["raw"]))
    key = B._dedupe_key(li)
    before = [copy.deepcopy({k: li.raw.get(k) for k in B._RAW_WATCH_KEYS})]

    # mimic _apply()'s in-place append
    li.raw["divorce"] = {"fetched_at": NOW.isoformat(), "case_count": 1, "match": "agrees"}
    li.raw["distress_stack"]["categories"].append("divorce")

    patches, collisions = B.build_patches([li], [key], before)
    assert collisions == 0
    ds = patches[key]["raw"]["distress_stack"]
    assert ds["categories"] == ["divorce"]
    assert ds["tier"] == "warm" and ds["score"] == 55 and ds["signals"] == ["recorded_debt"]


def test_build_patches_drops_both_candidates_on_a_dedupe_key_collision():
    rec_a = _sc_row("dup", fetched_days_ago=40)
    rec_b = dict(rec_a)
    rec_b["source"] = "counties_sc.vacant_lot"  # different source, SAME identity fields
    candidates = []
    keys = []
    before = []
    for rec in (rec_a, rec_b):
        li = Listing.model_construct(**{k: rec.get(k) for k in B._IDENTITY_FIELDS},
                                      source=rec["source"], owner_name=rec["owner_name"],
                                      sale_date=rec["sale_date"], raw=copy.deepcopy(rec["raw"]))
        li.raw["divorce"] = {"fetched_at": NOW.isoformat(), "case_count": 0}
        candidates.append(li)
        k = B._dedupe_key(li)
        keys.append(k)
        before.append({kk: None for kk in B._RAW_WATCH_KEYS})
    assert keys[0] == keys[1]  # same identity -> same key, by construction

    patches, collisions = B.build_patches(candidates, keys, before)
    assert patches == {}
    assert collisions == 2


# --------------------------------------------------------------------------- #
# --dry-run: pass-1 only, zero network, zero writes
# --------------------------------------------------------------------------- #

def test_dry_run_never_calls_enrich_or_patch(tmp_path, monkeypatch, capsys):
    rows = [_sc_row(1, fetched_days_ago=40), _sc_row(2, fetched_days_ago=None)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_sc_divorce.py", "--dry-run"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    (tmp_path / "docs").mkdir(exist_ok=True)

    def _boom_enrich(*a, **kw):
        raise AssertionError("enrich_sc_divorce must not be called on a dry run")

    def _boom_patch(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called on a dry run")

    monkeypatch.setattr(B, "enrich_sc_divorce", _boom_enrich)
    monkeypatch.setattr(B, "patch_existing_rows", _boom_patch)

    rc = B.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "pending (never-checked or stale): 2" in out
    assert "DRY RUN" in out


# --------------------------------------------------------------------------- #
# A real round: patches built from exactly the searched/changed candidates,
# written once inside board_lock().
# --------------------------------------------------------------------------- #

def test_real_round_writes_patches_for_searched_rows_once(tmp_path, monkeypatch):
    rows = [_sc_row(1, fetched_days_ago=40), _sc_row(2, fetched_days_ago=None)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_sc_divorce.py", "--max-rounds", "1"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    (tmp_path / "docs").mkdir(exist_ok=True)

    async def _fake_enrich(candidates, max_lookups=None):
        now = datetime.now(timezone.utc)
        for li in candidates:
            li.raw["divorce"] = {"fetched_at": now.isoformat(), "case_count": 0}
        return {"pending": len(candidates), "targets": len(candidates),
                "searched": len(candidates), "with_divorce": 0, "cases_found": 0, "errors": 0}

    monkeypatch.setattr(B, "enrich_sc_divorce", _fake_enrich)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    calls = []

    def _fake_patch(patches, summary, docs_dir):
        calls.append(patches)
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)

    rc = B.main()
    assert rc == 0
    assert len(calls) == 1
    assert len(calls[0]) == 2  # both rows searched and changed


# --------------------------------------------------------------------------- #
# Round-to-round: a patched row is no longer selected on the next round's
# fresh re-scan -- no in-memory state carried between rounds, by design.
# --------------------------------------------------------------------------- #

def test_second_round_does_not_reselect_a_row_the_first_round_just_refreshed(tmp_path, monkeypatch):
    board = [_sc_row(1, fetched_days_ago=None), _sc_row(2, fetched_days_ago=None)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(board)))
    monkeypatch.setattr(sys, "argv", ["backfill_sc_divorce.py", "--max-rounds", "5"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    (tmp_path / "docs").mkdir(exist_ok=True)

    rounds_seen = []

    async def _fake_enrich(candidates, max_lookups=None):
        rounds_seen.append(sorted(li.parcel_id for li in candidates))
        now = datetime.now(timezone.utc)
        for li in candidates:
            li.raw["divorce"] = {"fetched_at": now.isoformat(), "case_count": 0}
        return {"pending": len(candidates), "targets": len(candidates),
                "searched": len(candidates), "with_divorce": 0, "cases_found": 0, "errors": 0}

    monkeypatch.setattr(B, "enrich_sc_divorce", _fake_enrich)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _fake_patch(patches, summary, docs_dir):
        # mutate the shared `board` list in place, as a real patch_existing_rows
        # would mutate the on-disk board -- so the NEXT scan_thin() re-read
        # reflects this round's own write.
        by_key = {_dedupe_key_of_rec(r): r for r in board}
        for key, patch in patches.items():
            row = by_key.get(key)
            if row is not None:
                row["raw"].update(patch["raw"])
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)

    rc = B.main()
    assert rc == 0
    # round 1 searches both never-fetched rows; by round 2 both are freshly
    # fetched (0 days ago) and no longer stale, so the backfill stops with
    # nothing left rather than re-searching them.
    assert rounds_seen == [["P1", "P2"]]


# --------------------------------------------------------------------------- #
# patch_with_lock_progress(): bounded board-lock wait with visible progress.
#
# Found 2026-12-21: board_lock(wait=3600, poll=10) retried silently for up to
# an hour on a busy lock -- zero output, zero CPU -- indistinguishable from a
# real hang (confirmed live twice: ps showed no CPU movement and lsof showed
# no open connections for the whole wait). The lock call itself was always
# bounded (BoardLockBusy does fire), so the fix is proportion + visibility,
# not a new timeout: shorter overall budget, retried in short sub-waits with
# a progress line printed between them.
# --------------------------------------------------------------------------- #

def test_patch_with_lock_progress_gives_up_within_budget_and_prints_progress(
        tmp_path, monkeypatch, capsys):
    # Tiny budget/interval so the test runs in well under a second, not 900s.
    monkeypatch.setattr(B, "_LOCK_TOTAL_WAIT_S", 0.3)
    monkeypatch.setattr(B, "_LOCK_PROGRESS_EVERY_S", 0.1)

    calls = []

    def _always_busy(*a, **kw):
        # A real board_lock(wait=W) blocks internally (polling) for up to W
        # seconds before raising -- mirror that pacing here, or this fake
        # returns instantly and the retry loop spins far more than a real
        # bounded wait ever would.
        calls.append(kw.get("wait"))
        time.sleep(kw.get("wait") or 0)
        raise B.BoardLockBusy(tmp_path / "docs", 999, "some_other_writer")

    monkeypatch.setattr(B, "board_lock", _always_busy)
    monkeypatch.setattr(B, "patch_existing_rows", lambda *a, **kw: pytest.fail(
        "must never patch -- the lock was never actually acquired"))

    B.patch_with_lock_progress(tmp_path, round_n=1, patches={"k1": {}}, collisions=0)

    # Retried more than once (progress is only visible if there's more than
    # one attempt) but a bounded, small number of times -- not spun forever.
    assert 1 < len(calls) < 20
    out = capsys.readouterr().out
    assert "still waiting on the board lock" in out  # at least one progress line
    assert "patches lost" in out and "redone next run" in out  # final give-up message
    assert "1 patches lost" in out  # len(patches) made it into the message


def test_patch_with_lock_progress_patches_once_lock_is_free(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())
    calls = []
    monkeypatch.setattr(B, "patch_existing_rows",
                         lambda patches, summary, docs_dir: calls.append(patches) or
                         {"applied": len(patches)})

    B.patch_with_lock_progress(tmp_path, round_n=1, patches={"k1": {}, "k2": {}}, collisions=0)

    assert len(calls) == 1
    assert calls[0] == {"k1": {}, "k2": {}}


def test_main_does_not_hang_or_crash_when_lock_stays_busy_all_run(tmp_path, monkeypatch):
    """The BoardLockBusy-catch path main() depends on, exercised through main()
    itself (not mocked away with _NullCtx like the other main() tests) -- the
    gap that let the opaque 3600s wait ship unnoticed in the first place."""
    monkeypatch.setattr(B, "_LOCK_TOTAL_WAIT_S", 0.2)
    monkeypatch.setattr(B, "_LOCK_PROGRESS_EVERY_S", 0.1)

    rows = [_sc_row(1, fetched_days_ago=40)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_sc_divorce.py", "--max-rounds", "1"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    (tmp_path / "docs").mkdir(exist_ok=True)

    async def _fake_enrich(candidates, max_lookups=None):
        now = datetime.now(timezone.utc)
        for li in candidates:
            li.raw["divorce"] = {"fetched_at": now.isoformat(), "case_count": 0}
        return {"pending": len(candidates), "targets": len(candidates),
                "searched": len(candidates), "with_divorce": 0, "cases_found": 0, "errors": 0}

    monkeypatch.setattr(B, "enrich_sc_divorce", _fake_enrich)

    def _always_busy(*a, **kw):
        time.sleep(kw.get("wait") or 0)
        raise B.BoardLockBusy(tmp_path / "docs", 999, "some_other_writer")

    monkeypatch.setattr(B, "board_lock", _always_busy)

    rc = B.main()  # must return, not hang, even though every lock attempt fails
    assert rc == 0
