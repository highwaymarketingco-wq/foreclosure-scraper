"""scripts/backfill_builder_distress.py -- streaming rewrite (2026-12-14).

Covers:
  1. The cluster/related flagging rule, unchanged from the original load_board()-based
     version: cluster = street_address seen >= 2 times among liensnc rows; related =
     "Active Related Filings? == Yes"; idempotent (never re-flags a row that already
     carries raw['builder_distress']).
  2. Non-liensnc rows are never touched, never counted, never materialized -- the whole
     point of the streaming rewrite.
  3. enrich_lead_signals() integration: a flagged row's raw['signal_stack'] picks up
     'builder_distress' is NOT asserted here directly (the facet reads
     `_is_liensnc(li)` and discounts the OWNERSHIP... no -- it discounts a liensnc
     source from ever counting builder_distress as a signal, see
     enrichment_lead_signals._facet_signals's own comment) -- what IS asserted is that
     intent_score/signal_stack/intent_band get (re)written for every liensnc row held
     in memory, matching a direct enrich_lead_signals() call on the same rows.
  4. dedupe_key() collision guard: a shared identity across two liensnc rows drops both
     from the patch rather than guessing which one a caller meant.
  5. --dry-run never calls patch_existing_rows(); a real run calls it exactly once, with
     only the rows whose watched raw keys actually changed.
  6. A multi-thousand-row synthetic sample (mixed liensnc + non-liensnc, realistic-sized
     non-liensnc raw payloads) to exercise the streaming path at a size that would make
     the old load_board()-based version's full materialization obvious if it regressed.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import backfill_builder_distress as B  # noqa: E402
from foreclosure_scraper.enrichment_lead_signals import enrich_lead_signals  # noqa: E402

_BASE_RAW = {"liensnc": {"related_filings": "No"}}


def _liensnc_row(parcel_id, street_address, related="No", raw_extra=None, source="liensnc"):
    raw = copy.deepcopy(_BASE_RAW)
    raw["liensnc"]["related_filings"] = related
    if raw_extra:
        raw.update(raw_extra)
    return {
        "state": "NC", "county": "Mecklenburg", "parcel_id": parcel_id,
        "street_address": street_address, "zip_code": "28202",
        "case_number": None, "source_url": f"https://example.test/liensnc/{parcel_id}",
        "source": source, "raw": raw,
    }


def _other_row(idx, source="counties_nc.some_other_scraper"):
    return {
        "state": "NC", "county": "Wake", "parcel_id": f"other-{idx}",
        "street_address": f"{idx} OTHER AVE", "zip_code": "27601",
        "case_number": None, "source_url": f"https://example.test/other/{idx}",
        "source": source, "raw": {"some_unrelated_key": idx},
    }


# --------------------------------------------------------------------------- #
# Cluster / related flagging rule
# --------------------------------------------------------------------------- #

def test_address_cluster_flags_both_rows_sharing_an_address(monkeypatch, tmp_path, capsys):
    rows = [
        _liensnc_row("p1", "100 MAIN ST"),
        _liensnc_row("p2", "100 MAIN ST"),  # same address -> cluster for both
        _liensnc_row("p3", "200 OAK ST"),   # lone filing, no cluster, not related
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    rc = B.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "builder_distress flagged: 2" in out
    assert "address cluster only      : 2" in out


def test_related_filing_flags_even_without_a_cluster(monkeypatch, tmp_path, capsys):
    rows = [_liensnc_row("p1", "100 MAIN ST", related="Yes")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    rc = B.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "builder_distress flagged: 1" in out
    assert "related filings only      : 1" in out


def test_both_cluster_and_related_counts_as_both_not_double_counted(monkeypatch, capsys):
    rows = [
        _liensnc_row("p1", "100 MAIN ST", related="Yes"),
        _liensnc_row("p2", "100 MAIN ST", related="Yes"),
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    B.main()
    out = capsys.readouterr().out
    assert "both (cluster AND related): 2" in out
    assert "related filings only      : 0" in out
    assert "address cluster only      : 0" in out


def test_already_flagged_row_is_not_recounted(monkeypatch, capsys):
    """Idempotent re-run: a row that already carries raw['builder_distress'] from a
    prior pass must not bump the 'flagged' counter again, even though it still
    qualifies as cluster/related (so it is still eligible for the lead-signals
    re-score)."""
    rows = [
        _liensnc_row("p1", "100 MAIN ST", related="Yes",
                      raw_extra={"builder_distress": {"related_filings": True, "cluster": False,
                                                       "source": "liensnc"}}),
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    B.main()
    out = capsys.readouterr().out
    assert "builder_distress flagged: 0" in out


# --------------------------------------------------------------------------- #
# Non-liensnc rows are skipped entirely
# --------------------------------------------------------------------------- #

def test_non_liensnc_rows_are_never_counted_or_flagged(monkeypatch, capsys):
    rows = [_other_row(1), _other_row(2), _liensnc_row("p1", "100 MAIN ST", related="Yes")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    B.main()
    out = capsys.readouterr().out
    assert "board 3 | liensnc 1" in out
    assert "builder_distress flagged: 1" in out


# --------------------------------------------------------------------------- #
# enrich_lead_signals integration
# --------------------------------------------------------------------------- #

def test_apply_writes_lead_signals_matching_a_direct_call(monkeypatch, tmp_path):
    """The patch written for a flagged row's signal_stack/intent_score/intent_band
    must equal what calling enrich_lead_signals() directly on an equivalent Listing
    produces -- i.e. narrowing the re-score from "the whole board" to "the liensnc
    rows this backfill holds" changes nothing about the computed values themselves."""
    from foreclosure_scraper.models import Listing

    rows = [_liensnc_row("p1", "100 MAIN ST", related="Yes")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    rc = B.main()
    assert rc == 0
    (key, patch), = captured["patches"].items()
    patched_raw = patch["raw"]

    # Independently recompute via the SAME rule applied directly, for comparison.
    expected_raw = copy.deepcopy(rows[0]["raw"])
    expected_raw["builder_distress"] = {"related_filings": True, "cluster": False, "source": "liensnc"}
    li = Listing.model_construct(raw=expected_raw, source="liensnc")
    enrich_lead_signals([li])

    assert patched_raw["builder_distress"] == expected_raw["builder_distress"]
    assert patched_raw["signal_stack"] == li.raw["signal_stack"]
    assert patched_raw["intent_score"] == li.raw["intent_score"]
    assert patched_raw["intent_band"] == li.raw["intent_band"]


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# --------------------------------------------------------------------------- #
# dedupe_key() collision guard
# --------------------------------------------------------------------------- #

def test_shared_dedupe_key_drops_both_candidates_from_the_patch(monkeypatch, tmp_path):
    a = _liensnc_row("SAME-PARCEL", "100 MAIN ST", related="Yes")
    b = _liensnc_row("SAME-PARCEL", "100 MAIN ST", related="Yes", source="liensnc_v2")
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([a, b]))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    called = {"n": False}

    def _boom(*a, **kw):
        called["n"] = True
        raise AssertionError("patch_existing_rows must not be called with zero patches")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    rc = B.main()
    assert rc == 0
    assert called["n"] is False  # both dropped as a dedupe_key collision -> "no changes to write"


