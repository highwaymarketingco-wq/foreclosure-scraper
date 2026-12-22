"""Pure-logic tests for scripts/backfill_rod_lien_priority_sweep.py: the board-scan
generalization of _candidates() to an arbitrary county set, the _status_fn dispatch that
reaches every ROD_CONFIG vendor module's truncation-aware search synchronously (never through
rod/nc_platform.py's broken CountyFusion async wrapper -- see the module docstring), and the
same "patches must be nested under raw" regression this lane has already needed once."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_rod_lien_priority_sweep as mod  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.rod.sc_polite import LookupBudget  # noqa: E402


def _rec(state="NC", county="Durham", raw=None, **extra):
    row = {"state": state, "county": county, "raw": raw if raw is not None else {"rod": {"found": True}},
           "source": "x", "source_url": "u", "listing_type": "foreclosure_sale",
           "defendant": "JOHN SMITH"}
    row.update(extra)
    return row


TARGET = ("NC", "Durham")


def test_candidates_excludes_rows_outside_the_target_set(monkeypatch):
    rows = [
        _rec(state="NC", county="Wake"),   # not a sweep target
        _rec(state="NC", county="Durham"),  # eligible
    ]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod.candidates(Path("/unused"), {TARGET: object()})
    assert len(out[TARGET]) == 1


def test_candidates_excludes_rows_without_rod_gate(monkeypatch):
    rows = [_rec(raw={})]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod.candidates(Path("/unused"), {TARGET: object()})
    assert out[TARGET] == []


def test_candidates_never_reclobbers_an_existing_lien_priority(monkeypatch):
    rows = [_rec(raw={"rod": {"found": True}, "lien_priority": {"foreclosing_position": 1}})]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod.candidates(Path("/unused"), {TARGET: object()})
    assert out[TARGET] == []


def test_candidates_tolerates_a_county_suffix(monkeypatch):
    rows = [_rec(county="Durham County")]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    out = mod.candidates(Path("/unused"), {TARGET: object()})
    assert len(out[TARGET]) == 1


def test_build_targets_excludes_already_done_and_excluded_counties():
    targets = mod.build_targets()
    for key in mod._ALREADY_DONE | mod._EXCLUDED:
        assert key not in targets


def test_build_targets_recovers_polk_via_the_nc_cott_v4_override():
    # rod/cott.py (ROD_CONFIG's own module name for Polk) has no ADAPTER/make_searcher of its
    # own; its own search_by_name_status() just delegates to nc_cott_v4.ADAPTER for this
    # county, so the override must point there directly instead of dropping Polk.
    targets = mod.build_targets()
    assert ("NC", "Polk") in targets
    assert targets[("NC", "Polk")].__name__.endswith("nc_cott_v4")


def test_build_targets_skips_vendors_with_no_status_interface():
    targets = mod.build_targets()
    assert ("SC", "Greenville") not in targets  # publicsearch: in _NO_STATUS_FN


class _FakeAdapterModule:
    """Stand-in for an rod/nc_*.py module: .ADAPTER exposes search_by_name_status_sync
    directly, the same interface _status_fn must reach without going through the module's
    (possibly broken, see CountyFusion) async wrapper."""

    def __init__(self, responses):
        self._responses = list(responses)

        class _Adapter:
            def search_by_name_status_sync(_self, state, county, name, max_docs=30):
                return self._responses.pop(0)
        self.ADAPTER = _Adapter()
        self.__name__ = "fake_nc_module"


class _FakeSearcherModule:
    """Stand-in for an rod/sc_*.py module with only make_searcher() (acclaim_names/sc_lookup/
    sc_online_record_system/sc_cott_esearch's own shape): _status_fn must fall back to
    sc_chain.run_search_status() against it directly."""

    PLATFORM = "fake_sc_platform"
    __name__ = "fake_sc_module"

    def __init__(self, responses):
        self._responses = list(responses)

    def make_searcher(self, state, county, session=None):
        def searcher(query, mode, extra):
            return self._responses.pop(0)
        return searcher


class _RawDocs(list):
    def __init__(self, items=(), truncated=False):
        super().__init__(items)
        self.truncated = truncated


def test_status_fn_dispatches_to_adapter_sync_when_present():
    fake = _FakeAdapterModule([([], "ok", False)])
    fn = mod._status_fn(fake, LookupBudget(cap=10))
    assert fn("NC", "Durham", "JOHN SMITH", max_docs=30) == ([], "ok", False)


def test_status_fn_dispatches_to_make_searcher_via_run_search_status():
    fake = _FakeSearcherModule([_RawDocs([], truncated=False)])
    fn = mod._status_fn(fake, LookupBudget(cap=10))
    docs, status, truncated = fn("SC", "TestCounty", "JOHN SMITH", max_docs=30)
    assert status == "ok" and truncated is False


def test_status_fn_none_for_a_vendor_with_neither_interface():
    class _Bare:
        __name__ = "bare"
    assert mod._status_fn(_Bare(), LookupBudget(cap=10)) is None


def _candidate_row(key, name, state="NC", county="Durham"):
    li = Listing.model_construct(
        state=state, county=county, defendant=name, source="x", source_url=key,
        listing_type=ListingType.FORECLOSURE_SALE, raw={"rod": {"found": True}})
    return key, li


def test_process_county_counts_truncated_separately_from_stamped_and_no_owner():
    target = ("NC", "Durham")
    cands = [
        _candidate_row("k_trunc", "JOHN TRUNCATED SMITH"),
        _candidate_row("k_stamp", "JANE STAMPED DOE"),
        _candidate_row("k_noowner", ""),
    ]
    fake = _FakeAdapterModule([
        ([], "ok", True),   # k_trunc: too-broad query, not a real zero-liens result
        ([], "ok", False),  # k_stamp: genuine search, writes lien_priority
    ])
    patches, totals = mod.process_county("NC", "Durham", fake, cands, "2026-12-21T00:00:00+00:00")
    assert totals["stamped"] == 1
    assert totals["truncated"] == 1
    assert totals["no_owner"] == 1
    assert len(patches) == 1


def test_process_county_writes_patches_nested_under_raw():
    target = ("NC", "Durham")
    cands = [_candidate_row("k_stamp", "JANE STAMPED DOE")]
    fake = _FakeAdapterModule([([], "ok", False)])
    patches, _ = mod.process_county("NC", "Durham", fake, cands, "2026-12-21T00:00:00+00:00")
    patch = patches["k_stamp"]
    # Same correctness property this lane has already needed a dedicated regression test for
    # (scripts/backfill_rod_lien_priority.py, tests/test_backfill_lien_stack_boardwide.py):
    # patch_existing_rows() merges a patch's "raw" sub-key into the row's raw dict, so a bare
    # top-level key would never be visible to raw.get("lien_priority") on reread.
    assert set(patch) == {"raw"}
    assert "lien_priority" in patch["raw"]
    assert "rod_docs" in patch["raw"]


def test_main_list_prints_table_without_writing(monkeypatch, capsys):
    target = ("NC", "Durham")
    cands = [_candidate_row("k1", "JANE DOE")]
    monkeypatch.setattr(mod, "build_targets", lambda: {target: _FakeAdapterModule([])})
    monkeypatch.setattr(mod, "candidates", lambda docs_dir, targets: {target: cands})
    monkeypatch.setattr(sys, "argv", ["prog", "--list"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "NC Durham: 1" in out


def test_main_nothing_left_returns_exit_code_3(monkeypatch, capsys):
    target = ("NC", "Durham")
    monkeypatch.setattr(mod, "build_targets", lambda: {target: _FakeAdapterModule([])})
    monkeypatch.setattr(mod, "candidates", lambda docs_dir, targets: {target: []})
    monkeypatch.setattr(sys, "argv", ["prog"])

    assert mod.main() == 3
    assert "nothing left to do" in capsys.readouterr().out


def test_main_county_flag_refuses_a_county_with_no_eligible_rows(monkeypatch, capsys):
    target = ("NC", "Durham")
    other = ("SC", "NoSuchCounty")
    cands = [_candidate_row("k1", "JANE DOE")]
    monkeypatch.setattr(mod, "build_targets",
                        lambda: {target: _FakeAdapterModule([]), other: _FakeAdapterModule([])})
    monkeypatch.setattr(mod, "candidates", lambda docs_dir, targets: {target: cands, other: []})
    monkeypatch.setattr(sys, "argv", ["prog", "--county", "SC:NoSuchCounty"])

    assert mod.main() == 1
    assert "REFUSING" in capsys.readouterr().out


def test_main_dry_run_never_calls_board_lock_or_patch_existing_rows(monkeypatch, capsys):
    target = ("NC", "Durham")
    cands = [_candidate_row("k1", "JANE DOE")]
    fake = _FakeAdapterModule([([], "ok", False)])
    monkeypatch.setattr(mod, "build_targets", lambda: {target: fake})
    monkeypatch.setattr(mod, "candidates", lambda docs_dir, targets: {target: cands})

    def boom(*a, **kw):
        raise AssertionError("must not write during --dry-run")
    monkeypatch.setattr(mod, "board_lock", boom)
    monkeypatch.setattr(mod, "patch_existing_rows", boom)
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run", "--county", "NC:Durham"])

    assert mod.main() == 0
    assert "DRY RUN -- nothing written." in capsys.readouterr().out


def test_main_writes_through_board_lock_when_not_dry_run(monkeypatch):
    target = ("NC", "Durham")
    cands = [_candidate_row("k1", "JANE DOE")]
    fake = _FakeAdapterModule([([], "ok", False)])
    monkeypatch.setattr(mod, "build_targets", lambda: {target: fake})
    monkeypatch.setattr(mod, "candidates", lambda docs_dir, targets: {target: cands})
    monkeypatch.setattr(mod, "board_patch_size_state", lambda docs_dir: {"ok": True})

    captured = {}

    @contextmanager
    def fake_lock(*a, **kw):
        yield

    def fake_patch(patches, summary, docs_dir=None):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "board_lock", fake_lock)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(sys, "argv", ["prog", "--county", "NC:Durham"])

    assert mod.main() == 0
    assert "k1" in captured["patches"]