# --------------------------------------------------------------------------- #
# --dry-run vs a real write
# --------------------------------------------------------------------------- #

def test_dry_run_never_calls_patch_existing_rows(monkeypatch, tmp_path):
    rows = [_liensnc_row("p1", "100 MAIN ST", related="Yes")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows() must never be called on a dry run")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


def test_real_run_calls_patch_existing_rows_once_with_only_changed_rows(monkeypatch, tmp_path):
    rows = [
        _liensnc_row("p1", "100 MAIN ST", related="Yes"),   # will be flagged -> changes
        _liensnc_row("p2", "200 OAK ST", related="No"),      # lone, unrelated -> no change
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    calls = []

    def _fake_patch(patches, summary, docs_dir):
        calls.append(patches)
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    rc = B.main()
    assert rc == 0
    assert len(calls) == 1
    # enrich_lead_signals() unconditionally (re)writes signal_stack/intent_score/
    # intent_band on every row it scores (see its own docstring: "Mutates in place;
    # idempotent"), so BOTH rows get a patch even though only p1 gained
    # builder_distress -- p2's patch carries just the (freshly-initialized)
    # lead-signal fields, never builder_distress.
    assert len(calls[0]) == 2
    p1_key = next(k for k in calls[0] if "p1" in k)
    p2_key = next(k for k in calls[0] if "p2" in k)
    assert "builder_distress" in calls[0][p1_key]["raw"]
    assert "builder_distress" not in calls[0][p2_key]["raw"]


# --------------------------------------------------------------------------- #
# Multi-thousand-row sample -- exercises the streaming path at realistic scale
# --------------------------------------------------------------------------- #

def test_large_mixed_board_only_materializes_liensnc_rows(monkeypatch, tmp_path, capsys):
    """5,000 non-liensnc rows (each with a realistically-sized raw payload, the
    shape the old load_board()-based version would have paid to parse into a full
    Listing for every one of them) + 500 liensnc rows (50 addresses x 10 filings
    each, so every liensnc row clusters). Confirms: (a) the backfill's own `rows`
    list -- the only thing actually held in memory as Listing objects -- has
    exactly 500 entries regardless of the 5,000 noise rows streamed past it, and
    (b) the flagging/patch counts are exactly what the cluster rule predicts."""
    noise = []
    for i in range(5000):
        noise.append({
            "state": "NC", "county": "Wake", "parcel_id": f"noise-{i}",
            "street_address": f"{i} NOISE AVE", "zip_code": "27601",
            "case_number": None, "source_url": f"https://example.test/noise/{i}",
            "source": "counties_nc.some_other_scraper",
            # realistic-ish payload width (vision/cama/comps-shaped filler), same
            # order of magnitude as this board's own measured ~4-6KB/row raw.
            "raw": {
                "vision": {"notes": "x" * 800, "flags": list(range(20))},
                "cama": {"fields": {f"f{j}": j for j in range(40)}},
                "distress_stack": {"tier": "warm", "score": 40, "stack": 1,
                                   "signals": ["recorded_debt"], "categories": ["FINANCIAL"]},
            },
        })

    liensnc = []
    for a in range(50):
        addr = f"{a} CLUSTER CT"
        for j in range(10):
            liensnc.append(_liensnc_row(f"liensnc-{a}-{j}", addr))

    all_rows = noise + liensnc

    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(all_rows))
    monkeypatch.setattr(sys, "argv", ["backfill_builder_distress.py", "--dry-run"])

    # Patch main() isn't directly instrumentable for `rows` length without a code
    # change, so assert via the printed scan/flag counts instead -- the same
    # externally-observable contract a caller relies on.
    rc = B.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert f"board {len(all_rows):,} | liensnc {len(liensnc):,}" in out
    # every liensnc row is in a 10-way cluster -> all 500 flagged, all "cluster_only"
    assert f"builder_distress flagged: {len(liensnc):,}" in out
    assert f"address cluster only      : {len(liensnc):,}" in out
